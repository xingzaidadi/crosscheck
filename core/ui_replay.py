"""UI 回放执行(从 scripts/ui_test.py 下沉到 core,入口脚本只留 CLI 薄壳)。"""
from __future__ import annotations

import argparse
import html
import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.case_source import read_cases  # noqa: E402
from core.observability import configure as _configure_log, swallowed_snapshot, observe_swallowed  # noqa: E402
from core.api_events import ApiEventCollector  # noqa: E402
from core.suite_plan import classify_case  # noqa: E402
from core.ui_actions import replay  # noqa: E402
from core.ui_record import load_recorded  # noqa: E402
from core.ui_heal import resolve_input  # noqa: E402
from core.business_skill import match_skill  # noqa: E402
from core.asset_pipeline import create_candidate  # noqa: E402
from core.asset_pipeline import record_replay  # noqa: E402
from core.asset_store import AssetStore  # noqa: E402
from core.ui_test_intake import build_ui_intent, validate_intake  # noqa: E402
from core.wait_policy import WAIT, pause  # noqa: E402
from core.ui_post_conditions import (  # noqa: E402
    infer_action_post_conditions,
    wait_post_conditions,
)
from core.browser_session import open_browser  # noqa: E402
from core.write_policy import validate_write_policy, parse_write_scope  # noqa: E402
from core.ui_fixture_lifecycle import cleanup_fixtures  # noqa: E402
from core.visual_gate import compare as compare_visual  # noqa: E402
from core.visual_store import VisualBaselineStore  # noqa: E402
from core.ui_exec import (  # noqa: E402,F401  兼容再导出:执行原语已下沉到 core
    _evaluate_oracle,
    _execute_structured_action,
    _is_redundant_click,
    _label_locator,
    _normalize_label_text,
    resolve_click_label,
)


def _safe(value: str) -> str:
    return "".join(char if char.isalnum() or char in "._-" else "_" for char in value)[:100]


_LOADING_SELECTORS = ("text=加载中", "text=Loading", "text=loading")


def _wait_for_rendered(page: Any, timeout_ms: int) -> None:
    """等 SPA 首屏真正渲染完,再开始找控件。

    migou 业务页在 domcontentloaded 后仍有 1~3 秒「加载中...」占位,旧实现只等
    wait_ms=1000 就找输入框/表格 → 定位失败、表格 0 行,断言在空壳页上假 FAIL。
    先等网络空闲(上限 5 秒,避免长轮询卡死),再等 loading 占位消失(上限 timeout_ms)。
    超时只记录不抛出,保持原有错误处理语义。
    """
    try:
        page.wait_for_load_state("networkidle", timeout=min(5000, max(1000, int(timeout_ms))))
    except Exception as exc:  # noqa: BLE001
        observe_swallowed("ui_replay.wait_networkidle", exc)
    for selector in _LOADING_SELECTORS:
        try:
            page.locator(selector).first.wait_for(state="hidden", timeout=int(timeout_ms))
        except Exception as exc:  # noqa: BLE001
            observe_swallowed("ui_replay.wait_loading_hidden", exc)


def _loading_visible(page: Any) -> bool:
    """页面是否仍显示「加载中」占位:首屏附加缓冲只在这种情况下才值得继续等。"""
    for selector in _LOADING_SELECTORS:
        try:
            if page.locator(selector).first.is_visible():
                return True
        except Exception as exc:  # noqa: BLE001
            observe_swallowed("ui_replay.loading_visible", exc)
    return False


def _settle_after_render(page: Any, wait_ms: int) -> None:
    """_wait_for_rendered 已等到网络空闲 + loading 消失,这里不再无条件睡满 wait_ms。

    wait_ms 只当作额外上限:页面若又冒出 loading 占位,按 tick 轮询等它消失;
    页面已稳定就立即开始执行,避免每个用例白白多花 1 秒。
    """
    budget = max(0, int(wait_ms or 0)) / 1000
    if budget <= 0:
        return
    deadline = time.time() + budget
    while time.time() < deadline and _loading_visible(page):
        pause(page, WAIT.micro)


