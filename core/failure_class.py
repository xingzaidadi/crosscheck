"""Canonical failure taxonomy shared by runners, reports, and acceptance gates."""
from __future__ import annotations

import re
from enum import Enum


class FailureClass(str, Enum):
    SPEC_ERROR = "SPEC_ERROR"
    PLAN_ERROR = "PLAN_ERROR"
    SAFETY_BLOCKED = "SAFETY_BLOCKED"
    PREREQUISITE_FAILED = "PREREQUISITE_FAILED"
    ENV_ERROR = "ENV_ERROR"
    AUTH_FAILED = "AUTH_FAILED"
    TIMEOUT = "TIMEOUT"
    ASSET_MISSING = "ASSET_MISSING"
    CAPABILITY_DRIFT = "CAPABILITY_DRIFT"
    TARGET_FAIL = "TARGET_FAIL"
    UNKNOWN = "UNKNOWN"
    CLEANUP_FAILED = "CLEANUP_FAILED"
    HEALED_SUSPECT = "HEALED_SUSPECT"


def classify_verdict(verdict: str, *, blocked_category: str = "", cleanup_ok: bool = True,
                     target_assertion_failed: bool = False,
                     exc: BaseException | None = None) -> FailureClass | None:
    """Map legacy verdicts and gate categories without changing verdict semantics.

    When ``exc`` is supplied for an ``env_error`` verdict, the exception type is used to
    split generic environment errors into AUTH_FAILED / TIMEOUT / ASSET_MISSING / ... so
    reports point at the real cause instead of a catch-all ENV_ERROR.
    """
    if not cleanup_ok:
        return FailureClass.CLEANUP_FAILED
    if target_assertion_failed or verdict == "fail":
        return FailureClass.TARGET_FAIL
    if verdict == "invalid_spec":
        return FailureClass.SPEC_ERROR
    if verdict == "aborted":
        return FailureClass.SAFETY_BLOCKED
    if verdict == "blocked":
        return {
            "DATA_NOT_READY": FailureClass.PREREQUISITE_FAILED,
            "AUTH_NOT_READY": FailureClass.AUTH_FAILED,
            "ENV_NOT_READY": FailureClass.ENV_ERROR,
            "TOOL_POLICY": FailureClass.SAFETY_BLOCKED,
            "SPEC_NOT_READY": FailureClass.SPEC_ERROR,
        }.get(blocked_category, FailureClass.PREREQUISITE_FAILED)
    if verdict == "env_error":
        return classify_exception(exc) if exc is not None else FailureClass.ENV_ERROR
    if verdict in {"partial", "skip"}:
        return FailureClass.UNKNOWN
    return None


def classify_exception(exc: BaseException, *, stage: str = "") -> FailureClass:
    """Classify an exception by type first, then by execution stage.

    Type wins because it is the most reliable signal; ``stage`` only disambiguates
    generic OSError/ValueError that can mean different things per phase.
    """
    name = type(exc).__name__.lower()
    module = type(exc).__module__.lower()
    stage = (stage or "").lower()

    if issubclass(type(exc), TimeoutError) or "timeout" in name:
        return FailureClass.TIMEOUT
    if "permission" in name or "auth" in name or "login" in name:
        return FailureClass.AUTH_FAILED
    if issubclass(type(exc), (ConnectionError, OSError)) and "playwright" not in module:
        return FailureClass.ENV_ERROR
    if "playwright" in module and any(token in name for token in ("targetclosed", "browserclosed", "connectionclosed")):
        return FailureClass.ENV_ERROR
    if "selector" in name or "locator" in name or "binding" in name or "asset" in name:
        return FailureClass.ASSET_MISSING
    if stage in {"login", "auth", "session"}:
        return FailureClass.AUTH_FAILED
    if stage in {"asset", "selector", "binding", "replay"}:
        return FailureClass.ASSET_MISSING
    if stage in {"fixture", "data", "prep", "cleanup"}:
        return FailureClass.PREREQUISITE_FAILED
    if stage in {"spec", "compile", "plan"}:
        return FailureClass.SPEC_ERROR
    if isinstance(exc, (KeyError, TypeError, AttributeError, IndexError)):
        return FailureClass.PLAN_ERROR
    if isinstance(exc, ValueError):
        return FailureClass.SPEC_ERROR
    return FailureClass.UNKNOWN


