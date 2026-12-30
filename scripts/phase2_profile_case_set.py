"""Phase 2 真机 profile 验收:从真实 PageProfile(dialogs + api_calls)生成弹窗/异步/路由用例集。

与 ``phase2_case_set.py``(合成 profile)的区别:事实源是真实 workspace profile YAML,
``dialogs`` / ``api_calls`` 由真机只读探针补全;用例的迁移序列(flow)从
``build_state_model`` 生成的状态模型里派生,不手写固定 transition id:

* 弹窗:每个 dialog 生成 打开+关闭(正序)、加载中不可打开、已打开不可切页签;
* 异步:初始路由上每条 async 迁移生成 等待落定(正序)、异步中不可开弹窗、异步中不可切页签;
* 路由:初始路由 → 次路由 → 返回 跳转、loading 中不可切页签、可解析 URL 的直达落点。

每条用例仍走 ``compile_scenario`` 的步骤绑定 + ``check_order`` 的迁移顺序校验。
真机浏览器回放见 ``phase2_profile_ui_replay.py``。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.page_state_model import (advance_settled, build_state_model,  # noqa: E402
                                   check_order, initial_state_for, route_of)
from core.scenario_planner import compile_scenario  # noqa: E402

_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


def load_profile(path: Any) -> dict:
    """读 PageProfile YAML(含 dialogs / api_calls / fixtures)成纯 dict。"""
    import yaml

    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    return data if isinstance(data, dict) else {}


def fill_placeholders(url: Any, profile: dict) -> tuple[str, list[str]]:
    """把 URL 里的 ``{fixture_key}`` 用 fixtures 的 value(或首条 refs)解析;返回 (url, 缺失键)。"""
    missing: list[str] = []

    def repl(match: re.Match) -> str:
        key = match.group(1)
        fixture = (profile.get("fixtures") or {}).get(key) or {}
        if fixture.get("present") is True:
            value = fixture.get("value")
            if value not in (None, ""):
                return str(value)
            refs = fixture.get("refs")
            if isinstance(refs, list) and refs:
                return str(refs[0])
        missing.append(key)
        return match.group(0)

    resolved = _PLACEHOLDER_RE.sub(repl, str(url or ""))
    return resolved, missing


def _state_key(state: dict) -> str:
    return str(state.get("state_id") or "").split(":", 1)[-1]


def _dialog_specs(profile: dict) -> list[dict]:
    """profile.dialogs(or modals)规整成 {name, trigger, title, before}。"""
    specs: list[dict] = []
    for raw in (profile.get("dialogs") or profile.get("modals") or []):
        if isinstance(raw, str) and raw.strip():
            specs.append({"name": raw.strip(), "trigger": raw.strip(), "title": "", "before": []})
        elif isinstance(raw, dict):
            name = str(raw.get("name") or raw.get("id") or "").strip()
            trigger = str(raw.get("trigger") or raw.get("control") or name).strip()
            before = [str(item) for item in (raw.get("before") or []) if str(item).strip()]
            specs.append({"name": name, "trigger": trigger,
                          "title": str(raw.get("title") or "").strip(), "before": before})
    return [spec for spec in specs if spec["name"]]


def _lines(actions: list[tuple[str, str]]) -> str:
    """[("打开", url), ("点击", target)] → 编号步骤文本。"""
    return "\n".join(f"{index}. {verb} {arg}" for index, (verb, arg) in enumerate(actions, 1))


def _async_paths(model: dict, route_key: str) -> list[str]:
    prefix = f"async:{route_key}:"
    paths: list[str] = []
    for transition in model.get("transitions") or []:
        tid = str(transition.get("transition_id") or "")
        if tid.startswith(prefix):
            target = str((transition.get("action") or {}).get("target") or tid[len(prefix):])
            paths.append(target)
    return paths


def _slug(text: str) -> str:
    return re.sub(r"\W+", "_", str(text or "")).strip("_") or "root"


def generate_cases(profile: dict, model: dict | None = None) -> tuple[list[dict], list[dict]]:
    """从状态模型派生 dialog / async / route 用例;返回 (cases, skipped)。"""
    model = model or build_state_model(profile)
    transitions = {str(t.get("transition_id")) for t in (model.get("transitions") or [])}
    normals = [s for s in (model.get("states") or []) if s.get("kind") == "normal"]
    if not normals:
        return [], [{"id": "ALL", "reason": "状态模型没有 normal 状态"}]
    initial_route = str(model.get("initial_state") or "").split(":", 1)[-1]
    by_key = {_state_key(state): state for state in normals}
    initial_state = by_key.get(initial_route) or normals[0]
    initial_route = _state_key(initial_state)
    initial_url = str(initial_state.get("url") or "/")
    tabs = [str(tab) for tab in (profile.get("tabs") or []) if str(tab).strip()]
    first_tab = tabs[0] if tabs else ""
    dialogs = _dialog_specs(profile)
    cases: list[dict] = []
    skipped: list[dict] = []

    # ── 弹窗 ────────────────────────────────────────────────
    for spec in dialogs:
        name, trigger = spec["name"], spec["trigger"]
        open_tid, close_tid = f"dialog_open:{name}", f"dialog_close:{name}"
        if open_tid not in transitions or close_tid not in transitions:
            skipped.append({"id": f"DLG-{name}", "reason": "状态模型没有该弹窗的 open/close 迁移"})
            continue
        before = [tab for tab in spec["before"] if f"tab:{initial_route}:{tab}" in transitions]
        positive_actions = [("打开", initial_url)]
        positive_actions += [("点击", f"「{tab}」") for tab in before]
        positive_actions += [("点击", f"「{trigger}」"), ("点击", "「取消」")]
        cases.append({
            "id": f"DLG-{name}-01", "category": "dialog", "kind": "dialog_positive",
            "title": f"打开「{trigger}」弹窗后点取消关闭",
            "steps_text": _lines(positive_actions),
            "flow": [f"open:{initial_route}", f"ready:{initial_route}"]
                    + [f"tab:{initial_route}:{tab}" for tab in before]
                    + [open_tid, close_tid],
            "expect": "OK", "dialog": name, "trigger": trigger,
            "dialog_title": spec["title"],
        })
        cases.append({
            "id": f"DLG-{name}-02", "category": "dialog", "kind": "dialog_blocked_loading",
            "title": f"路由加载中不能打开「{trigger}」弹窗(错序拦截)",
            "steps_text": _lines([("打开", initial_url), ("点击", f"「{trigger}」")]),
            "flow": [f"open:{initial_route}", open_tid],
            "expect": "BLOCKED", "dialog": name, "trigger": trigger,
        })
        if first_tab and f"tab:{initial_route}:{first_tab}" in transitions:
            cases.append({
                "id": f"DLG-{name}-03", "category": "dialog", "kind": "dialog_blocked_open",
                "title": f"「{trigger}」弹窗打开中不能切换页签(错序拦截)",
                "steps_text": _lines([("打开", initial_url),
                                     ("点击", f"「{trigger}」"), ("点击", f"「{first_tab}」")]),
                "flow": [open_tid, f"tab:{initial_route}:{first_tab}"],
                "expect": "BLOCKED", "dialog": name, "trigger": trigger,
            })

    # ── 异步 ────────────────────────────────────────────────
    first_dialog = dialogs[0] if dialogs else None
    for path in _async_paths(model, initial_route):
        slug = _slug(path)
        async_tid = f"async:{initial_route}:{path}"
        done_tid = f"async_done:{initial_route}"
        if done_tid not in transitions:
            skipped.append({"id": f"ASY-{slug}", "reason": "状态模型没有 async_done 迁移"})
            continue
        positive_actions = [("打开", initial_url)]
        positive_flow = [f"open:{initial_route}", f"ready:{initial_route}"]
        if first_tab and f"tab:{initial_route}:{first_tab}" in transitions:
            positive_actions.append(("点击", f"「{first_tab}」"))
            positive_flow.append(f"tab:{initial_route}:{first_tab}")
        positive_flow += [async_tid, done_tid]
        cases.append({
            "id": f"ASY-{slug}-01", "category": "async", "kind": "async_positive",
            "title": f"等待异步响应 {path} 并落定回稳定态",
            "steps_text": _lines(positive_actions),
            "flow": positive_flow, "expect": "OK", "async_path": path,
        })
        if first_dialog is not None:
            cases.append({
                "id": f"ASY-{slug}-02", "category": "async", "kind": "async_blocked_dialog",
                "title": f"异步请求 {path} 进行中不能打开弹窗(错序拦截)",
                "steps_text": _lines([("打开", initial_url),
                                     ("点击", f"「{first_dialog['trigger']}」")]),
                "flow": [f"open:{initial_route}", f"ready:{initial_route}",
                         async_tid, f"dialog_open:{first_dialog['name']}"],
                "expect": "BLOCKED", "async_path": path,
            })
        if first_tab and f"tab:{initial_route}:{first_tab}" in transitions:
            cases.append({
                "id": f"ASY-{slug}-03", "category": "async", "kind": "async_blocked_tab",
                "title": f"异步请求 {path} 进行中不能切页签(错序拦截)",
                "steps_text": _lines([("打开", initial_url), ("点击", f"「{first_tab}」")]),
                "flow": [async_tid, f"tab:{initial_route}:{first_tab}"],
                "expect": "BLOCKED", "async_path": path,
            })

    # ── 路由 ────────────────────────────────────────────────
    others = [state for state in normals if _state_key(state) != initial_route]
    initial_resolved, initial_missing = fill_placeholders(initial_url, profile)
    route_seq = 0
    for other in others:
        other_key = _state_key(other)
        other_resolved, other_missing = fill_placeholders(str(other.get("url") or "/"), profile)
        if initial_missing or other_missing:
            missing = sorted(set(initial_missing) | set(other_missing))
            skipped.append({
                "id": f"RTE-HOP-{initial_route}-{other_key}", "kind": "route_hop",
                "reason": f"URL 占位符无法从 fixtures 解析: {', '.join(missing)}",
            })
            continue
        route_seq += 1
        cases.append({
            "id": f"RTE-{route_seq:02d}", "category": "route", "kind": "route_hop",
            "title": f"路由 {initial_route} → {other_key} 并完成加载",
            "steps_text": _lines([("打开", initial_resolved), ("打开", other_resolved)]),
            "flow": [f"open:{initial_route}", f"ready:{initial_route}",
                     f"open:{other_key}", f"ready:{other_key}"],
            "expect": "OK", "expect_route": route_of(other_resolved),
        })
        route_seq += 1
        cases.append({
            "id": f"RTE-{route_seq:02d}", "category": "route", "kind": "route_hop",
            "title": f"路由 {other_key} → {initial_route} 并完成加载",
            "steps_text": _lines([("打开", other_resolved), ("打开", initial_resolved)]),
            "flow": [f"open:{other_key}", f"ready:{other_key}",
                     f"open:{initial_route}", f"ready:{initial_route}"],
            "expect": "OK", "expect_route": route_of(initial_resolved),
        })
    if first_tab and f"tab:{initial_route}:{first_tab}" in transitions:
        route_seq += 1
        cases.append({
            "id": f"RTE-{route_seq:02d}", "category": "route", "kind": "route_blocked_loading",
            "title": "路由加载中不能切换页签(错序拦截)",
            "steps_text": _lines([("打开", initial_url), ("点击", f"「{first_tab}」")]),
            "flow": [f"open:{initial_route}", f"tab:{initial_route}:{first_tab}"],
            "expect": "BLOCKED",
        })
    for state in [initial_state] + others:
        key = _state_key(state)
        raw_url = str(state.get("url") or "")
        resolved, missing = fill_placeholders(raw_url, profile)
        if missing:
            skipped.append({
                "id": f"RTE-LAND-{key}",
                "reason": f"URL 占位符无法从 fixtures 解析: {', '.join(missing)}",
            })
            continue
        route_seq += 1
        cases.append({
            "id": f"RTE-{route_seq:02d}", "category": "route", "kind": "route_landing",
            "title": f"URL 直达 {key} 落点与 loading 落定",
            "steps_text": _lines([("打开", resolved)]),
            "flow": [f"open:{key}", f"ready:{key}"],
            "expect": "OK", "initial_url": resolved,
            "expect_initial_state": f"normal:{key}",
            "expect_settled": {"from": f"loading:{key}", "to": f"normal:{key}"},
            "expect_route": route_of(resolved),
        })

    return cases, skipped


def run_case_set(profile: dict, *, model: dict | None = None) -> dict:
    """逐条跑 profile 用例集:binding + check_order + 落点/落定,返回证据报告。"""
    model = model or build_state_model(profile)
    cases, skipped = generate_cases(profile, model)
    results: list[dict] = []
    for case in cases:
        compiled = compile_scenario(case["steps_text"], profile)
        binding = compiled["binding"]
        initial_state = None
        initial_ok = True
        if case.get("initial_url"):
            initial_state = initial_state_for(model, case["initial_url"])
            initial_ok = initial_state == case.get("expect_initial_state")
        settled_ok = True
        if case.get("expect_settled"):
            settled = case["expect_settled"]
            settled_ok = advance_settled(model, settled["from"]) == settled["to"]
        order = check_order(model, case["flow"], initial_state=initial_state)
        verdict_ok = order["verdict"] == case["expect"]
        blocked_ok = (order.get("blocked_at") == len(case["flow"]) - 1
                      if case["expect"] == "BLOCKED" else True)
        passed = bool(binding["ratio"] == 1.0 and verdict_ok and blocked_ok
                      and initial_ok and settled_ok)
        results.append({
            "id": case["id"], "category": case["category"], "kind": case["kind"],
            "title": case["title"], "steps_text": case["steps_text"], "flow": case["flow"],
            "binding": binding, "verdict": order["verdict"],
            "expected_verdict": case["expect"], "blocked_at": order.get("blocked_at"),
            "final_state": order.get("final_state"), "initial_state": initial_state,
            "initial_ok": initial_ok, "settled_ok": settled_ok, "passed": passed,
        })
    by_category: dict[str, dict] = {}
    for item in results:
        bucket = by_category.setdefault(item["category"], {"total": 0, "passed": 0})
        bucket["total"] += 1
        bucket["passed"] += int(item["passed"])
    passed_count = sum(1 for item in results if item["passed"])
    bound_total = sum(item["binding"]["total"] for item in results)
    bound_ok = sum(item["binding"]["bound"] for item in results)
    return {
        "schema_version": 1,
        "generated_at": datetime.now().replace(microsecond=0).isoformat(),
        "mode": "live_profile_offline_check",
        "scope_note": "事实源 = 真机探针补全的 PageProfile(dialogs + api_calls);"
                      "本报告只做 compile 绑定 + check_order 迁移顺序校验,"
                      "真机浏览器回放见 phase2_profile_ui_replay.py 产出的回放报告",
        "profile": str(profile.get("site") or ""),
        "total": len(results), "passed": passed_count,
        "binding_overall": {"total": bound_total, "bound": bound_ok,
                            "ratio": round(bound_ok / bound_total, 4) if bound_total else 0.0},
        "by_category": by_category,
        "state_model": {
            "states": len(model.get("states") or []),
            "transitions": len(model.get("transitions") or []),
            "coverage": model.get("coverage"),
            "dialog_ids": model.get("dialog_ids") or [],
            "kinds": sorted({str(s.get("kind")) for s in (model.get("states") or [])}),
        },
        "skipped": skipped,
        "cases": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 2 真机 profile 弹窗/异步/路由用例集(离线校验)")
    parser.add_argument("--profile", required=True, help="PageProfile YAML 路径")
    parser.add_argument("--out", default=None)
    parser.add_argument("--json", action="store_true", help="stdout 输出完整报告")
    args = parser.parse_args(argv)
    profile = load_profile(args.profile)
    report = run_case_set(profile)
    out = Path(args.out) if args.out else (
        ROOT / "workspace" / "reports" / "phase2-acceptance" / "profile-dialog-async-routes.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(json.dumps({"out": str(out), "total": report["total"],
                          "passed": report["passed"],
                          "binding_overall": report["binding_overall"],
                          "by_category": report["by_category"],
                          "skipped": report["skipped"]}, ensure_ascii=False, indent=2))
    return 0 if report["passed"] == report["total"] else 4


if __name__ == "__main__":
    raise SystemExit(main())