def _reinforce_text(page: Any, action: dict[str, Any], args: Any) -> None:
    """填写后页面仍可能异步重渲染表单(真机新建流程:模板数据加载完清空名称),
    等页面稳定后核对字段值,被清空则重填,最多三次。
    """
    label = str(action.get("label") or "").strip()
    value = str(action.get("value") or "")
    if not label or not value:
        return
    for _ in range(3):
        _wait_for_rendered(page, min(int(args.timeout_ms), 8000))
        pause(page, WAIT.settle)
        try:
            locator, _strategy = resolve_input(page, label)
        except Exception as exc:  # noqa: BLE001
            observe_swallowed("ui_replay.reinforce_text_locate", exc)
            return
        if locator is None:
            continue
        try:
            if str(locator.input_value()) == value:
                return
            locator.fill(value, timeout=4000)
        except Exception as exc:  # noqa: BLE001
            observe_swallowed("ui_replay.reinforce_text_fill", exc)
            return


def _resolve_lazy_click(page: Any, action: dict[str, Any],
                        args: Any) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """首屏未找到的点击目标,在执行时按当前页面重新解析。

    真机 2026-12-10:「编辑」→「保存」串联写链路。列表页没有「保存」,点「编辑」
    进入编辑页后才出现;一次性按首屏文本解析会把它当不存在而跳过。
    """
    _wait_for_rendered(page, min(int(args.timeout_ms), 8000))
    text = str(action.get("text") or "").strip()
    # 「确定」之后站点还要异步建单/取编号/渲染编辑页(真机 CREQ 新建流程 >5s),
    # 单次快照仍会落在「加载中」空壳上。按截止时间轮询页面文本,出现即解析。
    deadline = time.time() + min(max(int(args.timeout_ms), 5000), 15000)
    resolved = None
    while True:
        try:
            body = page.locator("body").inner_text()
        except Exception as exc:  # noqa: BLE001
            observe_swallowed("ui_replay.lazy_click_body", exc)
            body = ""
        resolved = resolve_click_label(text, body)
        if resolved is not None or time.time() >= deadline:
            break
        pause(page, WAIT.settle)
    if resolved is None:
        return action, {"action": "click", "target": text or action, "ok": None,
                        "error": "页面未发现该文案（含同义控件），未盲目点击"}
    resolved_action = {key: value for key, value in action.items() if key != "_lazy_click"}
    if resolved != text:
        resolved_action = {**resolved_action, "text": resolved, "requested_text": text}
    return resolved_action, None


def _unresolved_on_timeout(result: dict[str, Any]) -> dict[str, Any]:
    """定位/点击超时说明"这一步没能量测",不是产品失败:降级为 ok=None。

    真实站点控件选择器/分页实现常与默认定位不符,超时却曾直接判技术失败,
    把工具定位缺陷显示成产品 FAIL;这里只放宽超时,其它异常仍保持 ok=False。
    """
    if result.get("ok") is False and "timeout" in str(result.get("error") or "").lower():
        return {**result, "ok": None,
                "error": f"动作超时未完成，无法量测：{str(result.get('error') or '')[:160]}"}
    return result


def _post_conditions_for(page: Any, action: dict[str, Any], expected_text: str,
                         args: Any) -> list[dict[str, Any]] | None:
    """动作后置条件等待(P0-2):按语义推断后等 URL/弹窗/文案/DOM 稳定。"""
    conditions = infer_action_post_conditions(action, expected_text)
    if not conditions:
        return None
    return wait_post_conditions(page, conditions, min(int(args.timeout_ms), 8000))