# 真实执行里异常常被序列化成文本(报告行只有 reason/execution.error,没有异常对象)。
# 这些正则只做"拿不到异常类型时"的兜底,顺序与 classify_exception 的类型优先一致。
_TIMEOUT_TEXT = re.compile(r"(?i)(timeout|timed out|超时|\d+\s*ms exceeded)")
_ENV_TEXT = re.compile(
    r"(?i)(err_[a-z]+|econn[a-z]*|enotfound|net::|connection refused|"
    r"connect(?:ion)? error|dns )")
_AUTH_TEXT = re.compile(r"(?i)(auth|login|登录|会话)")
_LOCATOR_TEXT = re.compile(
    r"(点击失败|定位|selector|locator|not found|元素不存在|ASSET_MISSING|no safe semantic path)")
_BLOCKED_STATUSES = {"BLOCKED", "AUTH_REQUIRED", "AUTH_UNCERTAIN", "ENV_ERROR"}

# canonical FailureClass -> 报告里的中文归因桶(run_quality/HTML 报告的下游键)。
_ATTRIBUTION_BUCKETS = {
    FailureClass.CLEANUP_FAILED: "cleanup",
    FailureClass.AUTH_FAILED: "auth",
    FailureClass.ENV_ERROR: "environment",
    FailureClass.TIMEOUT: "environment",
    FailureClass.ASSET_MISSING: "locator",
    FailureClass.TARGET_FAIL: "assertion",
    FailureClass.HEALED_SUSPECT: "locator",
}


def classify_error_text(text: str, *, assertion_failed: bool = False) -> FailureClass:
    """把序列化后的错误文本归到 canonical 类别(异常对象拿不到时的兜底)。"""
    value = str(text or "")
    if _TIMEOUT_TEXT.search(value):
        return FailureClass.TIMEOUT
    if _AUTH_TEXT.search(value):
        return FailureClass.AUTH_FAILED
    if _ENV_TEXT.search(value):
        return FailureClass.ENV_ERROR
    if _LOCATOR_TEXT.search(value):
        return FailureClass.ASSET_MISSING
    if assertion_failed:
        return FailureClass.TARGET_FAIL
    return FailureClass.UNKNOWN


def _has_failed_gating_assertion(case: dict) -> bool:
    execution = case.get("execution") if isinstance(case.get("execution"), dict) else {}
    acceptance = case.get("acceptance") if isinstance(case.get("acceptance"), dict) else {}
    rows = list(execution.get("assertions") or []) + list(acceptance.get("results") or [])
    return any(isinstance(row, dict) and row.get("gating", True)
               and row.get("passed") is False for row in rows)


def canonical_failure(case: dict) -> str:
    """一条 case-run 报告行 → 统一失败归因桶:清理 > 登录/权限 > 环境 > 定位 > 断言 > 其他。

    run_quality、HTML 报告都从这里取归因,和 executor 的 FailureClass 同源;
    结构化状态(cleanup/AUTH_*/ENV_ERROR/TIMEOUT/失败断言)优先,文本正则只兜底。
    """
    case = case if isinstance(case, dict) else {}
    status = str(case.get("status") or "").upper()
    verdict = str(case.get("verdict") or "").upper()
    cleanup = case.get("cleanup")
    if isinstance(cleanup, dict) and str(cleanup.get("status") or "").upper() == "FAILED":
        return "cleanup"
    execution = case.get("execution") if isinstance(case.get("execution"), dict) else {}
    text = " ".join(str(value) for value in
                    (case.get("reason"), execution.get("error")) if value)
    if status.startswith("AUTH") or (status in _BLOCKED_STATUSES and _AUTH_TEXT.search(text)):
        return "auth"
    if (status in {"ENV_ERROR", "TIMEOUT"} or _TIMEOUT_TEXT.search(text)
            or _ENV_TEXT.search(text)):
        return "environment"
    if _LOCATOR_TEXT.search(text):
        return "locator"
    if verdict == "FAIL" or _has_failed_gating_assertion(case):
        return "assertion"
    return "other"


def failure_bucket(failure_class: FailureClass | None) -> str:
    """canonical FailureClass → 归因桶;未识别类别统一落 other。"""
    return _ATTRIBUTION_BUCKETS.get(failure_class, "other") if failure_class else "other"


# ── B5 失败归因:三分类桶 / 置信度 / 最小证据集 / FailureReport ──────────────
# 三分类桶(方案 v1.6 B5):产品缺陷 / 环境 / 定位或用例建模问题。
ATTRIBUTION_BUCKETS = ("product_bug", "environment", "locator_or_modeling")
DEFAULT_REVIEW_THRESHOLD = 0.7

