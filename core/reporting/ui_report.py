"""UI-only 摘要 → 规范报告:把 summary.json 里的用例行渲染成 HTML。

从 scripts/render_ui_report.py 迁入,让执行层(core.ui_replay)不必反向依赖 scripts/。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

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
        "name": "预期台账（框架能力缺口）",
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


_POLICY_OUTCOME_LABEL = {"passed": "通过", "failed": "失败", "pending": "未执行"}


def _pass_policy_layer(acceptance: dict) -> list[dict]:
    """自定义成功规则:列出达标/未达标项(PARTIAL_PASS 必带两份清单)。"""
    gate = acceptance.get("gate") if isinstance(acceptance.get("gate"), dict) else {}
    policy = gate.get("pass_policy") if isinstance(gate.get("pass_policy"), dict) else None
    if not policy:
        return []
    met = [item for item in gate.get("met_items") or [] if isinstance(item, dict)]
    unmet = [item for item in gate.get("unmet_items") or [] if isinstance(item, dict)]
    rows = []
    for label, items in (("达标", met), ("未达标", unmet)):
        for item in items:
            rows.append([
                label,
                ", ".join(str(oid) for oid in item.get("oracle_ids") or []) or "—",
                str(item.get("line") or "")[:160],
                _POLICY_OUTCOME_LABEL.get(str(item.get("outcome") or ""),
                                          str(item.get("outcome") or "")),
                _actual_text(item.get("weight")),
                "是" if item.get("critical") else "否",
            ])
    verdict = str(acceptance.get("verdict") or "")
    ok = True if verdict == "PASS" else False if verdict == "FAIL" else None
    ptype = str(policy.get("type") or "all")
    actual = f"{verdict or 'NOT_RUN'} · 规则 {ptype}"
    if ptype == "weighted":
        actual += f" · 阈值 {float(policy.get('threshold') or 0):.0%}"
    actual += f" · 达标 {len(met)} 条 / 未达标 {len(unmet)} 条"
    return [{
        "name": "成功规则达标情况",
        "ok": ok,
        "status": verdict,
        "expected": "按用例声明的 pass_policy 判定达标与未达标项",
        "actual": actual,
        "cols": ["达标情况", "断言", "预期原文", "结果", "权重", "关键"],
        "rows": rows,
    }]


def _cleanup_layer(item: dict) -> list[dict]:
    """写用例清理:执行前后各自按 marker 反查残留,残留 0 才算干净。

    没有清理证据(未执行写用例/核对未跑)不渲染该层——普通只读用例不受影响。
    """
    cleanup = item.get("cleanup")
    if not isinstance(cleanup, dict) or not cleanup:
        return []
    status = str(cleanup.get("status") or "").strip().upper()
    residue = cleanup.get("residue")
    residue_num = None
    if residue is not None and not isinstance(residue, bool):
        try:
            residue_num = float(residue)
        except (TypeError, ValueError):
            residue_num = None
    if status == "FAILED" or (residue_num is not None and residue_num > 0):
        ok = False
    elif status == "PASSED" and residue_num == 0.0:
        ok = True
    else:
        ok = None
    before = {str(row.get("table") or "") + "." + str(row.get("column") or ""): row.get("count")
              for row in cleanup.get("before_targets") or [] if isinstance(row, dict)}
    rows = []
    for target in cleanup.get("targets") or []:
        if not isinstance(target, dict):
            continue
        key = str(target.get("table") or "") + "." + str(target.get("column") or "")
        rows.append([str(target.get("table") or ""), str(target.get("column") or ""),
                     _actual_text(before.get(key)), _actual_text(target.get("count")),
                     _actual_text(target.get("error"))])
    actual = (f"{status or 'NOT_RUN'} · marker={cleanup.get('marker') or ''}"
              f" · 残留 {residue if residue is not None else '未知'}")
    if cleanup.get("message"):
        actual += f" · {cleanup.get('message')}"
    return [{
        "name": "写操作清理",
        "ok": ok,
        "status": status,
        "expected": "按 marker 反查每张目标表残留 = 0",
        "actual": actual,
        "cols": ["表", "列", "执行前残留", "执行后残留", "错误"],
        "rows": rows,
    }]


def _fault_layer_layer(item: dict) -> list[dict]:
    """故障层归因:失败/证据不足的执行,按固定权重给出主故障层与证据链。"""
    fault = item.get("fault_layer")
    if not isinstance(fault, dict) or not fault:
        return []
    primary = str(fault.get("primary_layer") or "unknown")
    confidence = fault.get("confidence")
    chain = [entry for entry in fault.get("chain") or [] if isinstance(entry, dict)]
    return [{
        "name": "故障层归因",
        "ok": None,
        "status": primary.upper(),
        "badge": f"主故障层 {primary} · 置信度 {confidence}",
        "expected": "由执行证据（动作/控制台/页面异常/失败请求/接口差异/层结论/视觉）按固定权重判定主故障层",
        "actual": str(fault.get("summary") or ""),
        "cols": ["证据信号", "故障层", "权重", "说明"],
        "rows": [[entry.get("signal"), entry.get("layer"), entry.get("weight"),
                  str(entry.get("detail") or "")[:200]] for entry in chain[:20]],
    }]


def _step_checkpoint_layer(item: dict) -> list[dict]:
    """每步 checkpoint:声明了 checkpoint 的用例才渲染。"""
    summary = item.get("step_checkpoints")
    if not isinstance(summary, dict) or not summary:
        return []
    status = str(summary.get("status") or "")
    ok = True if status == "PASSED" else False if status == "FAILED" else None
    rows = []
    for step in summary.get("steps") or []:
        if not isinstance(step, dict):
            continue
        checks = [check for check in step.get("checks") or [] if isinstance(check, dict)]
        details = "；".join(
            f"{check.get('kind') or check.get('id') or ''}:{check.get('status')}"
            + (f"（{check.get('detail')}）" if check.get("detail") else "")
            for check in checks)
        rows.append([step.get("step_index"), step.get("action") or "", step.get("status") or "",
                     str(details)[:300]])
    actual = f"{status} · 评估 {summary.get('evaluated', 0)} 步"
    if summary.get("failed"):
        actual += f" · 未通过 step {summary.get('failed')}"
    if summary.get("inconclusive"):
        actual += f" · 证据不足 step {summary.get('inconclusive')}"
    return [{
        "name": "步骤检查点",
        "ok": ok,
        "status": status,
        "expected": "每个声明 checkpoint 的步骤:oracle 子集与 page_health/url/dialog 检查通过",
        "actual": actual,
        "cols": ["step", "动作", "结果", "检查明细"],
        "rows": rows,
    }]


_COVERAGE_LABELS = (("pages", "页面"), ("api", "接口"), ("db", "数据库"),
                    ("rules", "规则"), ("requirements", "PRD 条目"))
_ATTRIBUTION_LABELS = (("locator", "定位失效"), ("assertion", "断言失败"),
                       ("environment", "环境问题"), ("auth", "登录/权限"),
                       ("cleanup", "清理失败"), ("other", "其他"))


def _pct(value) -> str:
    try:
        return f"{float(value or 0.0):.0%}"
    except (TypeError, ValueError):
        return "—"


def _quality_layer(quality: dict) -> dict:
    dimensions = [item for item in quality.get("dimensions") or []
                  if isinstance(item, dict)]
    rows = []
    for dim in dimensions:
        applicable = bool(dim.get("applicable"))
        rows.append([dim.get("label") or dim.get("name"),
                     _pct(dim.get("weight")) if applicable else "—",
                     _pct(dim.get("ratio")) if applicable else "N/A",
                     dim.get("score") if applicable else "—"])
    actual = f"{quality.get('score')} / 100（{quality.get('grade') or ''}）"
    penalties = [item for item in quality.get("penalties") or []
                 if isinstance(item, dict)]
    if penalties:
        actual += " · 扣分：" + "，".join(
            f"{item.get('label')} -{item.get('points')}" for item in penalties)
    layer = {
        "name": "运行质量分",
        "badge": f"等级 {quality.get('grade') or '—'}",
        "expected": "衡量本次运行的可判定程度与证据完整度，不代表被测系统业务通过率",
        "actual": actual,
        "cols": ["维度", "权重", "比率", "得分"],
        "rows": rows,
    }
    findings = [str(item) for item in quality.get("findings") or []]
    if findings:
        layer["note"] = "主要发现：" + "；".join(findings[:8])
    return layer


def _coverage_layer(coverage: dict) -> dict:
    rows = []
    for key, label in _COVERAGE_LABELS:
        entry = coverage.get(key) if isinstance(coverage.get(key), dict) else {}
        if key == "requirements":
            # 用例没写 traceability 时不出空行，避免旧 summary 出现"PRD 条目 0/0"。
            if not int(entry.get("total") or 0):
                continue
            rows.append([label, entry.get("total", 0), entry.get("covered", 0),
                         "—", _pct(entry.get("rate")), "—"])
        elif key == "pages":
            rows.append([label, entry.get("total", 0), entry.get("executed", 0),
                         "—", _pct(entry.get("rate")), "—"])
        elif key == "rules":
            rows.append([label, entry.get("total", 0), entry.get("covered", 0),
                         "—", _pct(entry.get("rate")), "—"])
        else:
            rows.append([label, entry.get("requested", 0), entry.get("executed", 0),
                         entry.get("passed", 0), _pct(entry.get("rate")),
                         _pct(entry.get("pass_rate"))])
    pages = coverage.get("pages") if isinstance(coverage.get("pages"), dict) else {}
    api = coverage.get("api") if isinstance(coverage.get("api"), dict) else {}
    db = coverage.get("db") if isinstance(coverage.get("db"), dict) else {}
    rules = coverage.get("rules") if isinstance(coverage.get("rules"), dict) else {}
    requirements = (coverage.get("requirements")
                    if isinstance(coverage.get("requirements"), dict) else {})
    badge = (f"页面 {_pct(pages.get('rate'))} · 接口 {_pct(api.get('rate'))}"
             f" · 数据库 {_pct(db.get('rate'))} · 规则 {_pct(rules.get('rate'))}")
    if int(requirements.get("total") or 0):
        badge += f" · PRD 条目 {_pct(requirements.get('rate'))}"
    return {
        "name": "覆盖率",
        "badge": badge,
        "expected": "页面执行、接口/数据库跨层执行、规则严格断言覆盖、PRD 条目覆盖",
        "actual": "覆盖率 = 已执行 / 声明；通过率 = 通过 / 声明",
        "cols": ["维度", "总量", "已执行", "通过", "覆盖率", "通过率"],
        "rows": rows,
    }


def _attribution_layer(attribution: dict, locatable) -> dict:
    rows = [[label, int(attribution.get(key) or 0)]
            for key, label in _ATTRIBUTION_LABELS]
    facts = locatable if isinstance(locatable, dict) else {}
    failed = int(facts.get("failed_cases") or 0)
    located = int(facts.get("locatable") or 0)
    rate = _pct(facts.get("rate"))
    return {
        "name": "失败归因",
        "badge": f"失败 {failed} 条 · 可定位率 {rate}",
        "expected": "失败用例都有主因归类，且有现场证据可定位",
        "actual": f"失败用例 {failed} 条，其中有现场证据可定位 {located} 条（{rate}）",
        "cols": ["类别", "数量"],
        "rows": rows,
    }


def _source_gap_layer(gaps) -> dict | None:
    if not isinstance(gaps, dict):
        return None
    items = [item for item in gaps.get("items") or [] if item]
    if not items:
        return None
    rows = []
    for item in items[:50]:
        if isinstance(item, dict):
            rows.append([item.get("text") or "", item.get("file") or "",
                         item.get("kind") or "", item.get("selector") or "—"])
        else:
            rows.append([str(item), "", "", "—"])
    return {
        "name": "未解析前端文案（i18n 缺口）",
        "badge": f"{int(gaps.get('count') or len(items))} 条",
        "expected": "前端按钮/标签文案能解析成可点击、可断言的文本",
        "actual": "这些控件既点不到也断不了言：补 i18n 词典或补 data-testid 后重跑",
        "cols": ["文案", "文件", "控件类型", "已有关联选择器"],
        "rows": rows,
    }


def _quality_overview(summary: dict, run_dir: Path) -> dict | None:
    """汇总页顶部的运行质量板块:质量分、覆盖率、失败归因、i18n 缺口。

    优先读 summary 里已算好的 run_quality(避免重算口径漂移);旧 summary 没有
    时回填同目录 run_quality.json。都没有时只渲染 i18n 缺口(若有)。
    """
    quality = summary.get("run_quality")
    if not isinstance(quality, dict):
        quality_path = run_dir / "run_quality.json"
        if quality_path.is_file():
            try:
                quality = json.loads(quality_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                quality = None
    layers: list[dict] = []
    if isinstance(quality, dict) and (quality.get("dimensions")
                                      or quality.get("score") is not None):
        layers.append(_quality_layer(quality))
        facts = quality.get("facts") if isinstance(quality.get("facts"), dict) else {}
        coverage = facts.get("coverage")
        if isinstance(coverage, dict) and coverage:
            layers.append(_coverage_layer(coverage))
        attribution = facts.get("failure_attribution")
        if isinstance(attribution, dict) and attribution:
            layers.append(_attribution_layer(attribution,
                                             facts.get("failure_locatable")))
    gap_layer = _source_gap_layer(summary.get("source_gaps"))
    if gap_layer:
        layers.append(gap_layer)
    if not layers:
        return None
    return {
        "score": quality.get("score") if isinstance(quality, dict) else None,
        "grade": quality.get("grade") if isinstance(quality, dict) else "",
        "layers": layers,
    }


def render_summary(run_dir: str | Path) -> Path:
    run_dir = Path(run_dir).resolve()
    summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    mapping = {"PASS": Verdict.PASS, "FAIL": Verdict.FAIL, "PARTIAL_PASS": Verdict.PARTIAL,
               "INCONCLUSIVE": Verdict.PARTIAL,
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
                    *_pass_policy_layer(acceptance),
                    *_cross_layer_rows(item),
                    *_cleanup_layer(item),
                    *_step_checkpoint_layer(item),
                    *_fault_layer_layer(item),
                ],
                "evidence": evidence,
                "ui_diagnostics": diagnostics,
                "technical_execution": execution,
                "business_acceptance": acceptance,
            },
        ))
    return render(str(summary.get("run_id") or run_dir.name), results, run_dir,
                  write_summary=False, overview=_quality_overview(summary, run_dir))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("run_dir")
    args = parser.parse_args()
    render_summary(args.run_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