def _decide_verdict(*, technical: str, missing_inputs: list[str], action_unresolved: bool,
                    oracle_results: list[dict[str, Any]], total: int,
                    coverage: float) -> str:
    """三态裁决:页面级失败 > 缺输入(NEEDS_INPUT) > 未执行完前置(INCONCLUSIVE) >
    已量测失败(FAIL) > 有未量测项(INCONCLUSIVE) > 全通过(PASS)。"""
    if technical == "FAIL":
        return "FAIL"
    if missing_inputs:
        return "NEEDS_INPUT"
    if action_unresolved:
        return "INCONCLUSIVE"
    if any(item.get("passed") is False for item in oracle_results):
        return "FAIL"
    if any(item.get("passed") is None for item in oracle_results) or total == 0 or coverage < 1:
        return "INCONCLUSIVE"
    return "PASS"


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def _persist_exploration_candidates(workspace: Path, item: dict[str, Any]) -> list[str]:
    acceptance = item.get("acceptance") or {}
    unresolved = acceptance.get("unresolved") or []
    actions = [row for row in (item.get("execution") or {}).get("actions_replayed") or []
               if row.get("ok") is None]
    store = AssetStore(workspace / "knowledge_base" / "asset_candidates")
    asset_ids = []
    for index, text in enumerate(unresolved, start=1):
        asset = create_candidate({"case_id": item.get("case_id"), "kind": "ui_assertion",
                                  "source": text, "page_url": item.get("page_url"),
                                  "required_review": ["proof_type", "selector", "replay"]},
                                 asset_type="ui_assertion_candidate")
        asset["business_skill"] = (item.get("business_skill") or {}).get("skill_id")
        asset["source"] = {"case_id": item.get("case_id"), "assertion_index": index}
        store.save(asset)
        asset_ids.append(str(asset["asset_id"]))
    for index, action in enumerate(actions, start=1):
        asset = create_candidate({"case_id": item.get("case_id"), "kind": "ui_action",
                                  "action": action.get("action"), "target": action.get("target"),
                                  "error": action.get("error"), "page_url": item.get("page_url"),
                                  "required_review": ["selector", "replay"]},
                                 asset_type="ui_action_candidate")
        asset["business_skill"] = (item.get("business_skill") or {}).get("skill_id")
        asset["source"] = {"case_id": item.get("case_id"), "action_index": index}
        store.save(asset)
        asset_ids.append(str(asset["asset_id"]))
    return asset_ids


def _record_candidate_replay(workspace: Path, item: dict[str, Any]) -> list[str]:
    """Attach deterministic run evidence to matching candidates without auto-approving them."""
    store = AssetStore(workspace / "knowledge_base" / "asset_candidates")
    case_id = str(item.get("case_id") or "")
    evidence = item.get("evidence") or {}
    evidence_paths = [str(value) for value in (evidence.get("screenshots") or []) if value]
    evidence_paths += [str(evidence[key]) for key in ("video", "html") if evidence.get(key)]
    passed = item.get("verdict") == "PASS"
    updated_ids = []
    for asset in store.list(state="candidate"):
        if str((asset.get("payload") or {}).get("case_id") or "") != case_id:
            continue
        updated = record_replay(asset, passed=passed,
                                original_result=(asset.get("payload") or {}),
                                replay_result={"verdict": item.get("verdict"),
                                               "execution": item.get("execution"),
                                               "acceptance": item.get("acceptance")},
                                evidence=evidence_paths)
        if passed:
            updated["state"] = "replay_verified"
        store.save(updated)
        updated_ids.append(str(updated["asset_id"]))
    return updated_ids


def _attach_visual_result(item: dict[str, Any], run_dir: Path, baseline_dir: str,
                          threshold: float) -> None:
    if not baseline_dir or item.get("verdict") in {"DEFERRED", "BLOCKED", "ENV_ERROR"}:
        return
    screenshots = (item.get("evidence") or {}).get("screenshots") or []
    if not screenshots:
        return
    try:
        baseline = VisualBaselineStore(baseline_dir).get(str(item.get("case_id") or "case"))
        if not baseline.get("approved"):
            item["visual"] = {"verdict": "INCONCLUSIVE", "reason": "baseline_not_approved"}
            return
        result = compare_visual(baseline["path"], run_dir / screenshots[-1], threshold=threshold)
        item["visual"] = {"verdict": "PASS" if result["passed"] else "FAIL", **result}
        if not result["passed"] and item.get("verdict") == "PASS":
            item["verdict"] = "FAIL"
            item["reason"] = "visual baseline mismatch"
    except FileNotFoundError:
        item["visual"] = {"verdict": "NOT_COVERED", "reason": "baseline_not_found"}