_BUCKET_BY_FAILURE_CLASS = {
    FailureClass.TARGET_FAIL: "product_bug",
    FailureClass.CLEANUP_FAILED: "environment",
    FailureClass.ENV_ERROR: "environment",
    FailureClass.TIMEOUT: "environment",
    FailureClass.AUTH_FAILED: "environment",
    FailureClass.PREREQUISITE_FAILED: "environment",
    FailureClass.ASSET_MISSING: "locator_or_modeling",
    FailureClass.CAPABILITY_DRIFT: "locator_or_modeling",
    FailureClass.SPEC_ERROR: "locator_or_modeling",
    FailureClass.PLAN_ERROR: "locator_or_modeling",
    FailureClass.SAFETY_BLOCKED: "locator_or_modeling",
    FailureClass.UNKNOWN: "locator_or_modeling",
    FailureClass.HEALED_SUSPECT: "locator_or_modeling",
}

# 每类失败的最小证据集:缺了就不下结论(降级 INCONCLUSIVE,不误报 bug)。
MIN_EVIDENCE = {
    "product_bug": {"assertion_failed", "api_diff", "data_mismatch", "api_error",
                    "ui_error", "visual_diff", "db_mismatch"},
    "environment": {"env_signal", "timeout", "auth_failed", "connection_error",
                    "gateway_error", "env_error"},
    "locator_or_modeling": {"locator_missing", "spec_error", "plan_error",
                            "asset_missing", "capability_drift", "ui_error"},
}


def _validate_threshold(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"confidence_threshold 必须是数字: {value!r}")
    number = float(value)
    if not (0.0 <= number <= 1.0):
        raise ValueError("confidence_threshold 必须在 [0, 1] 区间内")
    return number


def _layer_affinity(primary: str, bucket: str) -> float:
    """主故障层与归因桶是否一致:一致加分,明显矛盾减分。"""
    if not primary or primary == "unknown":
        return 0.0
    if bucket == "environment":
        return 0.2 if primary == "env" else -0.1
    if bucket == "product_bug":
        return 0.2 if primary in {"api", "data", "visual", "ui"} else -0.1
    if bucket == "locator_or_modeling":
        if primary == "ui":
            return 0.2
        if primary == "env":
            return -0.1
        return 0.0
    return 0.0


def _signal_tokens(evidence: dict) -> list[str]:
    """执行证据 → 归因 token(``层:信号`` + 语义别名),复用故障层分类器信号。"""
    from core.fault_layer_classifier import failure_signals

    tokens: list[str] = []

    def add(token: str) -> None:
        token = str(token or "").strip()
        if token and token not in tokens:
            tokens.append(token)

    for layer, entries in failure_signals(evidence).items():
        for entry in entries:
            signal = str(entry.get("signal") or "")
            detail = str(entry.get("detail") or "")
            add(f"{layer}:{signal}")
            if layer == "env":
                add("timeout" if "超时" in detail else "env_signal")
                if "网关错误" in detail:
                    add("gateway_error")
                if "网络层失败" in detail:
                    add("connection_error")
            elif layer == "api":
                add("api_error")
            elif layer == "data":
                add("data_mismatch")
            elif layer == "ui":
                add("ui_error")
                if "定位" in detail or "点击失败" in detail:
                    add("locator_missing")
            elif layer == "visual":
                add("visual_diff")
    for flag in ("assertion_failed", "db_mismatch", "provider_missing", "locator_failed",
                 "spec_error", "plan_error", "capability_drift", "env_error"):
        if evidence.get(flag):
            add(flag)
    return tokens


def _tokens_from_fault_layer(fault_layer: dict | None) -> list[str]:
    if not isinstance(fault_layer, dict):
        return []
    tokens: list[str] = []
    chain = fault_layer.get("chain")
    if isinstance(chain, list):
        for entry in chain:
            if isinstance(entry, dict) and entry.get("layer") and entry.get("signal"):
                token = f"{entry['layer']}:{entry['signal']}"
                if token not in tokens:
                    tokens.append(token)
    primary = str(fault_layer.get("primary_layer") or fault_layer.get("primary") or "")
    mapping = {"env": "env_signal", "ui": "ui_error", "api": "api_error",
               "data": "data_mismatch", "visual": "visual_diff"}
    if primary in mapping and mapping[primary] not in tokens:
        tokens.append(mapping[primary])
    return tokens


