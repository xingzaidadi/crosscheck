"""通用页面事实探测 → PageProfile 草稿(只读、零业务)。

探测脚本 ``scripts/page_profile_probe.py`` 用已保存的登录态打开一个页面,收集页面事实:
title / final url / tabs / table headers / buttons / links / row_actions / pagination /
body_text 片段,以及 xhr/fetch 接口端点(只记 method + path + status,不记 query/cookie)。

纯函数 ``build_profile_draft(facts, *, site, base_url)`` 把事实转成可被
``core.casegen.PageProfile`` 读取的草稿字典:
  - 来自实测:routes(兜底 module_regex="." 指向实测路径)、tabs、columns、known_texts、
    controls{common,list}、row_actions、api_calls(证据);
  - 留空待人工补齐:fixtures / data_hooks / data_keywords / status_fixtures / status_text。
草稿带 ``draft: true`` 与 ``draft_notes``:生成器不会把草稿里的猜测当既成事实。
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

from core.discovery.page_probe import pick_data_table
from core.observability import observe_swallowed

# 通用对话框/查询类控件文案(非业务):命中者进 controls.common,其余进 controls.list
GENERIC_CONTROLS = ("确定", "取消", "返回", "查询", "重置", "关闭", "搜索", "刷新", "展开", "收起")

# 记录 ID 形态的文本(如 REQ2026122200013):行内链接常带记录号,不算控件/文案词
_ID_LIKE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{7,}$")

PROBE_JS = """() => {
  const vis = (el) => !!(el && (el.offsetWidth || el.offsetHeight || el.getClientRects().length));
  const txt = (el) => ((el && (el.innerText || el.textContent)) || '').trim().replace(/\\s+/g, ' ');
  const uniq = (arr) => Array.from(new Set((arr || []).map(s => (s || '').trim()).filter(Boolean)));
  const inRow = (el) => !!(el && el.closest && el.closest('tbody'));
  const tabSels = ['[role="tab"]', '.ant-tabs-tab', '[class*="tabs-tab"]', '[class*="tabs__item"]',
                   '[class*="tabs-item"]', '[class*="tab-item"]'];
  const tabs = uniq(tabSels.flatMap(s => Array.from(document.querySelectorAll(s)).filter(vis).map(txt))).slice(0, 40);
  const tables = Array.from(document.querySelectorAll('table')).map(t => {
    const wrap = t.closest('[class*=table]');
    return {
      wrapper: wrap ? wrap.className : '',
      headers: Array.from(t.querySelectorAll('thead th')).map(txt),
      row0: Array.from(t.querySelectorAll('tbody tr:first-child td')).map(txt),
      rows: t.querySelectorAll('tbody tr').length,
      visible: vis(t)
    };
  });
  const buttons = uniq(Array.from(document.querySelectorAll('button, [role="button"], [class*="btn"]'))
    .filter(el => vis(el) && !inRow(el)).map(txt)).slice(0, 80);
  const links = Array.from(document.querySelectorAll('a[href]')).filter(vis)
    .map(a => ({text: txt(a).slice(0, 60), href: a.getAttribute('href') || ''})).slice(0, 80);
  const rowActions = uniq(Array.from(document.querySelectorAll('tbody tr')).slice(0, 20)
    .flatMap(tr => Array.from(tr.querySelectorAll('button, a, [role="button"]')).map(txt))).slice(0, 40);
  const pagination = uniq(Array.from(document.querySelectorAll('[class*="pagination"], [class*="pager"]'))
    .filter(vis).map(txt)).slice(0, 10);
  const bodyText = ((document.body && document.body.innerText) || '').split('\\n')
    .map(s => s.trim()).filter(Boolean).slice(0, 300);
  return {title: document.title || '', url: location.href, tabs: tabs, tables: tables,
          buttons: buttons, links: links, row_actions: rowActions,
          pagination: pagination, body_text: bodyText};
}"""


def _looks_like_id(text: str) -> bool:
    return bool(_ID_LIKE.match(text)) and any(ch.isdigit() for ch in text)


def _clean_list(values: Any, *, drop_ids: bool = False, drop_numbers: bool = False) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values or []:
        text = str(value or "").strip()
        if not text or text in seen:
            continue
        if drop_ids and _looks_like_id(text):
            continue
        if drop_numbers and text.isdigit():
            continue
        seen.add(text)
        out.append(text)
    return out


def _path_with_query(url: str) -> str:
    try:
        parsed = urlparse(str(url or ""))
    except ValueError:
        return ""
    if not parsed.path:
        return ""
    return parsed.path + (f"?{parsed.query}" if parsed.query else "")


def _table_headers(tables: list[dict], data_idx: int) -> list[str]:
    """数据表自身有表头用它;否则(表头/表体分表)去同组 'table-header' 表取。"""
    own = [str(h or "").strip() for h in (tables[data_idx].get("headers") or [])]
    if any(own):
        return own
    for index, table in enumerate(tables):
        if index == data_idx:
            continue
        if "table-header" in str(table.get("wrapper") or "").lower():
            headers = [str(h or "").strip() for h in (table.get("headers") or [])]
            if any(headers):
                return headers
    return own


def build_profile_draft(facts: dict | None, *, site: str, base_url: str,
                        route_url: str | None = None) -> dict:
    """把页面事实字典转成 PageProfile 草稿(只描述观察到的事实,不猜)。"""
    data = facts if isinstance(facts, dict) else {}
    tables = [item for item in (data.get("tables") or []) if isinstance(item, dict)]
    columns: list[str] = []
    if tables:
        index = pick_data_table(tables, api_len=None)
        columns = _clean_list(_table_headers(tables, index))

    tabs = _clean_list(data.get("tabs"), drop_ids=True)
    buttons = _clean_list(data.get("buttons"), drop_ids=True)
    row_actions = _clean_list(data.get("row_actions"), drop_ids=True)
    pagination = _clean_list(data.get("pagination"), drop_numbers=True)
    common = [button for button in buttons if button in GENERIC_CONTROLS]
    list_controls = [button for button in buttons if button not in GENERIC_CONTROLS]
    known_texts = _clean_list(tabs + columns + buttons + row_actions + pagination,
                              drop_ids=True, drop_numbers=True)
    url = route_url or _path_with_query(str(data.get("url") or "")) or "/"
    api_calls = [dict(item) for item in (data.get("api_calls") or []) if isinstance(item, dict)]

    return {
        "site": str(site or ""),
        "base_url": str(base_url or "").rstrip("/"),
        "draft": True,
        "draft_notes": [
            "routes/tabs/columns/controls/row_actions/known_texts 来自页面实测"
            "(scripts/page_profile_probe.py 只读探测)",
            "fixtures/data_hooks/data_keywords/status_fixtures/status_text 需人工补齐后再生成用例",
            "api_calls 是探测到的 xhr/fetch 端点(仅 method/path/status),供人工确认检索/详情接口",
        ],
        "routes": [{"module_regex": ".", "page": "list", "url": url}],
        "tabs": tabs,
        "columns": columns,
        "known_texts": known_texts,
        "controls": {"common": common, "list": list_controls, "edit": []},
        "row_actions": row_actions,
        "data_hooks": [],
        "data_keywords": [],
        "status_fixtures": {},
        "status_text": {},
        "fixtures": {},
        "api_calls": api_calls,
        "probe": {
            "source": str(data.get("source") or "live"),
            "title": str(data.get("title") or ""),
            "url": str(data.get("url") or ""),
            "probed_at": str(data.get("probed_at") or ""),
        },
    }


def probe_page_facts(page_url: str, *, session_file: str | None = None, wait_ms: int = 3500,
                     headless: bool = True, max_api: int = 80,
                     screenshot: str | None = None) -> dict:
    """只读打开页面,收集页面事实 + xhr/fetch 端点(不点击写操作、不填表)。"""
    from core.browser_session import SessionOptions, open_session

    captured: list[dict] = []
    seen: set[tuple[str, str]] = set()

    def on_response(resp) -> None:
        try:
            resource_type = resp.request.resource_type
        except Exception as exc:  # noqa: BLE001
            observe_swallowed("profile_probe.on_response.resource_type", exc)
            return
        if resource_type not in {"xhr", "fetch"}:
            return
        try:
            path = urlparse(resp.url).path
            method = str(resp.request.method or "").upper()
        except Exception as exc:  # noqa: BLE001
            observe_swallowed("profile_probe.on_response.request", exc)
            return
        if not path or (method, path) in seen:
            return
        seen.add((method, path))
        captured.append({"method": method, "path": path, "status": int(resp.status or 0)})

    options = SessionOptions(headless=headless, storage_state=session_file,
                             viewport={"width": 1600, "height": 900})
    with open_session(options) as session:
        context = session.context
        context.on("response", on_response)
        page = session.page
        try:
            page.goto(page_url, wait_until="networkidle", timeout=20000)
        except Exception:  # noqa: BLE001  长轮询页面 networkidle 可能不收敛,退回 DOM 就绪
            page.goto(page_url, wait_until="domcontentloaded", timeout=30000)
            try:
                page.wait_for_load_state("networkidle", timeout=8000)
            except Exception as exc:  # noqa: BLE001
                observe_swallowed("profile_probe.wait_networkidle", exc)
        page.wait_for_timeout(int(wait_ms))
        facts = page.evaluate(PROBE_JS)
        if screenshot:
            page.screenshot(path=str(screenshot), full_page=False)

    data = facts if isinstance(facts, dict) else {}
    data["api_calls"] = captured[:max_api]
    data["probed_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    data["source"] = "live"
    data["page_url"] = str(page_url)
    return data
