"""v2 用例合同的结构校验(无第三方依赖)。

schemas/case-contract.v2.schema.json 是对外发布的合同;这里实现同一约束的
最小校验器,用于编译/执行入口自检——不引入 jsonschema 依赖,离线可用。
"""
from __future__ import annotations

import json
from pathlib import Path

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "schemas" / "case-contract.v2.schema.json"

STEP_ACTIONS = ("page", "click", "fill", "select", "date", "press", "check", "uncheck",
                "hover", "switch_tabs", "go_to_page", "select_first_row",
                "open_first_record", "prepare_filter", "filter", "frame_click",
                "download", "file_edit", "upload")
ORACLE_OPERATORS = ("exists", "equals", "contains", "matches",
                    "columns_equals", "rows_equals", "sheet_exists", "cell_equals")
ORACLE_PROOFS = ("ui", "api", "db", "manual")
ORACLE_STRENGTHS = ("L1", "L2", "L3")
ISSUE_CODES = ("NEEDS_VALUE", "COMPOUND_STEP", "NAVIGATION_UNRESOLVED", "NOT_OBSERVABLE",
               "ROUTED_API", "ROUTED_DB", "NEEDS_CAPABILITY", "WEAK_SCOPE", "WRITE_CASE",
               "NEEDS_CONFIG")
REQUIRED = ("schema_version", "case_id", "title", "intent", "steps", "oracles",
            "issues", "risk", "source")


def load_schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def validate_contract(spec) -> list[str]:
    """返回人类可读的错误列表;空列表表示合同结构合法。"""
    errors: list[str] = []
    if not isinstance(spec, dict):
        return ["合同必须是 JSON 对象"]
    for key in REQUIRED:
        if key not in spec:
            errors.append(f"缺少必需字段 {key}")
    if errors:
        return errors
    if spec.get("schema_version") != 2:
        errors.append(f"schema_version 必须为 2,实际 {spec.get('schema_version')!r}")
    for key in ("case_id", "title"):
        if not isinstance(spec.get(key), str) or not spec.get(key).strip():
            errors.append(f"{key} 必须是非空字符串")
    if not isinstance(spec.get("intent"), dict):
        errors.append("intent 必须是对象")
    if spec.get("risk") not in ("read_only", "write"):
        errors.append(f"risk 只能是 read_only/write,实际 {spec.get('risk')!r}")
    if spec.get("risk") == "write":
        from core.write_cleanup import cleanup_contract_errors

        errors.extend(cleanup_contract_errors(spec))
    if not isinstance(spec.get("source"), dict):
        errors.append("source 必须是对象")

    steps = spec.get("steps")
    if not isinstance(steps, list) or not steps:
        errors.append("steps 必须是非空数组")
    else:
        for index, step in enumerate(steps):
            if not isinstance(step, dict):
                errors.append(f"steps[{index}] 必须是对象")
                continue
            action = step.get("action")
            if action not in STEP_ACTIONS:
                errors.append(f"steps[{index}].action={action!r} 不在允许集合")

    oracles = spec.get("oracles")
    if not isinstance(oracles, list):
        errors.append("oracles 必须是数组")
    else:
        for index, oracle in enumerate(oracles):
            if not isinstance(oracle, dict):
                errors.append(f"oracles[{index}] 必须是对象")
                continue
            for key in ("subject", "operator", "expected", "proof", "strength", "source"):
                if key not in oracle:
                    errors.append(f"oracles[{index}] 缺少 {key}")
            if oracle.get("operator") not in ORACLE_OPERATORS:
                errors.append(
                    f"oracles[{index}].operator={oracle.get('operator')!r} 不在允许集合")
            if oracle.get("proof") not in ORACLE_PROOFS:
                errors.append(f"oracles[{index}].proof={oracle.get('proof')!r} 不在允许集合")
            if oracle.get("strength") not in ORACLE_STRENGTHS:
                errors.append(
                    f"oracles[{index}].strength={oracle.get('strength')!r} 不在允许集合")

    issues = spec.get("issues")
    if not isinstance(issues, list):
        errors.append("issues 必须是数组")
    else:
        for index, issue in enumerate(issues):
            if not isinstance(issue, dict):
                errors.append(f"issues[{index}] 必须是对象")
                continue
            if issue.get("code") not in ISSUE_CODES:
                errors.append(f"issues[{index}].code={issue.get('code')!r} 不在允许集合")
            if not isinstance(issue.get("message"), str) or not issue.get("message"):
                errors.append(f"issues[{index}].message 必须是非空字符串")
    return errors