def _tokens_from_text(text: str) -> list[str]:
    value = str(text or "")
    tokens: list[str] = []
    if not value:
        return tokens
    if _TIMEOUT_TEXT.search(value):
        tokens.append("timeout")
    if _AUTH_TEXT.search(value):
        tokens.append("auth_failed")
    if _ENV_TEXT.search(value):
        tokens.append("env_signal")
    if _LOCATOR_TEXT.search(value):
        tokens.append("locator_missing")
    return tokens


def build_attribution(failure_class: FailureClass | str | None, *,
                      evidence: dict | list | tuple | set | None = None,
                      fault_layer: dict | None = None,
                      text: str = "",
                      artifacts: dict | None = None,
                      confidence_threshold: float = DEFAULT_REVIEW_THRESHOLD) -> dict:
    """B5 失败归因:canonical FailureClass → 三分类桶 + 置信度 + 证据 + 是否需人工复核。

    每类失败有最小证据集(``MIN_EVIDENCE``):缺证据时 ``insufficient_evidence=True``,
    置信度封顶 0.3 并强制进人工复核,报告层据此把结论降级为 INCONCLUSIVE。
    """
    threshold = _validate_threshold(confidence_threshold)
    if isinstance(failure_class, FailureClass):
        fc = failure_class
    elif failure_class:
        try:
            fc = FailureClass(str(failure_class))
        except ValueError:
            fc = FailureClass.UNKNOWN
    else:
        fc = FailureClass.UNKNOWN
    bucket = _BUCKET_BY_FAILURE_CLASS.get(fc, "locator_or_modeling")

    if not isinstance(fault_layer, dict) and isinstance(evidence, dict) and evidence:
        from core.fault_layer_classifier import classify_failure
        fault_layer = classify_failure(evidence)
    tokens: list[str] = []

    def add(token: str) -> None:
        token = str(token or "").strip()
        if token and token not in tokens:
            tokens.append(token)

    if isinstance(evidence, dict):
        for token in _signal_tokens(evidence):
            add(token)
    elif isinstance(evidence, (list, tuple, set)):
        for item in evidence:
            add(item)
    for token in _tokens_from_fault_layer(fault_layer):
        add(token)
    for token in _tokens_from_text(text):
        add(token)

    required = MIN_EVIDENCE.get(bucket, set())
    matched = [token for token in tokens if token in required]
    insufficient = not matched
    artifacts_present = bool(artifacts) and any(
        value for value in (artifacts.values() if isinstance(artifacts, dict) else []))

    primary = str((fault_layer or {}).get("primary_layer")
                  or (fault_layer or {}).get("primary") or "unknown") \
        if isinstance(fault_layer, dict) else "unknown"
    layer_conf = 0.0
    if isinstance(fault_layer, dict) and not isinstance(fault_layer.get("confidence"), bool):
        try:
            layer_conf = float(fault_layer.get("confidence") or 0.0)
        except (TypeError, ValueError):
            layer_conf = 0.0

    score = 0.4
    score += _layer_affinity(primary, bucket)
    if primary != "unknown" and layer_conf > 0:
        score += 0.15 * min(1.0, layer_conf)
    if tokens:
        score += min(0.15, 0.05 * len(tokens))
    if matched:
        score += 0.1
    if artifacts_present:
        score += 0.1
    confidence = round(max(0.05, min(0.95, score)), 2)
    if insufficient:
        confidence = min(confidence, 0.3)

    review_required = bool(confidence < threshold or insufficient)
    if insufficient:
        reason = "缺少最小证据集,结论降级为 INCONCLUSIVE,需人工复核"
    elif review_required:
        reason = f"置信度 {confidence} 低于阈值 {threshold},需人工复核"
    else:
        reason = f"归因 {bucket} 置信度 {confidence} 达到阈值 {threshold}"
    if fc is FailureClass.UNKNOWN and not tokens:
        reason = "未能自动归类且缺少证据,需人工复核"

    return {
        "bucket": bucket,
        "confidence": confidence,
        "verdict_confidence": confidence,
        "evidence": tokens[:20],
        "review_required": review_required,
        "insufficient_evidence": insufficient,
        "threshold": threshold,
        "reason": reason,
    }


