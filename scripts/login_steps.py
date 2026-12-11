"""Draft ``login.steps`` from a live login page (read-only, no credentials).

Usage:
  python scripts/login_steps.py --url https://app.test/login --out login-draft.yaml

The tool only reads the DOM. It never types credentials, never submits a
login, and never bypasses MFA/CAPTCHA. The draft contains selectors plus
credential *key names*; review it before merging into a profile.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.login_steps import (  # noqa: E402
    build_login_draft,
    inventory_from_page,
    render_profile_login_yaml,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="从登录页 DOM 生成 login.steps 草稿（不含凭据）")
    parser.add_argument("--url", required=True, help="登录页 URL；会被重定向到统一认证页也支持")
    parser.add_argument("--workspace", default="workspace")
    parser.add_argument("--site", default="", help="草稿对应的站点名，仅用于标注")
    parser.add_argument("--liveness-url", default="", help="登录成功后的业务页 URL，用于 profile.liveness_url")
    parser.add_argument("--out", default="", help="输出文件（.yaml/.yml 或 .json）；缺省打印到 stdout")
    parser.add_argument("--wait-ms", type=int, default=4000, help="页面加载后等待渲染的毫秒数")
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出完整草稿（含诊断）")
    args = parser.parse_args()

    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=not args.headed)
        context = browser.new_context()
        page = context.new_page()
        try:
            page.goto(args.url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(max(0, args.wait_ms))
            inventory = inventory_from_page(page)
            draft = build_login_draft(
                page.url or args.url, inventory, site=args.site,
                liveness_url=args.liveness_url)
        finally:
            context.close()
            browser.close()

    if args.json:
        text = json.dumps(draft, ensure_ascii=False, indent=2)
        suffix = ".json"
    else:
        text = render_profile_login_yaml(draft, site=args.site)
        suffix = ".yaml"
    if args.out:
        out = Path(args.out)
        if out.suffix.lower() == ".json" and suffix != ".json":
            text = json.dumps(draft, ensure_ascii=False, indent=2)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8")
        print(f"draft written: {out}")
        for warning in draft.get("warnings") or []:
            print(f"warning: {warning}")
        print(f"complete: {draft.get('complete')}  review_required: true")
    else:
        print(text)
    return 0 if draft.get("complete") else 2


if __name__ == "__main__":
    raise SystemExit(main())
