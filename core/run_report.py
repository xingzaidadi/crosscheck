"""
富测试报告渲染:一次运行一个文件夹,report.html 详列每条用例的
  做了什么 / 预期 / 实际 / 查了哪些库表 / 执行的 SQL / 数据样本 / 逐字段对比 / 截图 + 录像。

CaseResult.report 的结构(由各执行器填充):
  {
    "did": [str],                      # 做了什么(有序步骤)
    "layers": [                        # 各校验层
      {"name","ok","expected","actual","tables":[str],"sql":str,"note":str,
       "cols":[str],"rows":[[cell...]]}  # 可选:逐条/逐字段明细表(最后一列渲染为 ✓/✗)
    ],
    "evidence": {"screenshots":[相对路径], "video":相对路径}
  }
"""
from __future__ import annotations

from core.observability import observe_swallowed

import html
import json
import time
from pathlib import Path

from core.interfaces import CaseResult, Verdict

_LABEL = {Verdict.PASS: "通过", Verdict.FAIL: "失败", Verdict.PARTIAL: "无法判定（证据不完整）",
          Verdict.ENV_ERROR: "环境错", Verdict.ABORTED: "作废", Verdict.SKIP: "跳过"}
_COLOR = {Verdict.PASS: "#1a7f37", Verdict.FAIL: "#cf222e", Verdict.PARTIAL: "#9a6700",
          Verdict.ENV_ERROR: "#9a6700", Verdict.ABORTED: "#8250df", Verdict.SKIP: "#57606a"}


def _esc(v) -> str:
    return html.escape("" if v is None else str(v))


def _detail_table(cols, rows) -> str:
    if not cols:
        return ""
    head = "".join(f"<th>{_esc(c)}</th>" for c in cols)
    body = []
    for r in rows:
        tds = "".join(f"<td>{_esc(c)}</td>" for c in r)
        body.append(f"<tr>{tds}</tr>")
    return f"<table class=dt><thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table>"


def _layer_html(ly: dict) -> str:
    ok = ly.get("ok")
    status = str(ly.get("status") or "")
    if ly.get("badge"):
        badge = (f"<span class='{_esc(ly.get('badge_class') or 'note')}'>"
                 f"{_esc(ly['badge'])}</span>")
    elif status == "INCONCLUSIVE":
        badge = "<span class='note'>无法判定（证据不完整）</span>"
    elif ok is None:
        badge = "<span class='note'>未执行</span>"
    else:
        badge = "<span class='ok'>一致 ✓</span>" if ok else "<span class='bad'>不一致 ✗</span>"
    parts = [f"<div class=layer><div class=lh><b>{_esc(ly.get('name'))}</b> {badge}</div>"]
    if ly.get("expected") is not None:
        parts.append(f"<div class=kv><span>预期</span>{_esc(ly['expected'])}</div>")
    if ly.get("actual") is not None:
        parts.append(f"<div class=kv><span>实际</span>{_esc(ly['actual'])}</div>")
    if ly.get("tables"):
        parts.append(f"<div class=kv><span>查的库表</span>{_esc('、'.join(ly['tables']))}</div>")
    if ly.get("sql"):
        parts.append(f"<div class=kv><span>SQL</span><code>{_esc(ly['sql'])}</code></div>")
    if ly.get("note"):
        parts.append(f"<div class=note>{_esc(ly['note'])}</div>")
    if ly.get("cols"):
        parts.append(_detail_table(ly["cols"], ly.get("rows", [])))
    parts.append("</div>")
    return "".join(parts)