def failure_class_of_row(row: dict) -> FailureClass:
    """一条报告行 → canonical FailureClass(复用 canonical_failure 的结构化优先规则)。"""
    row = row if isinstance(row, dict) else {}
    bucket = canonical_failure(row)
    execution = row.get("execution") if isinstance(row.get("execution"), dict) else {}
    text = " ".join(str(value) for value in (row.get("reason"), execution.get("error"))
                    if value)
    if bucket == "cleanup":
        return FailureClass.CLEANUP_FAILED
    if bucket == "auth":
        return FailureClass.AUTH_FAILED
    if bucket == "locator":
        return FailureClass.ASSET_MISSING
    if bucket == "assertion":
        return FailureClass.TARGET_FAIL
    if bucket == "environment":
        refined = classify_error_text(text)
        if refined in {FailureClass.TIMEOUT, FailureClass.AUTH_FAILED, FailureClass.ENV_ERROR}:
            return refined
        return FailureClass.ENV_ERROR
    return classify_error_text(text)


_FAULT_LAYER_FIELDS = ("screenshot", "dom", "video", "trace", "calls", "sql")
_ARTIFACT_ALIASES = {
    "screenshot": ("screenshot", "screenshots", "shot"),
    "dom": ("dom", "html"),
    "video": ("video",),
    "trace": ("trace",),
    "calls": ("calls", "api_calls", "network", "har", "requests"),
    "sql": ("sql", "queries"),
}


def _first_path(value) -> str | None:
    if isinstance(value, (list, tuple)):
        for item in value:
            found = _first_path(item)
            if found:
                return found
        return None
    if isinstance(value, dict):
        for key in ("path", "file", "uri", "url"):
            if value.get(key):
                return str(value[key])
        return None
    text = str(value or "").strip()
    return text or None


def _collect_artifacts(*sources) -> dict:
    """从多个证据来源汇总 FailureReport 的 artifacts 六件套(缺的为 None)。"""
    out: dict[str, str | None] = {key: None for key in _FAULT_LAYER_FIELDS}
    for source in sources:
        if not isinstance(source, dict):
            continue
        for key, aliases in _ARTIFACT_ALIASES.items():
            if out[key] is not None:
                continue
            for alias in aliases:
                value = source.get(alias)
                if value:
                    out[key] = _first_path(value)
                    if out[key] is not None:
                        break
        for item in source.get("data") or []:
            name = str(item or "")
            lower = name.lower()
            if not name:
                continue
            if out["trace"] is None and lower.endswith("trace.json"):
                out["trace"] = name
            elif out["calls"] is None and (lower.endswith(".har") or "calls.json" in lower
                                           or lower.endswith("network.json")):
                out["calls"] = name
            elif out["sql"] is None and lower.endswith(".sql"):
                out["sql"] = name
            elif out["screenshot"] is None and lower.endswith((".png", ".jpg", ".jpeg", ".webp")):
                out["screenshot"] = name
            elif out["dom"] is None and lower.endswith((".html", ".htm")):
                out["dom"] = name
            elif out["video"] is None and lower.endswith((".webm", ".mp4")):
                out["video"] = name
    return out


