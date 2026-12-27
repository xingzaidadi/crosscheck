"""Phase 1 二.2 scenario_taxonomy:场景类型 taxonomy、覆盖矩阵与边界值批量生成。

零业务、确定性:
  * SCENARIO_TYPES:positive / negative / boundary / permission / idempotent /
    concurrency / recovery / eventual 八类,兼容旧别名(happy / idempotency / 中文);
  * normalize_scenario_type / infer_scenario_type / validate_scenario_type /
    stamp_scenario_type:用例强制携带 scenario_type,缺省按显式字段 → intent →
    tags → 文本提示词推断;
  * coverage_matrix / coverage_gaps / render_matrix_markdown / write_matrix:
    输出「模块 × 类型」覆盖矩阵与缺口(缺失类型、缺 scenario_type 的用例);
  * boundary_values / boundary_cases:从契约 / 库表约束批量生成边界 draft 用例
    (数值 min/max/min±1/max±1、字符串 0/1/max/max+1、空/null/重复、日期边界、
    枚举非法值),全部通过 core.case_v2.validate_v2。
"""
from __future__ import annotations

import copy
import datetime as _dt
import json
import re
from pathlib import Path
from typing import Any

SCENARIO_TYPES: tuple[str, ...] = (
    "positive", "negative", "boundary", "permission",
    "idempotent", "concurrency", "recovery", "eventual",
)

_ALIASES: dict[str, str] = {
    "positive": "positive", "happy": "positive", "happy_path": "positive",
    "happy-path": "positive", "normal": "positive",
    "正常": "positive", "正向": "positive", "正例": "positive", "正向场景": "positive",
    "negative": "negative", "invalid": "negative",
    "负向": "negative", "反例": "negative", "异常": "negative", "负向场景": "negative",
    "boundary": "boundary", "边界": "boundary", "临界": "boundary", "边界值": "boundary",
    "permission": "permission", "auth": "permission",
    "权限": "permission", "权限场景": "permission",
    "idempotent": "idempotent", "idempotency": "idempotent",
    "幂等": "idempotent", "幂等性": "idempotent",
    "concurrency": "concurrency", "concurrent": "concurrency",
    "并发": "concurrency", "并发场景": "concurrency",
    "recovery": "recovery", "recover": "recovery",
    "恢复": "recovery", "故障恢复": "recovery", "回滚": "recovery",
    "eventual": "eventual", "eventual_consistency": "eventual",
    "最终一致": "eventual", "最终一致性": "eventual", "异步": "eventual",
}

# 文本提示词:顺序即优先级(先匹配更具体的场景类型)。
_HINT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("concurrency", re.compile(r"并发|同时提交|同时操作|concurren", re.I)),
    ("idempotent", re.compile(r"幂等|重复提交|重复点击|重复执行|idempoten", re.I)),
    ("recovery", re.compile(r"恢复|回滚|重试|补偿|故障|宕机|recover|rollback", re.I)),
    ("eventual", re.compile(r"最终一致|最终状态|异步|稍后生效|eventual", re.I)),
    ("permission", re.compile(r"权限|无权|越权|角色|forbidden|unauthori", re.I)),
    ("boundary", re.compile(
        r"边界|临界|上限|下限|最大值|最小值|空值|空串|超长|超出|不超过|最多|最少|"
        r">=|<=|≥|≤|boundary", re.I)),
    ("negative", re.compile(r"禁止|不允许|不得|非法|无效|异常|失败|报错|错误提示|拒绝|negative", re.I)),
)

_REQUIRED_FIELD = "scenario_type"


# ── 场景类型 ──────────────────────────────────────────────────────────
def normalize_scenario_type(value: Any) -> str:
    """把场景类型/别名规范为 8 类之一;无法识别返回空串。"""
    token = str(value or "").strip().lower()
    if not token:
        return ""
    return _ALIASES.get(token, "")


