"""Phase 2 真机 UI 回放:按 profile 生成 live 计划,在真实浏览器回放 N 轮。

live 计划来自 ``phase2_profile_case_set.generate_cases`` 里的正序用例
(dialog_positive / async_positive / route_hop / route_landing),逐条:

* dialog: page 打开 → (可选页签) → 点 trigger → 断言可见弹窗且文案含 title → 点「取消」→ 断言弹窗归零;
* async : page 打开 → (可选页签) → 断言观测到 profile 异步接口 path 的 200 响应;
* route : page 跳转/直达 → 断言最终 URL 路由等于期望路由且正文非空。

只读:只点开/关弹窗、切页签、打开页面,不点 确定/保存/提交,不产生写操作。
会话文件仅作为 storage_state 路径传给 Playwright,不读取/不落盘其内容。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.page_state_model import build_state_model, route_of  # noqa: E402
from core.scenario_planner import compile_scenario  # noqa: E402
from core.wait_policy import WAIT, pause  # noqa: E402

try:
    import phase2_profile_case_set as case_set
except ImportError:  # pragma: no cover - 以 scripts.xxx 包路径导入时
    from scripts import phase2_profile_case_set as case_set

DIALOG_SEL = (
    "[role=dialog]:visible, dialog:visible, .modal:visible, .drawer:visible, "
    ".hi-v5-modal:visible, .hi-v5-drawer:visible, .hi-v5-drawer-content:visible"
)


def clean_target(raw: Any) -> str:
    """步骤 target 去掉「」引号/首尾空白(步骤散文用「」包控件名)。"""
    return str(raw or "").strip().strip("「」\"'“”").strip()


def is_login_redirect(url: Any, base_url: Any) -> bool:
    """落点是否被重定向到登录页:host 变了,或同 host 但路由是 /login(CAS 会话失效)。"""
    parsed = urlparse(str(url or ""))
    base = urlparse(str(base_url or ""))
    if not parsed.netloc:
        return False
    if base.netloc and parsed.netloc.lower() != base.netloc.lower():
        return True
    route = route_of(url)
    return route == "/login" or route.startswith("/login/")


def build_live_plan(profile: dict, model: dict | None = None) -> tuple[list[dict], list[dict]]:
    """从生成的用例筛出可真机回放的正序用例,返回 (live_cases, skipped)。"""
    model = model or build_state_model(profile)
    cases, skipped = case_set.generate_cases(profile, model)
    dialogs = {spec["name"]: spec for spec in case_set._dialog_specs(profile)}
    live: list[dict] = []
    for case in cases:
        kind = case.get("kind")
        entry: dict = {
            "id": f"LIVE-{case['id']}", "case_id": case["id"],
            "category": case["category"], "kind": kind, "title": case["title"],
            "steps_text": case["steps_text"],
            "steps": compile_scenario(case["steps_text"], profile)["steps"],
        }
        if kind == "dialog_positive":
            spec = dialogs.get(case["dialog"]) or {}
            entry.update({"dialog": case["dialog"], "trigger": case["trigger"],
                          "dialog_title": spec.get("title") or case.get("dialog_title") or ""})
        elif kind == "async_positive":
            entry["async_path"] = case["async_path"]
        elif kind in ("route_hop", "route_landing"):
            entry["expect_route"] = case["expect_route"]
        else:
            continue  # 错序拦截用例只做状态机校验,不在真机复现 loading/async 中间态
        live.append(entry)
    return live, skipped


def evaluate_live_case(live_case: dict, observations: list[dict],
                       responses: list[dict]) -> dict:
    """按 live kind 对一轮回放的观测/响应做判定,返回 {status, detail}。"""
    kind = live_case.get("kind")
    if kind == "dialog_positive":
        trigger = live_case.get("trigger") or ""
        title = live_case.get("dialog_title") or ""
        steps = live_case.get("steps") or []
        trigger_obs = None
        for step, obs in zip(steps, observations):
            if step.get("action") == "click" and clean_target(step.get("target")) == trigger:
                trigger_obs = obs
                break
        if trigger_obs is None:
            return {"status": "FAILED", "detail": "回放步骤里找不到触发点击"}
        problems: list[str] = []
        if int(trigger_obs.get("dialog_count") or 0) < 1:
            problems.append("点击触发后未观察到可见弹窗")
        if title and title not in str(trigger_obs.get("dialog_text") or ""):
            problems.append(f"弹窗文案不含标题「{title}」")
        final = observations[-1] if observations else {}
        if int(final.get("dialog_count") or 0) != 0:
            problems.append("关闭后弹窗仍可见")
        return {"status": "FAILED" if problems else "PASSED", "detail": "; ".join(problems)}
    if kind == "async_positive":
        path = live_case.get("async_path") or ""
        hits = [r for r in responses
                if r.get("path") == path and int(r.get("status") or 0) == 200]
        if hits:
            return {"status": "PASSED", "detail": f"观测到 {path} 200 x{len(hits)}"}
        return {"status": "FAILED", "detail": f"未观测到 200 响应 {path}"}
    if kind in ("route_hop", "route_landing"):
        final = observations[-1] if observations else {}
        url = str(final.get("url") or "")
        want = str(live_case.get("expect_route") or "")
        problems = []
        if route_of(url) != want:
            problems.append(f"落点路由 {route_of(url)} != {want}")
        if int(final.get("body_length") or 0) <= 0:
            problems.append("页面正文为空")
        return {"status": "FAILED" if problems else "PASSED", "detail": "; ".join(problems)}
    return {"status": "FAILED", "detail": f"未知 live kind: {kind}"}


def _observe(page) -> dict:
    dialog = page.locator(DIALOG_SEL)
    count = dialog.count()
    text = ""
    if count:
        try:
            text = " ".join((dialog.first.inner_text(timeout=1200) or "").split())[:500]
        except Exception:  # noqa: BLE001
            text = ""
    try:
        body_length = len(page.locator("body").inner_text(timeout=2000) or "")
    except Exception:  # noqa: BLE001
        body_length = 0
    return {"url": page.url, "dialog_count": count, "dialog_text": text,
            "body_length": body_length}


def _execute_live_case(page, live_case: dict, base_url: str, timeout_ms: int) -> dict:
    """在 page 上按 compiled steps 执行一条 live 用例,返回 {id, status, detail, observations, responses}。"""
    from core.ui_actions import replay as ui_replay_actions

    responses: list[dict] = []

    def on_response(resp):
        try:
            if resp.request.resource_type in ("xhr", "fetch"):
                responses.append({"path": urlparse(resp.url).path, "status": resp.status})
        except Exception:  # noqa: BLE001
            pass

    page.on("response", on_response)
    observations: list[dict] = []
    steps = live_case.get("steps") or []
    tabs = set(live_case.get("_tabs") or [])
    error = ""
    expired = False
    for step in steps:
        action = step.get("action")
        if action == "page":
            target = str(step.get("target") or "")
            absolute = target if target.startswith("http") else base_url.rstrip("/") + target
            try:
                page.goto(absolute, wait_until="domcontentloaded", timeout=timeout_ms)
            except Exception as exc:  # noqa: BLE001
                error = f"goto 失败: {str(exc)[:160]}"
                observations.append(_observe(page))
                break
            pause(page, WAIT.page_boot)
        elif action == "click":
            target = clean_target(step.get("target"))
            click = [{"action": "click", "text": target}]
            result = ui_replay_actions(page, click)
            if not result or not result[0].get("ok"):
                error = f"点击「{target}」失败: {str((result or [{}])[0].get('error') or '')[:160]}"
                observations.append(_observe(page))
                break
            pause(page, WAIT.nav if target in tabs else WAIT.page_boot)
        else:
            continue
        observations.append(_observe(page))
        if is_login_redirect(page.url, base_url):
            expired = True
            error = "会话失效:被重定向到登录页(需先刷新登录态再回放)"
            break
    if expired:
        verdict = {"status": "SESSION_EXPIRED", "detail": error}
    else:
        verdict = evaluate_live_case(live_case, observations, responses) if not error \
            else {"status": "FAILED", "detail": error}
    return {"id": live_case["id"], "case_id": live_case.get("case_id"),
            "category": live_case.get("category"), "kind": live_case.get("kind"),
            "title": live_case.get("title"), "status": verdict["status"],
            "detail": verdict.get("detail") or "",
            "observations": observations, "responses": responses}


def _preflight_session(page, base_url: str, timeout_ms: int) -> dict:
    """回放前探一下会话:打开 base_url,若被重定向到登录页则判会话失效,不再跑业务用例。"""
    try:
        page.goto(base_url.rstrip("/") + "/", wait_until="domcontentloaded", timeout=timeout_ms)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "reason": f"goto base_url 失败: {str(exc)[:160]}", "url": page.url}
    pause(page, WAIT.page_boot)
    if is_login_redirect(page.url, base_url):
        return {"ok": False, "reason": "会话失效:打开首屏即被重定向到登录页", "url": page.url}
    return {"ok": True, "reason": "", "url": page.url}


def run_replay(profile: dict, session: Any, *, rounds: int = 5,
               headless: bool = True, timeout_ms: int = 30000) -> dict:
    """真机回放 N 轮:每轮对每条 live 用例开新 page 执行,汇总通过率。"""
    from playwright.sync_api import sync_playwright

    model = build_state_model(profile)
    plan, skipped = build_live_plan(profile, model)
    base_url = str(profile.get("base_url") or "").rstrip("/")
    tabs = [str(tab) for tab in (profile.get("tabs") or [])]
    for item in plan:
        item["_tabs"] = tabs
    by_category: dict[str, dict] = {}
    per_round: list[dict] = []
    preflight: dict = {"ok": True, "reason": "", "url": ""}
    aborted_reason = ""
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=headless)
        context = browser.new_context(storage_state=str(session),
                                      viewport={"width": 1600, "height": 900})
        preflight_page = context.new_page()
        try:
            preflight = _preflight_session(preflight_page, base_url, timeout_ms)
        finally:
            preflight_page.close()
        if not preflight["ok"]:
            aborted_reason = str(preflight["reason"])
        for round_index in range(1, int(rounds) + 1):
            if aborted_reason:
                break
            results: list[dict] = []
            for live_case in plan:
                page = context.new_page()
                try:
                    result = _execute_live_case(page, live_case, base_url, timeout_ms)
                finally:
                    page.close()
                results.append(result)
                if result["status"] == "SESSION_EXPIRED":
                    aborted_reason = f"第 {round_index} 轮 {result['id']} 时{result['detail']}"
                    break
            passed = sum(1 for item in results if item["status"] == "PASSED")
            per_round.append({"round": round_index, "total": len(results),
                              "passed": passed, "cases": results})
        context.close()
        browser.close()
    total_runs = sum(item["total"] for item in per_round)
    passed_runs = sum(item["passed"] for item in per_round)
    for entry in per_round:
        for item in entry["cases"]:
            bucket = by_category.setdefault(item["category"], {"total": 0, "passed": 0})
            bucket["total"] += 1
            bucket["passed"] += int(item["status"] == "PASSED")
    binding = {
        item["id"]: compile_scenario(item["steps_text"], profile)["binding"]
        for item in plan
    }
    bound_total = sum(item["total"] for item in binding.values())
    bound_ok = sum(item["bound"] for item in binding.values())
    session_expired = bool(aborted_reason)
    return {
        "schema_version": 1,
        "generated_at": datetime.now().replace(microsecond=0).isoformat(),
        "mode": "live_ui_replay",
        "profile": str(profile.get("site") or ""),
        "rounds": int(rounds),
        "rounds_completed": len(per_round),
        "headless": bool(headless),
        "session_preflight": {"ok": bool(preflight.get("ok")),
                              "reason": str(preflight.get("reason") or "")},
        "session_expired": session_expired,
        "aborted_reason": aborted_reason,
        "live_cases": [{k: v for k, v in item.items() if k != "_tabs"} for item in plan],
        "binding": {"total": bound_total, "bound": bound_ok,
                    "ratio": round(bound_ok / bound_total, 4) if bound_total else 0.0,
                    "per_case": binding},
        "skipped": skipped,
        "total_case_runs": total_runs, "passed": passed_runs,
        "pass_rate": round(passed_runs / total_runs, 4) if total_runs else 0.0,
        "by_category": by_category,
        "rounds_all_passed": (not session_expired and len(per_round) == int(rounds)
                              and all(entry["passed"] == entry["total"] for entry in per_round)),
        "per_round": per_round,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 2 真机 UI 回放(弹窗/异步/路由 live 用例)")
    parser.add_argument("--profile", required=True, help="PageProfile YAML 路径")
    parser.add_argument("--session", required=True, help="storage_state 会话文件路径(只传给浏览器)")
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--out", default=None)
    parser.add_argument("--headed", action="store_true", help="非 headless 运行")
    parser.add_argument("--timeout-ms", type=int, default=30000)
    parser.add_argument("--json", action="store_true", help="stdout 输出完整报告")
    args = parser.parse_args(argv)
    profile = case_set.load_profile(args.profile)
    report = run_replay(profile, args.session, rounds=args.rounds,
                        headless=not args.headed, timeout_ms=args.timeout_ms)
    out = Path(args.out) if args.out else (
        ROOT / "workspace" / "reports" / "phase2-acceptance" / "profile-ui-replay.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(json.dumps({"out": str(out), "rounds": report["rounds"],
                          "rounds_completed": report["rounds_completed"],
                          "total_case_runs": report["total_case_runs"],
                          "passed": report["passed"], "pass_rate": report["pass_rate"],
                          "binding": {"total": report["binding"]["total"],
                                      "bound": report["binding"]["bound"],
                                      "ratio": report["binding"]["ratio"]},
                          "by_category": report["by_category"],
                          "rounds_all_passed": report["rounds_all_passed"],
                          "session_expired": report["session_expired"],
                          "aborted_reason": report["aborted_reason"],
                          "skipped": report["skipped"]}, ensure_ascii=False, indent=2))
    if report["rounds_all_passed"]:
        return 0
    return 2 if report["session_expired"] else 4


if __name__ == "__main__":
    raise SystemExit(main())