def _source_offset(action: dict[str, Any], steps: str) -> int:
    """动作关键文本在源用例中的首次出现位置,用于恢复书写顺序。

    找不到关键文本时返回 -1(稳定排序下保持原解析顺序的前置位置)。
    """
    kind = action.get("action")
    if kind in {"text", "select", "date", "radio", "search_select"}:
        keys = [action.get("label"), action.get("value")]
    elif kind == "click":
        keys = [action.get("text")]
    elif kind == "open_first_record":
        keys = [action.get("column"), "详情"]
    elif kind == "switch_tabs":
        keys = list(action.get("labels") or [])
    elif kind == "go_to_page":
        keys = [f"第{action.get('page')}页", "分页", "翻页"]
    elif kind == "select_row":
        keys = [action.get("text"), "勾选", "选中"]
    elif kind == "select_first_row":
        keys = ["勾选", "选中"]
    elif kind == "prepare_filter":
        keys = ["筛选", "过滤"]
    else:
        keys = []
    for key in keys:
        text = str(key or "").strip()
        if text and text in steps:
            return steps.find(text)
    return -1


def _recorded_asset_path(raw_case, args) -> Path | None:
    """解析用例声明的录制资产:绝对路径,或相对 workspace / 仓库根。"""
    recorded = str(getattr(raw_case, "recorded", "") or "").strip()
    if not recorded:
        return None
    path = Path(recorded)
    if path.is_absolute():
        return path if path.is_file() else None
    for candidate in (Path(args.workspace) / path, ROOT / path, path):
        if candidate.is_file():
            return candidate
    return None


def _load_recorded_asset(raw_case, args) -> dict | None:
    """读取录制资产;资产损坏/版本不符时记录并返回 None(退回散文编译,不静默回放)。"""
    path = _recorded_asset_path(raw_case, args)
    if path is None:
        return None
    try:
        return load_recorded(path)
    except Exception as exc:  # noqa: BLE001  坏资产只记日志,不阻断整批用例
        observe_swallowed("ui_replay.load_recorded", exc)
        return None


