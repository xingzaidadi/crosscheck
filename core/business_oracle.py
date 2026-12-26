"""B2 业务 Oracle DSL + 模板库。

把"业务结果"拆成可证明条件集合,用统一 YAML 表达,并编译成统一断言结构
(见 core.evidence_model)供解释/证据模型使用:

  object_state        对象字段等于期望值(默认 db 权威 + api 佐证)
  amount_equals       两侧取值在容差内相等(接口返回值 vs DB 落库值)
  count_equals        按条件过滤后的条数等于期望值
  relation_exists     关联对象存在
  audit_contains      审计/操作日志包含期望事件(strict 默认 false,只作辅助证据)
  eventual_consistency 异步流程在等待窗口内收敛到期望状态

权威层约定(方案 B1/B2):模板默认 ``authority: db``(以 DB 行值为准),
``corroborate: [api]``(API 响应作为佐证,须与 DB 一致);``evidence`` 列出的层
都要采证,但判定以 authority 层为准。

本模块零业务:模板不含任何具体表名/字段名/页面。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from core.evidence_model import (
    INCONCLUSIVE,
    PROVEN,
    UNPROVEN,
    normalize_provenance,
)
from core.oracle import _MISSING, _apply, dig

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "oracle_templates"
VALID_LAYERS = {"db", "api", "ui", "log", "event", "compare"}
_REF_RE = re.compile(r"^\s*\$\{([^}]+)\}\s*$")


# ── 模板加载 ──────────────────────────────────────────────────────────
def load_templates(directory: str | Path | None = None) -> dict[str, dict]:
    """读取 oracle_templates/*.yaml,返回 {type: template}。"""
    import yaml

    base = Path(directory) if directory else TEMPLATES_DIR
    templates: dict[str, dict] = {}
    if not base.is_dir():
        return templates
    for path in sorted(base.glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("type"):
            templates[str(data["type"])] = data
    return templates


def template_types(directory: str | Path | None = None) -> list[str]:
    return sorted(load_templates(directory))


# ── 引用解析 ──────────────────────────────────────────────────────────
def ref_path(value: Any) -> str:
    """``${api.baseline.total_amount}`` → ``api.baseline.total_amount``;普通串原样返回。"""
    text = str(value or "").strip()
    match = _REF_RE.match(text)
    return match.group(1).strip() if match else text


def resolve_ref(value: Any, evidence: dict | None) -> Any:
    """按 ``${layer.path.to.field}`` 从各层证据取值;缺失返回 _MISSING。"""
    path = ref_path(value)
    if not path:
        return _MISSING
    parts = path.split(".")
    layer = parts[0]
    if not isinstance(evidence, dict) or layer not in evidence:
        return _MISSING
    return dig(evidence[layer], ".".join(parts[1:])) if len(parts) > 1 else evidence[layer]


# ── 校验 ──────────────────────────────────────────────────────────────
def _filled(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict)):
        return bool(value)
    return True


def validate_business_oracle(item: dict, templates: dict | None = None) -> list[str]:
    """校验一条 business_oracle;返回错误列表(空 = 合法)。"""
    templates = templates if templates is not None else load_templates()
    errors: list[str] = []
    if not isinstance(item, dict):
        return ["business_oracle 必须是对象"]
    bo_id = str(item.get("id") or "").strip()
    if not bo_id:
        errors.append("business_oracle.id 不能为空")
    btype = str(item.get("type") or "").strip()
    template = templates.get(btype)
    if template is None:
        errors.append(f"business_oracle {bo_id}: 未知 type {btype!r} "
                      f"(支持 {sorted(templates)})")
        return errors
    for field in template.get("required") or []:
        if not _filled(item.get(field)):
            errors.append(f"business_oracle {bo_id}: 缺少必填字段 {field}")
    authority = str(item.get("authority") or (template.get("defaults") or {}).get("authority") or "")
    if authority and authority not in VALID_LAYERS:
        errors.append(f"business_oracle {bo_id}: authority 必须是 {sorted(VALID_LAYERS)} 之一")
    corroborate = item.get("corroborate")
    if corroborate is not None:
        if not isinstance(corroborate, list):
            errors.append(f"business_oracle {bo_id}: corroborate 必须是层名列表")
        else:
            for layer in corroborate:
                if str(layer) not in VALID_LAYERS:
                    errors.append(f"business_oracle {bo_id}: corroborate 含未知层 {layer!r}")
    if "strict" in item and not isinstance(item.get("strict"), bool):
        errors.append(f"business_oracle {bo_id}: strict 必须是布尔值")
    if btype == "amount_equals":
        tolerance = item.get("tolerance", (template.get("defaults") or {}).get("tolerance", 0.01))
        if isinstance(tolerance, bool) or not isinstance(tolerance, (int, float)) or tolerance < 0:
            errors.append(f"business_oracle {bo_id}: tolerance 必须是非负数字")
    if btype == "eventual_consistency":
        for key in ("timeout_s", "interval_s"):
            raw = item.get(key, (template.get("defaults") or {}).get(key))
            if raw is not None and (isinstance(raw, bool) or not isinstance(raw, (int, float)) or raw <= 0):
                errors.append(f"business_oracle {bo_id}: {key} 必须是正数")
    if item.get("provenance") is not None:
        try:
            normalize_provenance(item.get("provenance"))
        except ValueError as exc:
            errors.append(f"business_oracle {bo_id}: {exc}")
    return errors


def validate_business_oracles(case: dict) -> list[str]:
    """校验用例级 ``business_oracles`` 列表(id 唯一 + 逐条模板校验)。"""
    raw = case.get("business_oracles")
    if raw is None:
        return []
    if not isinstance(raw, list):
        return ["business_oracles 必须是列表"]
    templates = load_templates()
    errors: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        item_errors = validate_business_oracle(item, templates)
        errors.extend(f"business_oracles[{index}] {msg}" for msg in item_errors)
        bo_id = str(item.get("id") or "") if isinstance(item, dict) else ""
        if bo_id:
            if bo_id in seen:
                errors.append(f"business_oracles[{index}] 重复 id: {bo_id}")
            seen.add(bo_id)
    return errors


# ── 编译 ──────────────────────────────────────────────────────────────
def _defaults(template: dict) -> dict:
    return dict(template.get("defaults") or {})


def _layer_evidence(template: dict, layer: str) -> list[str]:
    spec = (template.get("layers") or {}).get(layer) or {}
    return list(spec.get("evidence_required") or [])


def _target_ref(target: Any, layer: str) -> str:
    """把 target 规整成 ``${layer.path}`` 引用。"""
    if isinstance(target, str):
        return target if _REF_RE.match(target) else f"${{{layer}.{target}}}"
    if not isinstance(target, dict):
        return ""
    if target.get("ref"):
        return str(target["ref"])
    if target.get("path"):
        return f"${{{layer}.{target['path']}}}"
    parts = [layer]
    for key in ("table", "key", "field"):
        value = target.get(key)
        if value not in (None, ""):
            parts.append(str(value).strip("${}"))
    return "${" + ".".join(parts) + "}" if len(parts) > 1 else ""


def _assertion(*, assertion_id: str, bo_id: str, btype: str, layer: str, operator: str,
               expected: Any, target: str, strict: bool, evidence_required: list[str],
               provenance: dict, authority: bool, corroborate: bool,
               source: str = "", extra: dict | None = None) -> dict:
    item = {
        "id": assertion_id,
        "business_oracle_id": bo_id,
        "kind": f"{layer}.{btype}",
        "layer": layer,
        "layer_authority": "authoritative" if authority else "corroborating",
        "target": target,
        "operator": operator,
        "expected": expected,
        "strict": strict,
        "authority": authority,
        "corroborate": corroborate,
        "evidence_required": list(evidence_required),
        "provenance": provenance,
        "source": source,
    }
    if extra:
        item.update(extra)
    return item


def compile_business_oracle(item: dict, templates: dict | None = None) -> list[dict]:
    """把一条 business_oracle 编译成统一断言列表(权威层 + 佐证层)。

    非法输入抛 ValueError(调用方应先用 validate_business_oracle 校验)。
    """
    templates = templates if templates is not None else load_templates()
    errors = validate_business_oracle(item, templates)
    if errors:
        raise ValueError("; ".join(errors))
    btype = str(item["type"])
    template = templates[btype]
    defaults = _defaults(template)
    bo_id = str(item["id"])
    strict = bool(item.get("strict", defaults.get("strict", True)))
    authority = str(item.get("authority") or defaults.get("authority") or "db")
    corroborate = item.get("corroborate", defaults.get("corroborate") or [])
    provenance = normalize_provenance(item.get("provenance"),
                                      default_author=str(item.get("author") or ""))
    source = str(item.get("source") or "")
    compiled: list[dict] = []

    if btype == "amount_equals":
        tolerance = float(item.get("tolerance", defaults.get("tolerance", 0.01)))
        evidence_required = _layer_evidence(template, "compare") or ["api_call", "sql"]
        compiled.append(_assertion(
            assertion_id=f"{bo_id}:compare", bo_id=bo_id, btype=btype, layer="compare",
            operator="approx_equals",
            expected={"left": item["left"], "right": item["right"], "tolerance": tolerance},
            target=f"{item['left']} ≈ {item['right']} (±{tolerance})", strict=strict,
            evidence_required=evidence_required, provenance=provenance,
            authority=True, corroborate=False, source=source))
        return compiled

    if btype == "audit_contains":
        source_layer = str(item.get("source") or "log")
        compiled.append(_assertion(
            assertion_id=f"{bo_id}:{source_layer}", bo_id=bo_id, btype=btype,
            layer=source_layer, operator="contains", expected=item["expect"],
            target=str(item["expect"]), strict=strict,
            evidence_required=_layer_evidence(template, "log") or ["log"],
            provenance=provenance, authority=True, corroborate=False, source=source))
        return compiled

    extra: dict[str, Any] = {}
    if btype == "eventual_consistency":
        extra["eventual"] = {
            "timeout_s": float(item.get("timeout_s", defaults.get("timeout_s", 10))),
            "interval_s": float(item.get("interval_s", defaults.get("interval_s", 1))),
        }
    operator = "exists" if btype == "relation_exists" else "equals"
    expected = item.get("expect", True if btype == "relation_exists" else None)
    target = item.get("target")
    ref = _target_ref(target, authority)
    compiled.append(_assertion(
        assertion_id=f"{bo_id}:{authority}", bo_id=bo_id, btype=btype, layer=authority,
        operator=operator, expected=expected, target=ref, strict=strict,
        evidence_required=_layer_evidence(template, authority),
        provenance=provenance, authority=True, corroborate=False, source=source, extra=extra))
    for layer in corroborate or []:
        layer = str(layer)
        if layer == authority:
            continue
        if layer == "api":
            api_ref = str(item.get("api_field") or "")
            if api_ref:
                api_ref = api_ref if _REF_RE.match(api_ref) else f"${{api.{api_ref}}}"
            elif isinstance(target, dict):
                api_ref = _target_ref({"field": target.get("field"), "path": target.get("path")},
                                      "api")
            else:
                api_ref = ""
            corr_target = api_ref or ref.replace(f"${{{authority}.", "${api.", 1)
        else:
            corr_target = _target_ref(target, layer)
        compiled.append(_assertion(
            assertion_id=f"{bo_id}:{layer}", bo_id=bo_id, btype=btype, layer=layer,
            operator=operator, expected=expected, target=corr_target, strict=strict,
            evidence_required=_layer_evidence(template, layer),
            provenance=provenance, authority=False, corroborate=True,
            source=source, extra=extra))
    return compiled


def compile_business_oracles(case: dict, templates: dict | None = None) -> dict:
    """编译用例里全部 business_oracles;返回 {assertions, errors}。"""
    templates = templates if templates is not None else load_templates()
    raw = case.get("business_oracles")
    if raw is None:
        return {"assertions": [], "errors": []}
    if not isinstance(raw, list):
        return {"assertions": [], "errors": ["business_oracles 必须是列表"]}
    assertions: list[dict] = []
    errors: list[str] = []
    for index, item in enumerate(raw):
        try:
            assertions.extend(compile_business_oracle(item, templates))
        except ValueError as exc:
            errors.append(f"business_oracles[{index}] {exc}")
    return {"assertions": assertions, "errors": errors}


# ── 判定 ──────────────────────────────────────────────────────────────
def _lookup_target(target: Any, layer: str, evidence: dict) -> Any:
    """按 ref 取值;取不到时支持 target 为 {table, where, field} 的行列表查找。"""
    if isinstance(target, dict) and not target.get("ref") and not target.get("path") \
            and target.get("table"):
        rows = dig(evidence, f"{layer}.{target['table']}")
        if isinstance(rows, list):
            where = target.get("where") or {}
            if isinstance(where, dict) and where:
                rows = [row for row in rows if isinstance(row, dict)
                        and all(str(row.get(k)) == str(v) for k, v in where.items())]
            field = target.get("field")
            if field:
                if not rows:
                    return _MISSING
                return rows[0].get(field) if isinstance(rows[0], dict) else _MISSING
            return rows
    return resolve_ref(_target_ref(target, layer), evidence)


def _count_target(target: Any, layer: str, evidence: dict) -> Any:
    if isinstance(target, dict) and target.get("table"):
        rows = dig(evidence, f"{layer}.{target['table']}")
        if rows is _MISSING and isinstance(evidence.get(layer), list):
            rows = evidence[layer]
        if not isinstance(rows, list):
            return _MISSING
        where = target.get("where") or {}
        if isinstance(where, dict) and where:
            rows = [row for row in rows if isinstance(row, dict)
                    and all(str(row.get(k)) == str(v) for k, v in where.items())]
        return len(rows)
    rows = resolve_ref(target, evidence) if isinstance(target, str) else _MISSING
    return len(rows) if isinstance(rows, list) else _MISSING


def _status(strict: bool, passed: bool | None) -> str:
    if passed is None:
        return INCONCLUSIVE
    if not strict:
        return INCONCLUSIVE  # 弱断言(如 audit_contains)永不单独判 PROVEN
    return PROVEN if passed else UNPROVEN


def evaluate_business_oracle(item: dict, evidence: dict,
                             templates: dict | None = None) -> dict:
    """按业务 Oracle 语义对给定证据(各层数据)判定,返回三态结果。"""
    templates = templates if templates is not None else load_templates()
    btype = str(item.get("type") or "")
    template = templates.get(btype) or {}
    defaults = _defaults(template)
    strict = bool(item.get("strict", defaults.get("strict", True)))
    authority = str(item.get("authority") or defaults.get("authority") or "db")
    evidence = evidence or {}
    result = {"id": str(item.get("id") or ""), "type": btype, "authority": authority,
              "strict": strict, "passed": None, "actual": None, "expected": None,
              "layer": authority}
    if btype == "amount_equals":
        tolerance = float(item.get("tolerance", defaults.get("tolerance", 0.01)))
        left = resolve_ref(item.get("left"), evidence)
        right = resolve_ref(item.get("right"), evidence)
        result["layer"] = "compare"
        result["expected"] = {"left": item.get("left"), "right": item.get("right"),
                              "tolerance": tolerance}
        if left is _MISSING or right is _MISSING:
            result["status"] = INCONCLUSIVE
            result["detail"] = "两侧取值缺失"
            return result
        try:
            diff = abs(float(left) - float(right))
        except (TypeError, ValueError):
            result["status"] = INCONCLUSIVE
            result["detail"] = "两侧取值非数值"
            return result
        result["actual"] = {"left": left, "right": right, "diff": diff}
        result["passed"] = diff <= tolerance + 1e-9
        result["status"] = _status(strict, result["passed"])
        return result

    if btype == "audit_contains":
        source = str(item.get("source") or "log")
        raw = evidence.get(source)
        text = " ".join(str(x) for x in raw) if isinstance(raw, (list, tuple)) else str(raw or "")
        result["layer"] = source
        result["expected"] = item.get("expect")
        result["actual"] = text
        result["passed"] = str(item.get("expect") or "") in text
        result["status"] = _status(strict, result["passed"])
        return result

    target = item.get("target")
    result["expected"] = item.get("expect", True if btype == "relation_exists" else None)
    if btype == "count_equals":
        actual = _count_target(target, authority, evidence)
        result["actual"] = None if actual is _MISSING else actual
        if actual is _MISSING:
            result["status"] = INCONCLUSIVE
            result["detail"] = "未找到目标集合"
            return result
        result["passed"] = _apply("equals", actual, result["expected"])
        result["status"] = _status(strict, result["passed"])
        return result

    actual = _lookup_target(target, authority, evidence)
    if actual is _MISSING:
        result["status"] = INCONCLUSIVE
        result["detail"] = "未取到目标字段值"
        return result
    result["actual"] = actual
    if btype == "relation_exists":
        expected = item.get("expect", True)
        result["passed"] = bool(actual) if expected in (True, None) else _apply("equals", actual, expected)
    else:  # object_state / eventual_consistency
        result["passed"] = _apply("equals", actual, result["expected"])
    result["status"] = _status(strict, result["passed"])
    return result
