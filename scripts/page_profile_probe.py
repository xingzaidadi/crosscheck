"""crosscheck page-profile-probe:只读探测一个页面 → PageProfile 草稿(Phase 0 环境探测)。

用法:
  # 用已保存的登录态打开页面(只读:不点击写操作、不填表),抓页面事实 → 草稿 YAML
  python scripts/page_profile_probe.py --site migou-demand \
      --url https://migou.test.mioffice.cn/purchase/demand/management \
      --session workspace/.auth/migou.json \
      --out-json workspace/reports/migou-probe/demand.json \
      --out-profile workspace/profiles/migou-demand.page.yaml \
      [--screenshot path.png] [--wait-ms 3500] [--json]
  # 离线重放:已有 facts JSON → 重新生成草稿(不开浏览器)
  python scripts/page_profile_probe.py --site migou-demand --facts-json facts.json \
      --out-profile workspace/profiles/migou-demand.page.yaml

只记录 xhr/fetch 的 method + path + status,不记 query / cookie / header。
退出码:0 成功;2 输入错误 / 探测失败。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.discovery.profile_probe import build_profile_draft, probe_page_facts  # noqa: E402
from core.profile_draft import write_draft  # noqa: E402


def _origin(url: str) -> str:
    try:
        parsed = urlparse(str(url or ""))
    except ValueError:
        return ""
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return ""


def _counts(facts: dict, draft: dict) -> dict:
    return {
        "tabs": len(draft.get("tabs") or []),
        "columns": len(draft.get("columns") or []),
        "buttons": len(facts.get("buttons") or []),
        "row_actions": len(draft.get("row_actions") or []),
        "known_texts": len(draft.get("known_texts") or []),
        "api_calls": len(draft.get("api_calls") or []),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="crosscheck page-profile-probe",
                                     description="只读探测页面事实 → PageProfile 草稿")
    parser.add_argument("--site", required=True, help="草稿的 site 名(如 migou-demand)")
    parser.add_argument("--url", default=None, help="要探测的页面 URL(只读打开)")
    parser.add_argument("--facts-json", dest="facts_json", default=None,
                        help="已有页面事实 JSON(离线重放,不开浏览器)")
    parser.add_argument("--session", default=None, help="已保存的登录态 storage_state JSON")
    parser.add_argument("--out-json", dest="out_json", default=None,
                        help="页面事实(探测证据)输出 JSON 路径")
    parser.add_argument("--out-profile", dest="out_profile", default=None,
                        help="PageProfile 草稿输出 YAML 路径")
    parser.add_argument("--screenshot", default=None, help="可选:页面截图输出 PNG 路径")
    parser.add_argument("--wait-ms", dest="wait_ms", type=int, default=3500,
                        help="页面加载后额外等待毫秒(默认 3500)")
    parser.add_argument("--base-url", dest="base_url", default=None,
                        help="覆盖草稿 base_url(默认取页面 URL 的 origin)")
    parser.add_argument("--json", action="store_true", help="只向 stdout 输出 JSON")
    args = parser.parse_args(argv)

    if bool(args.url) == bool(args.facts_json):
        print("需要且只能给 --url 或 --facts-json 其中之一", file=sys.stderr)
        return 2
    try:
        if args.facts_json:
            facts_path = Path(args.facts_json)
            if not facts_path.exists():
                raise FileNotFoundError(f"页面事实文件不存在: {facts_path}")
            facts = json.loads(facts_path.read_text(encoding="utf-8"))
            if not isinstance(facts, dict):
                raise ValueError(f"页面事实必须是 JSON 对象: {facts_path}")
            facts.setdefault("source", "facts-json")
        else:
            if args.screenshot:
                Path(args.screenshot).parent.mkdir(parents=True, exist_ok=True)
            facts = probe_page_facts(args.url, session_file=args.session, wait_ms=args.wait_ms,
                                     screenshot=args.screenshot)
        base_url = args.base_url or _origin(str(facts.get("url") or args.url or ""))
        draft = build_profile_draft(facts, site=args.site, base_url=base_url)
        if args.out_json:
            out_json = Path(args.out_json)
            out_json.parent.mkdir(parents=True, exist_ok=True)
            out_json.write_text(json.dumps(facts, ensure_ascii=False, indent=2), encoding="utf-8")
        if args.out_profile:
            write_draft(draft, args.out_profile)
        result = {"site": args.site, "base_url": base_url,
                  "profile": str(args.out_profile or ""), "facts": str(args.out_json or ""),
                  "counts": _counts(facts, draft), "draft": True}
    except Exception as exc:  # noqa: BLE001
        print(f"page-profile-probe 失败: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"PageProfile 草稿: {result['profile']}（site={args.site}）")
        print(f"  探测到 tabs={result['counts']['tabs']} columns={result['counts']['columns']} "
              f"buttons={result['counts']['buttons']} row_actions={result['counts']['row_actions']} "
              f"api_calls={result['counts']['api_calls']}")
        print("  草稿带 draft: true,fixtures/data_hooks/data_keywords 需人工补齐后再生成用例")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