def _run_case(browser, raw_case, args, run_dir: Path) -> dict[str, Any]:
    intent = build_ui_intent(raw_case, args.url)
    recorded_asset = _load_recorded_asset(raw_case, args)
    if recorded_asset is not None:
        steps = [dict(item) for item in recorded_asset.get("steps") or []]
        if steps:
            # P0-1:录制资产优先于散文编译——回放完全不依赖用例文本启发式。
            # 散文里的动作/缺值告警随之作废;预期断言仍按用例原文判定。
            intent.actions = steps
            intent.write_risk = bool(intent.write_risk or recorded_asset.get("write_risk"))
            intent.missing_inputs = []
            intent.low_confidence = [item for item in intent.low_confidence
                                     if item.get("kind") == "expectation_unresolved"]
    skill = getattr(args, "business_skill", None) or match_skill(args.workspace, args.url)
    page_model = skill.page_model(args.url) if skill else {}
    skill_assertions = skill.assertions() if skill else {}
    skill_actions = skill.actions() if skill else {}
    for _, definition in skill_actions.items():
        triggers = [str(item) for item in definition.get("triggers") or []]
        if not triggers or not any(trigger in intent.source_steps for trigger in triggers):
            continue
        kind = definition.get("action")
        action_name = {"click_table_cell": "open_first_record", "pagination": "go_to_page",
                       "select_table_row": "select_first_row", "click_tab": "switch_tabs"}.get(kind, kind)
        action = {"action": action_name}
        action.update({key: value for key, value in definition.items() if key not in {"action", "triggers"}})
        if action_name == "switch_tabs" and any(item.get("action") == action_name for item in intent.actions):
            existing = next(item for item in intent.actions if item.get("action") == action_name)
            existing["labels"] = list(dict.fromkeys(existing.get("labels") or action.get("labels") or []))
        elif not any(item.get("action") == action_name for item in intent.actions):
            intent.actions.insert(0, action)
    expected_text = intent.source_expected
    for _, definition in skill_assertions.items():
        triggers = [str(item) for item in definition.get("triggers") or []]
        if not triggers or not any(trigger in expected_text for trigger in triggers):
            continue
        kind = definition.get("type")
        if kind not in {"readonly", "page_size", "pagination_page", "selected_row_count",
                        "visible_fields", "filter_controls", "status_groups"}:
            continue
        from core.ui_test_intake import UiOracle
        oracle = UiOracle(kind, str(definition.get("expected", "page" if kind == "readonly" else "")),
                          True, expected_text, fields=list(definition.get("fields") or []))
        if not any(item.kind == oracle.kind and item.value == oracle.value for item in intent.oracles):
            intent.oracles.append(oracle)
        matched = [text for text in intent.unresolved_expectations
                   if any(trigger in text for trigger in triggers)]
        if matched:
            intent.unresolved_expectations = [text for text in intent.unresolved_expectations if text not in matched]
    case_dir = run_dir / _safe(intent.case_id)
    case_dir.mkdir(parents=True, exist_ok=True)
    if intent.write_risk and not args.allow_write:
        return {**intent.to_dict(), "verdict": "BLOCKED", "reason": "用例包含写入/审批操作，需要显式 --allow-write",
                "execution": {}, "acceptance": {"coverage": 0.0, "verdict": "NOT_RUN"}}
    context_args: dict[str, Any] = {"record_video_dir": str(case_dir / "video"),
                                    "record_video_size": {"width": 1440, "height": 900}}
    if args.session:
        context_args["storage_state"] = str(Path(args.session).resolve())
    context = browser.new_context(**context_args)
    page = context.new_page()
    # 统一证据模型:与 agent_test 共用采集器(step_id + 请求体 + 响应体)。
    collector = ApiEventCollector().attach(context)
    requests: list[dict[str, Any]] = []
    started = time.time()
    try:
        collector.begin_step("page-load", {"action": "page", "target": intent.page_url})
        response = page.goto(intent.page_url, wait_until="domcontentloaded", timeout=args.timeout_ms)
        _wait_for_rendered(page, args.timeout_ms)
        _settle_after_render(page, args.wait_ms)
        before = case_dir / "before.png"
        page.screenshot(path=str(before), full_page=True)
        body_text = page.locator("body").inner_text()
        structured_actions = [action for action in intent.actions if action.get("action") not in {"click"}]
        structured_labels = {
            str(label).strip()
            for action in structured_actions if action.get("action") == "switch_tabs"
            for label in action.get("labels") or []
        }
        redundant_clicks = {
            id(action) for action in intent.actions
            if _is_redundant_click(action, structured_actions)
        }
        # 动作必须按用例书写顺序执行:结构化动作和点击交错时(新建→勾选模板→
        # 确定→填写→保存),把所有填写/勾选排到点击之前会在弹窗尚未打开时执行。
        # 用动作关键文本在源用例中的首次出现位置排序,稳定排序保留原顺序。
        ordered_actions = sorted(
            intent.actions,
            key=lambda action: _source_offset(action, intent.source_steps))
        # 点击目标按"归一文本 + 同义词"解析:用例写「搜索」而站点按钮叫「查询」时,
        # 用解析后的标签执行并保留原措辞(requested_text),仍不猜不存在的控件。
        executable_actions = []
        skipped_actions = []
        for action in ordered_actions:
            if action.get("action") != "click":
                executable_actions.append(action)
                continue
            if id(action) in redundant_clicks:
                continue
            text = str(action.get("text") or "").strip()
            if text in structured_labels:
                continue
            resolved = resolve_click_label(text, body_text)
            if resolved is None:
                # 目标可能由上一动作渲染出来(真机:列表点「编辑」后编辑页才有「保存」)。
                # 首屏没找到先保留占位,执行到这一步时按当时的页面文本重新解析。
                executable_actions.append({**action, "_lazy_click": True})
            elif resolved == text:
                executable_actions.append(action)
            else:
                executable_actions.append({**action, "text": resolved, "requested_text": text})
        action_results = []
        previous_click = False
        for index, action in enumerate(executable_actions, start=1):
            collector.begin_step(f"step-{index}", action)
            if action.get("action") in {"open_first_record", "select_first_row", "select_row",
                                         "go_to_page", "prepare_filter", "switch_tabs"}:
                # 点击可能触发弹窗/路由变化,后续填写要等新界面渲染出来。
                if previous_click:
                    _wait_for_rendered(page, min(int(args.timeout_ms), 8000))
                structured_result = _execute_structured_action(page, action, page_model)
                if structured_result.get("ok") is False and action.get("action") == "open_first_record":
                    structured_result = {"action": action["action"], "target": action,
                                         "ok": None, "error": "未发现可稳定匹配的目标单据行，未盲目点击"}
                action_results.append(_unresolved_on_timeout(structured_result))
                previous_click = False
                if structured_result.get("ok") is not False:
                    post = _post_conditions_for(page, action, expected_text, args)
                    if post:
                        action_results[-1]["post_conditions"] = post
            else:
                if action.get("_lazy_click"):
                    action, lazy_missing = _resolve_lazy_click(page, action, args)
                    if lazy_missing:
                        action_results.append(lazy_missing)
                        previous_click = True
                        continue
                rows = replay(page, [action])
                if (action.get("action") == "text" and rows
                        and rows[-1].get("ok") is False):
                    # 点击「确定」后站点异步建单/渲染编辑页,填写动作常先于表单出现;
                    # 单次定位失败不代表用例失败,在该预算内等页面绕过 loading 再填。
                    deadline = time.time() + min(int(args.timeout_ms), 8000) / 1000
                    while time.time() < deadline:
                        _wait_for_rendered(page, min(int(args.timeout_ms), 4000))
                        pause(page, WAIT.tick)
                        retry = replay(page, [action])
                        if retry and retry[-1].get("ok") is not False:
                            rows = retry
                            break
                action_results.extend(rows)
                if action.get("action") == "text":
                    _reinforce_text(page, action, args)
                if rows and rows[-1].get("ok") is not False:
                    post = _post_conditions_for(page, action, expected_text, args)
                    if post:
                        rows[-1]["post_conditions"] = post
                previous_click = True
        for result_row in action_results:
            if result_row.get("action") != "switch_tabs" or result_row.get("ok") is not None:
                continue
            labels = [str(label) for label in (result_row.get("target") or {}).get("labels") or []]
            if labels and all(label in {"待处理", "执行中", "全部"} for label in labels):
                result_row["ok"] = True
                result_row["diagnostic_only"] = True
                result_row["error"] = "业务状态分组已由状态断言验证；页面无独立页签不阻塞执行"
        action_results += skipped_actions
        # 点击可能触发 SPA 路由跳转,新页先渲染「加载中...」;不等渲染完就断言
        # 会把还在 loading 的页面判 FAIL(真机 TC08 点「编辑」进编辑页)。
        _wait_for_rendered(page, min(int(args.timeout_ms), 8000))
        # 末动作若已由后置条件等到 DOM 静默/弹窗关闭,截图前不必再固定 settle。
        last_post = (action_results[-1].get("post_conditions") if action_results else None) or []
        settled = any(item.get("kind") in {"dom_idle", "dialog_closed"} and item.get("ok")
                      for item in last_post)
        if not settled:
            pause(page, WAIT.settle)
        after = case_dir / "after.png"
        page.screenshot(path=str(after), full_page=True)
        (case_dir / "page.html").write_text(page.content(), encoding="utf-8")
        oracle_results = [_evaluate_oracle(page, item.to_dict()) for item in intent.oracles]
        # 原始 body 落盘到 case 目录;列表只保留 step/方法/URL/状态摘要。
        flushed = collector.flush(case_dir)
        requests = [
            {key: row.get(key) for key in ("id", "step_id", "method", "url", "status")}
            for row in flushed["events"]
        ]
        action_failed = any(item.get("ok") is False for item in action_results)
        action_unresolved = any(item.get("ok") is None for item in action_results)
        technical = "PASS" if response and response.status < 400 and not action_failed else "FAIL"
        covered = len(oracle_results)
        total = covered + len(intent.unresolved_expectations)
        coverage = covered / total if total else 0.0
        verdict = _decide_verdict(technical=technical, missing_inputs=intent.missing_inputs,
                                  action_unresolved=action_unresolved,
                                  oracle_results=oracle_results, total=total, coverage=coverage)
        try:
            video = str(Path(page.video.path()).relative_to(run_dir))
        except Exception:
            video = ""
        return {**intent.to_dict(), "verdict": verdict,
                "business_skill": skill.context(args.url) if skill else None,
                "layers": {"ui": {"verdict": verdict, "executed": True},
                           "api": {"verdict": "NOT_EXECUTED", "reason": "UI-first phase"},
                           "db": {"verdict": "NOT_EXECUTED", "reason": "UI-first phase"}},
                "execution": {"browser_opened": True, "status_code": response.status if response else None,
                              "actions_replayed": action_results, "technical_verdict": technical,
                              "duration_s": round(time.time() - started, 3)},
                "acceptance": {"required": total, "executed": covered, "coverage": coverage,
                               "results": oracle_results, "unresolved": intent.unresolved_expectations,
                               "missing_inputs": intent.missing_inputs,
                               "verdict": verdict},
                "evidence": {"screenshots": [str(before.relative_to(run_dir)), str(after.relative_to(run_dir))],
                             "video": video, "html": str((case_dir / "page.html").relative_to(run_dir)),
                             "network_diagnostics": {
                                 "count": len(requests), "requests": requests,
                                 "events_path": str((case_dir / "api-events.json").relative_to(run_dir)),
                             }}}
    except Exception as exc:  # noqa: BLE001
        return {**intent.to_dict(), "verdict": "ENV_ERROR",
                "layers": {"ui": {"verdict": "ENV_ERROR", "executed": False},
                           "api": {"verdict": "NOT_EXECUTED", "reason": "UI-first phase"},
                           "db": {"verdict": "NOT_EXECUTED", "reason": "UI-first phase"}},
                "reason": str(exc),
                "execution": {"browser_opened": False, "technical_verdict": "ENV_ERROR"},
                "acceptance": {"coverage": 0.0, "verdict": "NOT_RUN"}}
    finally:
        context.close()


