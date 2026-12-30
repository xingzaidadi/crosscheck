"""多角色真机切换 CLI（通用、零业务）：

    python scripts/role_switch.py --site <site> --role <角色>=<模拟账号> [--role ...] [--dry-run]

  --dry-run 只打印切换计划（角色 → 模拟账号 → 会话文件），不登录；
  非 dry-run 时逐角色 ensure_session（credential 模式 + act_as，headless）并写
  workspace/accounts/<site>.yaml（roles: {角色: 会话文件}，供 rolemap/执行选账号）。
  基础会话 <auth>/<site>.json 从不被改动 —— 切回原账号即继续用基础会话。

退出码：0=全部角色就绪（或 dry-run 成功）；2=参数/账号不合法或 profile 不存在；
4=有角色登录失败（不写 accounts 文件）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.bootstrap import write_accounts  # noqa: E402
from core.profile import load_profile  # noqa: E402
from core.role_sessions import actor_session_path, ensure_role_sessions, parse_role_actors  # noqa: E402


def _plan(site: str, role_actors: dict[str, str]) -> list[dict]:
    rows = []
    for role, actor in role_actors.items():
        session = str(actor_session_path(site, actor))
        rows.append({"role": role, "act_as": actor, "session": session, "ok": False, "error": ""})
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="多角色真机切换：act_as 角色会话注册")
    parser.add_argument("--site", required=True)
    parser.add_argument("--role", action="append", default=[], help="角色=模拟账号，可重复")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    try:
        role_actors = parse_role_actors(args.role)
        plan = _plan(args.site, role_actors)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if args.dry_run:
        print(json.dumps({"dry_run": True, "site": args.site, "plan": plan},
                         ensure_ascii=False, indent=2))
        return 0

    try:
        profile = load_profile(args.site)
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: 无法加载 profile {args.site!r}: {str(exc)[:200]}", file=sys.stderr)
        return 2

    result = ensure_role_sessions(profile, role_actors)
    result["dry_run"] = False
    result["accounts_written"] = False
    if result["ok"]:
        accounts_path = write_accounts(args.site, {row["role"]: row["session"]
                                                   for row in result["roles"]})
        result["accounts_written"] = True
        result["accounts_file"] = str(accounts_path)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    for row in result["roles"]:
        if not row["ok"]:
            print(f"ERROR: 角色 {row['role']}(act_as={row['act_as']}) 失败: {row['error']}")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 4


if __name__ == "__main__":
    raise SystemExit(main())
