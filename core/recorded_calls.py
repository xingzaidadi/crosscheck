"""已录制流量 → 用例实际调用过的接口(零业务、只读)。

目录约定与 fixture_draft 读的录制一致:<runs>/**/<用例键>/api_request.json。
用例键 = api_request.json 所在目录名,对应用例 source_key;多批次同键取并集。
产出 [{method, path}],按 (method, path) 排序去重;读不了的文件跳过,不拖垮调用方。
"""
from __future__ import annotations

from core.observability import observe_swallowed

import json
from pathlib import Path
from urllib.parse import urlparse


def load_recorded_calls(runs_dir) -> dict[str, list[dict]]:
    """runs 目录 -> {用例键: [{method, path}]}。无录制返回 {}。"""
    root = Path(runs_dir) if runs_dir else None
    if not root or not root.is_dir():
        return {}
    out: dict[str, dict[tuple[str, str], dict]] = {}
    for req_file in sorted(root.rglob("api_request.json")):
        try:
            req = json.loads(req_file.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001  单份录制坏了跳过
            observe_swallowed("recorded_calls.load_recorded_calls", exc)
            continue
        if not isinstance(req, dict) or not req.get("url"):
            continue
        method = str(req.get("method") or "GET").upper()
        path = urlparse(str(req["url"])).path or str(req["url"])
        out.setdefault(req_file.parent.name, {})[(method, path)] = {"method": method, "path": path}
    return {key: [calls[k] for k in sorted(calls)] for key, calls in sorted(out.items())}
