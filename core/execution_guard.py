"""B5 执行守卫:默认执行链路强制门禁。

默认链路(方案 v1.6 B5):
  preflight → readiness → session_ensure → snapshot_before
      → execute → verify → cleanup → evidence_sufficiency → verdict

- 前置四关(preflight/readiness/session_ensure/snapshot_before)任一未通过即短路:
  不进入 execute,直接给出 ENV_ERROR / BLOCKED,剩余阶段标 not_run;
- 进入 execute 后,verify / cleanup / evidence_sufficiency 一律执行(失败也要留证与清理),
  最后汇总 verdict;清理失败优先级最高(CLEANUP_FAILED);
- 失败时给出三分类归因(置信度/证据/是否需人工复核,低置信度进 triage review 队列);
- guard 结果写入 run_manifest(``run_manifest.execution_guard``)。

阶段回调签名为 ``fn(ctx) -> outcome``,outcome 可为:
  - True / None(通过) 或 False(未通过);
  - dict: ``{ok | passed | verdict, reason, detail, blocking, failure_class}``。
未提供的回调标 skipped,不影响结论。本模块零业务、只用标准库。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from core.failure_class import (DEFAULT_REVIEW_THRESHOLD, FailureClass, build_attribution,
                                classify_error_text, classify_exception, classify_verdict)

SCHEMA_VERSION = 1

STAGES = ("preflight", "readiness", "session_ensure", "snapshot_before",
          "execute", "verify", "cleanup", "evidence_sufficiency", "verdict")
GATE_STAGES = ("preflight", "readiness", "session_ensure", "snapshot_before")
POST_STAGES = ("execute", "verify", "cleanup", "evidence_sufficiency")

# 前置门禁失败时的默认结论:阶段 → (verdict, blocked_category)
_GATE_FAILURE = {
    "preflight": ("ENV_ERROR", "ENV_NOT_READY"),
    "readiness": ("BLOCKED", "SPEC_NOT_READY"),
    "session_ensure": ("BLOCKED", "AUTH_NOT_READY"),
    "snapshot_before": ("ENV_ERROR", "ENV_NOT_READY"),
}

_PASS_VERDICTS = {"PASS", "PASSED", "PARTIAL_PASS"}
_CLEAN_VERDICTS = {"PASS", "PARTIAL_PASS"}

_SPECIAL_VERDICT_CLASSES = {
    FailureClass.TIMEOUT, FailureClass.AUTH_FAILED,
    FailureClass.ENV_ERROR, FailureClass.ASSET_MISSING,
}


def _as_failure_class(value: str) -> FailureClass:
    try:
        return FailureClass(str(value or ""))
    except ValueError:
        return FailureClass.UNKNOWN


def _default_failure_class(verdict: str, reason: str = "") -> str:
    key = str(verdict or "").strip().lower()
    if key == "fail":
        if reason:
            refined = classify_error_text(reason)
            if refined in _SPECIAL_VERDICT_CLASSES:
                return refined.value
        return FailureClass.TARGET_FAIL.value
    if key == "inconclusive":
        return FailureClass.UNKNOWN.value
    if key == "blocked":
        if reason:
            refined = classify_error_text(reason)
            if refined in _SPECIAL_VERDICT_CLASSES:
                return refined.value
        return FailureClass.PREREQUISITE_FAILED.value
    if key in {"env_error", "error"}:
        if reason:
            refined = classify_error_text(reason)
            if refined is not FailureClass.UNKNOWN:
                return refined.value
        return FailureClass.ENV_ERROR.value
    if reason:
        return classify_error_text(reason).value
    return FailureClass.UNKNOWN.value


def _normalize_outcome(name: str, raw: Any) -> dict:
    """把阶段回调返回值规整为统一结果。"""
    if raw is None or raw is True:
        return {"ok": True, "verdict": "", "reason": "", "detail": {},
                "blocking": True, "failure_class": ""}
    if raw is False:
        return {"ok": False, "verdict": "", "reason": f"{name} 未通过", "detail": {},
                "blocking": True, "failure_class": ""}
    if isinstance(raw, dict):
        verdict = str(raw.get("verdict") or "")
        if "ok" in raw:
            ok = bool(raw.get("ok"))
        elif "passed" in raw:
            ok = bool(raw.get("passed"))
        elif verdict:
            ok = verdict.strip().upper() in _PASS_VERDICTS
        else:
            ok = True
        detail = raw.get("detail")
        if not isinstance(detail, dict):
            detail = {key: value for key, value in raw.items()
                      if key not in {"ok", "passed", "verdict", "reason", "detail",
                                     "blocking", "failure_class"}}
        return {"ok": ok, "verdict": verdict,
                "reason": str(raw.get("reason") or raw.get("missing") or ""),
                "detail": detail, "blocking": bool(raw.get("blocking", True)),
                "failure_class": str(raw.get("failure_class") or "")}
    return {"ok": bool(raw), "verdict": "", "reason": "", "detail": {},
            "blocking": True, "failure_class": ""}


def _run_stage(name: str, fn: Callable | None, ctx: dict) -> tuple[dict, bool]:
    """执行一个阶段;异常被捕获并归到 canonical failure_class,不中断守卫。"""
    if fn is None:
        record = {"stage": name, "status": "skipped", "reason": "未提供阶段回调",
                  "detail": {}, "verdict": "", "failure_class": ""}
        return record, False
    try:
        outcome = _normalize_outcome(name, fn(ctx))
    except Exception as exc:  # noqa: BLE001  阶段异常转成失败结论,继续走收口
        outcome = {"ok": False, "verdict": "",
                   "reason": f"{name} 异常: {str(exc)[:200]}", "detail": {},
                   "blocking": True,
                   "failure_class": classify_exception(exc, stage=name).value}
    record = {"stage": name, "status": "passed" if outcome["ok"] else "failed",
              "reason": outcome["reason"], "detail": outcome["detail"],
              "verdict": outcome["verdict"], "failure_class": outcome["failure_class"]}
    return record, bool(outcome["blocking"])


def _not_run(name: str, reason: str = "前置门禁未通过,不进入后续阶段") -> dict:
    return {"stage": name, "status": "not_run", "reason": reason, "detail": {},
            "verdict": "", "failure_class": ""}


def _compose_verdict(post: dict[str, dict]) -> dict:
    """按优先级汇总 execute/verify/cleanup/evidence_sufficiency 的结论。"""
    cleanup = post.get("cleanup") or {}
    execute = post.get("execute") or {}
    verify = post.get("verify") or {}
    evidence = post.get("evidence_sufficiency") or {}

    if cleanup.get("status") == "failed":
        return {"verdict": cleanup.get("verdict") or "FAIL",
                "failure_class": cleanup.get("failure_class") or FailureClass.CLEANUP_FAILED.value,
                "reason": cleanup.get("reason") or "清理未通过"}
    if execute.get("status") == "failed":
        verdict = execute.get("verdict") or "FAIL"
        return {"verdict": verdict,
                "failure_class": execute.get("failure_class")
                or _default_failure_class(verdict, execute.get("reason", "")),
                "reason": execute.get("reason") or "执行未通过"}
    if verify.get("status") == "failed":
        verdict = verify.get("verdict") or "FAIL"
        return {"verdict": verdict,
                "failure_class": verify.get("failure_class")
                or _default_failure_class(verdict, verify.get("reason", "")),
                "reason": verify.get("reason") or "校验未通过"}
    if evidence.get("verdict"):
        verdict = str(evidence["verdict"]).strip().upper()
        if verdict in _PASS_VERDICTS:
            return {"verdict": "PASS", "failure_class": "",
                    "reason": evidence.get("reason") or "证据充分"}
        return {"verdict": verdict,
                "failure_class": evidence.get("failure_class")
                or _default_failure_class(verdict, evidence.get("reason", "")),
                "reason": evidence.get("reason") or "证据不足"}
    if evidence.get("status") == "failed":
        return {"verdict": "INCONCLUSIVE",
                "failure_class": evidence.get("failure_class") or FailureClass.UNKNOWN.value,
                "reason": evidence.get("reason") or "证据不足"}
    if verify.get("verdict"):
        verdict = str(verify["verdict"]).strip().upper()
        if verdict in _PASS_VERDICTS:
            return {"verdict": "PASS", "failure_class": "", "reason": verify.get("reason") or ""}
        return {"verdict": verdict,
                "failure_class": verify.get("failure_class")
                or _default_failure_class(verdict, verify.get("reason", "")),
                "reason": verify.get("reason") or ""}
    if execute.get("verdict"):
        verdict = str(execute["verdict"]).strip().upper()
        if verdict in _PASS_VERDICTS:
            return {"verdict": "PASS", "failure_class": "", "reason": execute.get("reason") or ""}
        return {"verdict": verdict,
                "failure_class": execute.get("failure_class")
                or _default_failure_class(verdict, execute.get("reason", "")),
                "reason": execute.get("reason") or ""}
    return {"verdict": "PASS", "failure_class": "", "reason": "全部阶段通过"}


def _finalize(*, records: list[dict], verdict: str, failure_class: str, reason: str,
              stopped_at: str, ctx: dict, run_id: str, case_id: str,
              manifest: dict | None, confidence_threshold: float) -> dict:
    attribution = None
    if verdict not in _CLEAN_VERDICTS:
        evidence = ctx.get("evidence") or ctx.get("fault_layer_evidence")
        fault = None
        if isinstance(evidence, dict) and evidence:
            from core.fault_layer_classifier import classify_failure
            fault = classify_failure(evidence)
        artifacts = ctx.get("artifacts") if isinstance(ctx.get("artifacts"), dict) else None
        attribution = build_attribution(_as_failure_class(failure_class), evidence=evidence,
                                        fault_layer=fault, text=reason, artifacts=artifacts,
                                        confidence_threshold=confidence_threshold)
    summary = {
        "schema_version": SCHEMA_VERSION,
        "run_id": str(run_id or ctx.get("run_id") or ""),
        "case_id": str(case_id or ctx.get("case_id") or ""),
        "passed": verdict in _CLEAN_VERDICTS,
        "verdict": verdict,
        "failure_class": failure_class if verdict not in _CLEAN_VERDICTS else "",
        "reason": reason,
        "stopped_at": stopped_at,
        "entered_execute": any(item["stage"] == "execute"
                               and item["status"] in {"passed", "failed"}
                               for item in records),
        "stages": records,
        "attribution": attribution,
        "review_required": bool((attribution or {}).get("review_required")),
        "verdict_confidence": (attribution or {}).get("confidence"),
    }
    manifest_out = dict(manifest or {})
    manifest_out["execution_guard"] = {
        **{key: value for key, value in summary.items() if key != "stages"},
        "stages": [{"stage": item["stage"], "status": item["status"],
                    "reason": item["reason"]} for item in records],
    }
    summary["run_manifest"] = manifest_out
    return summary


def run_guard(context: dict | None = None, *, stages: dict | None = None,
              run_id: str = "", case_id: str = "", manifest: dict | None = None,
              confidence_threshold: float = DEFAULT_REVIEW_THRESHOLD) -> dict:
    """跑一遍执行守卫,返回结论 + 阶段记录 + run_manifest。"""
    ctx = dict(context or {})
    callbacks = dict(stages or {})
    records: list[dict] = []
    gate_failed_at = ""

    for name in GATE_STAGES:
        record, blocking = _run_stage(name, callbacks.get(name), ctx)
        records.append(record)
        if record["status"] == "failed" and blocking:
            gate_failed_at = name
            break

    if gate_failed_at:
        recorded = {item["stage"] for item in records}
        for name in STAGES:
            if name in recorded:
                continue
            records.append(_not_run(name))
        gate_record = next(item for item in records if item["stage"] == gate_failed_at)
        default_verdict, blocked_category = _GATE_FAILURE[gate_failed_at]
        verdict = (gate_record["verdict"] or default_verdict).strip().upper()
        if gate_record["failure_class"]:
            failure_class = gate_record["failure_class"]
        elif verdict == "BLOCKED":
            failure_class = (classify_verdict("blocked", blocked_category=blocked_category)
                             or FailureClass.PREREQUISITE_FAILED).value
        elif verdict in {"ENV_ERROR", "FAIL", "TIMEOUT"}:
            failure_class = _default_failure_class(verdict, gate_record["reason"])
        else:
            failure_class = FailureClass.ENV_ERROR.value
        return _finalize(records=records, verdict=verdict, failure_class=failure_class,
                         reason=gate_record["reason"] or f"{gate_failed_at} 未通过",
                         stopped_at=gate_failed_at, ctx=ctx, run_id=run_id, case_id=case_id,
                         manifest=manifest, confidence_threshold=confidence_threshold)

    for name in POST_STAGES:
        record, _ = _run_stage(name, callbacks.get(name), ctx)
        records.append(record)

    post = {item["stage"]: item for item in records}
    verdict_info = _compose_verdict(post)
    verdict_cb = callbacks.get("verdict")
    if verdict_cb is not None:
        ctx_with = {**ctx, "stages": {item["stage"]: item for item in records},
                    "verdict": verdict_info["verdict"]}
        record, _ = _run_stage("verdict", verdict_cb, ctx_with)
        if record["verdict"]:
            verdict_info["verdict"] = record["verdict"].strip().upper()
        if record["failure_class"]:
            verdict_info["failure_class"] = record["failure_class"]
        if record["reason"]:
            verdict_info["reason"] = record["reason"]
        records.append(record)
    else:
        records.append({
            "stage": "verdict",
            "status": "passed" if verdict_info["verdict"] in _CLEAN_VERDICTS else "failed",
            "reason": verdict_info["reason"], "detail": {},
            "verdict": verdict_info["verdict"],
            "failure_class": verdict_info["failure_class"] if verdict_info["verdict"]
            not in _CLEAN_VERDICTS else "",
        })

    verdict = verdict_info["verdict"]
    failure_class = verdict_info["failure_class"] if verdict not in _CLEAN_VERDICTS else ""
    stopped_at = ""
    if verdict not in _CLEAN_VERDICTS:
        stopped_at = next((item["stage"] for item in reversed(records)
                           if item["stage"] != "verdict" and item["status"] == "failed"), "")
    return _finalize(records=records, verdict=verdict, failure_class=failure_class,
                     reason=verdict_info["reason"], stopped_at=stopped_at, ctx=ctx,
                     run_id=run_id, case_id=case_id, manifest=manifest,
                     confidence_threshold=confidence_threshold)


def write_guard_manifest(result: dict, output: str | Path) -> Path:
    """把 guard 的 run_manifest 写成 UTF-8 JSON 文件,返回写入路径。"""
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = result.get("run_manifest") if isinstance(result, dict) else None
    path.write_text(json.dumps(payload or result, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    return path


# ── 真实阶段结果 → 阶段回调 outcome 的适配器 ─────────────────────────────

def preflight_outcome(preflight_result: dict | None) -> dict:
    """``core.preflight.run_preflight`` 结果 → preflight 阶段 outcome。"""
    steps = preflight_result.get("steps") if isinstance(preflight_result, dict) else None
    if not isinstance(steps, dict) or not steps:
        return {"ok": False, "reason": "preflight 没有任何维度结果"}
    failed = [name for name, step in steps.items()
              if not (isinstance(step, dict) and step.get("ok"))]
    if failed:
        return {"ok": False,
                "reason": f"preflight 未通过维度: {'、'.join(failed)}",
                "detail": {"failed": failed}}
    return {"ok": True, "reason": f"preflight 通过: {'、'.join(steps)}",
            "detail": {"dimensions": list(steps)}}


def readiness_outcome(readiness: dict | None, case_id: str) -> dict:
    """``core.readiness.load_readiness`` 结果 → readiness 阶段 outcome。"""
    entry = readiness.get(case_id) if isinstance(readiness, dict) else None
    if not isinstance(entry, dict):
        return {"ok": False, "reason": f"readiness 缺少用例 {case_id}"}
    if not entry.get("ready"):
        blocked = entry.get("blocked_by") or []
        if not isinstance(blocked, (list, tuple)):
            blocked = [blocked]
        text = "、".join(str(item) for item in blocked) or "unknown"
        return {"ok": False, "reason": f"用例 {case_id} 未就绪: {text}",
                "detail": {"blocked_by": list(blocked), "note": entry.get("note") or ""}}
    return {"ok": True, "reason": str(entry.get("note") or "ready")}


def session_outcome(session_results: list[dict] | None) -> dict:
    """``core.session_ensure.ensure_batch_sessions`` 结果 → session_ensure 阶段 outcome。"""
    errors = [item for item in session_results or []
              if isinstance(item, dict) and item.get("action") == "error"]
    if errors:
        detail = "; ".join(f"{item.get('site', '?')}: {item.get('error', '')}"
                           for item in errors)
        return {"ok": False, "reason": f"会话续期失败: {detail}",
                "detail": {"errors": errors}}
    return {"ok": True, "reason": "会话就绪"}
