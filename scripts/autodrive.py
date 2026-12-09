"""autodrive 可运行入口：一条命令从「url + 自然语言用例」跑到诚实结论。

两档:
  --check-only（默认）  只做规划期编排(core.autodrive)：识别断言缺口、补候选断言、
                        输出诚实就绪度 JSON。离线、零浏览器、确定性可复现。
  --run                 先规划；仅当 readiness==READY 时才接 AgentRuntime 在真实浏览器里
                        自驱执行(步骤2 能力),把执行结果并入输出。非 READY 一律不跑，诚实报缺口。

红线:非 READY 绝不启动浏览器、绝不假跑；候选断言恒 candidate、不自动过闸；入参非法报 BLOCKED 不崩。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.autodrive import autodrive  # noqa: E402
from core.autodrive_batch import autodrive_batch  # noqa: E402
from core.agent_test_intake import AgentTestRequest, build_agent_plan  # noqa: E402
from core.write_policy import validate_write_cli  # noqa: E402


def _emit(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def main() -> int:
    parser = argparse.ArgumentParser(description="autodrive：url+用例 → 断言缺口/候选断言/诚实就绪度（可选真跑）")
    parser.add_argument("--url")
    parser.add_argument("--instruction")
    parser.add_argument("--batch", help="批量模式：一个 JSON 文件，内容为 [{url,instruction,id?}, ...]")
    parser.add_argument("--role", default="default")
    parser.add_argument("--risk-policy", choices=("read_only", "authorized_write"), default="read_only")
    parser.add_argument("--allow-write", action="store_true",
                        help="放开写动作；需同时给 --risk-policy authorized_write 与 --write-scope")
    parser.add_argument("--write-scope",
                        help="写测试范围（环境/数据标记/允许动作/清理策略）")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check-only", action="store_true", default=True,
                      help="只规划不跑浏览器（默认）")
    mode.add_argument("--run", action="store_true",
                      help="READY 时才接 AgentRuntime 在真实浏览器自驱执行")
    parser.add_argument("--max-steps", type=int, default=20)
    parser.add_argument("--evidence-dir", default="")
    parser.add_argument("--session", default="",
                        help="真跑时注入 Playwright storage_state 登录态 JSON（只读验证用）")
    args = parser.parse_args()
    write_error = validate_write_cli(args.risk_policy, args.allow_write, args.write_scope)
    if write_error:
        parser.error(write_error)

    # 批量模式：吃一个 JSON 清单，逐条 autodrive，输出聚合就绪度总表（离线、不跑浏览器）。
    if args.batch:
        with open(args.batch, encoding="utf-8") as fh:
            items = json.load(fh)
        if not isinstance(items, list):
            _emit({"error": "--batch 文件内容必须是 JSON 数组 [{url,instruction}, ...]"})
            return 2
        _emit(autodrive_batch(items).to_dict())
        return 0

    # 单条模式必须带 url/instruction 参数本身；但允许空字符串,交给 autodrive 诚实判 BLOCKED
    # (不在此处 parser.error,否则测试 test_cli_invalid_url_blocks_nonzero_or_blocked 拿不到 JSON)。
    if args.url is None or args.instruction is None:
        parser.error("单条模式必须同时给 --url 与 --instruction（或改用 --batch）")

    request = AgentTestRequest(url=args.url, instruction=args.instruction,
                               role=args.role, risk_policy=args.risk_policy,
                               allow_write=args.allow_write,
                               write_scope=args.write_scope or "")
    report = autodrive(request)
    payload = report.to_dict()

    # --run 且就绪:接步骤2 的浏览器自驱真跑;否则诚实停在规划,不启动浏览器。
    if args.run and report.readiness == "READY":
        try:
            from playwright.sync_api import sync_playwright
        except Exception as exc:  # pragma: no cover - 环境无 playwright
            payload["execution"] = {"status": "SKIPPED",
                                    "reason": f"playwright 不可用，无法真跑：{exc}"}
            _emit(payload)
            return 0
        from core.ui_agent.runtime import AgentRuntime
        plan = build_agent_plan(request)
        evidence_dir = args.evidence_dir or str(ROOT / "_autodrive_evidence")
        storage_state = args.session or None
        from core.browser_session import SessionOptions, open_session
        with open_session(SessionOptions(headless=True, storage_state=storage_state)) as session:
            result = AgentRuntime(policy=request.risk_policy, allow_write=request.allow_write,
                                  write_scope=request.write_scope,
                                  max_steps=args.max_steps).run(session.page, plan, evidence_dir)
        payload["execution"] = {"status": result.status, "error": result.error,
                                "actions": len(result.actions),
                                "planner_decisions": len(result.planner_decisions)}
    elif args.run:
        payload["execution"] = {"status": "NOT_RUN",
                                "reason": f"readiness={report.readiness}，非 READY 不启动浏览器（诚实不假跑）"}

    _emit(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
