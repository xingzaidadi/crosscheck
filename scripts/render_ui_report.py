"""Render UI-only JSON using the canonical evidence-aware report."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.interfaces import CaseResult, Verdict
from core.run_report import render


def _layer_outcome(verdict: str | None) -> tuple[bool | None, str | None]:
    """Keep INCONCLUSIVE distinct from a failed assertion in the HTML report."""
    if verdict == "PASS":
        return True, verdict
    if verdict == "FAIL":
        return False, verdict
    if verdict == "INCONCLUSIVE":
        return None, verdict
    return None, verdict


def _actual_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)[:500]
    return str(value)[:500]


def _cross_layer_rows(item: dict) -> list[dict]:
    """API/DB 有真实判定时渲染实际结果;没有时保持"未执行"的诚实标注。"""
    layers = item.get("layers") or {}
    rows = []
    for key, label in (("api", "API"), ("db", "DB")):
        value = layers.get(key) or {}
        results = value.get("results") or []
        if not results:
            rows.append({"name": f"{label}（未执行）", "ok": None,
                         "actual": "NOT_EXECUTED：" + str(
                             value.get("message") or "UI-first 阶段不执行该层验收")})
            continue
        status = str(value.get("status") or value.get("verdict") or "")
        rows.append({
            "name": f"{label} 验收",
            "ok": True if status == "PASSED" else False if status == "FAILED" else None,
            "status": status,
            "expected": "跨层 typed 断言全部可判定且通过",
            "actual": str(value.get("message") or status or ""),
            "cols": ["断言", "来源/预期", "实际", "结果"],
            "rows": [[row.get("id") or row.get("kind"),
                      str(row.get("source") or row.get("expected") or "")[:160],
                      _actual_text(row.get("actual")),
                      str(row.get("status") or "")] for row in results],
        })
    return rows


_STATUS_LABEL = {"strict": "严格断言", "cross_layer": "跨层 typed", "weak": "仅弱断言",
                 "observed": "仅观测", "manual": "人工观察", "unmatched": "无断言"}


def _expectation_layer(acceptance: dict) -> list[dict]:
    """预期台账:每条业务预期是否被断言覆盖,未覆盖项属于哪类通用能力。"""
    ledger = acceptance.get("expectations") or {}
    total = int(ledger.get("total") or 0)
    if not total:
        return []
    demand = acceptance.get("capability_demand") or []
    return [{
        "name": "预期台账（能力需求）",
        "ok": None,
        "expected": "每条业务预期都有可判定断言",
        "actual": (f"原文预期 {total} 条 · 有断言 {ledger.get('covered', 0)} 条 · "
                   f"可判定 {ledger.get('judgeable', 0)} 条 · "
                   f"未覆盖 {ledger.get('unresolved', 0)} 条"),
        "cols": ["业务预期", "当前状态", "通用能力缺口", "建议框架能力"],
        "rows": [[str(row.get("line") or "")[:160],
                  _STATUS_LABEL.get(str(row.get("status") or ""), str(row.get("status") or "")),
                  str(row.get("label") or ""),
                  str(row.get("suggestion") or "")] for row in demand],
    }]


def render_summary(run_dir: str | Path) -> Path:
    run_dir = Path(run_dir).resolve()
    summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    mapping = {"PASS": Verdict.PASS, "FAIL": Verdict.FAIL, "INCONCLUSIVE": Verdict.PARTIAL,
               "BLOCKED": Verdict.BLOCKED, "ENV_ERROR": Verdict.ENV_ERROR, "DEFERRED": Verdict.SKIP}
    results = []
    for item in summary.get("cases", []):
        execution = item.get("execution") or {}
        acceptance = item.get("acceptance") or {}
        tech = execution.get("technical_verdict")
        acceptance_verdict = acceptance.get("verdict")
        technical_ok, technical_status = _layer_outcome(tech)
        acceptance_ok, acceptance_status = _layer_outcome(acceptance_verdict)
        expectation_layer = _expectation_layer(acceptance)
        coverage_text = f"{acceptance_verdict or 'NOT_RUN'} / coverage={acceptance.get('coverage', 0)}"
        if acceptance.get("expectations"):
            coverage_text += (f" / 预期覆盖 {acceptance['expectations'].get('covered', 0)}"
                              f"/{acceptance['expectations'].get('total', 0)}"
                              f"（可判定 {acceptance['expectations'].get('judgeable', 0)}）")
        manual = acceptance.get("manual_confirmations") or {}
        if manual.get("expected"):
            coverage_text += (f" / 人工确认 {manual.get('confirmed', 0)}"
                              f"/{manual.get('expected')}")
        action_rows = execution.get("actions_replayed") or []
        assertions = acceptance.get("results") or []
        unresolved = acceptance.get("unresolved") or []
        assertion_rows = [
            {"id": row.get("id") or row.get("assertion_id") or f"assertion-{index}",
             "expected": row.get("source") or row.get("value") or row.get("expected"),
             "actual": row.get("actual"), "ok": row.get("passed")}
            for index, row in enumerate(assertions, start=1)
        ]
        assertion_rows.extend({"id": f"unresolved-{index}", "expected": text,
                               "actual": "未执行：缺少可执行 UI 断言", "ok": None}
                              for index, text in enumerate(unresolved, start=1))
        evidence = dict(item.get("evidence") or {})
        diagnostics = evidence.pop("network_diagnostics", None)
        evidence.pop("api", None)
        evidence.pop("db", None)
        source = {
            "module": item.get("source_module"),
            "preconditions": item.get("source_preconditions"),
            "steps": item.get("source_steps"),
            "expected": item.get("source_expected"),
        }
        did = []
        for index, row in enumerate(action_rows, start=1):
            status = "PASS" if row.get("ok") is True else (
                "未执行" if row.get("ok") is None else "FAIL"
            )
            target = row.get("target") or row.get("text") or "（未解析控件）"
            detail = row.get("error") or row.get("actual") or ""
            did.append(f"步骤 {index}: {row.get('action') or '操作'} {target} — {status}"
                       + (f"；{detail}" if detail else ""))
        for index, row in enumerate(assertion_rows, start=1):
            row["id"] = row.get("id") or f"assertion-{index}"
        results.append(CaseResult(
            case_id=str(item.get("case_id") or ""), title=str(item.get("title") or ""),
            verdict=mapping.get(str(item.get("verdict") or ""), Verdict.SKIP),
            details=[str(item.get("reason") or "")], kind="ui-only", mode="ui",
            duration_s=float(execution.get("duration_s") or 0), phase_verdict=f"UI_{item.get('verdict')}",
            report={
                "source": source,
                "did": did,
                "layers": [
                    *([{"name": "执行说明", "ok": None,
                       "actual": str(item.get("reason") or item.get("note") or "未执行") }]
                      if item.get("reason") or item.get("note") else []),
                    {"name": "UI 技术执行", "ok": technical_ok, "status": technical_status,
                     "expected": "页面打开且动作回放成功", "actual": tech or "NOT_RUN"},
                    {"name": "UI 业务验收", "ok": acceptance_ok, "status": acceptance_status,
                     "expected": "必需 UI 断言覆盖率 100% 且全部通过",
                     "actual": coverage_text,
                     "cols": ["断言", "预期", "实际", "结果"],
                     "rows": [[row.get("id"), row.get("expected"), row.get("actual"),
                               "PASS" if row.get("ok") is True else "FAIL" if row.get("ok") is False
                               else "NOT_EXECUTED"] for row in assertion_rows]},
                    *expectation_layer,
                    *_cross_layer_rows(item),
                ],
                "evidence": evidence,
                "ui_diagnostics": diagnostics,
                "technical_execution": execution,
                "business_acceptance": acceptance,
            },
        ))
    return render(str(summary.get("run_id") or run_dir.name), results, run_dir,
                  write_summary=False)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("run_dir")
    args = parser.parse_args()
    render_summary(args.run_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