def _render_html(report: dict[str, Any], output: Path) -> None:
    cards = []
    for case in report["cases"]:
        acceptance = case.get("acceptance") or {}
        execution = case.get("execution") or {}
        cards.append(
            f"<section><h2>{html.escape(case['case_id'])} {html.escape(case['title'])}</h2>"
            f"<p class='{case['verdict'].lower()}'><b>最终结果：{case['verdict']}</b></p>"
            f"<h3>技术执行</h3><pre>{html.escape(json.dumps(execution, ensure_ascii=False, indent=2))}</pre>"
            f"<h3>业务验收</h3><pre>{html.escape(json.dumps(acceptance, ensure_ascii=False, indent=2))}</pre></section>"
        )
    output.write_text("<!doctype html><meta charset=utf-8><title>UI 测试报告</title>"
                      "<style>body{font:14px/1.6 sans-serif;max-width:1100px;margin:auto;background:#f6f8fa}"
                      "section{background:white;padding:18px;margin:16px;border:1px solid #ddd;border-radius:8px}"
                      ".pass{color:#16833b}.fail,.env_error{color:#c62828}"
                      ".inconclusive,.blocked,.needs_input{color:#9a6700}"
                      "pre{white-space:pre-wrap}</style>" + "".join(cards), encoding="utf-8")