def _evidence_html(ev: dict, run_dir: Path) -> str:
    if not ev:
        return "<div class='evi empty'><b>运行证据</b><div>未执行，无截图、录屏或页面 HTML。</div></div>"
    out = ["<div class=evi><b>运行证据</b>"]
    root = run_dir.resolve()
    missing = list(ev.get("missing") or [])

    def evidence_path(value) -> tuple[str, bool]:
        candidate = Path(str(value))
        if not candidate.is_absolute():
            candidate = root / candidate
        try:
            resolved = candidate.resolve()
            relative = resolved.relative_to(root)
        except (OSError, ValueError):
            return "", False
        return relative.as_posix(), resolved.is_file()

    for index, screenshot in enumerate(ev.get("screenshots", []), start=1):
        rel, exists = evidence_path(screenshot)
        if not exists:
            missing.append(f"截图 {index} 不存在或不在运行目录内")
            continue
        out.append(f"<div><a href='{_esc(rel)}'>{_esc(rel)}</a><br>"
                   f"<img src='{_esc(rel)}' style='max-width:520px;border:1px solid #d0d7de'></div>")
    if ev.get("video"):
        video, exists = evidence_path(ev["video"])
        if exists:
            out.append(f"<div><a href='{_esc(video)}'>完整操作录像 {_esc(video)}</a><br>"
                       f"<video controls width='520' src='{_esc(video)}'></video></div>")
        else:
            missing.append("录屏不存在或不在运行目录内")
    if ev.get("html"):
        page_html, exists = evidence_path(ev["html"])
        if exists:
            out.append(f"<div><a href='{_esc(page_html)}'>页面 HTML {_esc(page_html)}</a></div>")
        else:
            missing.append("页面 HTML 不存在或不在运行目录内")
    for data_path in ev.get("data", []):
        rel, exists = evidence_path(data_path)
        if exists:
            out.append(f"<div><a href='{_esc(rel)}'>{_esc(rel)}</a></div>")
        else:
            missing.append("附加证据不存在或不在运行目录内")
    for item in dict.fromkeys(missing):
        out.append(f"<div class=note>缺失证据：{_esc(item)}</div>")
    out.append("</div>")
    return "".join(out)


def reconcile_layer(rec, mapping: dict) -> dict:
    """ReconcileResult + mapping → 报告层(查的表/SQL/接口vs库/字段样本)。"""
    tables = [mapping.get("table")] + [j.get("table") for j in (mapping.get("joins") or [])]
    cols = ["主键", "字段(库列)", "接口值", "库值", "一致"]
    rows = [[s["pk"], s["field"], s["api"], s["db"], "✓" if s["ok"] else "✗"]
            for s in rec.field_samples]
    act = []
    if rec.api_total is not None or rec.db_total is not None:
        act.append(f"接口总数={rec.api_total} · 库 COUNT(DISTINCT)={rec.db_total}")
    act.append(f"字段抽样 {len(rec.field_samples)} 项")
    return {"name": "接口 ↔ 库 对账", "ok": rec.consistent,
            "expected": "接口总数 == 库去重计数;抽样行逐字段相等",
            "actual": " · ".join(act),
            "tables": [t for t in tables if t], "sql": rec.count_sql or rec.where_sql,
            "cols": cols, "rows": rows}


def ui_layer(ui) -> dict:
    """UiResult → 报告层(逐行逐字段 页面 vs 接口)。"""
    cols = ["行", "字段", "页面显示", "接口值", "一致"]
    rows = [[p["row"], p["field"], p["page"], p["api"], "✓" if p["ok"] else "✗"] for p in ui.pairs]
    return {"name": "页面 ↔ 接口 渲染校验", "ok": ui.consistent,
            "expected": "页面每行每字段显示 == 接口返回",
            "actual": f"比对 {ui.checked_rows} 行 × {len(set(p['field'] for p in ui.pairs))} 字段",
            "cols": cols, "rows": rows}


def _evidence_tokens(ev: dict) -> list[str]:
    """把一条 evidence 结构里所有具名证据路径摊平成字符串列表,供"必备证据是否到位"比对。"""
    if not isinstance(ev, dict):
        return []
    tokens: list[str] = []
    for key in ("screenshots", "data"):
        tokens.extend(str(item) for item in (ev.get(key) or []))
    for key in ("video", "html"):
        value = ev.get(key)
        if value:
            tokens.append(str(value))
    return tokens


def _missing_evidence(report: dict, run_dir: Path) -> list[str]:
    """返回该用例缺失的证据(供 summary.json 的 evidence_errors)。

    两类缺失都算:
      1. required_evidence 声明的必备证据,在 evidence 里完全没有对应条目;
      2. evidence 里引用了具体文件路径,但该文件在 run_dir 下不存在。
    """
    report = report or {}
    ev = report.get("evidence") or {}
    missing: list[str] = []
    tokens = _evidence_tokens(ev)
    explicit = [str(item) for item in (ev.get("missing") or [])]
    for required in report.get("required_evidence") or []:
        name = str(required)
        if not any(name in token for token in tokens):
            missing.append(name)

    root = run_dir.resolve()

    def _check(value) -> None:
        if not value:
            return
        candidate = Path(str(value))
        if not candidate.is_absolute():
            candidate = root / candidate
        try:
            resolved = candidate.resolve()
            resolved.relative_to(root)
        except (OSError, ValueError):
            missing.append(str(value))
            return
        if not resolved.is_file():
            missing.append(str(value))

    for token in tokens:
        _check(token)
    for item in explicit:
        if item not in missing:
            missing.append(item)
    # 去重保序
    return list(dict.fromkeys(missing))


