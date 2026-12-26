"""B1 统一断言 / 证据模型。

把散落在 UI / API / DB 各层的断言与证据归一成同一套可解释结构:

- 断言(Assertion): id / kind / target / operator / expected / strict /
  evidence_required / provenance / status;
- 证据(Evidence): evidence_id / type / layer / uri / sha256 / captured_at /
  related_assertions / redaction;
- 状态语义: PROVEN(严格断言通过且有证据) / UNPROVEN(严格断言失败) /
  INCONCLUSIVE(证据缺失或不可判定); 弱断言永不单独判 PASS;
- 层间权威(方案 B1): db 为权威数据层, api 为佐证层, ui 只证明展示层。
  api 成功但 DB 无变化 → UNPROVEN; DB 与 API 不一致 → UNPROVEN 并给出两侧证据;
  DB 与 API 一致但页面显示不一致 → UI 层失败(UNPROVEN)。

本模块零业务,只处理结构与判定语义。
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from core.case_v2 import STRICT_OPERATORS

# ── 状态与枚举 ────────────────────────────────────────────────────────
PROVEN = "PROVEN"
UNPROVEN = "UNPROVEN"
INCONCLUSIVE = "INCONCLUSIVE"
ASSERTION_STATUSES = (PROVEN, UNPROVEN, INCONCLUSIVE)

EVIDENCE_TYPES = ("screenshot", "dom", "video", "trace", "har", "api_call", "sql", "log", "event")
PROVENANCE_ORIGINS = ("human", "requirement", "contract", "db_constraint", "llm_candidate")

# 层间权威关系: db 权威, api 佐证, ui 只证明展示层。
LAYER_AUTHORITY = {"db": "authoritative", "api": "corroborating", "ui": "display",
                   "event": "supporting", "log": "supporting", "file": "supporting",
                   "manual": "manual"}
AUTHORITY_LAYER = "db"
CORROBORATE_LAYERS = ("api",)

_EVIDENCE_LAYER_BY_TYPE = {
    "screenshot": "ui", "dom": "ui", "video": "ui",
    "api_call": "api", "sql": "db", "har": "api",
    "trace": "ui", "log": "log", "event": "event",
}

_EVIDENCE_REQUIRED_BY_PROOF = {
    "ui": ["screenshot", "dom"],
    "api": ["api_call"],
    "db": ["sql"],
    "event": ["event"],
    "file": ["log"],
    "manual": [],
}

_OBSERVED_KINDS = {"api_observed", "db_observed"}
_WS = re.compile(r"\s+")


def _norm_text(value: Any) -> str:
    return _WS.sub(" ", str(value or "")).strip()


def _sha256_json(payload: Any) -> str:
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()


# ── Provenance ────────────────────────────────────────────────────────
def normalize_provenance(raw: dict | None, *, default_author: str = "") -> dict[str, Any]:
    """规范化判定标准来源(谁定、依据什么),非法 origin 直接拒绝。"""
    data = dict(raw or {})
    origin = str(data.get("origin") or "human").strip()
    if origin not in PROVENANCE_ORIGINS:
        raise ValueError(f"provenance.origin 必须是 {PROVENANCE_ORIGINS} 之一: {origin!r}")
    source_quote = str(data.get("source_quote") or "")
    requirement_id = str(data.get("requirement_id") or "")
    content_hash = str(data.get("content_hash") or "")
    if not content_hash:
        content_hash = _sha256_json({"origin": origin, "requirement_id": requirement_id,
                                     "source_quote": source_quote})
    return {
        "origin": origin,
        "requirement_id": requirement_id,
        "source_quote": source_quote,
        "author": str(data.get("author") or default_author or ""),
        "approver": str(data.get("approver") or ""),
        "content_hash": content_hash,
    }


# ── Evidence ──────────────────────────────────────────────────────────
def normalize_evidence(raw: dict) -> dict[str, Any]:
    """规范化一条证据;type 必须在统一枚举内。"""
    if not isinstance(raw, dict):
        raise ValueError("evidence 必须是对象")
    etype = str(raw.get("type") or "").strip()
    if etype not in EVIDENCE_TYPES:
        raise ValueError(f"evidence.type 必须是 {EVIDENCE_TYPES} 之一: {etype!r}")
    layer = str(raw.get("layer") or _EVIDENCE_LAYER_BY_TYPE.get(etype, "")).strip()
    related = raw.get("related_assertions") or []
    if not isinstance(related, list):
        raise ValueError("evidence.related_assertions 必须是列表")
    return {
        "evidence_id": str(raw.get("evidence_id") or ""),
        "type": etype,
        "layer": layer,
        "uri": str(raw.get("uri") or ""),
        "sha256": str(raw.get("sha256") or ""),
        "captured_at": str(raw.get("captured_at") or ""),
        "related_assertions": [str(item) for item in related if str(item)],
        "redaction": str(raw.get("redaction") or ""),
    }


# ── Assertion ─────────────────────────────────────────────────────────
def _oracle_kind(oracle: dict) -> str:
    exec_shape = oracle.get("exec") if isinstance(oracle.get("exec"), dict) else {}
    return str(exec_shape.get("kind") or oracle.get("kind") or "")


def assertion_kind(oracle: dict) -> str:
    """``ui.field_value_equals`` / ``api.api_field`` / ``db.db_field`` 形式的统一 kind。"""
    proof = str(oracle.get("proof") or "manual")
    kind = _oracle_kind(oracle)
    return f"{proof}.{kind}" if kind else proof


def is_strict_assertion(oracle: dict) -> bool:
    """严格断言:可门禁、可判 PROVEN;弱断言(contains/exists/observed)只作证据。"""
    proof = str(oracle.get("proof") or "manual")
    operator = str(oracle.get("operator") or "")
    kind = _oracle_kind(oracle)
    return proof in {"ui", "api", "db"} and operator in STRICT_OPERATORS and kind not in _OBSERVED_KINDS


def evidence_required_for(oracle: dict) -> list[str]:
    proof = str(oracle.get("proof") or "manual")
    required = list(_EVIDENCE_REQUIRED_BY_PROOF.get(proof, []))
    extra = oracle.get("evidence_required")
    if isinstance(extra, list):
        for item in extra:
            name = str(item)
            if name and name not in required:
                required.append(name)
    return required


def normalize_assertion(oracle: dict, *, provenance: dict | None = None,
                        default_author: str = "") -> dict[str, Any]:
    """把一条 v2 oracle 归一成统一断言结构。"""
    if not isinstance(oracle, dict):
        raise ValueError("oracle 必须是对象")
    oid = str(oracle.get("id") or "")
    if not oid:
        raise ValueError("assertion.id 不能为空")
    proof = str(oracle.get("proof") or "manual")
    exec_shape = oracle.get("exec") if isinstance(oracle.get("exec"), dict) else {}
    target = oracle.get("subject") or exec_shape.get("path") or exec_shape.get("value") \
        or oracle.get("target") or ""
    raw_prov = oracle.get("provenance") if isinstance(oracle.get("provenance"), dict) else provenance
    return {
        "id": oid,
        "kind": assertion_kind(oracle),
        "layer": proof,
        "layer_authority": LAYER_AUTHORITY.get(proof, "supporting"),
        "target": str(target),
        "operator": str(oracle.get("operator") or ""),
        "expected": oracle.get("expected"),
        "strict": is_strict_assertion(oracle),
        "evidence_required": evidence_required_for(oracle),
        "provenance": normalize_provenance(raw_prov, default_author=default_author),
        "status": INCONCLUSIVE,
        "source": str(oracle.get("source") or ""),
    }


def evaluate_assertion_status(assertion: dict, *, passed: bool | None,
                              evidence_present: bool = True) -> str:
    """按统一语义把执行结果折算成 PROVEN / UNPROVEN / INCONCLUSIVE。

    - 严格断言通过且证据齐 → PROVEN;
    - 严格断言失败 → UNPROVEN;
    - 严格断言通过但缺证据 → INCONCLUSIVE;
    - 未执行/结果未知 → INCONCLUSIVE;
    - 弱断言永不单独判 PROVEN → 始终 INCONCLUSIVE(只作辅助证据)。
    """
    if not assertion.get("strict"):
        return INCONCLUSIVE
    if passed is None:
        return INCONCLUSIVE
    if passed is False:
        return UNPROVEN
    return PROVEN if evidence_present else INCONCLUSIVE


# ── 层间权威对账 ──────────────────────────────────────────────────────
def _norm_outcome(value: Any) -> str:
    if value is True:
        return "passed"
    if value is False:
        return "failed"
    text = str(value or "").strip().upper()
    if text in {"PASSED", "PASS", "OK", "TRUE"}:
        return "passed"
    if text in {"FAILED", "FAIL", "FALSE"}:
        return "failed"
    return "pending"


def resolve_layer_status(outcomes: dict[str, Any], *, authority: str = AUTHORITY_LAYER,
                         corroborate: tuple[str, ...] | list[str] = CORROBORATE_LAYERS) -> dict[str, Any]:
    """按层间权威关系给出一致性结论。

    ``outcomes`` 只需给出本断言涉及的层: ``{"db": "passed", "api": "passed", "ui": "passed"}``
    取值可为 bool / PASSED|FAILED / None(未采证)。

    规则(方案 B1):
      - 权威层(db)失败 → UNPROVEN;
      - 权威层缺证据/未判定 → INCONCLUSIVE;
      - 佐证层(api)与权威层不一致(任一方失败) → UNPROVEN,并在 mismatch 里给出两侧证据;
      - 佐证层缺证据 → INCONCLUSIVE(evidence 列出的层都要采证);
      - 展示层(ui)失败 → UNPROVEN(UI 层失败);
      - 全部一致通过 → PROVEN。
    """
    normalized = {layer: _norm_outcome(value) for layer, value in (outcomes or {}).items()
                  if layer in LAYER_AUTHORITY}
    auth_state = normalized.get(authority, "pending")
    result = {"status": INCONCLUSIVE, "authority": authority, "authority_state": auth_state,
              "layers": normalized, "mismatch": [], "reason": ""}
    if auth_state == "pending":
        result["reason"] = f"权威层({authority})没有证据,无法判定"
        return result
    if auth_state == "failed":
        result["status"] = UNPROVEN
        result["reason"] = f"权威层({authority})断言失败"
        return result
    pending: list[str] = []
    failed: list[str] = []
    for layer in corroborate:
        if layer == authority:
            continue
        state = normalized.get(layer, "pending")
        if state == "failed":
            failed.append(layer)
        elif state == "pending":
            pending.append(layer)
    if failed:
        result["status"] = UNPROVEN
        result["mismatch"] = [{"layer": layer, "authority": authority,
                               "authority_state": auth_state, "layer_state": "failed"}
                              for layer in failed]
        result["reason"] = (f"层间不一致:{'/'.join(failed)} 与权威层({authority})结论相反")
        return result
    if pending:
        result["reason"] = f"佐证层({'/'.join(pending)})缺少证据,证据不充分"
        return result
    ui_state = normalized.get("ui", "pending")
    if ui_state == "failed":
        result["status"] = UNPROVEN
        result["mismatch"] = [{"layer": "ui", "authority": authority,
                               "authority_state": auth_state, "layer_state": "failed"}]
        result["reason"] = f"数据层({authority})已通过但页面展示不一致(UI 层失败)"
        return result
    if ui_state == "pending" and "ui" in normalized:
        result["reason"] = "展示层(ui)缺少证据"
        return result
    result["status"] = PROVEN
    result["reason"] = f"权威层({authority})通过,佐证层一致"
    return result


# ── 汇总 ──────────────────────────────────────────────────────────────
def _collect_outcomes(result: dict | None) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """把执行报告里的 UI 断言与 API/DB 层结果按 id 与 source 原文建索引。"""
    by_id: dict[str, list[str]] = {}
    by_source: dict[str, list[str]] = {}
    if not isinstance(result, dict):
        return by_id, by_source

    def _index(row: dict, outcome: str) -> None:
        row_id = str(row.get("v2_id") or row.get("id") or "")
        if row_id:
            by_id.setdefault(row_id, []).append(outcome)
        source = _norm_text(row.get("source"))
        if source:
            by_source.setdefault(source, []).append(outcome)

    execution = result.get("execution") if isinstance(result.get("execution"), dict) else {}
    for row in execution.get("assertions") or []:
        if isinstance(row, dict):
            passed = row.get("passed")
            _index(row, "passed" if passed is True else "failed" if passed is False else "pending")
    for layer in (result.get("layers") or {}).values():
        if not isinstance(layer, dict):
            continue
        for row in layer.get("results") or []:
            if isinstance(row, dict):
                _index(row, _norm_outcome(row.get("status")))
    return by_id, by_source


def build_assertion_model(case: dict, result: dict | None = None, *,
                          default_author: str = "") -> dict[str, Any]:
    """把一份 v2 用例(含业务 Oracle)归一成断言清单 + 三态统计。"""
    case = case or {}
    by_id, by_source = _collect_outcomes(result)
    evidence_types = set()
    if isinstance(result, dict):
        for item in result.get("evidence") or []:
            if isinstance(item, dict):
                evidence_types.add(str(item.get("type") or ""))
            elif isinstance(item, str):
                evidence_types.add(item)
    assertions: list[dict[str, Any]] = []
    for oracle in case.get("oracles") or []:
        if not isinstance(oracle, dict) or not oracle.get("id"):
            continue
        item = normalize_assertion(oracle, default_author=default_author)
        outcomes = by_id.get(item["id"]) or by_source.get(_norm_text(item["source"])) or []
        if not outcomes:
            passed: bool | None = None
        elif "failed" in outcomes:
            passed = False
        elif all(state == "passed" for state in outcomes):
            passed = True
        else:
            passed = None
        required = item["evidence_required"]
        if not required:
            evidence_present = True
        elif evidence_types:
            evidence_present = all(ev in evidence_types for ev in required)
        else:
            # 执行报告未带 evidence 清单时,以"断言有结果"视作证据存在(保守不误判 INCONCLUSIVE)。
            evidence_present = passed is not None
        item["status"] = evaluate_assertion_status(item, passed=passed,
                                                   evidence_present=evidence_present)
        item["outcome"] = "passed" if passed is True else "failed" if passed is False else "pending"
        assertions.append(item)

    summary = {PROVEN: 0, UNPROVEN: 0, INCONCLUSIVE: 0}
    for item in assertions:
        summary[item["status"]] += 1
    return {
        "assertions": assertions,
        "summary": summary,
        "total": len(assertions),
        "by_layer": {
            layer: sum(1 for item in assertions if item["layer"] == layer)
            for layer in sorted({item["layer"] for item in assertions})
        },
    }
