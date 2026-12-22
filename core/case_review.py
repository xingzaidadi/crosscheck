"""P1-6:用例人工复核(case-review)—— 接受/驳回并写回 approval。

accept → approval.status = human_verified,并写入 reviewer / approved_at /
content_hash(= core.case_v2.content_hash(case),与 suite_compiler 的就绪校验一致);
reject → approval.status = rejected(附 reviewer/rejected_at/note,不写 content_hash)。

零业务、确定性(时间戳除外)。
"""
from __future__ import annotations

import copy
import time
from pathlib import Path
from typing import Any, Iterable

import yaml

from core.case_v2 import content_hash

DECISIONS = ("accept", "reject")


def review_case(case: dict[str, Any], *, decision: str, reviewer: str = "",
                note: str = "") -> dict[str, Any]:
    """返回写回 approval 后的新用例(不改入参)。"""
    if decision not in DECISIONS:
        raise ValueError(f"unsupported decision: {decision!r} (expected {DECISIONS})")
    result = copy.deepcopy(case)
    approval = dict(result.get("approval") or {})
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    if decision == "accept":
        approval.update({
            "status": "human_verified",
            "reviewer": str(reviewer or ""),
            "approved_at": now,
            "content_hash": content_hash(result),
            "note": str(note or ""),
        })
    else:
        approval.update({
            "status": "rejected",
            "reviewer": str(reviewer or ""),
            "rejected_at": now,
            "note": str(note or ""),
        })
        approval.pop("content_hash", None)
    result["approval"] = approval
    return result


def _matches(case_id: str, stem: str, wanted: str) -> bool:
    return wanted == case_id or wanted == stem or case_id.endswith("/" + wanted)


def review_files(paths: Iterable[str | Path], *, accept: Iterable[str] = (),
                 reject: Iterable[str] = (), reviewer: str = "",
                 note: str = "") -> dict[str, Any]:
    """对一组用例 YAML 文件执行复核并写回;返回 accepted/rejected/unmatched 台账。"""
    accept_list = [str(item) for item in accept or [] if str(item).strip()]
    reject_list = [str(item) for item in reject or [] if str(item).strip()]
    accepted: list[str] = []
    rejected: list[str] = []
    matched: set[str] = set()
    rows: list[dict[str, Any]] = []
    total = 0
    for raw_path in paths:
        path = Path(raw_path)
        case = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(case, dict):
            continue
        total += 1
        case_id = str(case.get("case_id") or path.stem)
        stem = path.stem
        decision = ""
        if any(_matches(case_id, stem, wanted) for wanted in accept_list):
            decision = "accept"
        elif any(_matches(case_id, stem, wanted) for wanted in reject_list):
            decision = "reject"
        if not decision:
            rows.append({"case_id": case_id, "file": str(path),
                         "decision": "skipped",
                         "approval_status": (case.get("approval") or {}).get("status", "")})
            continue
        wanted_hits = [w for w in (accept_list if decision == "accept" else reject_list)
                       if _matches(case_id, stem, w)]
        matched.update(wanted_hits)
        updated = review_case(case, decision=decision, reviewer=reviewer, note=note)
        path.write_text(yaml.safe_dump(updated, allow_unicode=True, sort_keys=False),
                        encoding="utf-8")
        (accepted if decision == "accept" else rejected).append(case_id)
        rows.append({"case_id": case_id, "file": str(path), "decision": decision,
                     "approval_status": updated["approval"]["status"],
                     "content_hash": updated["approval"].get("content_hash", "")})
    unmatched = [wanted for wanted in [*accept_list, *reject_list] if wanted not in matched]
    return {"total": total, "accepted": accepted, "rejected": rejected,
            "unmatched": unmatched, "cases": rows}
