"""统一的浏览器会话入口:launch / context / page / 关停只在这里定义一次。

迁移前每个 UI 入口各自写 sync_playwright() + chromium.launch() + new_context(),
headless、storage_state、录屏、viewport 参数靠复制粘贴保持一致,关停顺序各写各的。
这里收敛成两个上下文管理器:

* ``open_browser(headless)`` —— 只需要浏览器句柄(一个浏览器跑多个 context/页);
* ``open_session(options)`` —— 单 context 的常规场景,page 首次访问时才创建,
  便于调用方在开页前挂 tracing / 事件监听。

每个会话独立起停 sync_playwright:同一线程里两个常驻 Sync 驱动会互斥报错
("Playwright Sync API inside the asyncio loop"),所以不做全局单例。
"""
from __future__ import annotations

from core.observability import observe_swallowed

from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Iterator


@dataclass(frozen=True)
class SessionOptions:
    """开一个浏览器会话需要的全部参数;None/空表示不设置。"""

    headless: bool = True
    # 浏览器内核:默认 Chromium。Firefox/WebKit 是可选适配器(需 `playwright install
    # firefox/webkit`),只保证 API 通道一致,不承诺页面行为逐像素等价。
    browser: str = "chromium"
    storage_state: str | None = None
    viewport: dict | None = None
    record_video_dir: str | None = None
    record_video_size: dict | None = None
    # 其余原生 context 参数(如 locale / user_agent / extra_http_headers)直接透传
    extra_context: dict = field(default_factory=dict)

    def context_kwargs(self) -> dict[str, Any]:
        kwargs: dict[str, Any] = dict(self.extra_context)
        if self.storage_state:
            kwargs["storage_state"] = self.storage_state
        if self.viewport:
            kwargs["viewport"] = self.viewport
        if self.record_video_dir:
            kwargs["record_video_dir"] = self.record_video_dir
            if self.record_video_size:
                kwargs["record_video_size"] = self.record_video_size
        return kwargs


class BrowserSession:
    """一次 browser + 一个 context;page 懒创建,关闭由入口统一负责。"""

    def __init__(self, playwright: Any, browser: Any, context: Any):
        self.playwright = playwright
        self.browser = browser
        self.context = context
        self._page = None

    @property
    def page(self):
        if self._page is None:
            self._page = self.context.new_page()
        return self._page

    def new_page(self):
        return self.context.new_page()


def _close_safely(target: Any) -> None:
    try:
        target.close()
    except Exception as exc:  # noqa: BLE001  关停失败不掩盖主流程异常
        observe_swallowed("browser_session._close_safely", exc)


BROWSERS = ("chromium", "firefox", "webkit")


def browser_type(playwright: Any, name: str = "chromium") -> Any:
    """按名字取 Playwright 浏览器驱动;默认 Chromium,未知名字给出可执行的报错。"""
    key = str(name or "chromium").strip().lower()
    if key not in BROWSERS:
        raise ValueError(f"不支持的浏览器: {name!r}(可选 {'/'.join(BROWSERS)})")
    return getattr(playwright, key)


@contextmanager
def open_browser(*, headless: bool = True, browser: str = "chromium") -> Iterator[Any]:
    """起停一个浏览器(默认 Chromium);context/page 由调用方自行管理。"""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        launched = browser_type(playwright, browser).launch(headless=headless)
        try:
            yield launched
        finally:
            _close_safely(launched)


@contextmanager
def open_session(options: SessionOptions | None = None) -> Iterator[BrowserSession]:
    """起停一个 browser + context;退出时统一关停(视频/追踪在此落盘)。"""
    options = options or SessionOptions()
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        browser = browser_type(playwright, options.browser).launch(headless=options.headless)
        context = browser.new_context(**options.context_kwargs())
        session = BrowserSession(playwright, browser, context)
        try:
            yield session
        finally:
            _close_safely(context)
            _close_safely(browser)
