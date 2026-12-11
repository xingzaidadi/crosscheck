"""UI 录制回放 MVP(P0-1)入口:录制一次业务流程 → recorded 资产 → 语义定位链回放。

三种模式(与 ui_run.py 并列,不复用它的用例编译):
  --record               有头浏览器人工走一遍,捕获 click/fill/select/check → 存资产
  --events-file <json>   离线把已捕获的原始交互事件蒸馏成动作序列(CI 可用)
  --replay               读取录制资产,按「角色+名称 → label → placeholder → 文本 → CSS」
                         定位链回放,不依赖用例散文

录制资产是 schema_version=1 的可读 JSON,可 diff、可 review;含写操作(保存/删除等)
的资产回放必须显式 --allow-write,与 ui_run 的写保护纪律一致。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.browser_session import SessionOptions, open_session  # noqa: E402
from core.ui_actions import replay  # noqa: E402
from core.ui_record import (  # noqa: E402
    events_to_recorded_steps,
    load_recorded,
    record_raw,
    save_recorded,
)
from core.workspace import set_workspace  # noqa: E402
from core.write_policy import validate_write_policy  # noqa: E402


def _write_guard(artifact: dict, allow_write: bool, write_scope: str | None) -> dict | None:
    """含写资产的回放守卫:--allow-write + 非生产 --write-scope 缺一不可。

    返回 None 表示放行;否则返回可直接输出的 BLOCKED 说明。
    """
    if not artifact.get("write_risk"):
        return None
    if not allow_write:
        return {"status": "BLOCKED",
                "reason": "录制资产含写操作，需要显式 --allow-write"}
    errors = validate_write_policy(write_scope)
    if errors:
        return {"status": "BLOCKED",
                "reason": "写作用域缺失、不完整或指向生产环境，写操作已拦截",
                "errors": errors}
    return None


def _recorded_dir(workspace: Path, out: str) -> Path:
    return Path(out).resolve() if out else workspace / "knowledge_base" / "recorded"


def _asset_path(args, workspace: Path) -> Path:
    if args.asset:
        return Path(args.asset).resolve()
    return _recorded_dir(workspace, args.out) / f"{args.feature}.json"


def _session_state(args) -> str | None:
    if args.session and Path(args.session).is_file():
        return str(Path(args.session).resolve())
    return None


def _save(args, workspace: Path, steps: list[dict], page_url: str) -> Path:
    return save_recorded(args.feature, steps, page_url=page_url,
                         output_dir=_recorded_dir(workspace, args.out),
                         write_risk=args.write_risk)


def main() -> int:
    parser = argparse.ArgumentParser(description="UI 录制回放 MVP：record / distill / replay")
    parser.add_argument("--url", default="", help="目标页面 URL（record / replay 使用）")
    parser.add_argument("--feature", default="ui_flow", help="录制资产名（feature.json）")
    parser.add_argument("--workspace", default="workspace")
    parser.add_argument("--session", help="Playwright storage_state 路径（登录态）")
    parser.add_argument("--out", help="资产输出目录，默认 <workspace>/knowledge_base/recorded")
    parser.add_argument("--asset", help="回放时读取的资产路径，默认按 feature 推导")
    parser.add_argument("--events-file", help="离线蒸馏的原始事件 JSON 文件")
    parser.add_argument("--wait-ms", type=int, default=60000, help="非交互录制等待时长")
    parser.add_argument("--headed", action="store_true", help="回放时显示浏览器窗口")
    parser.add_argument("--write-risk", action="store_true", help="标记该录制包含写操作")
    parser.add_argument("--allow-write", action="store_true", help="允许回放含写操作的录制资产")
    parser.add_argument("--write-scope",
                        help="含写资产回放必须声明:environment=非生产环境; marker=测试数据标记; "
                             "actions=允许动作; cleanup=清理策略")
    parser.add_argument("--replay", action="store_true", help="回放录制资产")
    parser.add_argument("--record", action="store_true", help="有头浏览器交互式录制")
    args = parser.parse_args()

    workspace = Path(args.workspace).resolve()
    set_workspace(workspace)

    if args.replay:
        path = _asset_path(args, workspace)
        try:
            artifact = load_recorded(path)
        except (OSError, ValueError) as exc:
            print(json.dumps({"status": "NEEDS_INPUT", "reason": str(exc), "asset": str(path)},
                             ensure_ascii=False, indent=2))
            return 1
        guard = _write_guard(artifact, args.allow_write, args.write_scope)
        if guard is not None:
            guard["asset"] = str(path)
            print(json.dumps(guard, ensure_ascii=False, indent=2))
            return 1
        target_url = artifact.get("page_url") or args.url
        if not target_url:
            print(json.dumps({"status": "NEEDS_INPUT", "reason": "资产未记录 page_url，且未提供 --url"},
                             ensure_ascii=False, indent=2))
            return 1
        started = time.time()
        with open_session(SessionOptions(headless=not args.headed,
                                         storage_state=_session_state(args))) as session:
            page = session.page
            page.goto(target_url, wait_until="domcontentloaded", timeout=20000)
            results = replay(page, artifact.get("steps") or [])
            final_url = page.url
        ok = bool(results) and all(row.get("ok") for row in results)
        print(json.dumps({
            "status": "PASS" if ok else "FAIL",
            "asset": str(path), "feature": artifact.get("feature"), "url": target_url,
            "final_url": final_url, "steps": len(results),
            "failed": [row for row in results if not row.get("ok")],
            "duration_s": round(time.time() - started, 3),
        }, ensure_ascii=False, indent=2))
        return 0 if ok else 1

    if args.record:
        if not args.url:
            parser.error("--record 需要 --url")
        events = record_raw(args.url, session_file=_session_state(args),
                            wait_ms=args.wait_ms, headed=True)
        steps = events_to_recorded_steps(events)
        path = _save(args, workspace, steps, args.url)
        print(json.dumps({"status": "SAVED", "mode": "record", "asset": str(path),
                          "feature": args.feature, "events": len(events), "steps": len(steps),
                          "write_risk": args.write_risk}, ensure_ascii=False, indent=2))
        return 0

    if args.events_file:
        raw = json.loads(Path(args.events_file).read_text(encoding="utf-8"))
        events = raw.get("events") if isinstance(raw, dict) else raw
        steps = events_to_recorded_steps(events or [])
        path = _save(args, workspace, steps, args.url)
        print(json.dumps({"status": "SAVED", "mode": "distill", "asset": str(path),
                          "feature": args.feature, "events": len(events or []),
                          "steps": len(steps), "write_risk": args.write_risk},
                         ensure_ascii=False, indent=2))
        return 0

    parser.error("需要 --record / --replay / --events-file 三者之一")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