def render(run_id: str, results: list[CaseResult], run_dir: Path, *,
           write_summary: bool = True, overview: dict | None = None) -> Path:
    # 必备证据未到位:PASS 自动降级 PARTIAL(证据不足不得算通过)。
    evidence_errors: dict[str, list[str]] = {}
    for r in results:
        miss = _missing_evidence(r.report or {}, run_dir)
        if miss:
            evidence_errors[r.case_id] = miss
            if r.verdict is Verdict.PASS:
                r.verdict = Verdict.PARTIAL
    cards = []
    for r in results:
        rep = r.report or {}
        color = _COLOR.get(r.verdict, "#57606a")
        label = _LABEL.get(r.verdict, r.verdict.value)
        did = "".join(f"<li>{_esc(x)}</li>" for x in rep.get("did", []))
        layers = "".join(_layer_html(ly) for ly in rep.get("layers", []))
        source = rep.get("source") or {}
        source_html = "".join(
            f"<div class=kv><span>{_esc(label)}</span><pre>{_esc(source.get(key))}</pre></div>"
            for key, label in (("module", "模块"), ("preconditions", "前置条件"),
                               ("steps", "原始步骤"), ("expected", "原始预期"))
            if source.get(key)
        )
        diagnostics = rep.get("ui_diagnostics") or {}
        diagnostics_html = ""
        if diagnostics:
            diagnostics_html = (
                "<details class=diag><summary>UI 诊断（页面触发的网络请求，不是 API 测试结果）</summary>"
                f"<pre>{_esc(json.dumps(diagnostics, ensure_ascii=False, indent=2))}</pre></details>"
            )
        # 没有结构化 report 时,退回展示 details 文本
        if not rep:
            layers = "<div class=layer>" + "<br>".join(_esc(d) for d in r.details) + "</div>"
        evi = _evidence_html(rep.get("evidence", {}), run_dir)
        fid = r.fidelity or {}
        if fid.get("score") is not None:
            g = fid.get("grade", ""); sc = fid.get("score")
            gcolor = {"A": "#1a7f37", "B": "#2da44e", "C": "#bf8700", "D": "#cf222e"}.get(g, "#57606a")
            av = f" · {_esc(r.act_via)}" if r.act_via else ""
            score_chip = f"<span class=badge style='background:{gcolor}' title='走单对账保真度'>走单 {sc}/100 {_esc(g)}{av}</span>"
        else:
            score_chip = ""
        cards.append(f"""
<section class=case>
  <h2><span class=badge style='background:{color}'>{label}</span>
      {score_chip}
      {_esc(r.case_id)} <span class=title>{_esc(r.title)}</span>
      <span class=meta>{_esc(r.kind)}/{_esc(r.mode)} · {r.duration_s}s</span></h2>
  {'<div class=source><b>用例原文</b>'+source_html+'</div>' if source_html else ''}
  {'<div class=did><b>做了什么</b><ol>'+did+'</ol></div>' if did else ''}
  {layers}
  {evi}
  {diagnostics_html}
</section>""")

    overview_html = ""
    if overview:
        score = overview.get("score")
        grade = str(overview.get("grade") or "")
        chip = ""
        if score is not None:
            gcolor = {"A": "#1a7f37", "B": "#2da44e", "C": "#bf8700",
                      "D": "#cf222e"}.get(grade, "#57606a")
            chip = (f"<span class=badge style='background:{gcolor}'>"
                    f"{_esc(score)} / 100 · {_esc(grade)}</span>")
        body = "".join(_layer_html(ly) for ly in overview.get("layers") or [])
        if chip or body:
            overview_html = (f"<section class=case id=overview><h2>{chip} "
                             f"运行质量与覆盖</h2>{body}</section>")

    n = len(results)
    npass = sum(1 for r in results if r.verdict is Verdict.PASS)
    nfail = sum(1 for r in results if r.verdict is Verdict.FAIL)
    nskip = sum(1 for r in results if r.verdict is Verdict.SKIP)
    npartial = sum(1 for r in results if r.verdict is Verdict.PARTIAL)
    nblocked = sum(1 for r in results if r.verdict is Verdict.BLOCKED)
    ninvalid = sum(1 for r in results if r.verdict is Verdict.INVALID_SPEC)
    nenv = sum(1 for r in results if r.verdict is Verdict.ENV_ERROR)
    ncleanup = sum(1 for r in results if not r.cleanup_ok)
    doc = f"""<!doctype html><html lang=zh><head><meta charset=utf-8><title>测试报告 {run_id}</title>
<style>
body{{font:14px/1.7 -apple-system,Segoe UI,Arial,sans-serif;margin:0;background:#f6f8fa;color:#1f2328}}
header{{background:#24292f;color:#fff;padding:16px 28px}}
header .s{{font-size:13px;color:#c9d1d9;margin-top:6px}}
main{{max-width:980px;margin:0 auto;padding:20px}}
.case{{background:#fff;border:1px solid #d0d7de;border-radius:10px;padding:16px 20px;margin:16px 0}}
.case h2{{font-size:16px;margin:0 0 10px;display:flex;align-items:center;gap:8px;flex-wrap:wrap}}
.badge{{color:#fff;border-radius:6px;padding:2px 10px;font-size:13px}}
.title{{font-weight:400;color:#57606a}}
.meta{{margin-left:auto;font-size:12px;color:#8c959f;font-weight:400}}
.did ol{{margin:6px 0 12px;padding-left:22px}}
.layer{{border:1px solid #e4e8ec;border-radius:8px;padding:10px 12px;margin:10px 0;background:#fbfcfd}}
.lh{{margin-bottom:6px}}
.ok{{color:#1a7f37;font-weight:600}} .bad{{color:#cf222e;font-weight:600}}
.kv{{margin:3px 0}} .kv>span{{display:inline-block;min-width:76px;color:#57606a}}
.kv code{{background:#eef1f4;padding:2px 6px;border-radius:5px;font-size:12px;word-break:break-all}}
.kv pre,.diag pre{{white-space:pre-wrap;margin:5px 0 8px;background:#f6f8fa;padding:8px;border-radius:6px}}
.note{{color:#8c959f;font-size:12px;margin:4px 0}}
table.dt{{border-collapse:collapse;margin:8px 0;width:100%;font-size:13px}}
table.dt th,table.dt td{{border:1px solid #d9dee3;padding:4px 8px;text-align:left}}
table.dt th{{background:#f0f3f6}}
.evi{{margin-top:10px}} .evi>div{{margin:8px 0}} .evi.empty{{color:#8c959f}}
.diag{{margin-top:10px;color:#57606a}}
</style></head><body>
<header><div style='font-size:18px;font-weight:600'>测试报告</div>
<div class=s>运行 {run_id} · 共 {n} · <b style='color:#7ee787'>通过 {npass}</b>
 · <b style='color:#ff7b72'>失败 {nfail}</b> · 部分 {npartial} · 阻塞 {nblocked}
 · 规格错 {ninvalid} · 环境错 {nenv} · 未运行 {nskip} · 清理失败 {ncleanup}
 · 生成 {time.strftime('%Y-%m-%d %H:%M:%S')}</div></header>
<main>{overview_html}{''.join(cards)}</main></body></html>"""
    out = run_dir / "report.html"
    out.write_text(doc, encoding="utf-8")
    # 机器可读小结:供跨运行总览(render_index)聚合
    if write_summary:
        (run_dir / "summary.json").write_text(json.dumps({
        "run_id": run_id, "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "evidence_errors": evidence_errors,
        "total": n, "pass": npass, "fail": nfail, "skip": nskip,
        "partial": npartial, "blocked": nblocked, "invalid_spec": ninvalid,
        "env_error": nenv, "cleanup_failed": ncleanup,
        "cases": [{"case_id": r.case_id, "title": r.title, "verdict": r.verdict.value,
                   "kind": r.kind, "mode": r.mode, "duration_s": r.duration_s,
                   "score": (r.fidelity or {}).get("score"), "grade": (r.fidelity or {}).get("grade"),
                   "act_via": r.act_via, "ui_triggered": r.ui_triggered,
                   "required_assertions": r.required_assertions,
                   "executed_assertions": r.executed_assertions,
                   "assertion_coverage": (len(r.executed_assertions) / len(r.required_assertions)
                                          if r.required_assertions else None),
                   "cleanup_ok": r.cleanup_ok,
                   "failure_class": r.failure_class,
                   "asset_usage": (r.report or {}).get("asset_usage") or {},
                   "note": (r.details[0] if r.details else "")} for r in results],
        }, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def render_index(runs_root: Path) -> Path | None:
    """扫 runs_root 下各次运行的 summary.json,出一页总览 index.html:历次通过率 + 直达各报告。"""
    runs_root = Path(runs_root)
    rows, pts = [], []
    for d in sorted((item for item in runs_root.iterdir() if item.is_dir()), reverse=True):
        sj = d / "summary.json"
        if not sj.exists():
            continue
        try:
            s = json.loads(sj.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            observe_swallowed("run_report.render_index", exc)
            continue
        tot, pz, fl = s.get("total", 0), s.get("pass", 0), s.get("fail", 0)
        rate = (pz / tot * 100) if tot else 0
        pts.append(rate)
        rows.append(
            f"<tr><td><a href='{_esc(d.name)}/report.html'>{_esc(d.name)}</a></td>"
            f"<td>{_esc(s.get('generated_at',''))}</td><td>{tot}</td>"
            f"<td class=p>{pz}</td><td class=f>{fl}</td><td>{s.get('skip',0)}</td>"
            f"<td><b>{rate:.0f}%</b></td></tr>")
    if not rows:
        return None
    # 通过率趋势(老→新)做个极简 sparkline 条
    spark = "".join(
        f"<span title='{v:.0f}%' style='display:inline-block;width:8px;margin-right:2px;"
        f"height:{max(3,int(v*0.4))}px;background:{'#1a7f37' if v>=99 else '#9a6700' if v>=50 else '#cf222e'};"
        f"vertical-align:bottom'></span>" for v in reversed(pts))
    doc = f"""<!doctype html><html lang=zh><head><meta charset=utf-8><title>crosscheck 运行总览</title>
<style>
body{{font:14px/1.7 -apple-system,Segoe UI,Arial,sans-serif;margin:0;background:#f6f8fa;color:#1f2328}}
header{{background:#24292f;color:#fff;padding:16px 28px}}
main{{max-width:900px;margin:0 auto;padding:20px}}
table{{border-collapse:collapse;width:100%;background:#fff;border:1px solid #d0d7de;border-radius:8px;overflow:hidden}}
th,td{{border-bottom:1px solid #eaecef;padding:8px 12px;text-align:left;font-size:13px}}
th{{background:#f0f3f6}} td.p{{color:#1a7f37;font-weight:600}} td.f{{color:#cf222e;font-weight:600}}
.spark{{background:#fff;border:1px solid #d0d7de;border-radius:8px;padding:14px;margin:0 0 16px}}
</style></head><body>
<header><div style='font-size:18px;font-weight:600'>crosscheck 运行总览</div>
<div style='font-size:13px;color:#c9d1d9;margin-top:6px'>共 {len(rows)} 次运行 · 生成 {time.strftime('%Y-%m-%d %H:%M:%S')}</div></header>
<main>
<div class=spark><b>通过率趋势</b>(老 → 新)<div style='margin-top:8px;height:44px'>{spark}</div></div>
<table><thead><tr><th>运行</th><th>时间</th><th>共</th><th>通过</th><th>失败</th><th>跳过</th><th>通过率</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table>
</main></body></html>"""
    out = runs_root / "index.html"
    out.write_text(doc, encoding="utf-8")
    return out


def build_failure_reports(cases: list[dict], *, run_id: str = "",
                          confidence_threshold: float | None = None) -> list[dict]:
    """B5 统一 FailureReport:把失败/证据不足的报告行折算成标准失败报告。

    只处理失败行(FAIL/INCONCLUSIVE/ENV_ERROR/BLOCKED 或失败状态),通过行返回空;
    含故障层、三分类归因与置信度,低置信度/缺证据的项自动标 review_required。
    """
    from core.failure_class import (DEFAULT_REVIEW_THRESHOLD,
                                    build_failure_reports as _build_failure_reports)
    threshold = DEFAULT_REVIEW_THRESHOLD if confidence_threshold is None else confidence_threshold
    return _build_failure_reports(cases, run_id=run_id, confidence_threshold=threshold)
