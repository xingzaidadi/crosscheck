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
from core.case_v2 import STRICT_OPERATORS
from core.clarification_lists import assumptions_from_items, extract_items
from core.expectation_ledger import (
    aggregate_expectation_ledgers,
    build_expectation_ledger,
)
from core.manual_confirmations import resolve_manual
from core.query_steps import normalize_query_steps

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
    """
    actions: list[dict] = []
    for step in normalize_query_steps(steps):
        if not isinstance(step, dict):
            continue
        kind = str(step.get("action") or "")
        if kind == "prepare_filter":
            actions.append({"action": "observe", "target": "current_page"})
            continue
        builder = STEP_ACTION_MAP.get(kind)
        if builder is not None:
            actions.append(builder(step))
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
    plan.write_risk = bool(case.get("write_risk"))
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
