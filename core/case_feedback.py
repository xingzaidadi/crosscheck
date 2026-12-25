"""P2-10 失败归因回流:把 case-run 的失败行归因成 step/selector/assertion 类 issue 写回用例。

输入:
  - 用例目录/文件(v2 YAML/JSON,按 case_id 匹配);
  - 执行报告(summary.json 或含 summary.json 的报告目录)。
输出:
  - 每条失败用例的 issues 追加运行时归因条目(code/message/line/origin=run_id/detail);
  - 报告 JSON(未匹配到用例文件的失败行单独登记,不静默丢弃)。

归因来源(确定性,不猜):
  - acceptance.results 中 passed=False 的门禁断言 → RUNTIME_ASSERTION_FAILED;
  - acceptance.gate.rows 中 outcome=failed 的行 → RUNTIME_ASSERTION_FAILED(未被 results 覆盖时);
  - execution.actions_replayed 中 ok=False 的步骤 → 错误文本归到 locator 记
    RUNTIME_SELECTOR_FAILED,其余记 RUNTIME_STEP_FAILED;
  - 无结构化细节时退回 reason/execution.error 文本 + canonical_failure 归因桶。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from .failure_class import canonical_failure, classify_error_text, failure_bucket

_CODE_BY_KIND = {
    "step": "RUNTIME_STEP_FAILED",
    "selector": "RUNTIME_SELECTOR_FAILED",
    "assertion": "RUNTIME_ASSERTION_FAILED",
}


def load_run(run_path: str | Path) -> tuple[str, list[dict]]:
    """读取执行报告:--run 可以是 summary.json 或报告目录。返回 (run_id, cases)。"""
    path = Path(run_path)
    if path.is_dir():
        path = path / "summary.json"
    if not path.is_file():
        raise FileNotFoundError(f"未找到执行报告 summary.json: {run_path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return path.parent.name, []
    cases = [row for row in (data.get("cases") or []) if isinstance(row, dict)]
    run_id = str(data.get("run_id") or path.parent.name)
    return run_id, cases


def _is_failure(row: dict) -> bool:
    verdict = str(row.get("verdict") or "").upper()
    status = str(row.get("status") or "").upper()
    return verdict == "FAIL" or status == "FAILED"


def _short(value: Any, limit: int = 120) -> str:
    text = str(value if value is not None else "").replace("\n", " ").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _issue(code: str, message: str, line: str, run_id: str, detail: dict) -> dict:
    return {"code": code, "message": message, "line": line,
            "origin": "runtime_feedback", "run_id": run_id, "detail": detail}


def _bucket_for_text(text: str) -> str:
    return failure_bucket(classify_error_text(text))


def _action_failure_issue(action: dict, run_id: str) -> dict:
    step = action.get("step")
    raw = action.get("action") if isinstance(action.get("action"), dict) else {}
    name = str(raw.get("action") or action.get("plan_kind") or "")
    target = str(raw.get("target") or raw.get("value") or raw.get("text") or "")
    selector = str(raw.get("selector") or raw.get("locator") or raw.get("target") or "")
    error = str(action.get("error") or "")
    bucket = _bucket_for_text(error) if error else "other"
    kind = "selector" if bucket == "locator" else "step"
    message = f"[{run_id}] 步骤 {step} 执行失败({name} {_short(target, 60)}): {_short(error)}"
    detail = {"kind": kind, "bucket": bucket, "step": step, "action": name,
              "target": target, "selector": selector, "error": _short(error, 300)}
    return _issue(_CODE_BY_KIND[kind], message, "", run_id, detail)


def _fault_layer_of(row: dict) -> dict | None:
    """该行的故障层归因三元组:优先报告已写入的 fault_layer,否则按执行证据懒算。"""
    fault = row.get("fault_layer")
    if not isinstance(fault, dict) or not fault.get("primary_layer"):
        from .case_execution import fault_layer_evidence
        from .fault_layer_classifier import classify_failure
        fault = classify_failure(fault_layer_evidence(row))
    if not isinstance(fault, dict) or not fault.get("primary_layer"):
        return None
    return {"primary_layer": fault.get("primary_layer"),
            "confidence": fault.get("confidence"),
            "summary": fault.get("summary")}


def _attach_fault_layer(issues: list[dict], row: dict) -> list[dict]:
    """给每条归因 issue 的 detail 挂上故障层三元组(主层/置信度/摘要)。"""
    if not issues:
        return issues
    triple = _fault_layer_of(row)
    if triple is None:
        return issues
    for issue in issues:
        detail = issue.get("detail")
        if isinstance(detail, dict):
            detail.setdefault("fault_layer", dict(triple))
    return issues


def feedback_issues(row: dict, run_id: str) -> list[dict]:
    """一条失败报告行 → 回填到用例 issues 的归因条目(step/selector/assertion)。"""
    if not _is_failure(row):
        return []
    issues: list[dict] = []
    acceptance = row.get("acceptance") if isinstance(row.get("acceptance"), dict) else {}
    execution = row.get("execution") if isinstance(row.get("execution"), dict) else {}

    results = [item for item in (acceptance.get("results") or []) if isinstance(item, dict)]
    failed_assertions = [item for item in results
                         if item.get("passed") is False and item.get("gating", True)]
    gate = acceptance.get("gate") if isinstance(acceptance.get("gate"), dict) else {}
    gate_rows = [item for item in (gate.get("rows") or []) if isinstance(item, dict)]
    failed_lines = [str(item.get("line") or "") for item in gate_rows
                    if str(item.get("outcome") or "") == "failed"]
    covered: set[str] = set()
    for item in failed_assertions:
        line = str(item.get("source") or item.get("line") or "")
        if not line and failed_lines:
            line = failed_lines[0]
        covered.add(line)
        kind = str(item.get("kind") or "assertion")
        expected = item.get("expected", True)
        actual = item.get("actual")
        v2_id = str(item.get("v2_id") or "")
        message = (f"[{run_id}] 断言失败({kind}{(' ' + v2_id) if v2_id else ''}): "
                   f"{_short(line or kind)}; expected={_short(expected, 60)}, "
                   f"actual={_short(actual, 60)}")
        detail = {"kind": "assertion", "v2_id": v2_id, "oracle_kind": kind,
                  "expected": expected, "actual": actual, "value": item.get("value"),
                  "source": line}
        issues.append(_issue(_CODE_BY_KIND["assertion"], message, line, run_id, detail))
    for line in failed_lines:
        if line in covered:
            continue
        message = f"[{run_id}] 预期行未通过: {_short(line)}"
        issues.append(_issue(_CODE_BY_KIND["assertion"], message, line, run_id,
                             {"kind": "assertion", "source": line, "gate": "failed"}))
    actions = [item for item in (execution.get("actions_replayed") or []) if isinstance(item, dict)]
    for action in actions:
        if action.get("ok") is False:
            issues.append(_action_failure_issue(action, run_id))
    if issues:
        return _attach_fault_layer(issues, row)

    # 没有任何结构化失败细节:退回 reason / execution.error 文本归因
    reason = str(row.get("reason") or execution.get("error") or "")
    bucket = canonical_failure(row)
    if bucket == "other" and reason:
        bucket = _bucket_for_text(reason)
    kind = ("selector" if bucket == "locator"
            else "assertion" if bucket == "assertion" else "step")
    fallback = reason or str(gate.get("reason") or row.get("status") or "")
    message = f"[{run_id}] 执行失败({bucket or 'other'}): {_short(fallback)}"
    detail = {"kind": kind, "bucket": bucket or "other", "error": _short(reason, 300),
              "status": row.get("status"), "verdict": row.get("verdict")}
    return _attach_fault_layer(
        [_issue(_CODE_BY_KIND[kind], message, "", run_id, detail)], row)


def _case_files(cases_path: Path) -> list[Path]:
    if cases_path.is_dir():
        return sorted([*cases_path.glob("*.yaml"), *cases_path.glob("*.yml"),
                       *cases_path.glob("*.json")])
    return [cases_path] if cases_path.is_file() else []


def _read_doc(path: Path) -> tuple[Any, str]:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        return json.loads(text), "json"
    return yaml.safe_load(text), "yaml"


def _write_doc(path: Path, data: Any, fmt: str) -> None:
    if fmt == "json":
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
                        encoding="utf-8")


def apply_feedback(cases_path: str | Path, run_path: str | Path,
                   out: str | Path | None = None) -> dict:
    """把一次执行报告的失败归因写回用例 issues;返回报告(可落盘到 out)。"""
    cases_root = Path(cases_path)
    files = _case_files(cases_root)
    if not files:
        raise FileNotFoundError(f"未找到用例文件: {cases_path}")
    run_id, rows = load_run(run_path)

    index: dict[str, tuple[Path, dict, str, Any]] = {}
    for file in files:
        if file.name.startswith("_"):
            continue
        data, fmt = _read_doc(file)
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict) and isinstance(data.get("cases"), list):
            items = data["cases"]
        else:
            items = [data]
        for item in items:
            if isinstance(item, dict) and item.get("case_id"):
                index[str(item["case_id"])] = (file, item, fmt, data)

    failed_rows = [row for row in rows if _is_failure(row)]
    updated: list[str] = []
    unmatched: list[dict] = []
    by_code: dict[str, int] = {}
    details: list[dict] = []
    added = skipped = 0
    dirty: dict[Path, tuple[Any, str]] = {}

    for row in failed_rows:
        case_id = str(row.get("case_id") or "")
        issues = feedback_issues(row, run_id)
        if not issues:
            continue
        details.append({"case_id": case_id, "verdict": row.get("verdict"),
                        "status": row.get("status"), "bucket": canonical_failure(row),
                        "codes": [item["code"] for item in issues]})
        target = index.get(case_id)
        if target is None:
            unmatched.append({"case_id": case_id,
                              "codes": [item["code"] for item in issues]})
            continue
        file, case, fmt, top = target
        existing = case.get("issues") if isinstance(case.get("issues"), list) else []
        seen = {(str(item.get("code") or ""), str(item.get("message") or ""),
                 str(item.get("line") or ""))
                for item in existing if isinstance(item, dict)}
        changed = False
        for issue in issues:
            key = (issue["code"], issue["message"], issue["line"])
            if key in seen:
                skipped += 1
                continue
            existing.append(issue)
            seen.add(key)
            added += 1
            by_code[issue["code"]] = by_code.get(issue["code"], 0) + 1
            changed = True
        if changed:
            case["issues"] = existing
            dirty[file] = (top, fmt)
            if case_id not in updated:
                updated.append(case_id)

    for file, (top, fmt) in dirty.items():
        _write_doc(file, top, fmt)

    report = {
        "run_id": run_id,
        "run_path": str(Path(run_path)),
        "cases_path": str(cases_root),
        "total_rows": len(rows),
        "failed_rows": len(failed_rows),
        "issues_added": added,
        "skipped_existing": skipped,
        "updated_cases": updated,
        "by_code": by_code,
        "unmatched": unmatched,
        "rows": details,
    }
    if out:
        out_path = Path(out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        report["out"] = str(out_path)
    return report