def _case_text(case: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in ("title", "name", "description", "module"):
        if case.get(key):
            parts.append(str(case[key]))
    intent = case.get("intent")
    if isinstance(intent, dict):
        for key in ("under_test", "target_object", "target_action"):
            if intent.get(key):
                parts.append(str(intent[key]))
    source = case.get("source")
    if isinstance(source, dict):
        for key in ("steps", "expected"):
            if source.get(key):
                parts.append(str(source[key]))
    for key in ("tags", "steps", "oracles"):
        value = case.get(key)
        if value:
            parts.append(value if isinstance(value, str)
                         else json.dumps(value, ensure_ascii=False, default=str))
    return "\n".join(parts)


def infer_scenario_type(case: dict[str, Any]) -> str:
    """推断用例场景类型:显式 scenario_type → intent.scenario → tags → 文本 → positive。"""
    if not isinstance(case, dict):
        return "positive"
    explicit = normalize_scenario_type(case.get(_REQUIRED_FIELD))
    if explicit:
        return explicit
    intent = case.get("intent")
    if isinstance(intent, dict):
        from_intent = normalize_scenario_type(intent.get("scenario"))
        if from_intent:
            return from_intent
    tags = case.get("tags")
    tokens: list[str] = []
    if isinstance(tags, str):
        tokens = re.split(r"[,，;；\s]+", tags)
    elif isinstance(tags, (list, tuple)):
        tokens = [str(item) for item in tags]
    for token in tokens:
        normalized = normalize_scenario_type(token)
        if normalized:
            return normalized
    text = _case_text(case)
    for name, pattern in _HINT_PATTERNS:
        if pattern.search(text):
            return name
    return "positive"


def validate_scenario_type(case: dict[str, Any]) -> list[str]:
    """校验用例带合法 scenario_type;返回错误列表(空 = 合法)。"""
    if not isinstance(case, dict):
        return ["case must be an object"]
    raw = case.get(_REQUIRED_FIELD)
    if raw in (None, ""):
        return [f"{_REQUIRED_FIELD} is required"]
    if normalize_scenario_type(raw) == "":
        return [f"unsupported {_REQUIRED_FIELD}: {raw!r} (allowed: {', '.join(SCENARIO_TYPES)})"]
    return []


def stamp_scenario_type(case: dict[str, Any]) -> dict[str, Any]:
    """返回带规范化 scenario_type 的副本(不改入参)。"""
    stamped = copy.deepcopy(case) if isinstance(case, dict) else {}
    stamped[_REQUIRED_FIELD] = infer_scenario_type(case)
    return stamped


def stamp_scenario_types(cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [stamp_scenario_type(case) for case in cases or []]


# ── 覆盖矩阵 ──────────────────────────────────────────────────────────
def _module_of(case: dict[str, Any]) -> str:
    for key in ("module", "category"):
        value = case.get(key)
        if value not in (None, ""):
            return str(value)
    traceability = case.get("traceability")
    if isinstance(traceability, dict) and traceability.get("module"):
        return str(traceability["module"])
    source = case.get("source")
    if isinstance(source, dict) and source.get("module"):
        return str(source["module"])
    return "default"


def coverage_matrix(cases: list[dict[str, Any]], *, modules: list[str] | None = None,
                    types: list[str] | None = None) -> dict[str, Any]:
    """输出「模块 × 场景类型」覆盖矩阵与缺口。

    cases 里缺失/非法 scenario_type 的用例计入 invalid_cases(不落入任何类型桶),
    同时计入所在模块的 total,保证矩阵总量与输入一致。
    """
    type_list = [normalize_scenario_type(t) for t in (types or SCENARIO_TYPES)]
    type_list = [t for t in type_list if t]
    if not type_list:
        type_list = list(SCENARIO_TYPES)
    module_names: list[str] = []
    for module in modules or []:
        name = str(module)
        if name and name not in module_names:
            module_names.append(name)
    buckets: dict[str, dict[str, Any]] = {}

    def _bucket(module: str) -> dict[str, Any]:
        if module not in buckets:
            buckets[module] = {"total": 0, "counts": {t: 0 for t in type_list}}
            if module not in module_names:
                module_names.append(module)
        return buckets[module]

    for module in module_names:
        _bucket(module)
    invalid: list[dict[str, Any]] = []
    totals = {t: 0 for t in type_list}
    for case in cases or []:
        if not isinstance(case, dict):
            continue
        module = _module_of(case)
        bucket = _bucket(module)
        bucket["total"] += 1
        errors = validate_scenario_type(case)
        if errors:
            invalid.append({"case_id": str(case.get("case_id") or ""), "module": module,
                            "errors": errors})
            continue
        scenario = infer_scenario_type(case)
        if scenario not in bucket["counts"]:
            bucket["counts"][scenario] = 0
        bucket["counts"][scenario] += 1
        totals[scenario] = totals.get(scenario, 0) + 1
    matrix_modules: dict[str, Any] = {}
    gaps: list[dict[str, str]] = []
    for module in module_names:
        bucket = buckets[module]
        covered = [t for t in type_list if bucket["counts"].get(t, 0) > 0]
        missing = [t for t in type_list if bucket["counts"].get(t, 0) == 0]
        matrix_modules[module] = {
            "total": bucket["total"],
            "counts": {t: bucket["counts"].get(t, 0) for t in type_list},
            "covered_types": covered,
            "missing_types": missing,
            "coverage": round(len(covered) / len(type_list), 4) if type_list else 0.0,
        }
        for scenario in missing:
            gaps.append({"module": module, "scenario_type": scenario})
    valid_total = sum(totals.values())
    covered_pairs = sum(len(m["covered_types"]) for m in matrix_modules.values())
    possible_pairs = len(matrix_modules) * len(type_list)
    return {
        "schema_version": 1,
        "types": type_list,
        "modules": matrix_modules,
        "totals": {t: totals.get(t, 0) for t in type_list},
        "gaps": gaps,
        "total_cases": sum(m["total"] for m in matrix_modules.values()),
        "valid_cases": valid_total,
        "invalid_cases": invalid,
        "overall_coverage": (round(covered_pairs / possible_pairs, 4)
                             if possible_pairs else 0.0),
    }


def coverage_gaps(matrix: dict[str, Any]) -> list[dict[str, str]]:
    """从矩阵里取缺口列表(模块 × 缺失类型)。"""
    return [dict(gap) for gap in (matrix or {}).get("gaps") or []]


def render_matrix_markdown(matrix: dict[str, Any]) -> str:
    """把覆盖矩阵渲染为中文 Markdown 表格 + 缺口清单。"""
    types = list((matrix or {}).get("types") or SCENARIO_TYPES)
    modules = (matrix or {}).get("modules") or {}
    lines = ["# 场景覆盖矩阵", "",
             "| 模块 | 总数 | " + " | ".join(types) + " | 覆盖率 |",
             "| --- | --- | " + " | ".join("---" for _ in types) + " | --- |"]
    for module, info in modules.items():
        counts = info.get("counts") or {}
        cells = [str(counts.get(t, 0)) for t in types]
        lines.append(f"| {module} | {info.get('total', 0)} | "
                     + " | ".join(cells)
                     + f" | {info.get('coverage', 0.0):.0%} |")
    lines.append("")
    gaps = (matrix or {}).get("gaps") or []
    lines.append(f"## 缺口({len(gaps)} 项)")
    lines.append("")
    if gaps:
        for gap in gaps:
            lines.append(f"- {gap.get('module')} 缺少 {gap.get('scenario_type')} 场景")
    else:
        lines.append("- 无")
    invalid = (matrix or {}).get("invalid_cases") or []
    if invalid:
        lines.append("")
        lines.append(f"## 缺 scenario_type 的用例({len(invalid)} 条)")
        lines.append("")
        for item in invalid:
            lines.append(f"- {item.get('case_id') or '<unknown>'}: "
                         + "; ".join(item.get("errors") or []))
    return "\n".join(lines) + "\n"


def write_matrix(matrix: dict[str, Any], output: str | Path) -> Path:
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix.lower() in (".md", ".markdown"):
        path.write_text(render_matrix_markdown(matrix), encoding="utf-8")
    else:
        path.write_text(json.dumps(matrix, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


# ── 边界值批量生成 ────────────────────────────────────────────────────
_NUMERIC_TYPES = {"integer", "int", "long", "number", "decimal", "float", "double"}
_STRING_TYPES = {"string", "str", "text", "varchar", "char"}


def _number(value: Any) -> int | float:
    number = float(value)
    return int(number) if number.is_integer() else number


def _step_size(*values: Any) -> int | float:
    """按约束数值的小数位数确定步长(整数 1,小数 0.1/0.01…)。"""
    decimals = 0
    for value in values:
        if value is None:
            continue
        text = repr(float(value))
        if "." in text:
            decimals = max(decimals, len(text.split(".", 1)[1].rstrip("0")))
    if decimals <= 0:
        return 1
    return round(10 ** -decimals, decimals)


def _step(value: int | float, delta: int | float, size: int | float = 1) -> int | float:
    return _number(float(value) + delta * size)


def _date(value: Any) -> _dt.date | None:
    try:
        return _dt.date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _push(out: list[dict[str, Any]], seen: set[tuple], *, field: str, value: Any,
          label: str, kind: str, expect: str) -> None:
    key = (json.dumps(value, ensure_ascii=False, sort_keys=True), label, expect)
    if key in seen:
        return
    seen.add(key)
    out.append({"field": field, "value": value, "label": label, "kind": kind,
                "expect": expect})


def _type_name(raw: Any) -> str:
    text = str(raw or "").strip().lower()
    if text in _NUMERIC_TYPES:
        return "integer" if text in ("integer", "int", "long") else "number"
    if text in _STRING_TYPES:
        return "string"
    if text in ("date", "datetime", "timestamp"):
        return "date"
    if text in ("enum", "enumeration"):
        return "enum"
    if text in ("boolean", "bool"):
        return "boolean"
    return ""


def boundary_values(constraint: dict[str, Any]) -> list[dict[str, Any]]:
    """按单条字段约束生成边界值列表。

    约束字典字段:field / type / min / max / min_length / max_length / values /
    required / nullable / unique。返回项:{field, value, label, kind, expect}。
    """
    if not isinstance(constraint, dict):
        return []
    field = str(constraint.get("field") or constraint.get("name") or "").strip()
    if not field:
        return []
    values = constraint.get("values") or constraint.get("enum") or []
    raw_type = constraint.get("type")
    type_name = _type_name(raw_type)
    if not type_name and isinstance(values, (list, tuple)) and values:
        type_name = "enum"
    required = bool(constraint.get("required"))
    nullable = bool(constraint.get("nullable", not required))
    unique = bool(constraint.get("unique"))
    out: list[dict[str, Any]] = []
    seen: set[tuple] = set()

    if type_name in ("integer", "number"):
        low = constraint.get("min", constraint.get("minimum"))
        high = constraint.get("max", constraint.get("maximum"))
        size = _step_size(low, high)
        if low is not None:
            low = _number(low)
            _push(out, seen, field=field, value=low, label="min", kind="numeric",
                  expect="accepted")
            _push(out, seen, field=field, value=_step(low, -1, size), label="min-1",
                  kind="numeric", expect="rejected")
            _push(out, seen, field=field, value=_step(low, 1, size), label="min+1",
                  kind="numeric", expect="accepted")
        if high is not None:
            high = _number(high)
            _push(out, seen, field=field, value=high, label="max", kind="numeric",
                  expect="accepted")
            _push(out, seen, field=field, value=_step(high, 1, size), label="max+1",
                  kind="numeric", expect="rejected")
            _push(out, seen, field=field, value=_step(high, -1, size), label="max-1",
                  kind="numeric", expect="accepted")
        if low is None and high is None:
            _push(out, seen, field=field, value=0, label="zero", kind="numeric",
                  expect="accepted")
            _push(out, seen, field=field, value=-1, label="negative", kind="numeric",
                  expect="rejected")
        if required or not nullable:
            _push(out, seen, field=field, value=None, label="null", kind="numeric",
                  expect="rejected")
        elif nullable:
            _push(out, seen, field=field, value=None, label="null", kind="numeric",
                  expect="accepted")
        return out

    if type_name == "string":
        min_len = constraint.get("min_length", constraint.get("minLength"))
        max_len = constraint.get("max_length", constraint.get("maxLength"))
        min_len = int(min_len) if isinstance(min_len, (int, float)) and min_len >= 0 else None
        max_len = int(max_len) if isinstance(max_len, (int, float)) and max_len >= 0 else None
        low = min_len if min_len is not None else (1 if required else 0)
        high = max_len
        _push(out, seen, field=field, value="", label="empty", kind="string",
              expect="rejected" if low > 0 else "accepted")
        if low >= 1:
            _push(out, seen, field=field, value="a" * low, label="length_min",
                  kind="string", expect="accepted")
        if low + 1 >= 1 and (high is None or low + 1 <= high):
            _push(out, seen, field=field, value="a" * (low + 1), label="length_min+1",
                  kind="string", expect="accepted")
        if high is not None:
            if high >= 1:
                _push(out, seen, field=field, value="a" * high, label="length_max",
                      kind="string", expect="accepted")
            _push(out, seen, field=field, value="a" * (high + 1), label="length_max+1",
                  kind="string", expect="rejected")
        _push(out, seen, field=field, value=None, label="null", kind="string",
              expect="accepted" if (nullable and not required) else "rejected")
        if unique:
            sample = "a" * (high or max(low, 1))
            _push(out, seen, field=field, value=sample, label="duplicate", kind="string",
                  expect="rejected")
        return out

    if type_name == "date":
        low = _date(constraint.get("min", constraint.get("minimum")))
        high = _date(constraint.get("max", constraint.get("maximum")))
        if low is not None:
            _push(out, seen, field=field, value=low.isoformat(), label="min",
                  kind="date", expect="accepted")
            _push(out, seen, field=field,
                  value=(low - _dt.timedelta(days=1)).isoformat(), label="min-1",
                  kind="date", expect="rejected")
            _push(out, seen, field=field,
                  value=(low + _dt.timedelta(days=1)).isoformat(), label="min+1",
                  kind="date", expect="accepted")
        if high is not None:
            _push(out, seen, field=field, value=high.isoformat(), label="max",
                  kind="date", expect="accepted")
            _push(out, seen, field=field,
                  value=(high + _dt.timedelta(days=1)).isoformat(), label="max+1",
                  kind="date", expect="rejected")
            _push(out, seen, field=field,
                  value=(high - _dt.timedelta(days=1)).isoformat(), label="max-1",
                  kind="date", expect="accepted")
        if low is None and high is None:
            today = _dt.date.today().isoformat()
            _push(out, seen, field=field, value=today, label="today", kind="date",
                  expect="accepted")
        _push(out, seen, field=field, value=None, label="null", kind="date",
              expect="accepted" if (nullable and not required) else "rejected")
        return out

    if type_name == "enum":
        options = [item for item in (values if isinstance(values, (list, tuple)) else [])]
        if options:
            _push(out, seen, field=field, value=options[0], label="enum_valid",
                  kind="enum", expect="accepted")
        _push(out, seen, field=field, value="__NOT_IN_ENUM__", label="enum_invalid",
              kind="enum", expect="rejected")
        _push(out, seen, field=field, value=None, label="null", kind="enum",
              expect="accepted" if (nullable and not required) else "rejected")
        return out

    if type_name == "boolean":
        _push(out, seen, field=field, value=True, label="true", kind="boolean",
              expect="accepted")
        _push(out, seen, field=field, value=False, label="false", kind="boolean",
              expect="accepted")
        _push(out, seen, field=field, value="not_a_bool", label="type_mismatch",
              kind="boolean", expect="rejected")
        _push(out, seen, field=field, value=None, label="null", kind="boolean",
              expect="accepted" if (nullable and not required) else "rejected")
        return out

    return []


def _normalize_constraints(constraints: Any) -> list[dict[str, Any]]:
    if isinstance(constraints, dict):
        out: list[dict[str, Any]] = []
        for name, spec in constraints.items():
            if isinstance(spec, dict):
                merged = dict(spec)
                merged.setdefault("field", str(name))
                out.append(merged)
        return out
    if isinstance(constraints, list):
        return [item for item in constraints if isinstance(item, dict)]
    return []


def _boundary_case(index: int, item: dict[str, Any], *, id_prefix: str, module: str) -> dict[str, Any]:
    field = item["field"]
    label = item["label"]
    kind = item["kind"]
    expect = item["expect"]
    case_id = f"{id_prefix}-{index:03d}"
    from core.provenance import build_provenance

    return {
        "schema_version": 2,
        "case_id": case_id,
        "title": f"[边界] {field} {label}",
        "module": module,
        "scenario_type": "boundary",
        "traceability": {
            "requirements": [],
            "rules": [f"boundary:{kind}"],
            "risks": ["boundary"],
        },
        "intent": {
            "under_test": f"{field} {label}",
            "target_object": field,
            "target_action": "submit_boundary_value",
            "scenario": "boundary",
        },
        "preconditions": [],
        "action": {
            "capability": "api_run",
            "inputs": {"field": field, "value": item["value"]},
        },
        "steps": [],
        "oracles": [{
            "id": "B-001",
            "subject": f"{field}.validation",
            "operator": "equals",
            "expected": expect,
            "proof": "api",
            "source": f"boundary:{kind}:{label}",
        }],
        "business_oracles": [],
        "boundary": {"field": field, "value": item["value"], "label": label,
                     "kind": kind, "expect": expect},
        "wait": {},
        "open_questions": [],
        "issues": [],
        "risk": "read_only",
        "status": "draft",
        "source": {"steps": "", "expected": f"{field} {label} -> {expect}"},
        "generator": {"name": "scenario_taxonomy", "version": 1, "status": "draft"},
        "provenance": build_provenance("casegen", source_file=f"boundary:{kind}"),
    }


def boundary_cases(constraints: Any, *, module: str = "",
                   id_prefix: str = "BND") -> list[dict[str, Any]]:
    """从字段约束列表/字典批量生成边界 draft 用例(全部通过 validate_v2)。"""
    specs = _normalize_constraints(constraints)
    cases: list[dict[str, Any]] = []
    for spec in specs:
        for item in boundary_values(spec):
            cases.append(_boundary_case(len(cases) + 1, item, id_prefix=id_prefix,
                                        module=module))
    return cases


def boundary_cases_from_model(model: dict[str, Any] | list[dict[str, Any]], *,
                              module: str = "", id_prefix: str = "BND") -> list[dict[str, Any]]:
    """从 requirement_model 的 field_constraint 条目里收集约束并生成边界 draft 用例。"""
    items = model.get("items") if isinstance(model, dict) else model
    constraints: list[dict[str, Any]] = []
    for item in items or []:
        if not isinstance(item, dict) or item.get("kind") != "field_constraint":
            continue
        for constraint in item.get("constraints") or []:
            if isinstance(constraint, dict) and constraint.get("field"):
                merged = dict(constraint)
                merged.setdefault("module", item.get("module") or module)
                constraints.append(merged)
    return boundary_cases(constraints, module=module, id_prefix=id_prefix)