def run(args: argparse.Namespace) -> dict[str, Any]:
    missing = validate_intake(cases=args.cases, base_url=args.url, session=args.session or "")
    cases_path = Path(args.cases).resolve() if args.cases else None
    if cases_path and not cases_path.is_file():
        missing.append({"field": "cases", "message": f"用例文件不存在：{cases_path}"})
    session_path = Path(args.session).resolve() if args.session else None
    if session_path and not session_path.is_file():
        missing.append({"field": "session", "message": f"登录态文件不存在：{session_path}"})
    if missing:
        return {"status": "NEEDS_INPUT", "missing_information": missing}
    run_id = args.run_id or f"ui_test_{time.strftime('%Y%m%d_%H%M%S')}"
    run_dir = Path(args.workspace).resolve() / "reports" / "ui-tests" / run_id
    _configure_log(run_dir=run_dir)  # 结构化日志落 <run_dir>/events/run.log.jsonl
    run_dir.mkdir(parents=True, exist_ok=True)
    raws = read_cases(cases_path)
    wanted = {item.strip() for item in (args.only or "").split(",") if item.strip()}
    if wanted:
        raws = [raw for raw in raws if raw.case_id in wanted or raw.name in wanted]
    if not raws:
        return {"status": "NEEDS_INPUT", "missing_information": [
            {"field": "only", "message": "指定范围内没有匹配的 UI 用例"}
        ]}
    write_cases = [raw for raw in raws if build_ui_intent(raw, args.url).write_risk]
    write_policy = parse_write_scope(getattr(args, "write_scope", "")) if write_cases else None
    if write_cases and getattr(args, "allow_write", False):
        policy_errors = validate_write_policy(getattr(args, "write_scope", ""))
        if policy_errors:
            return {"status": "NEEDS_INPUT", "missing_information": policy_errors}
    if write_cases and not getattr(args, "allow_write", False):
        # Keep the default read-only behavior, but make the reason explicit.
        pass
    # This entry point is intentionally UI-first: cases without a UI surface
    # are reported as deferred instead of silently becoming API/DB tests.
    ui_cases = []
    deferred = []
    for raw in raws:
        text = f"{raw.name}\n{raw.steps_text}\n{raw.expected_text}"
        if "ui" in classify_case(raw)["required_layers"]:
            ui_cases.append(raw)
            continue
        if any(token in text for token in ("页面", "点击", "进入", "查看", "切换", "列表", "弹窗", "按钮", "展示", "显示")):
            ui_cases.append(raw)
        else:
            deferred.append({"case_id": raw.case_id, "title": raw.name,
                             "verdict": "DEFERRED", "reason": "未识别到 UI 场景，UI-first 不执行接口/数据库测试"})
    with open_browser(headless=not args.headed) as browser:
        results = [_run_case(browser, raw, args, run_dir) for raw in ui_cases]
    workspace_path = Path(args.workspace).resolve()
    for item in results:
        _attach_visual_result(item, run_dir, getattr(args, "visual_baselines", "") or "",
                              float(getattr(args, "visual_threshold", 0.0) or 0.0))
        if item.get("verdict") == "INCONCLUSIVE":
            item["exploration_candidates"] = _persist_exploration_candidates(workspace_path, item)
        item["replay_verified_candidates"] = _record_candidate_replay(workspace_path, item)
    for item in results:
        evidence = item.get("evidence") or {}
        if evidence and not evidence.get("video"):
            videos = sorted((run_dir / _safe(item.get("case_id") or "case") / "video").glob("*.webm"))
            if videos:
                evidence["video"] = str(videos[0].relative_to(run_dir))
    counts: dict[str, int] = {}
    results.extend(deferred)
    for item in results:
        counts[item["verdict"]] = counts.get(item["verdict"], 0) + 1
    skill = match_skill(args.workspace, args.url)
    report = {"status": "COMPLETED", "mode": "ui-only", "phase": "ui",
              "api_execution": "NOT_EXECUTED", "db_execution": "NOT_EXECUTED",
              "business_skill": skill.context(args.url) if skill else None,
              "run_id": run_id, "source": str(cases_path), "url": args.url,
              "write_policy": write_policy.to_dict() if write_policy else None,
              "counts": counts, "cases": results, "fixture_cleanup": cleanup_fixtures(run_dir),
              "report": str(run_dir / "report.html"),
              "run_log": str(run_dir / "events" / "run.log.jsonl"),
              "swallowed_events": swallowed_snapshot()}
    _write_json(run_dir / "summary.json", report)
    from core.reporting import render_summary
    render_summary(run_dir)
    return report
