"""人工确认回填:让 manual 预期有可追溯证据,而不是长期悬空。

确认文件是人工对某条原文预期的判定。框架只做匹配与记录:

- 确认 PASS 计入人工证据,**不让机器判定变绿**;
- 确认 FAIL 是真实反证,业务结论直接失败;
- 找不到确认的 manual 预期继续留在未覆盖清单里,不静默消失。
"""
from __future__ import annotations

import re
from pathlib import Path

_WS = re.compile(r"\s+")
_STATUS = {
    "PASS": "PASSED", "PASSED": "PASSED", "OK": "PASSED", "通过": "PASSED",
    "FAIL": "FAILED", "FAILED": "FAILED", "FAILURE": "FAILED", "不通过": "FAILED",
}
WILDCARD = "*"


def _key(text) -> str:
    return _WS.sub(" ", str(text or "")).strip()


def load_confirmations(path) -> dict[str, dict[str, dict]]:
    """读确认文件 → {case_id: {归一化预期文本: 确认记录}}。

    支持两种顶层形状:``confirmations: [...]`` 或直接一个列表。无效条目跳过,
    不因个别手写错误让整次运行失败。
    """
    if not path:
        return {}
    file_path = Path(path)
    if not file_path.is_file():
        return {}
    try:
        import yaml
        data = yaml.safe_load(file_path.read_text(encoding="utf-8")) or {}
    except (OSError, ValueError, ImportError):
        return {}
    items = data.get("confirmations") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return {}
    loaded: dict[str, dict[str, dict]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        case_id = str(item.get("case_id") or "").strip()
        line = _key(item.get("line"))
        status = _STATUS.get(str(item.get("verdict") or "").strip().upper())
        if not case_id or not line or not status:
            continue
        loaded.setdefault(case_id, {})[line] = {
            "status": status,
            "note": str(item.get("note") or ""),
            "by": str(item.get("by") or ""),
            "at": str(item.get("at") or ""),
        }
    return loaded


def _lookup(confirmations: dict, case_id: str, line: str) -> dict | None:
    for key in (str(case_id or ""), WILDCARD):
        entry = (confirmations.get(key) or {}).get(_key(line))
        if entry:
            return entry
    return None


def resolve_manual(ledger: dict, case_id: str, confirmations: dict | None) -> dict:
    """把台账里的 manual 行与人工确认对上;只承认 manual 行。"""
    confirmations = confirmations or {}
    rows: list[dict] = []
    confirmed = failed = 0
    for row in (ledger or {}).get("rows") or []:
        if str(row.get("status") or "") != "manual":
            continue
        line = str(row.get("line") or "")
        entry = _lookup(confirmations, case_id, line)
        status = str((entry or {}).get("status") or "UNCONFIRMED")
        if status == "PASSED":
            confirmed += 1
        elif status == "FAILED":
            failed += 1
        rows.append({"line": line, "status": status,
                     "note": str((entry or {}).get("note") or ""),
                     "by": str((entry or {}).get("by") or ""),
                     "at": str((entry or {}).get("at") or "")})
    unknown = sum(1 for row in rows if row["status"] == "UNCONFIRMED")
    return {"expected": len(rows), "confirmed": confirmed, "failed": failed,
            "unknown": unknown, "rows": rows}
