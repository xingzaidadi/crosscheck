"""
站点发现(core/sitemap.discover)的真实浏览器分支:同站目录 / 登录墙 / 空目录 / SPA 无 href 导航。

离线本地 HTTP 服务承载:根页 → 链接页(带 XHR 与表头/表单) → 目录;
根页 302 到另一端口 = 登录墙(AUTH_REQUIRED);无链接 = EMPTY;
无 href 的菜单项靠点击后 URL 变化被发现。

跑:python tests/test_sitemap_discover.py(需本地 Playwright Chromium)
"""
from __future__ import annotations

import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.sitemap import discover  # noqa: E402

ROOT_WITH_LINK = """<!doctype html><html><head><meta charset=utf-8><title>首页</title></head><body>
<a href="/list">订单列表</a>
</body></html>"""

LIST_PAGE = """<!doctype html><html><head><meta charset=utf-8><title>订单列表</title></head><body>
<div class="table-wrap"><table><thead><tr><th>单号</th><th>状态</th></tr></thead>
<tbody><tr><td>SO1</td><td>已完成</td></tr></tbody></table></div>
<div class="form-item"><span class="label">关键字</span><input id="kw"></div>
<script>fetch('/api/orders')</script>
</body></html>"""

ROOT_MENU = """<!doctype html><html><head><meta charset=utf-8><title>首页</title></head><body>
<div class="menu"><ul><li onclick="location.href='/report'">报表</li></ul></div>
</body></html>"""

REPORT_PAGE = """<!doctype html><html><head><meta charset=utf-8><title>报表</title></head><body>报表</body></html>"""

EMPTY_PAGE = """<!doctype html><html><head><meta charset=utf-8><title>空</title></head><body>没有链接</body></html>"""


class _Handler(BaseHTTPRequestHandler):
    routes: dict = {}
    redirect: str = ""

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.redirect:
            self.send_response(302)
            self.send_header("Location", self.redirect)
            self.end_headers()
            return
        body = self.routes.get(self.path)
        if self.path.startswith("/api/"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"data":{"records":[]}}')
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write((body if body is not None else EMPTY_PAGE).encode("utf-8"))


def _serve(routes: dict, redirect: str = ""):
    handler = type("H", (_Handler,), {"routes": routes, "redirect": redirect})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}"


def _stop(server):
    server.shutdown()
    server.server_close()


def test_discover_collects_same_site_page_apis_and_structure():
    server, base = _serve({"/": ROOT_WITH_LINK, "/list": LIST_PAGE})
    try:
        catalog = discover(base + "/", max_pages=4, wait_ms=300)
    finally:
        _stop(server)
    assert catalog["status"] == "OK", catalog
    page = next(p for p in catalog["pages"] if p["url"] == base + "/list")
    assert page["title"] == "订单列表"
    assert {a["path"] for a in page["apis"]} == {"/api/orders"}, page["apis"]
    assert ["单号", "状态"] in page["structure"]["tables"], page["structure"]
    labels = [f["label"] for f in page["structure"]["fields"]]
    assert "关键字" in labels, labels


def test_discover_reports_auth_required_when_redirected_offsite():
    other, other_base = _serve({})
    server, base = _serve({}, redirect=other_base + "/login")
    try:
        catalog = discover(base + "/", max_pages=2, wait_ms=300)
    finally:
        _stop(server)
        _stop(other)
    assert catalog["status"] == "AUTH_REQUIRED", catalog
    assert catalog["pages"] == []
    assert catalog["landed"].startswith(other_base), catalog["landed"]


def test_discover_empty_when_no_routes():
    server, base = _serve({})
    try:
        catalog = discover(base + "/", max_pages=2, wait_ms=300)
    finally:
        _stop(server)
    assert catalog["status"] == "EMPTY", catalog


def test_discover_finds_spa_menu_without_href():
    server, base = _serve({"/": ROOT_MENU, "/report": REPORT_PAGE})
    try:
        catalog = discover(base + "/", max_pages=3, wait_ms=300)
    finally:
        _stop(server)
    nav_pages = [p for p in catalog["pages"] if p.get("nav")]
    assert nav_pages, catalog
    assert nav_pages[0]["nav"] == "报表" and nav_pages[0]["url"] == base + "/report", nav_pages[0]


def main():
    tests = [value for name, value in sorted(globals().items())
             if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"    ✓ {test.__name__}")
    print(f"\n全部通过 ✅  —— sitemap discover 分支 {len(tests)} 组")


if __name__ == "__main__":
    main()
