"""crosscheck 实时登录工具 —— 登录态的统一获取/刷新/诊断入口。

把 core.login 的能力(ensure_session / manual / credential / session_metadata)包成一个
可复用 CLI:任何站点的登录态过期,跑一条 refresh 就地重登并存回 .auth/<site>.json,
之后 probe / 审批 / 回放直接复用,不必手工开浏览器导 cookie。

登录态按站点隔离落在 <workspace>/.auth/<site>.json;多角色用 --session 指定各自的文件。

子命令:
  status  <site>              看登录态诊断(存在/ cookie 数 / 年龄 / 是否仍存活),不强制重登
  refresh <site>             确保可用登录态:已存活→复用;过期/失效→按 mode 重登并存回
  list                       列出当前 workspace 的全部 site profile

用法:
  python scripts/login.py status  bpm
  python scripts/login.py refresh bpm                 # 失效才重登(manual 开有头浏览器,可过 CAS/2FA)
  python scripts/login.py refresh bpm --force         # 强制重登(不管是否还存活)
  python scripts/login.py refresh ebuy --mode credential   # 临时用声明式自动登录(账密取 credentials.yaml)
  python scripts/login.py refresh bpm --session workspace/.auth/bpm-approver.json  # 多角色各存一份
  python scripts/login.py refresh bpm --no-check      # 跳过存活性校验(liveness_url 不可达时)

退出码:0 成功/登录态可用;2 登录失败或存活校验未过;3 用法/找不到 profile。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.login import (  # noqa: E402
    LoginError,
    ensure_session,
    login_manually,
    login_preflight,
    session_metadata,
)
from core.profile import load_profile, list_profiles  # noqa: E402
from core.config import site_credentials  # noqa: E402


def _fmt_age(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    seconds = int(seconds)
    if seconds < 3600:
        return f"{seconds // 60} 分钟"
    if seconds < 86400:
        return f"{seconds // 3600} 小时"
    return f"{seconds // 86400} 天"


def _resolve_session(site: str, session: str | None) -> str:
    if session:
        return session
    return load_profile(site).session_file


def cmd_status(args: argparse.Namespace) -> int:
    try:
        profile = load_profile(args.site)
    except FileNotFoundError as e:
        print(f"✗ {e}")
        return 3
    session_file = args.session or profile.session_file
    meta = session_metadata(session_file)
    print(f"站点 {profile.site}  (mode={profile.login.mode})")
    print(f"  登录态文件: {session_file}")
    if not meta.get("exists"):
        print("  状态: 不存在 —— 需先 refresh 登录")
        return 0
    if not meta.get("valid_json"):
        print("  状态: 文件损坏(非合法 JSON)—— 建议 refresh --force 重登")
        return 0
    print(f"  cookie 数: {meta.get('cookies')}  origins: {meta.get('origins')}")
    print(f"  年龄: {_fmt_age(meta.get('age_seconds'))}(距上次保存)")
    ttl = profile.login.session_ttl_minutes
    if ttl:
        expired = meta.get("age_seconds", 0) > int(ttl) * 60
        print(f"  TTL: {ttl} 分钟 → {'已超期' if expired else '未超期'}")
    if args.check:
        from core.login import _check_live
        live = _check_live(profile, session_file)
        print(f"  存活校验: {'仍登录 ✓' if live else '已失效 ✗(需 refresh)'}")
    else:
        print("  存活校验: 已跳过(加 --check 实访 liveness_url 验证)")
    return 0


def cmd_refresh(args: argparse.Namespace) -> int:
    try:
        profile = load_profile(args.site)
    except FileNotFoundError as e:
        print(f"✗ {e}")
        return 3
    if args.mode:
        profile.login.mode = args.mode   # 临时覆盖登录方式(不改 profile 文件)
    creds = site_credentials(profile.credential_site) if profile.login.mode == "credential" else None
    session_file = args.session or profile.session_file
    started = time.time()
    try:
        path = ensure_session(profile, creds, force=args.force,
                              check=args.check, session_file=session_file)
    except LoginError as e:
        print(f"✗ 登录失败: {e}")
        return 2
    meta = session_metadata(path)
    print(f"✓ 登录态就绪 → {path}")
    print(f"  cookie 数: {meta.get('cookies')}  耗时 {int(time.time() - started)}s")
    return 0


def _print_preflight(pre: dict) -> None:
    session = pre.get("session") or {}
    cred_site = pre.get("credential_site") or pre["site"]
    print(f"站点：{pre['site']}（mode={pre['mode']}，凭据取 sites.{cred_site}）")
    print(f"登录地址：{pre['login_url']}")
    print(f"登录态文件：{pre['session_file']}"
          + (f"（已存在，{int(session.get('age_seconds', 0) // 60)} 分钟前保存）"
             if session.get("exists") else "（不存在）"))
    print(f"凭据键：{', '.join(pre['credential_keys']) or '（无）'}")
    if pre["missing_credential_keys"]:
        print(f"缺少凭据：{', '.join(pre['missing_credential_keys'])}")
        for action in pre["remediation"]:
            print(f"  - {action}")
    else:
        print("凭据：齐全")


def cmd_connect(args: argparse.Namespace) -> int:
    """按 URL 自动识别站点:先体检,凭据齐全就自动登录,否则明确提示缺口/手动登录。"""
    from core.workspace import set_workspace

    if not args.url and not args.site:
        print("✗ 需要 --url 或 --site")
        return 3
    workspace_path = Path(args.workspace).resolve()
    workspace_path.mkdir(parents=True, exist_ok=True)
    set_workspace(workspace_path)
    try:
        if args.site:
            profile = load_profile(args.site)
        else:
            from scripts.ui_run import _profile_for_url
            profile = _profile_for_url(workspace_path, args.url)
            if profile is None:
                print(f"✗ 没有可用 profile 匹配 {args.url};请用 --site 指定")
                return 3
        creds = site_credentials(profile.credential_site) if profile.login.mode == "credential" else {}
        pre = login_preflight(profile, creds, session_file=args.session)
        if not args.json:
            _print_preflight(pre)
        if args.headed:
            session = login_manually(profile, args.session, timeout_seconds=args.timeout)
            result = {"status": "OK", "mode": "manual", "session": session, **pre}
        elif pre["missing_credential_keys"]:
            result = {"status": "AUTH_REQUIRED", **pre}
        else:
            session = ensure_session(profile, creds, force=args.force,
                                     check=args.check, session_file=args.session)
            result = {"status": "OK", "mode": "reused_or_refreshed", "session": session, **pre}
    except LoginError as e:
        result = {"status": "AUTH_REQUIRED", "reason": str(e)}
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(f"✗ 登录失败：{e}")
        return 2
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        mark = "✓" if result["status"] == "OK" else "✗"
        print(f"{mark} {result['status']}：登录态 {result.get('session') or result.get('session_file')}")
    return 0 if result["status"] == "OK" else 2


def cmd_list(_args: argparse.Namespace) -> int:
    profs = list_profiles()
    if not profs:
        print("(当前 workspace 没有 profile)")
        return 0
    print("可登录站点(profiles/*.yaml):")
    for name in profs:
        try:
            p = load_profile(name)
            meta = session_metadata(p.session_file)
            state = "无登录态" if not meta.get("exists") else f"登录态年龄 {_fmt_age(meta.get('age_seconds'))}"
            print(f"  - {name:<16} mode={p.login.mode:<11} {state}")
        except Exception as e:  # noqa: BLE001
            print(f"  - {name:<16} (读取失败: {e})")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="crosscheck 实时登录工具(登录态获取/刷新/诊断)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("status", help="看某站点登录态诊断")
    sp.add_argument("site")
    sp.add_argument("--session", help="指定登录态文件(多角色)")
    sp.add_argument("--check", action="store_true", help="实访 liveness_url 做存活校验")
    sp.set_defaults(func=cmd_status)

    rp = sub.add_parser("refresh", help="确保可用登录态(失效自动重登并存回)")
    rp.add_argument("site")
    rp.add_argument("--session", help="指定登录态文件(多角色)")
    rp.add_argument("--force", action="store_true", help="强制重登(不管是否仍存活)")
    rp.add_argument("--mode", choices=["manual", "credential"], help="临时覆盖登录方式")
    rp.add_argument("--no-check", dest="check", action="store_false", help="跳过登录后存活校验")
    rp.set_defaults(func=cmd_refresh, check=True)

    lp = sub.add_parser("list", help="列出可登录站点")
    lp.set_defaults(func=cmd_list)

    cp = sub.add_parser("connect", help="按 URL 体检并登录(一条命令)")
    cp.add_argument("--url")
    cp.add_argument("--site")
    cp.add_argument("--workspace", default="workspace")
    cp.add_argument("--session", help="指定登录态文件(多角色)")
    cp.add_argument("--headed", action="store_true", help="打开有头浏览器人工登录一次")
    cp.add_argument("--force", action="store_true", help="强制重登")
    cp.add_argument("--timeout", type=int, default=240, help="人工登录轮询秒数")
    cp.add_argument("--json", action="store_true")
    cp.add_argument("--no-check", dest="check", action="store_false", help="跳过登录后存活校验")
    cp.set_defaults(func=cmd_connect, check=True)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
