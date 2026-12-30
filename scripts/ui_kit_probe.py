"""ui_kit 探测(通用、只读):用已登录会话打开页面,统计 DOM class 前缀 → 推断 UI 组件库。

用法:
    python scripts/ui_kit_probe.py --url <页面 URL> [--session <storage_state 路径>] [--out report.json]

- 只读页面 DOM,不填表、不点按钮;--session 仅作为 storage_state 路径传给浏览器,不读其内容;
- 复用 core.bootstrap.detect_ui_kit(class_names) 的前缀直方图(与 onboarding 同一口径);
- 输出 JSON: {"url", "final_url", "ui_kit": {"kit", "confidence", "top"}}。
退出码:0=成功;2=页面打不开/参数不合法。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.bootstrap import detect_ui_kit  # noqa: E402

_CLASSES_JS = (
    "() => Array.from(document.querySelectorAll('[class]')).slice(0, 4000)"
    ".map(e => e.getAttribute('class'))"
)


def collect_classes(url: str, *, session_file: str | None = None) -> tuple[str, list[str]]:
    """只读打开页面,取最终 URL 与所有元素的 class 串(最多 4000 个)。"""
    from core.browser_session import SessionOptions, open_session
    from core.wait_policy import WAIT, pause

    options = SessionOptions(headless=True, storage_state=session_file or None)
    with open_session(options) as session:
        page = session.page
        # 与仓库既有重型 SPA 导航口径一致:先等 networkidle,超时退回 domcontentloaded
        try:
            page.goto(url, wait_until="networkidle", timeout=30000)
        except Exception:  # noqa: BLE001 长轮询页面 networkidle 可能不收敛,退回 DOM 就绪
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
        pause(page, WAIT.page_boot)
        final_url = page.url
        classes = page.evaluate(_CLASSES_JS)
    return final_url, list(classes or [])


def probe_ui_kit(url: str, *, session_file: str | None = None, collect_fn=None) -> dict:
    """探测单个页面的 UI 组件库;collect_fn 可注入便于测试。"""
    collect = collect_fn or collect_classes
    final_url, classes = collect(url, session_file=session_file)
    return {"url": url, "final_url": final_url, "ui_kit": detect_ui_kit(list(classes or []))}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="ui_kit 探测:用会话打开页面,按 class 前缀推断 UI 组件库")
    parser.add_argument("--url", required=True, help="目标页面 URL")
    parser.add_argument("--session", default="", help="storage_state 文件路径(只传路径,不读内容)")
    parser.add_argument("--out", default="", help="把 JSON 结果写到文件")
    args = parser.parse_args(argv)
    try:
        result = probe_ui_kit(args.url, session_file=args.session or None)
    except Exception as exc:  # noqa: BLE001 页面打不开/探测失败 → 明确报错
        print(f"ERROR: ui_kit 探测失败: {str(exc)[:200]}", file=sys.stderr)
        return 2
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
