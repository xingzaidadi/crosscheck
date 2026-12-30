"""pilot run_report 聚合器：多轮真机验收 summary.json → 门禁可读的单系统证据报告。

背景（方案 v1.6 §4.7 选项 A）：`core.pilot_acceptance` 对每个试点系统读一份
run_report，要求 verification_level ∈ {pilot, external_pass}、total >= 20、
soak_runs >= 5、failed = blocked = 0、inconclusive 比例 <= 0，并由 manifest 的
verified_layers 声明 ui/api/db。本模块只做聚合，不补数、不推算：

  * 每轮来自一份真实落盘的 case-run summary.json（record 里保留路径与 sha256）；
  * 层覆盖按每轮 results[].layers 的 PASSED 状态统计；db 层可引用
    live-db-soak 的通过记录（同一 database 的读写 soak），报告里单列 db_soak；
  * soak_runs 只算整轮全过（status PASSED 且 pass == total、fail == 0）的轮数；
  * 证据不足时 verification_level 保持 external_ready，并在 gaps 里逐条写明。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path

REPORT_SCHEMA_VERSION = 1
PILOT_MIN_CASES = 20
PILOT_MIN_SOAK_RUNS = 5
PILOT_LAYERS = ("ui", "api", "db")
# 未知的非 PASSED 状态按失败计（不抬高结论）
_PASS = "PASSED"
_KNOWN_NONPASS = {"FAILED": "failed", "BLOCKED": "blocked", "INCONCLUSIVE": "inconclusive"}


def summarize_round(summary: dict) -> dict:
    """把一份 case-run summary.json 压成单轮统计（可直接 JSON 序列化）。"""
    results = summary.get("results") or []
    cases: dict[str, str] = {}
    layer_cases: dict[str, list[str]] = {}
    for row in results:
        cid = str(row.get("case_id") or "")
        if not cid:
            continue
        cases[cid] = str(row.get("status") or "").upper()
        for name, info in (row.get("layers") or {}).items():
            status = info.get("status") if isinstance(info, dict) else info
            if str(status or "").upper() == _PASS:
                layer_cases.setdefault(str(name), []).append(cid)
    return {
        "run_id": str(summary.get("run_id") or ""),
        "status": str(summary.get("status") or "").upper(),
        "total": int(summary.get("total") or len(results)),
        "pass": int(summary.get("pass") or 0),
        "fail": int(summary.get("fail") or 0),
        "cases": cases,
        "layer_cases": {k: sorted(set(v)) for k, v in sorted(layer_cases.items())},
    }


def _rel(path: Path, base: Path | None) -> str:
    if base is None:
        return path.as_posix()
    try:
        return path.resolve().relative_to(Path(base).resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def load_round(runs_dir: Path, run_id: str, *, base: Path | None = None) -> dict:
    """读一轮的 summary.json（容许 BOM），附带来源相对路径与文件 sha256。"""
    path = Path(runs_dir) / run_id / "summary.json"
    if not path.is_file():
        raise FileNotFoundError(f"round summary.json not found: {path}")
    raw = path.read_bytes()
    summary = json.loads(raw.decode("utf-8-sig"))
    out = summarize_round(summary)
    if not out["run_id"]:
        out["run_id"] = str(run_id)
    out["source"] = _rel(path, base)
    out["sha256"] = hashlib.sha256(raw).hexdigest()
    return out


def db_soak_entry(soak: dict, system_key: str) -> dict | None:
    """从 live-db-soak 报告里抽一个系统的 DB 层证据；没有该系统或未全过 → 不算证据。"""
    summary = (soak.get("system_summary") or {}).get(system_key)
    if not isinstance(summary, dict):
        return None
    executions = int(summary.get("executions") or 0)
    passed = int(summary.get("passed") or 0)
    rounds = int(soak.get("soak_runs") or len(soak.get("rounds") or []))
    case_ids: set[str] = set()
    for row in soak.get("rounds") or []:
        for case in row.get("cases") or []:
            if str(case.get("system") or "") == system_key:
                case_ids.add(str(case.get("case_id") or ""))
    residue = int(summary.get("residue") or 0)
    return {
        "system_key": system_key,
        "run_id": str(soak.get("run_id") or ""),
        "cases": len(case_ids) or (executions // rounds if rounds else 0),
        "rounds": rounds,
        "executions": executions,
        "passed": executions > 0 and passed == executions and residue == 0,
        "residue": residue,
    }


def build_report(system_id: str, rounds: list[dict], *, db_soak: dict | None = None,
                 note: str = "", generated_at: str | None = None) -> dict:
    """把多轮 summarize_round 结果聚合成单系统 run_report（pilot 门禁可读）。"""
    gaps: list[str] = []
    if not rounds:
        gaps.append("no evidence rounds")

    run_ids = [str(r.get("run_id") or "") for r in rounds]
    seen: set[str] = set()
    for rid in run_ids:
        if rid in seen:
            gaps.append(f"duplicate round {rid}")
        seen.add(rid)

    case_sets = [set(r.get("cases") or {}) for r in rounds]
    common: set[str] = set.intersection(*case_sets) if case_sets else set()
    union: set[str] = set.union(*case_sets) if case_sets else set()
    if rounds and common != union:
        gaps.append("case sets differ across rounds")

    passed = failed = blocked = inconclusive = 0
    for cid in sorted(common):
        statuses = [r["cases"].get(cid, "") for r in rounds]
        if all(s == _PASS for s in statuses):
            passed += 1
            continue
        bad = {_KNOWN_NONPASS.get(s, "failed") for s in statuses if s != _PASS}
        if "failed" in bad:
            failed += 1
        elif "blocked" in bad:
            blocked += 1
        elif "inconclusive" in bad:
            inconclusive += 1
        else:  # pragma: no cover - 只有 _PASS 才算通过,其余必落在上面某类
            failed += 1

    total = len(common)
    soak_runs = sum(
        1 for r in rounds
        if r.get("status") == _PASS and int(r.get("fail") or 0) == 0
        and int(r.get("pass") or 0) == int(r.get("total") or 0)
        and set(r.get("cases") or {}) == common
    )

    layer_names = sorted(
        set().union(*(set(r.get("layer_cases") or {}) for r in rounds)) if rounds else set()
    )
    layers: dict[str, dict] = {}
    for name in layer_names:
        covered = set.intersection(*(
            set((r.get("layer_cases") or {}).get(name) or []) & common for r in rounds
        ))
        if covered:
            layers[name] = {"cases": len(covered), "rounds": len(rounds)}

    if db_soak and db_soak.get("passed"):
        entry = layers.setdefault("db", {"cases": 0, "rounds": 0})
        entry["cases"] = max(int(entry["cases"]), int(db_soak.get("cases") or 0))
        entry["rounds"] = max(int(entry["rounds"]), int(db_soak.get("rounds") or 0))
        entry["source"] = "db_soak"

    if total < PILOT_MIN_CASES:
        gaps.append(f"total {total} < {PILOT_MIN_CASES}")
    if soak_runs < PILOT_MIN_SOAK_RUNS:
        gaps.append(f"soak_runs {soak_runs} < {PILOT_MIN_SOAK_RUNS}")
    if failed:
        gaps.append(f"failed {failed}")
    if blocked:
        gaps.append(f"blocked {blocked}")
    if inconclusive:
        gaps.append(f"inconclusive {inconclusive}")
    for name in PILOT_LAYERS:
        if not layers.get(name):
            gaps.append(f"layer {name} has no passing evidence")

    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "system": str(system_id),
        "generated_at": generated_at or datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "verification_level": "pilot" if not gaps else "external_ready",
        "total": total,
        "pass": passed,
        "passed": bool(total > 0 and passed == total),
        "failed": failed,
        "blocked": blocked,
        "inconclusive": inconclusive,
        "soak_runs": soak_runs,
        "rounds": [
            {"run_id": r.get("run_id"), "status": r.get("status"), "total": r.get("total"),
             "pass": r.get("pass"), "fail": r.get("fail"),
             "source": r.get("source", ""), "sha256": r.get("sha256", "")}
            for r in rounds
        ],
        "layers": layers,
        "db_soak": db_soak,
        "note": note,
        "gaps": gaps,
    }
