"""
浏览器会话入口:core/browser_session 的参数映射与真实起停。

不变量:
* SessionOptions 只在有值时给 context 传参(空 None 不覆盖默认);
* open_session 每次独立起停 sync Playwright(同线程不并存两个驱动);
* page 懒创建且只创建一次;new_page 每次都开新页;退出后浏览器已关。

跑:python tests/test_browser_session.py(需本地已装 Playwright Chromium)
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.browser_session import SessionOptions, open_browser, open_session  # noqa: E402


def test_context_kwargs_only_include_provided_values():
    assert SessionOptions().context_kwargs() == {}
    kwargs = SessionOptions(
        storage_state="state.json", viewport={"width": 800, "height": 600},
        record_video_dir="video", extra_context={"locale": "zh-CN"},
    ).context_kwargs()
    assert kwargs == {"locale": "zh-CN", "storage_state": "state.json",
                      "viewport": {"width": 800, "height": 600}, "record_video_dir": "video"}
    # 录屏但没给尺寸:只传目录,不传 None
    only_dir = SessionOptions(record_video_dir="video").context_kwargs()
    assert only_dir == {"record_video_dir": "video"}


def test_open_session_lazy_page_and_close(tmp_path: Path):
    with open_session(SessionOptions(headless=True)) as session:
        first = session.page
        assert session.page is first, "page 必须懒创建且复用"
        first.set_content("<p>会话内页面</p>")
        assert first.locator("p").inner_text() == "会话内页面"
        second = session.new_page()
        assert second is not first
        second.close()
        browser = session.browser
    assert not browser.is_connected()


def test_open_session_honours_viewport_and_video(tmp_path: Path):
    options = SessionOptions(headless=True, viewport={"width": 640, "height": 480},
                             record_video_dir=str(tmp_path), record_video_size={"width": 320, "height": 240})
    with open_session(options) as session:
        assert session.page.viewport_size == {"width": 640, "height": 480}
        session.page.set_content("<p>录屏</p>")
        session.page.wait_for_timeout(50)
    assert list(tmp_path.glob("*.webm")) or list(tmp_path.glob("**/*.webm")), "退出时视频应已落盘"


def test_open_browser_yields_usable_browser():
    with open_browser(headless=True) as browser:
        context = browser.new_context()
        page = context.new_page()
        page.set_content("<p>独立浏览器</p>")
        assert page.locator("p").inner_text() == "独立浏览器"
        assert browser.is_connected()
        context.close()
    assert not browser.is_connected()


def test_browser_selection_default_and_invalid():
    from core.browser_session import BROWSERS, browser_type

    class FakePlaywright:
        chromium = "c"
        firefox = "f"
        webkit = "w"

    assert BROWSERS == ("chromium", "firefox", "webkit")
    assert SessionOptions().browser == "chromium"
    assert browser_type(FakePlaywright()) == "c"
    assert browser_type(FakePlaywright(), "Firefox") == "f"
    assert browser_type(FakePlaywright(), "webkit") == "w"
    try:
        browser_type(FakePlaywright(), "opera")
    except ValueError as exc:
        assert "opera" in str(exc)
    else:
        raise AssertionError("未知浏览器必须报 ValueError")


def main():
    tests = [value for name, value in sorted(globals().items())
             if name.startswith("test_") and callable(value)]
    with tempfile.TemporaryDirectory() as tmp:
        for test in tests:
            if "tmp_path" in test.__code__.co_varnames[:test.__code__.co_argcount]:
                directory = Path(tmp) / test.__name__
                directory.mkdir()
                test(directory)
            else:
                test()
            print(f"    ✓ {test.__name__}")
    print(f"\n全部通过 ✅  —— browser_session {len(tests)} 组")


if __name__ == "__main__":
    main()