def compact_fault_layer(full: dict | None) -> dict:
    """故障层分类器完整输出 → FailureReport 的 fault_layer 精简结构。"""
    full = full if isinstance(full, dict) else {}
    primary = str(full.get("primary_layer") or full.get("primary") or "unknown")
    layers = full.get("layers") if isinstance(full.get("layers"), dict) else {}
    secondary = [layer for layer in sorted(
        (name for name, score in layers.items()
         if name != primary and isinstance(score, (int, float)) and score > 0),
        key=lambda name: (-float(layers[name]), name))]
    chain: list[str] = []
    for entry in full.get("chain") or []:
        if isinstance(entry, dict) and entry.get("layer") and entry.get("signal"):
            chain.append(f"{entry['layer']}:{entry['signal']}")
    try:
        confidence = float(full.get("confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    return {"primary": primary, "secondary": secondary,
            "confidence": confidence, "evidence_chain": chain[:10]}


def _expected_actual(row: dict) -> tuple[str, str]:
    acceptance = row.get("acceptance") if isinstance(row.get("acceptance"), dict) else {}
    results = acceptance.get("results") or []
    failed = next((item for item in results if isinstance(item, dict)
                   and item.get("gating", True) and item.get("passed") is False), None)
    layers = row.get("layers") if isinstance(row.get("layers"), dict) else {}
    layer_failed = None
    for name in ("api", "db", "event", "ui"):
        layer = layers.get(name)
        if not isinstance(layer, dict):
            continue
        layer_failed = next((item for item in layer.get("results") or []
                             if isinstance(item, dict)
                             and str(item.get("status") or "").upper() in {"FAILED", "FAIL"}), None)
        if layer_failed is not None:
            break
    expected = ""
    actual = ""
    if failed is not None:
        expected = str(failed.get("source") or failed.get("line") or "")
    if layer_failed is not None:
        if not expected:
            expected = str(layer_failed.get("source") or layer_failed.get("line") or "")
        exp_val = layer_failed.get("expected")
        act_val = layer_failed.get("actual")
        if exp_val is not None or act_val is not None:
            actual = f"期望 {exp_val!r},实际 {act_val!r}"
        elif layer_failed.get("message"):
            actual = str(layer_failed.get("message"))
    if not expected:
        gate = acceptance.get("gate") if isinstance(acceptance.get("gate"), dict) else {}
        for item in gate.get("rows") or []:
            if isinstance(item, dict) and item.get("outcome") == "failed":
                expected = str(item.get("line") or "")
                break
    if not expected:
        expected = str(row.get("source_expected") or "")
    if not actual:
        execution = row.get("execution") if isinstance(row.get("execution"), dict) else {}
        actual = str(row.get("reason") or execution.get("error")
                     or acceptance.get("verdict") or "")
    return expected, actual


def build_failure_report(row: dict, *, run_id: str = "", fault_layer: dict | None = None,
                         artifacts: dict | None = None, reproduce: str = "",
                         linked_issue=None,
                         confidence_threshold: float = DEFAULT_REVIEW_THRESHOLD,
                         verdict: str = "CASE_FAIL") -> dict:
    """B5 统一 FailureReport:故障层 + 三分类归因 + 证据 + 复现命令。

    缺最小证据集时结论降级为 INCONCLUSIVE(不误报 bug),并标记需人工复核。
    """
    row = row if isinstance(row, dict) else {}
    case_id = str(row.get("case_id") or "")
    failure_class = failure_class_of_row(row)
    from core.case_execution import fault_layer_evidence
    from core.fault_layer_classifier import classify_failure

    evidence = fault_layer_evidence(row)
    full_layer = fault_layer if isinstance(fault_layer, dict) else classify_failure(evidence)
    compact = compact_fault_layer(full_layer)
    arts = _collect_artifacts(artifacts, row.get("evidence"), row.get("artifacts"))
    execution = row.get("execution") if isinstance(row.get("execution"), dict) else {}
    text = str(row.get("reason") or execution.get("error") or "")
    attribution = build_attribution(failure_class, evidence=evidence, fault_layer=full_layer,
                                    text=text, artifacts=arts,
                                    confidence_threshold=confidence_threshold)
    final_verdict = "INCONCLUSIVE" if attribution["insufficient_evidence"] else verdict
    expected, actual = _expected_actual(row)
    return {
        "run_id": str(run_id or row.get("run_id") or ""),
        "case_id": case_id,
        "verdict": final_verdict,
        "failure_class": failure_class.value,
        "verdict_confidence": attribution["confidence"],
        "fault_layer": compact,
        "attribution": attribution,
        "expected": expected,
        "actual": actual,
        "artifacts": arts,
        "reproduce": reproduce or f"crosscheck case run {case_id} --repeat 1",
        "linked_issue": linked_issue if linked_issue is not None else row.get("linked_issue"),
    }


_FAILURE_VERDICTS = {"FAIL", "INCONCLUSIVE", "ENV_ERROR", "BLOCKED", "CLEANUP_FAILED"}
_FAILURE_STATUSES = {"FAILED", "ENV_ERROR", "BLOCKED", "AUTH_REQUIRED", "AUTH_UNCERTAIN"}


def is_failure_row(row: dict) -> bool:
    if not isinstance(row, dict):
        return False
    verdict = str(row.get("verdict") or "").upper()
    status = str(row.get("status") or "").upper()
    return verdict in _FAILURE_VERDICTS or status in _FAILURE_STATUSES


def build_failure_reports(rows, *, run_id: str = "",
                          confidence_threshold: float = DEFAULT_REVIEW_THRESHOLD) -> list[dict]:
    """一批报告行 → 只针对失败/证据不足行的 FailureReport 列表。"""
    return [build_failure_report(row, run_id=run_id, confidence_threshold=confidence_threshold)
            for row in rows or [] if is_failure_row(row)]
