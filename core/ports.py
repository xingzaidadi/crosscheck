"""跨层端口协议。

core 只依赖"能查/能写"的数据库端口和"能操作页面"的页面端口,不直接依赖
``db.client.DbClient`` 或 Playwright 的具体类。这样:
  - 单测可以传任意满足协议的替身(已有多处这么用);
  - 换库/换浏览器实现不动 core;
  - 静态检查可要求 core 顶层不 import db.* / playwright。

注意:这里只声明 core 实际用到的方法,不要摊大饼。
"""
from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class DbPort(Protocol):
    """只读查询 + 受控写(造数/清理)。"""

    def query(self, sql: str, params: dict | None = None) -> list[dict]: ...

    def execute_write(self, sql: str, params: dict | None = None) -> int: ...


@runtime_checkable
class PagePort(Protocol):
    """Playwright page 的最小可用面(步骤执行/探针依赖的部分)。"""

    url: str

    def goto(self, url: str, **kwargs: Any) -> Any: ...

    def fill(self, selector: str, value: str, **kwargs: Any) -> Any: ...

    def click(self, selector: str, **kwargs: Any) -> Any: ...

    def select_option(self, selector: str, **kwargs: Any) -> Any: ...

    def press(self, selector: str, key: str, **kwargs: Any) -> Any: ...

    def wait_for_selector(self, selector: str, **kwargs: Any) -> Any: ...

    def wait_for_timeout(self, timeout: int) -> Any: ...

    def locator(self, selector: str) -> Any: ...

    def inner_text(self, **kwargs: Any) -> str: ...
