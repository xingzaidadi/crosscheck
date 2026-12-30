"""Compiled v2 case -> executable agent plan (no prose re-parsing).

The compiler writes semantic ``steps`` and typed oracles. This adapter turns
them back into the exact action / oracle shapes the deterministic executor
already replays, so a compiled case runs from its own data instead of being
re-interpreted from the original Chinese prose.

Gate rule: only strict operators (see ``core.case_v2.STRICT_OPERATORS``) are
allow-listed to turn a run green; weak/contains/exists checks stay as auxiliary
evidence and can never manufacture a PASS on their own.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from core.acceptance_gate import evaluate_acceptance
from core.agent_test_intake import AgentTestPlan
from core.case_schedule import write_risk_flag
from core.case_v2 import STRICT_OPERATORS
from core.clarification_lists import assumptions_from_items, extract_items
from core.expectation_ledger import (
    aggregate_expectation_ledgers,
    build_expectation_ledger,
)
from core.fault_layer_classifier import classify_failure
from core.manual_confirmations import resolve_manual
from core.query_steps import normalize_query_steps
from core.step_checkpoint import evaluate_checkpoints, has_checkpoints

# Compiled step action -> executor action. ``page`` is navigation, handled by
# the plan URL, so it is not replayed as an action.
STEP_ACTION_MAP = {
    # page 步骤必须按顺序真实导航:v2 用例常有多段 URL(无效 ID/无参数/恢复参数),
    # 过去只取首条喂给 plan.url,后续 page 步骤被丢弃,断言落在错误页面上。
    # URL 既可能写在 target,也可能写在 value(v2 原生 page 步骤),两者都认。
    "page": lambda s: {"action": "goto",
                       "url": str(s.get("target") or s.get("value") or "")},
    # 行内按钮常与表头同名(如「状态履历」):v2 步骤可带 role,优先按角色+名称定位。
    # row_scope:绑定阶段发现行内控件但步骤缺 row_text 的标记,带到计划里提示补行文本。
    "click": lambda s: {"action": "click", "text": str(s.get("target") or ""),
                        **({"role": str(s["role"])} if s.get("role") else {}),
                        **({"name": str(s["name"])} if s.get("name") else {}),
                        **({"selector": str(s["selector"])} if s.get("selector") else {}),
                        **({"row_text": str(s["row_text"])} if s.get("row_text") else {}),
                        **({"row_index": int(s["row_index"])}
                           if s.get("row_index") is not None else {}),
                        **({"row_scope": True} if s.get("row_scope") else {})},
    # 行展开(表格行 switcher 内嵌子表):target 可选,指定要展开的记录行。
    "expand_row": lambda s: {"action": "expand_row", "text": str(s.get("target") or "")},
    "fill": lambda s: {"action": "text", "label": str(s.get("target") or ""),
                       "value": str(s.get("value") or ""),
                       **({"purpose": str(s["purpose"])} if s.get("purpose") else {}),
                       **({"selector": str(s["selector"])} if s.get("selector") else {})},
    # 筛选/搜索框输入是只读验收的一部分:显式 purpose=query,让风险策略把它
    # 识别为读取输入(而不是被当成"改表单"的写动作拦下)。
    "filter": lambda s: {"action": "text", "label": str(s.get("target") or ""),
                         "value": str(s.get("value") or ""), "purpose": "query",
                         **({"selector": str(s["selector"])} if s.get("selector") else {})},
    # 列表页筛选下拉可用 purpose=query 声明为只读筛选输入(与 filter 步骤同口径);
    # 不声明时仍按写动作参与风险策略判定。
    "select": lambda s: {"action": "select", "label": str(s.get("target") or ""),
                         "value": str(s.get("value") or ""),
                         **({"purpose": str(s["purpose"])} if s.get("purpose") else {}),
                         **({"selector": str(s["selector"])} if s.get("selector") else {})},
    # 搜索型选择器(hi-v5 tag-input/fn-search-select):点开→搜索→点选项。
    "search_select": lambda s: {"action": "search_select", "label": str(s.get("target") or ""),
                                "value": str(s.get("value") or ""),
                                **({"selector": str(s["selector"])} if s.get("selector") else {})},
    "date": lambda s: {"action": "date", "label": str(s.get("target") or ""),
                       "value": str(s.get("value") or ""),
                       **({"selector": str(s["selector"])} if s.get("selector") else {})},
    "press": lambda s: {"action": "press", "key": str(s.get("value") or "")},
    "switch_tabs": lambda s: {"action": "switch_tabs",
                              "labels": [str(item) for item in s.get("targets") or []]},
    "go_to_page": lambda s: {"action": "go_to_page", "page": s.get("value")},
    "select_first_row": lambda s: {"action": "select_first_row"},
    "open_first_record": lambda s: {
        "action": "open_first_record",
        **({"column": str(s["target"])} if s.get("target") else {}),
    },
    "check": lambda s: {"action": "check", "label": str(s.get("target") or ""),
                        **({"selector": str(s["selector"])} if s.get("selector") else {})},
    "uncheck": lambda s: {"action": "uncheck", "label": str(s.get("target") or ""),
                          **({"selector": str(s["selector"])} if s.get("selector") else {})},
    "hover": lambda s: {"action": "hover", "text": str(s.get("target") or ""),
                        **({"selector": str(s["selector"])} if s.get("selector") else {})},
    # 下载 → 编辑 → 回传闭环:download 保存文件,file_edit 改本地副本,
    # upload 回传编辑后的文件。路径用 ${last_download}/${last_edit} 在步骤间传递。
    "download": lambda s: {"action": "download", "text": str(s.get("target") or ""),
                           **({"filename": str(s["filename"])} if s.get("filename") else {}),
                           **({"output_dir": str(s["output_dir"])} if s.get("output_dir") else {})},
    "file_edit": lambda s: {"action": "file_edit",
                            "path": str(s.get("value") or s.get("target") or "${last_download}"),
                            "ops": [dict(item) for item in (s.get("ops") or [])
                                    if isinstance(item, dict)],
                            **({"output": str(s["output"])} if s.get("output") else {})},
    "upload": lambda s: {"action": "upload",
                         **({"label": str(s["target"])} if s.get("target") else {}),
                         **({"selector": str(s["selector"])} if s.get("selector") else {}),
                         "path": str(s.get("value") or "${last_edit}")},
    "frame_click": lambda s: {"action": "frame_click", "frame": str(s.get("target") or "")},
}


def steps_to_actions(steps: list[dict] | None) -> list[dict]:
    """Map compiled steps to replayable actions.

    ``prepare_filter`` compiles from "观察/保留筛选条件" prose; it carries no
    field or value and the executor would report it as unresolved (ok=None),
    which would fail the whole run. It means "leave the page as loaded", so it
    becomes an observation instead of a fake page mutation.

    A step that declares a ``checkpoint`` keeps its original index in
    ``step_index`` so the runtime can tag the post-action observation with it
    (per-step checkpoint evidence for the report).
    """
    actions: list[dict] = []
    for index, step in enumerate(normalize_query_steps(steps)):
        if not isinstance(step, dict):
            continue
        kind = str(step.get("action") or "")
        if kind == "prepare_filter":
            action: dict | None = {"action": "observe", "target": "current_page"}
        else:
            builder = STEP_ACTION_MAP.get(kind)
            action = builder(step) if builder is not None else None
        if action is None:
            continue
        if "checkpoint" in step:
            action["step_index"] = index
        actions.append(action)
    return actions


def _fallback_kind(oracle: dict) -> str:
    if str(oracle.get("kind")) == "formula_equals":
        return "formula_equals"
    if str(oracle.get("operator")) == "exists":
        return "visibility"
    return "field_value_equals"


def _plan_row(proof: str, oracle: dict, shape: dict) -> dict:
    row = dict(shape)
    row.setdefault("value", oracle.get("expected"))
    row["proof"] = proof
    row.setdefault("source", str(oracle.get("source") or ""))
    # 跨层断言只作证据,不参与 UI 门禁。
    row["gating"] = False
    row["v2_id"] = str(oracle.get("id") or "")
    return row


def _legacy_layer_shapes(oracle: dict, proof: str) -> list[dict]:
    """旧编译产物没有 exec:按 source 原文用当前提取器回填 typed 形状。"""
    from core.case_compile import typed_layer_oracles
    text = str(oracle.get("source") or oracle.get("subject") or "")
    shapes = [dict(item.get("exec") or {}) for item in typed_layer_oracles(text, proof)]
    return [item for item in shapes if item.get("kind")] or [{"kind": f"{proof}_observed"}]


def oracle_to_plan_oracle(oracle: dict) -> dict | None:
    """v2 oracle -> executor oracle, preserving the compiler's original kind.

    UI 断言透传 ``exec``;API/DB 断言同样透传,不再执行前丢弃——这正是
    之前 29 条跨层预期"存在但从未运行"的根因。手写 v2 用例没有 ``exec`` 时,
    API/DB 按 source 回填,UI 退化为保守的 visibility/field 检查。
    """
    proof = str(oracle.get("proof") or "")
    if proof in {"api", "db"}:
        exec_shape = dict(oracle.get("exec") or {})
        if not exec_shape:
            shapes = _legacy_layer_shapes(oracle, proof)
            return _plan_row(proof, oracle, shapes[0])
        return _plan_row(proof, oracle, exec_shape)
    if proof != "ui":
        return None
    exec_shape = dict(oracle.get("exec") or {})
    if not exec_shape:
        exec_shape = {"kind": _fallback_kind(oracle),
                      "value": oracle.get("subject"),
                      "expected": oracle.get("expected")}
    # v2 用例常把 expected 只写在 oracle 顶层;扁平化后执行层读不到会退默认值
    # (dialog_open 默认期望弹框打开),必须镜像到 exec。
    if oracle.get("expected") is not None:
        exec_shape.setdefault("expected", oracle.get("expected"))
    exec_shape.setdefault("source", str(oracle.get("source") or ""))
    exec_shape["gating"] = str(oracle.get("operator")) in STRICT_OPERATORS
    exec_shape["v2_id"] = str(oracle.get("id") or "")
    return exec_shape


def oracles_to_plan_oracles(oracles: list[dict] | None) -> list[dict]:
    rows: list[dict] = []
    for oracle in oracles or []:
        if not isinstance(oracle, dict):
            continue
        proof = str(oracle.get("proof") or "")
        if proof in {"api", "db"} and not oracle.get("exec"):
            # 一行可能同时产出多条 typed 断言(例如"状态变为 X + 返回 true"),
            # 旧产物只有一条 oracle,这里全部展开,避免只保留其中一条。
            rows.extend(_plan_row(proof, oracle, shape)
                        for shape in _legacy_layer_shapes(oracle, proof))
            continue
        row = oracle_to_plan_oracle(oracle)
        if row:
            rows.append(row)
    return rows


def strict_oracles(case: dict) -> list[dict]:
    return [o for o in case.get("oracles") or []
            if str(o.get("proof") or "") == "ui"
            and str(o.get("operator") or "") in STRICT_OPERATORS]


def weak_oracles(case: dict) -> list[dict]:
    return [o for o in case.get("oracles") or []
            if str(o.get("proof") or "") == "ui"
            and str(o.get("operator") or "") not in STRICT_OPERATORS]


def build_plan_from_case(case: dict, *, url: str = "", role: str = "default",
                         risk_policy: str | None = None, allow_write: bool | None = None,
                         write_scope: str | None = None,
                         persist_regression: bool = False) -> AgentTestPlan:
    from core.write_policy import effective_write_policy

    # 默认与各入口一致:authorized_write + 默认 scope;显式 read_only/allow_write=False 才关闭。
    risk_policy, allow_write, write_scope = effective_write_policy(
        risk_policy, allow_write, write_scope)
    base_url = url
    page_step = next((step for step in case.get("steps") or []
                      if isinstance(step, dict) and step.get("action") == "page"), None)
    if page_step and (page_step.get("target") or page_step.get("value")):
        base_url = str(page_step.get("target") or page_step.get("value"))
    if not base_url:
        base_url = str((case.get("action") or {}).get("inputs", {}).get("url") or "")
    plan = AgentTestPlan(
        plan_id=f"compiled-{case.get('case_id')}",
        title=str(case.get("title") or ""),
        url=base_url,
        role=role,
        risk_policy=risk_policy,
    )
    plan.api_calls = [dict(item) for item in (case.get("api_calls") or [])
                      if isinstance(item, dict)]
    plan.cleanup = dict(case.get("cleanup") or {}) if isinstance(case.get("cleanup"), dict) else {}
    plan.case_id = str(case.get("case_id") or "")
    has_ui_oracle = any(str((oracle or {}).get("proof") or "") == "ui"
                        for oracle in case.get("oracles") or [])
    # 纯接口用例(只声明 api 断言 + 有 api_calls):不需要浏览器动作与 ui 层。
    api_only = bool(plan.api_calls) and not has_ui_oracle
    plan.actions = [] if api_only else (
        steps_to_actions(case.get("steps")) or [{"action": "observe", "target": "current_page"}])
    # 首个 page 步骤已由 plan.url 完成导航,不再重复 goto。
    if (not api_only and plan.actions and plan.actions[0].get("action") == "goto"
            and str(plan.actions[0].get("url") or "") == plan.url):
        plan.actions.pop(0)
        if not plan.actions:
            plan.actions = [{"action": "observe", "target": "current_page"}]
    plan.oracles = oracles_to_plan_oracles(case.get("oracles"))
    # 编译出的 API/DB 断言必须实际执行,否则又会回到"存在但从未运行"。
    layers = [] if api_only else ["ui"]
    for oracle in case.get("oracles") or []:
        proof = str((oracle or {}).get("proof") or "")
        if proof in {"api", "db", "event"}:
            layers.append(proof)
    for issue in case.get("issues") or []:
        code = str((issue or {}).get("code") or "")
        if code == "ROUTED_API":
            layers.append("api")
        elif code == "ROUTED_DB":
            layers.append("db")
    plan.requested_layers = list(dict.fromkeys(layers))
    # Compiled issues stay in the case/report. They must not force every run
    # INCONCLUSIVE; strictness is enforced by oracle gating instead.
    plan.unresolved_expectations = []
    plan.write_risk = write_risk_flag(case.get("write_risk"))
    plan.source_instruction = f"compiled:{case.get('case_id')}"
    plan.clarification_list = extract_items(case)
    plan.assumptions = assumptions_from_items(plan.clarification_list)
    return plan


def load_compiled_cases(path: str | Path) -> list[dict]:
    """Load compiled v2 cases from a file or directory (yaml/json)."""
    target = Path(path)
    if target.is_dir():
        files = sorted([*target.glob("*.yaml"), *target.glob("*.yml"), *target.glob("*.json")])
    elif target.is_file():
        files = [target]
    else:
        raise FileNotFoundError(str(path))
    cases: list[dict] = []
    for file in files:
        text = file.read_text(encoding="utf-8")
        if file.suffix.lower() == ".json":
            data: Any = json.loads(text)
        else:
            import yaml
            data = yaml.safe_load(text)
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict) and isinstance(data.get("cases"), list):
            items = data["cases"]
        else:
            items = [data]
        for item in items:
            if not isinstance(item, dict):
                continue
            try:
                version = int(item.get("schema_version") or 1)
            except (TypeError, ValueError):
                version = 1
            if version >= 2 and item.get("steps") is not None:
                cases.append(item)
    return cases


_VERDICT = {"PASSED": "PASS", "FAILED": "FAIL", "INCONCLUSIVE": "INCONCLUSIVE",
            "BLOCKED": "BLOCKED", "ENV_ERROR": "ENV_ERROR", "NEEDS_INPUT": "DEFERRED",
            "AUTH_REQUIRED": "BLOCKED", "AUTH_UNCERTAIN": "BLOCKED"}


def _declared_layers(oracles: list[dict] | None, *, api_only: bool = False) -> list[str]:
    """从 oracle.proof 推导用例声明的执行层:ui 永远在内,api/db 按声明。

    这是 layer_contract 的输入:声明了却没执行,报告必须据此判证据不足,
    不能再让"实际执行了什么"自己证明"该执行的都执行了"。
    纯接口用例(api_only)不声明 ui 层。
    """
    layers = [] if api_only else ["ui"]
    for oracle in oracles or []:
        proof = str((oracle or {}).get("proof") or "")
        if proof in {"api", "db"} and proof not in layers:
            layers.append(proof)
    return layers


def traceability_ids(case: dict) -> dict[str, list[str]]:
    """v2 用例的 traceability(需求/规则/风险 ID),容忍缺省与字符串写法。"""
    trace = case.get("traceability") if isinstance(case.get("traceability"), dict) else {}
    ids: dict[str, list[str]] = {}
    for key in ("requirements", "rules", "risks"):
        values = trace.get(key) or []
        if isinstance(values, str):
            values = [values]
        ids[key] = [str(item) for item in values if str(item).strip()]
    return ids


# ───────────────────────── 故障层归因(P2-2) ─────────────────────────


def fault_layer_evidence(result: dict) -> dict:
    """一次性执行结果 → 故障层分类器输入(字段都可缺失,缺失视为无信号)。

    新链路结果(agent 报告)带嵌套的 ``execution``;报告行(row)把断言/层结论摊平,
    两种形态都认。这里只做证据搬运,判定规则全部留在 ``core.fault_layer_classifier``。
    """
    if not isinstance(result, dict):
        return {}
    execution = result.get("execution") if isinstance(result.get("execution"), dict) else result
    evidence: dict[str, Any] = {}
    actions = execution.get("actions")
    if not isinstance(actions, list):
        actions = execution.get("actions_replayed") or []
    for action in actions:
        if not isinstance(action, dict):
            continue
        ok = action.get("ok")
        error = str(action.get("error") or "")
        if ok is False or (ok is None and error):
            evidence["action"] = {
                "ok": False, "error": error,
                "target": str(action.get("target") or action.get("action") or ""),
            }
            break
    quality = execution.get("quality") if isinstance(execution.get("quality"), dict) else None
    if quality is None and isinstance(result.get("quality"), dict):
        quality = result["quality"]
    if isinstance(quality, dict):
        if quality.get("console_errors"):
            evidence["console"] = list(quality["console_errors"])
        if quality.get("page_errors"):
            evidence["pageerrors"] = list(quality["page_errors"])
        if quality.get("failed_requests"):
            evidence["failed_requests"] = list(quality["failed_requests"])
    layers = result.get("layers") if isinstance(result.get("layers"), dict) else {}
    layer_status: dict[str, str] = {}
    for name, value in layers.items():
        if str(name) == "ui":
            continue
        status = value.get("status") if isinstance(value, dict) else value
        if isinstance(status, str) and status.strip():
            layer_status[str(name)] = status.strip()
    other_failed = any(str(status).upper() in {"FAILED", "FAIL"}
                       for status in layer_status.values())
    ui_layer = layers.get("ui") if isinstance(layers.get("ui"), dict) else {}
    ui_status = str(execution.get("status") or ui_layer.get("status") or "").strip()
    # 技术执行结论 ENV_ERROR 归环境层;跨层失败会把 execution.status 一并改成 FAILED,
    # 这时不能再把 UI 层记成失败,否则 api/db 的失败会被错算一层给 ui。
    if ui_status.upper() == "ENV_ERROR":
        layer_status["env"] = "FAILED"
    elif ui_status.upper() == "FAILED" and not other_failed:
        layer_status["ui"] = "FAILED"
    if layer_status:
        evidence["layers"] = layer_status
    diffs: list[dict[str, Any]] = []
    for name in ("api", "db", "event"):
        layer = layers.get(name)
        if not isinstance(layer, dict):
            continue
        for row in layer.get("results") or []:
            if not isinstance(row, dict):
                continue
            if str(row.get("status") or "").upper() not in {"FAILED", "FAIL"}:
                continue
            diffs.append({
                "path": str(row.get("id") or row.get("kind") or name),
                "expect": row.get("expected"),
                "actual": (row.get("actual") if row.get("actual") is not None
                           else row.get("message")),
            })
    acceptance = result.get("acceptance") if isinstance(result.get("acceptance"), dict) else {}
    for row in acceptance.get("results") or []:
        if not isinstance(row, dict):
            continue
        proof = str(row.get("proof") or "").lower()
        if proof not in {"api", "db"}:
            continue
        failed = (row.get("passed") is False
                  or str(row.get("status") or "").upper() in {"FAILED", "FAIL"})
        if failed:
            diffs.append({
                "path": str(row.get("id") or row.get("v2_id") or row.get("kind") or proof),
                "expect": row.get("expected"), "actual": row.get("actual"),
            })
    if diffs:
        evidence["api_diff"] = diffs[:20]
    capabilities = (result.get("capabilities")
                    if isinstance(result.get("capabilities"), dict) else {})
    visual = (capabilities.get("visual")
              if isinstance(capabilities.get("visual"), dict) else {})
    if str(visual.get("status") or "").upper() == "FAILED":
        visual_diff: dict[str, Any] = {"passed": False}
        for key in ("score", "ratio", "threshold"):
            if visual.get(key) is not None:
                visual_diff[key] = visual[key]
        evidence["visual_diff"] = visual_diff
    return evidence


_FAULT_LAYER_VERDICTS = {"FAIL", "INCONCLUSIVE", "ENV_ERROR"}


# ───────────────────────── 每步 checkpoint 接线(P1-4) ─────────────────────────


def _split_path(path: str) -> list[str]:
    """与 core.oracle.dig 一致的路径拆分规则。"""
    return [part for part in str(path).replace("[", ".").replace("]", "").split(".") if part]


def _set_path(evidence: dict, path: str, value: Any) -> None:
    parts = _split_path(path)
    if not parts:
        return
    cursor = evidence
    for part in parts[:-1]:
        nxt = cursor.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cursor[part] = nxt
        cursor = nxt
    cursor[parts[-1]] = value


def _ui_evidence_from_observation(observation: dict) -> dict:
    """一次页面观察 → step checkpoint 的 ui 证据(page_health / url / dialog)。"""
    ui: dict[str, Any] = {}
    url = str(observation.get("url") or "")
    if url:
        ui["url"] = url
    body_text = str(observation.get("body_text") or "")
    if body_text.strip():
        from core.ui_exec import _PAGE_ERROR_RE
        ui["page_health"] = {"url": url, "body_length": len(body_text.strip()),
                             "has_error": bool(_PAGE_ERROR_RE.search(body_text))}
    dialogs = observation.get("dialogs")
    if isinstance(dialogs, int) and not isinstance(dialogs, bool):
        ui["dialog"] = {"open": dialogs > 0, "count": dialogs}
    return ui


def checkpoint_step_evidence(case: dict, result: dict) -> dict[int, dict]:
    """按声明了 checkpoint 的 step 下标,从执行结果重建 checkpoint 证据。

    - oracle 实际值来自本次执行的断言结果(按 oracle id → subject 回填);
    - page_health / url / dialog 取该步执行后被打上 ``checkpoint_step`` 标记的
      观察(运行时在动作成功后写入);没跑到/没标记的步骤不拿别步的观察硬凑,
      缺失证据按 step_checkpoint 的规则判 INCONCLUSIVE。
    """
    execution = result.get("execution") if isinstance(result.get("execution"), dict) else result
    acceptance = result.get("acceptance") if isinstance(result.get("acceptance"), dict) else {}
    layers = result.get("layers") if isinstance(result.get("layers"), dict) else {}
    subject_by_id = {
        str(oracle.get("id")): str(oracle.get("subject"))
        for oracle in case.get("oracles") or []
        if isinstance(oracle, dict) and oracle.get("id") and oracle.get("subject")
    }
    actual_by_id: dict[str, Any] = {}
    rows: list[dict] = []
    rows.extend(row for row in execution.get("assertions") or [] if isinstance(row, dict))
    for layer in layers.values():
        if isinstance(layer, dict):
            rows.extend(row for row in layer.get("results") or [] if isinstance(row, dict))
    rows.extend(row for row in acceptance.get("results") or [] if isinstance(row, dict))
    for row in rows:
        oid = str(row.get("v2_id") or row.get("id") or "")
        if oid in subject_by_id and "actual" in row and row.get("actual") is not None:
            actual_by_id[oid] = row["actual"]
    ui_by_step: dict[int, dict] = {}
    for observation in execution.get("observations") or []:
        if not isinstance(observation, dict):
            continue
        step_index = observation.get("checkpoint_step")
        if isinstance(step_index, int) and not isinstance(step_index, bool):
            ui_by_step.setdefault(step_index, _ui_evidence_from_observation(observation))
    evidence_by_step: dict[int, dict] = {}
    for index, step in enumerate(case.get("steps") or []):
        if not isinstance(step, dict) or "checkpoint" not in step:
            continue
        evidence: dict[str, Any] = {}
        for oid, actual in actual_by_id.items():
            _set_path(evidence, subject_by_id[oid], actual)
        ui = ui_by_step.get(index) or {}
        if ui and isinstance(evidence.get("ui"), (dict, type(None))):
            merged = dict(evidence.get("ui") or {})
            for key, value in ui.items():
                merged.setdefault(key, value)
            evidence["ui"] = merged
        evidence_by_step[index] = evidence
    return evidence_by_step


def _case_without_checkpoint_wait(case: dict) -> dict:
    """事后评估用:证据静态不变,清零 wait.timeout_s,避免 poll 空等到超时。"""
    steps: list[dict] = []
    for step in case.get("steps") or []:
        if isinstance(step, dict) and isinstance(step.get("checkpoint"), dict) \
                and isinstance(step["checkpoint"].get("wait"), dict):
            wait = {**step["checkpoint"]["wait"], "timeout_s": 0}
            step = {**step, "checkpoint": {**step["checkpoint"], "wait": wait}}
        steps.append(step)
    return {**case, "steps": steps}


def attach_step_checkpoints(case: dict, result: dict) -> dict | None:
    """新链路:按 case 里每个 step 的 checkpoint 评估,返回汇总(不修改传入的 result)。

    用例没有任何 checkpoint 时返回 None(旧行为不变)。调用方已预先评估过
    (``result["step_checkpoints"]``)则直接复用。
    """
    if not has_checkpoints(case):
        return None
    existing = result.get("step_checkpoints")
    if isinstance(existing, dict):
        return existing
    evidence_by_step = checkpoint_step_evidence(case, result)
    oracles = case.get("oracles") or []
    evaluated: list[dict] = []
    for index, step in enumerate(case.get("steps") or []):
        if not isinstance(step, dict) or "checkpoint" not in step:
            continue
        single = _case_without_checkpoint_wait({"steps": [step], "oracles": oracles})
        summary = evaluate_checkpoints(single, evidence_supplier=evidence_by_step.get(index, {}))
        for item in summary.get("steps") or []:
            evaluated.append({**item, "step_index": index})
    failed = [item["step_index"] for item in evaluated if item["status"] == "FAILED"]
    inconclusive = [item["step_index"] for item in evaluated if item["status"] == "INCONCLUSIVE"]
    if not evaluated:
        status = "SKIPPED"
    elif failed:
        status = "FAILED"
    elif inconclusive:
        status = "INCONCLUSIVE"
    else:
        status = "PASSED"
    return {
        "schema_version": 1,
        "evaluated": len(evaluated),
        "status": status,
        "passed": status in {"PASSED", "SKIPPED"},
        "failed": failed,
        "inconclusive": inconclusive,
        "steps": evaluated,
    }


def to_report_case(case: dict, result: dict, *, trace_rel: str = "",
                   confirmations: dict | None = None,
                   evidence: dict | None = None) -> dict:
    """One compiled run -> the summary shape consumed by render_ui_report."""
    status = str(result.get("status") or "INCONCLUSIVE")
    execution = dict(result.get("execution") or {})
    assertions = list(execution.get("assertions") or [])
    annotated = []
    for item in assertions:
        row = dict(item)
        if not row.get("gating", True):
            # 弱断言(contains/exists)只作辅助证据,在报告里明确标注,
            # 避免"某条弱检查 FAIL"被误读成业务判定失败。
            row["source"] = "弱·辅助｜" + str(row.get("source") or row.get("value") or "")
        annotated.append(row)
    run_evidence = dict(evidence or {})
    if trace_rel:
        run_evidence.setdefault("trace", trace_rel)
    if not run_evidence.get("trace"):
        # 证据清单里已含 trace 时据此回填,run_quality 按 evidence.trace 计分。
        run_evidence["trace"] = next(
            (str(path) for path in run_evidence.get("data") or []
             if str(path).endswith("trace.json")), "")
    source = case.get("source") or {}
    # 预期台账:每条原文预期对账到断言;未覆盖项必须在报告里出现,不能再被静默清零。
    ledger = build_expectation_ledger(case)
    # 业务验收:UI 严格断言与已执行的 API/DB typed 断言同台对账。技术结论仍留在
    # status/execution 里,这里只回答"业务上能不能判过"。
    gate = evaluate_acceptance(case, result)
    # 人工确认回填:manual 预期有确认记录时计入证据;确认 FAIL 直接推翻业务结论。
    manual = resolve_manual(ledger, str(case.get("case_id") or ""), confirmations)
    confirmed_lines = {row["line"] for row in manual["rows"]
                       if row["status"] != "UNCONFIRMED"}
    if manual["failed"]:
        failed_lines = [row["line"] for row in manual["rows"] if row["status"] == "FAILED"]
        gate = {**gate, "verdict": "FAIL",
                "reason": "人工确认失败: " + "；".join(failed_lines)}
    # 每步 checkpoint:新链路不再只有 run_batch 能评估;FAILED 直接推翻业务结论,
    # 证据不足且原本为 PASS/PARTIAL_PASS 时降为 INCONCLUSIVE(缺失证据绝不当 PASS)。
    step_checkpoints = attach_step_checkpoints(case, result)
    if step_checkpoints is not None:
        if step_checkpoints.get("status") == "FAILED":
            gate = {**gate, "verdict": "FAIL",
                    "reason": "步骤检查点未通过: step " + ", ".join(
                        str(index) for index in step_checkpoints.get("failed") or [])}
        elif (step_checkpoints.get("status") == "INCONCLUSIVE"
              and str(gate.get("verdict") or "") in {"PASS", "PARTIAL_PASS"}):
            gate = {**gate, "verdict": "INCONCLUSIVE",
                    "reason": "步骤检查点证据不足: step " + ", ".join(
                        str(index) for index in step_checkpoints.get("inconclusive") or [])}
    # 故障层归因:只有真的失败/证据不足/环境错误才归因;PASS 与 DEFERRED/BLOCKED 不硬贴标签。
    fault_layer = None
    if str(gate.get("verdict") or "") in _FAULT_LAYER_VERDICTS:
        fault_layer = classify_failure(fault_layer_evidence(result))
    unresolved = [row["line"] for row in ledger["rows"]
                  if row["status"] in {"manual", "unmatched"}
                  and row["line"] not in confirmed_lines]
    capability_demand = [
        {"line": row["line"], "status": row["status"], "class": row.get("class"),
         "label": row.get("label"), "suggestion": row.get("suggestion")}
        for row in ledger["rows"] if row.get("class")
    ]
    return {
        "case_id": str(case.get("case_id") or ""),
        "title": str(case.get("title") or ""),
        "verdict": gate["verdict"],        "status": status,
        "reason": str(result.get("error") or execution.get("error") or ""),
        "risk": str(case.get("risk") or ""),
        "assumptions": assumptions_from_items(extract_items(case)),
        "clarifications": extract_items(case),
        "strict_oracles": len(strict_oracles(case)),
        "weak_oracles": len(weak_oracles(case)),
        # 编译诊断随报告走:读者能直接看到"这条为什么没执行/为什么只算辅助证据"。
        "compiled_issues": [dict(item) for item in (case.get("issues") or [])
                            if isinstance(item, dict)],
        "source_module": source.get("module") or (case.get("intent") or {}).get("target_object"),
        "source_preconditions": "\n".join(
            str(item.get("object") if isinstance(item, dict) else item)
            for item in (case.get("preconditions") or [])),
        "source_steps": source.get("steps") or "",
        "source_expected": source.get("expected") or "",
        "execution": {
            "technical_verdict": _VERDICT.get(str(execution.get("status") or status), "INCONCLUSIVE"),
            "actions_replayed": execution.get("actions") or [],
            "duration_s": execution.get("duration_s") or 0,
            "error": execution.get("error") or "",
        },
        "acceptance": {
            "verdict": gate["verdict"],
            "gate": gate,
            "results": annotated,
            "unresolved": unresolved,
            # 门禁覆盖率:至少一条严格断言(旧口径,保留给既有报表)。
            "coverage": 1.0 if any(a.get("gating", True) for a in assertions) else 0.0,
            # 预期覆盖率:原文预期里有多少条至少有一条断言在管。
            "expectation_coverage": ledger["coverage"],
            "strict_coverage": ledger["strict_coverage"],
            "expectations": ledger,
            "capability_demand": capability_demand,
            "manual_confirmations": manual,
        },
        "manual_confirmations": manual,
        "evidence": run_evidence,
        "cleanup": dict(result["cleanup"]) if isinstance(result.get("cleanup"), dict) else None,
        # 每步 checkpoint 评估汇总(仅声明了 checkpoint 的用例才有;否则 None)。
        "step_checkpoints": step_checkpoints,
        # 故障层归因(主故障层/证据链/置信度);非失败结论时为 None。
        "fault_layer": fault_layer,
        # PRD 条目追溯:需求/规则/风险 ID 随报告走,run_quality 据此统计条目覆盖。
        "requirements": traceability_ids(case)["requirements"],
        # 用例声明的执行层(oracle.proof 推导):与 layers 实际执行对账。
        "required_layers": _declared_layers(case.get("oracles"), api_only=bool(
            case.get("api_calls")) and not any(
            str((oracle or {}).get("proof") or "") == "ui"
            for oracle in case.get("oracles") or [])),
        "layers": dict(result.get("layers") or {}),
        "agent_run_id": str(result.get("run_id") or ""),
        "report_dir": str(result.get("report_dir") or ""),
    }


def compiled_coverage(cases: list[dict], results: list[dict]) -> dict:
    rows = []
    ledgers = []
    for case, result in zip(cases, results):
        ledger = build_expectation_ledger(case)
        ledgers.append(ledger)
        rows.append({
            "case_id": str(case.get("case_id") or ""),
            "title": str(case.get("title") or ""),
            "risk": str(case.get("risk") or ""),
            "steps": len(case.get("steps") or []),
            "oracles": len(case.get("oracles") or []),
            "strict_oracles": len(strict_oracles(case)),
            "weak_oracles": len(weak_oracles(case)),
            "expectation_total": ledger["total"],
            "expectation_covered": ledger["covered"],
            "expectation_judgeable": ledger["judgeable"],
            "expectation_unresolved": ledger["unresolved"],
            "expectation_coverage": ledger["coverage"],
            "issues": [item.get("code") for item in case.get("issues") or []],
            "status": str(result.get("status") or ""),
        })
    total = len(rows)
    strict_total = sum(row["strict_oracles"] for row in rows)
    weak_total = sum(row["weak_oracles"] for row in rows)
    return {
        "schema_version": 1,
        "total": total,
        "strict_oracles": strict_total,
        "weak_oracles": weak_total,
        "strict_ratio": round(strict_total / (strict_total + weak_total), 3)
        if (strict_total + weak_total) else 0.0,
        # 用例预期 → 断言覆盖,以及未覆盖项折算出的通用能力缺口。
        "expectations": aggregate_expectation_ledgers(ledgers),
        "cases": rows,
    }
