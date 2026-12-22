"""P1-8 金标回归集:规则/生成器变更后跑 case-audit + casegen + acceptance,输出趋势。

金标集定义在 <workspace>/config/golden_sets.yaml(缺省用 DEFAULT_GOLDEN_SETS,只含仓库内
resident 的 compiled 集;workspace 侧的业务金标集写在 workspace 配置里,core 不写业务路径):
  - kind: compiled —— 已编译的 v2 用例目录(只做 audit + 可选验收);
  - kind: prose    —— 散文用例 xlsx/csv + page profile(跑 casegen 出 executable rate / strict ratio,
                     再对生成产物做 audit)。
acceptance 的 pass rate 只来自真实执行(--execute 跑验收;执行编排由 scripts 层通过
execute_runner 注入,core 不反向依赖 scripts)或已记录的真实 summary.json(run_report),
没有就保持 null,绝不臆造。
趋势写 --history(JSON 列表,runs[] 逐次追加)便于跨版本比较。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable

import yaml

from .case_auditor import audit_cases
from .case_execution import load_compiled_cases
from .case_source import read_cases
from .case_v2 import STRICT_OPERATORS
from .casegen import PageProfile, generate_all, report as casegen_report, write_outputs
from .provenance import git_commit

ROOT = Path(__file__).resolve().parent.parent

DEFAULT_GOLDEN_SETS: list[dict[str, Any]] = [
    {"id": "supplier-risk", "kind": "compiled",
     "cases": "tests/fixtures/acceptance/supplier-risk",
     "run_report": "workspace/reports/case-runs/supplier-risk-full-r4/summary.json"},
]


def _resolve(value: str | Path, root: Path) -> Path:
    path = Path(str(value))
    return path if path.is_absolute() else (root / path)


def load_specs(workspace: str | Path | None = None, *, root: Path = ROOT) -> list[dict[str, Any]]:
    """读 <workspace>/config/golden_sets.yaml;缺省回落到 DEFAULT_GOLDEN_SETS。"""
    if workspace:
        config = _resolve(workspace, root) / "config" / "golden_sets.yaml"
        if config.is_file():
            data = yaml.safe_load(config.read_text(encoding="utf-8")) or {}
            sets = data.get("sets") if isinstance(data, dict) else data
            if isinstance(sets, list) and sets:
                return [dict(item) for item in sets if isinstance(item, dict)]
    return [dict(item) for item in DEFAULT_GOLDEN_SETS]


def _strict_ratio(cases: list[dict[str, Any]]) -> float:
    total = strict = 0
    for case in cases:
        for oracle in case.get("oracles") or []:
            total += 1
            if str(oracle.get("proof")) == "ui" and str(oracle.get("operator")) in STRICT_OPERATORS:
                strict += 1
    return round(strict / total, 4) if total else 0.0


def _issue_kind_counts(audit: dict[str, Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in audit.get("cases") or []:
        for issue in item.get("issues") or []:
            kind = str(issue.get("kind") or "unknown")
            counts[kind] = counts.get(kind, 0) + 1
    return counts


def _acceptance_from_summary(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    total = int(data.get("total") or 0)
    passed = int(data.get("pass") or 0)
    failed = int(data.get("fail") or 0)
    verdict = "PASS" if total and passed == total and not failed else "FAIL"
    return {"source": str(path), "run_id": data.get("run_id") or path.parent.name,
            "verdict": verdict, "total": total, "pass": passed, "fail": failed,
            "pass_rate": round(passed / total, 4) if total else 0.0,
            "status": data.get("status")}


def evaluate_set(spec: dict[str, Any], *, root: Path = ROOT,
                 out_dir: Path | None = None, execute: bool = False,
                 execute_runner: Callable[..., dict[str, Any]] | None = None) -> dict[str, Any]:
    """评估一个金标集:audit + (prose 的) casegen + acceptance。"""
    set_id = str(spec.get("id") or "")
    kind = str(spec.get("kind") or "compiled")
    cases_path = _resolve(spec.get("cases") or "", root)
    entry: dict[str, Any] = {"id": set_id, "kind": kind, "cases": str(cases_path),
                             "total": 0, "audit": None, "casegen": None, "acceptance": None}
    if not cases_path.exists():
        entry["error"] = f"金标用例不存在: {cases_path}"
        return entry

    generated_dir: Path | None = None
    if kind == "prose":
        profile_path = _resolve(spec.get("profile") or "", root)
        if not profile_path.is_file():
            entry["error"] = f"profile 不存在: {profile_path}"
            return entry
        profile = PageProfile.load(profile_path)
        results = generate_all(read_cases(cases_path), profile,
                               source_file=str(cases_path), commit=git_commit(root))
        gen = casegen_report(results)
        total = int(gen["total"])
        executable = int((gen.get("by_status") or {}).get("executable", 0))
        entry["total"] = total
        entry["casegen"] = {
            "by_status": gen["by_status"], "by_issue": gen["by_issue"],
            "oracles_total": gen["oracles_total"],
            "strict_oracles_total": gen["strict_oracles_total"],
            "strict_ratio": gen["strict_ratio"],
            "ui_oracles_total": gen.get("ui_oracles_total"),
            "ui_strict_oracles_total": gen.get("ui_strict_oracles_total"),
            "ui_strict_ratio": gen.get("ui_strict_ratio"),
            "executable_rate": round(executable / total, 4) if total else 0.0,
        }
        cases = [item.case for item in results]
        if out_dir is not None:
            generated_dir = Path(out_dir) / "cases" / (set_id or "golden")
            write_outputs(results, generated_dir)
    else:
        cases = load_compiled_cases(cases_path)
        entry["total"] = len(cases)
        if out_dir is not None:
            generated_dir = cases_path

    audit = audit_cases(cases)
    audit_total = int(audit["total"])
    blocked_by_open_question = 0
    ready_excluding_open_questions = 0
    for report in audit["cases"]:
        error_kinds = {str(item.get("kind") or "") for item in report.get("issues") or []
                       if item.get("severity") == "error"}
        if "open_question" in error_kinds:
            blocked_by_open_question += 1
        if not (error_kinds - {"open_question"}):
            ready_excluding_open_questions += 1
    entry["audit"] = {
        "total": audit_total, "ready": audit["ready"],
        "ready_ratio": round(audit["ready"] / audit_total, 4) if audit_total else 0.0,
        "issue_kinds": _issue_kind_counts(audit),
        # 拆分口径:open_questions 是"待澄清"而不是质量缺陷,仍按严格口径计 error(ready 不变);
        # 单独给出被 open_question 阻塞的条数,以及排除它之后可审的条数/比例。
        "blocked_by_open_question": blocked_by_open_question,
        "ready_excluding_open_questions": ready_excluding_open_questions,
        "ready_ratio_excluding_open_questions": (
            round(ready_excluding_open_questions / audit_total, 4) if audit_total else 0.0),
    }

    run_report = str(spec.get("run_report") or "")
    if execute and generated_dir is not None:
        run_id = f"golden-{set_id}-{time.strftime('%Y%m%d_%H%M%S')}"
        if execute_runner is None:
            entry["acceptance"] = {"verdict": "INCONCLUSIVE",
                                   "error": "execute_runner 未注入(执行编排属于 scripts 层)"}
        else:
            try:
                entry["acceptance"] = execute_runner(
                    generated_dir, spec,
                    workspace=_resolve(spec.get("workspace") or "workspace", root),
                    run_id=run_id)
            except Exception as exc:  # noqa: BLE001 执行失败不推翻审计/生成指标
                entry["acceptance"] = {"verdict": "INCONCLUSIVE", "error": str(exc)}
    elif run_report and _resolve(run_report, root).is_file():
        entry["acceptance"] = _acceptance_from_summary(_resolve(run_report, root))

    strict_ratio = (entry["casegen"]["strict_ratio"] if entry["casegen"]
                    else _strict_ratio(cases))
    entry["trend"] = {
        "executable_rate": (entry["casegen"] or {}).get("executable_rate"),
        "strict_ratio": strict_ratio,
        "pass_rate": (entry["acceptance"] or {}).get("pass_rate"),
        "audit_ready_ratio": entry["audit"]["ready_ratio"],
        "audit_ready_ratio_excluding_open_questions":
            entry["audit"]["ready_ratio_excluding_open_questions"],
    }
    return entry


def run_golden(*, workspace: str | Path = "workspace", out: str | Path | None = None,
               history: str | Path | None = None, execute: bool = False,
               root: Path = ROOT, specs: list[dict[str, Any]] | None = None,
               execute_runner: Callable[..., dict[str, Any]] | None = None) -> dict[str, Any]:
    root = Path(root)
    workspace_path = _resolve(workspace, root)
    if specs is None:
        specs = load_specs(workspace_path, root=root)
    out_dir = _resolve(out, root) if out else None
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
    sets = [evaluate_set(spec, root=root, out_dir=out_dir, execute=execute,
                         execute_runner=execute_runner) for spec in specs]
    payload: dict[str, Any] = {
        "schema_version": 1,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "commit": git_commit(root),
        "execute": bool(execute),
        "sets": sets,
        "trend": {entry["id"]: entry.get("trend") or {} for entry in sets},
    }
    if out_dir is not None:
        report_path = out_dir / "golden-regression.json"
        report_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        payload["out"] = str(report_path)
    if history:
        hist_path = _resolve(history, root)
        records: list[dict[str, Any]] = []
        if hist_path.is_file():
            data = json.loads(hist_path.read_text(encoding="utf-8") or "[]")
            if isinstance(data, dict):
                records = list(data.get("runs") or [])
            elif isinstance(data, list):
                records = list(data)
        records.append({"generated_at": payload["generated_at"], "commit": payload["commit"],
                        "execute": bool(execute), "trend": payload["trend"]})
        hist_path.parent.mkdir(parents=True, exist_ok=True)
        hist_path.write_text(json.dumps({"runs": records}, ensure_ascii=False, indent=2),
                             encoding="utf-8")
        payload["history"] = {"path": str(hist_path), "runs": len(records)}
    return payload
