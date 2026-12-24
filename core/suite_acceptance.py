"""验收自检:把一次 case-run 的 summary 判成"可否交付"。

运行质量分衡量"跑得好不好";验收自检回答另一个问题——"这次结果能不能当作
验收结论"。两者都不能用业务通过率代替:失败的用例必须拒收,未执行的用例
只能算不确定,弱断言和不可判定预期不能让 PASS 混过去。

纯函数输入 summary dict,输出稳定 JSON,便于报告落盘与 CI 断言。
"""
from __future__ import annotations

from typing import Any

from core.suite_sequence import evaluate_sequence_verdict

_EXECUTED_FAIL = {"FAILED", "ENV_ERROR", "ERROR"}
_LAYER_EXECUTED = {"PASSED", "FAILED", "INCONCLUSIVE"}
_BLOCKED = {"BLOCKED", "AUTH_REQUIRED", "AUTH_UNCERTAIN", "SKIPPED", "SKIPPED_NEEDS_AUTH",
            "SKIPPED_UNKNOWN_STATE", "NOT_RUN", "UNKNOWN"}


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _residue_number(value: Any) -> float | None:
    """残留数只认数值(或可解析的数字字符串);缺失/布尔/无法解析 → None。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _expected_ids(results: list[dict], statuses: set[str], limit: int = 5) -> str:
    ids = [str(row.get("case_id") or row.get("title") or "")
           for row in results
           if isinstance(row, dict) and str(row.get("status") or "").upper() in statuses]
    ids = [item for item in ids if item]
    if not ids:
        return ""
    shown = ", ".join(ids[:limit])
    return shown if len(ids) <= limit else f"{shown} 等 {len(ids)} 条"


def _unresolved_examples(results: list[dict], limit: int = 3) -> list[str]:
    """取预期台账里未匹配/仅人工的原文行,让"预期不可判定"可直接定位。"""
    lines: list[str] = []
    for row in results:
        if not isinstance(row, dict):
            continue
        acceptance = row.get("acceptance") if isinstance(row.get("acceptance"), dict) else {}
        ledger = (acceptance.get("expectations")
                  if isinstance(acceptance.get("expectations"), dict) else {})
        for item in ledger.get("rows") or []:
            if not isinstance(item, dict):
                continue
            if str(item.get("status") or "") not in {"unmatched", "manual"}:
                continue
            text = str(item.get("line") or "").strip()
            if text and text not in lines:
                lines.append(text)
            if len(lines) >= limit:
                return lines
    return lines


def _layer_ran(entry: dict) -> bool:
    """层真的执行过 = 有断言结果且结论已判定(与 run_quality 同一口径)。"""
    return any(str(item.get("status") or "").upper() in _LAYER_EXECUTED
               for item in entry.get("results") or [] if isinstance(item, dict))


def evaluate_suite_acceptance(summary: dict, *, min_quality: float = 90.0,
                              allow_partial_pass: bool = False) -> dict:
    """返回 {verdict, reasons, metrics};verdict ∈ PASS/FAIL/INCONCLUSIVE。

    ``allow_partial_pass`` 默认 False:PARTIAL_PASS 只表示用例按自定义成功规则
    部分达标,发布/验收默认不认(与 release-policy 的 partial_pass_allowed: false 一致)。
    """
    summary = summary or {}
    results = [row for row in (summary.get("results") or []) if isinstance(row, dict)]
    raw_sequences = summary.get("sequences") if isinstance(summary.get("sequences"), list) else []
    seq_items = [item for item in raw_sequences if isinstance(item, dict)] if raw_sequences else []
    seq_verdicts: dict[str, str] = {}
    seq_fail_reasons: list[str] = []
    seq_inconclusive_reasons: list[str] = []
    for item in seq_items:
        seq_id = str(item.get("sequence_id") or "")
        if isinstance(item.get("steps"), list) and item.get("steps"):
            evaluated = evaluate_sequence_verdict(
                item.get("steps"),
                item.get("cleanup") if isinstance(item.get("cleanup"), dict) else None,
                cleanup_scope=str(item.get("cleanup_scope") or "") or None,
            )
            seq_verdict = evaluated["verdict"]
            seq_reasons = list(evaluated.get("reasons") or [])
        else:
            seq_verdict = str(item.get("verdict") or "INCONCLUSIVE").strip().upper()
            seq_verdict = {"PASSED": "PASS", "FAILED": "FAIL"}.get(seq_verdict, seq_verdict)
            if seq_verdict not in {"PASS", "FAIL", "INCONCLUSIVE"}:
                seq_verdict = "INCONCLUSIVE"
            seq_reasons = [str(reason) for reason in (item.get("reasons") or [])]
        seq_verdicts[seq_id] = seq_verdict
        if seq_verdict == "FAIL":
            seq_fail_reasons.extend(
                f"序列 {seq_id}: {reason}" for reason in (seq_reasons or ["序列判定 FAIL"]))
        elif seq_verdict != "PASS":
            seq_inconclusive_reasons.extend(
                f"序列 {seq_id}: {reason}" for reason in (seq_reasons or ["序列未能判定通过"]))
    coverage = summary.get("coverage") if isinstance(summary.get("coverage"), dict) else {}
    expectations = (coverage.get("expectations")
                    if isinstance(coverage.get("expectations"), dict) else {})
    quality = summary.get("run_quality") if isinstance(summary.get("run_quality"), dict) else {}
    facts = quality.get("facts") if isinstance(quality.get("facts"), dict) else {}

    cases = _int(summary.get("total")) or len(results)
    passed = _int(summary.get("pass"))
    failed = _int(summary.get("fail"))
    needs_input = _int(summary.get("needs_input"))
    skipped = _int(summary.get("skip"))
    if "partial_pass" in summary:
        partial_pass = _int(summary.get("partial_pass"))
    else:
        partial_pass = sum(
            1 for row in results
            if str(row.get("verdict") or "").upper() == "PARTIAL_PASS")

    strict_oracles = _int(coverage.get("strict_oracles"))
    weak_oracles = _int(coverage.get("weak_oracles"))
    strict_ratio = _float(coverage.get("strict_ratio"), 1.0 if not strict_oracles else 0.0)
    exp_total = _int(expectations.get("total"))
    exp_judgeable = _int(expectations.get("judgeable"))
    exp_unresolved = _int(expectations.get("unresolved"))
    exp_coverage = _float(expectations.get("coverage"), 0.0)
    cross_requested = _int(facts.get("cross_layer_requested"))
    cross_executed = _int(facts.get("executed_layers"))
    score = quality.get("score")
    quality_present = score is not None

    metrics = {
        "cases": cases,
        "passed": passed,
        "failed": failed,
        "needs_input": needs_input,
        "skipped": skipped,
        "partial_pass": partial_pass,
        "strict_oracles": strict_oracles,
        "weak_oracles": weak_oracles,
        "expectations": exp_total,
        "expectation_judgeable": exp_judgeable,
        "expectation_coverage": exp_coverage,
        "cross_layer_requested": cross_requested,
        "cross_layer_executed": cross_executed,
        "quality": _float(score) if quality_present else None,
        "grade": quality.get("grade"),
        "min_quality": min_quality,
    }
    if seq_items:
        metrics["sequences"] = seq_verdicts
        metrics["sequence_count"] = len(seq_items)

    if cases == 0 and not seq_items:
        return {"verdict": "INCONCLUSIVE",
                "reasons": ["没有可验收的用例结果"],
                "metrics": metrics}

    fail_reasons: list[str] = list(seq_fail_reasons)
    inconclusive_reasons: list[str] = list(seq_inconclusive_reasons)

    failed_ids = _expected_ids(results, _EXECUTED_FAIL)
    failed_rows = sum(
        1 for row in results if str(row.get("status") or "").upper() in _EXECUTED_FAIL)
    if failed or failed_rows:
        count = max(failed, failed_rows)
        detail = f"（{failed_ids}）" if failed_ids else ""
        fail_reasons.append(f"{count} 条用例失败{detail}")

    if weak_oracles:
        fail_reasons.append(f"存在 {weak_oracles} 条弱断言,不能支撑验收结论")
    elif strict_ratio < 1.0:
        fail_reasons.append(f"严格断言占比 {strict_ratio:.2f} < 1.0")

    if cases > 0:
        if exp_unresolved:
            examples = _unresolved_examples(results)
            detail = f"（如：{'；'.join(examples)}）" if examples else ""
            fail_reasons.append(f"{exp_unresolved} 条预期不可判定{detail}")
        elif exp_coverage < 1.0:
            fail_reasons.append(f"预期可判定覆盖率 {exp_coverage:.2f} < 1.0")
        elif exp_total and exp_judgeable < exp_total:
            fail_reasons.append(f"仅 {exp_judgeable}/{exp_total} 条预期可判定")

    # layer_contract:用例声明(oracle.proof / required_layers)的执行层必须真的跑过;
    # 声明了 DB/API 却没执行,只能算证据不足,不能靠"实际执行的层"自证清白。
    layer_gaps: list[str] = []
    for row in summary.get("cases") or []:
        if not isinstance(row, dict):
            continue
        required = [str(name) for name in row.get("required_layers") or []
                    if str(name) and str(name) != "ui"]
        if not required:
            continue
        entries = row.get("layers") if isinstance(row.get("layers"), dict) else {}
        missing = [name for name in required
                   if not _layer_ran(entries.get(name) or {})]
        if missing:
            layer_gaps.append(f"{row.get('case_id')}({'/'.join(missing)})")
    if layer_gaps:
        inconclusive_reasons.append(
            f"{len(layer_gaps)} 条用例声明了跨层验收但未执行: {'、'.join(layer_gaps[:5])}")
    metrics["layer_declared_not_executed"] = len(layer_gaps)

    # 请求了 N 层跨层校验,实际只执行 M 层。声明层缺失已单独判 INCONCLUSIVE,
    # 这里只抓"没有声明缺口的执行不一致",避免同一事实被两种结论同时覆盖。
    if cross_requested > cross_executed and not layer_gaps:
        fail_reasons.append(
            f"请求了 {cross_requested} 层跨层校验,实际只执行 {cross_executed} 层")

    if not quality_present:
        if cases > 0 or not seq_items:
            inconclusive_reasons.append("缺少运行质量分,无法判断本次运行是否可交付")
    elif _float(score) < min_quality:
        fail_reasons.append(f"运行质量分 {_float(score):.1f} < 阈值 {min_quality:g}")

    blocked_ids = _expected_ids(results, _BLOCKED)
    if skipped or blocked_ids:
        detail = f"（{blocked_ids}）" if blocked_ids else ""
        inconclusive_reasons.append(f"{max(skipped, 1)} 条用例 BLOCKED/跳过{detail}")
    if needs_input:
        inconclusive_reasons.append(f"{needs_input} 条用例缺少执行所需输入（NEEDS_INPUT）")
    if partial_pass and not allow_partial_pass:
        inconclusive_reasons.append(
            f"{partial_pass} 条用例为 PARTIAL_PASS,发布默认不认(partial_pass_allowed: false)")

    # 写用例清理门禁:残留 > 0 或清理 FAILED → FAIL;只有"清理 PASSED 且残留
    # 明确为 0"才算可核实,其余(缺证据/状态非 PASSED/缺残留数字)→ INCONCLUSIVE。
    write_rows = [row for row in (summary.get("cases") or [])
                  if isinstance(row, dict) and str(row.get("risk") or "") == "write"]
    dirty: list[str] = []
    unverified: list[str] = []
    verified = 0
    for row in write_rows:
        case_id = str(row.get("case_id") or "")
        cleanup = row.get("cleanup") if isinstance(row.get("cleanup"), dict) else {}
        status = str(cleanup.get("status") or "").strip().upper()
        residue = cleanup.get("residue")
        residue_num = _residue_number(residue)
        if status == "FAILED" or (residue_num is not None and residue_num > 0):
            dirty.append(f"{case_id}(残留 {residue})")
        elif status == "PASSED" and residue_num == 0.0:
            verified += 1
        else:
            unverified.append(case_id)
    if dirty:
        fail_reasons.append(f"{len(dirty)} 条写用例清理后仍有残留: {'、'.join(dirty[:5])}")
    if unverified:
        inconclusive_reasons.append(
            f"{len(unverified)} 条写用例缺少可核实的清理证据(需清理 PASSED 且残留=0): "
            f"{'、'.join(unverified[:5])}")
    metrics["write_cases"] = len(write_rows)
    metrics["cleanup_passed"] = verified
    metrics["cleanup_unverified"] = len(unverified)
    metrics["cleanup_residue"] = len(dirty)

    effective_passed = passed + (partial_pass if allow_partial_pass else 0)
    if effective_passed < cases and not fail_reasons and not inconclusive_reasons:
        inconclusive_reasons.append(
            f"仅 {effective_passed}/{cases} 条用例 PASS,不足以判定全量通过")

    if fail_reasons:
        return {"verdict": "FAIL", "reasons": fail_reasons + inconclusive_reasons,
                "metrics": metrics}
    if inconclusive_reasons:
        return {"verdict": "INCONCLUSIVE", "reasons": inconclusive_reasons,
                "metrics": metrics}
    return {"verdict": "PASS", "reasons": [], "metrics": metrics}
