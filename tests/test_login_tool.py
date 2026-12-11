"""实时登录工具 scripts/login.py 验证(离线、不开浏览器)。

只测工具的诊断/选择逻辑(年龄格式化、status 的存活判定分支),真实重登走
core.login.ensure_session(活链路,已由 test_session_ensure 等覆盖)。

跑:python tests/test_login_tool.py
"""
from __future__ import annotations

import os
import sys
from types import SimpleNamespace

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import scripts.login as tool  # noqa: E402


def _fake_profile(mode="credential", ttl=None):
    login = SimpleNamespace(mode=mode, session_ttl_minutes=ttl, liveness_url="x", logged_in_selector=None)
    return SimpleNamespace(site="bpm", login=login, session_file="ws/.auth/bpm.json")


def main():
    print("实时登录工具验证:\n")

    assert tool._fmt_age(None) == "—"
    assert tool._fmt_age(120) == "2 分钟"
    assert tool._fmt_age(7200) == "2 小时"
    assert tool._fmt_age(2 * 86400) == "2 天"
    print("    ✓ 年龄格式化: 秒 → 分钟/小时/天")

    # status: 登录态存在但存活校验判失效 → 如实报失效,退出码 0(诊断成功)
    prof = _fake_profile(ttl=60)
    tool.load_profile = lambda s: prof
    tool.session_metadata = lambda p: {"exists": True, "valid_json": True,
                                       "cookies": 5, "origins": 1, "age_seconds": 15 * 86400}
    import core.login as cl
    cl._check_live = lambda profile, sf: False
    args = SimpleNamespace(site="bpm", session=None, check=True)
    rc = tool.cmd_status(args)
    assert rc == 0, rc
    print("    ✓ status: 登录态存在+存活校验失效 → 如实报失效(rc=0)")

    # status: 登录态文件不存在 → 提示需先 refresh
    tool.session_metadata = lambda p: {"exists": False}
    rc = tool.cmd_status(SimpleNamespace(site="bpm", session=None, check=False))
    assert rc == 0
    print("    ✓ status: 无登录态文件 → 提示先 refresh")

    # 找不到 profile → 退出码 3
    def _raise(_s):
        raise FileNotFoundError("no profile")
    tool.load_profile = _raise
    rc = tool.cmd_status(SimpleNamespace(site="nope", session=None, check=False))
    assert rc == 3
    print("    ✓ 找不到 profile → 退出码 3")

    print("\n全部通过 ✅  —— 实时登录工具诊断逻辑就位(真实重登复用 ensure_session)")


if __name__ == "__main__":
    main()
