# -*- coding: utf-8 -*-
"""页面采集：把真实页面结构写成 page_model.json，并重写 casebook 的「页面表」。

- 只读：不点保存/提交/锁定/删除，只打开筛选抽屉和「新建」选择弹框，随后 ESC/取消关闭；
- 输入：casebook.xlsx（页面表里的页面编号与 URL）；
- 输出：page_model.json（含每页 XHR/fetch 接口清单、同源链接候选）+ 采集后的 casebook 副本；
- 安全：base URL 必须是 *.test.mioffice.cn，否则拒绝运行。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import sys
from pathlib import Path
from urllib.parse import urlparse

from openpyxl import load_workbook
from playwright.sync_api import sync_playwright

from core.wait_policy import WAIT, pause

JS_PAGE = r"""
() => {
  const vis = el => {
    const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none' && s.opacity !== '0';
  };
  const txt = el => (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
  const clean = t => (t || '').replace(/^[\s*＊]+/, '').replace(/\s+/g, ' ').trim();
  const uniq = a => Array.from(new Set(a.filter(Boolean)));
  const labelOf = el => {
    const c = el.closest('.hi-v5-form-label__content:not([class*="__control"])');
    if (c) {
      const line = (c.innerText || '').replace(/\s+/g, ' ').trim();
      if (line) return line.split(' ')[0].slice(0, 20);
    }
    const c2 = el.closest('label, [class*=form-label], [class*=form-item]');
    if (c2) {
      const t = (c2.innerText || '').replace(/\s+/g, ' ').trim();
      if (t) return t.split(' ')[0].slice(0, 20);
    }
    return (el.getAttribute('aria-label') || '').trim().slice(0, 20);
  };
  const inDialog = el => !!el.closest('[role=dialog]');
  const headers = uniq(Array.from(document.querySelectorAll('thead th')).filter(e => vis(e) && !inDialog(e)).map(e => clean(txt(e))));
  const buttons = uniq(Array.from(document.querySelectorAll('button, [role=button]'))
    .filter(e => vis(e) && !inDialog(e))
    .map(e => clean(txt(e)))
    .filter(t => t && t.length <= 20 && !/^CREQ\d+$/.test(t)));
  const tabs = uniq(Array.from(document.querySelectorAll('[role=tab], [class*=tabs] [class*=item], [class*=tab-item]'))
    .filter(vis).map(e => clean(txt(e))).filter(t => t && t.length <= 30));
  const inputs = [];
  Array.from(document.querySelectorAll('input, textarea')).filter(vis).forEach(e => {
    const label = labelOf(e); const ph = (e.placeholder || '').trim();
    if (label || ph) inputs.push({label, placeholder: ph});
  });
  const selects = [];
  Array.from(document.querySelectorAll('[role=picker], [role=combobox]')).filter(vis).forEach(e => {
    const cls = (e.className || '').toString();
    selects.push({label: labelOf(e), control: cls.slice(0, 120), multi: /check-select|multiple/.test(cls)});
  });
  const rows = Array.from(document.querySelectorAll('tbody tr'))
    .filter(tr => vis(tr) && tr.getAttribute('aria-hidden') !== 'true').slice(0, 8);
  const rowActions = uniq(rows.map(tr => {
    const cells = tr.querySelectorAll('td');
    if (!cells.length) return [];
    const last = cells[cells.length - 1];
    return Array.from(last.querySelectorAll('button, [role=button], a')).map(e => clean(txt(e)))
      .filter(t => t && t.length <= 10);
  }).flat());
  const hasRowMenu = rows.some(tr => {
    const cells = tr.querySelectorAll('td');
    if (!cells.length) return false;
    const last = cells[cells.length - 1];
    return Array.from(last.querySelectorAll('button, [role=button], [class*=more], [class*=ellipsis]')).some(e => {
      const t = (e.innerText || '').trim();
      const a = (e.getAttribute('aria-label') || '') + (e.getAttribute('title') || '');
      return t === '···' || t === '...' || /更多|more/i.test(a) || /more|ellipsis/i.test((e.className || '').toString());
    });
  });
  const checkboxCount = document.querySelectorAll('[role=checkbox], input[type=checkbox]').length;
  const body = (document.body.innerText || '').slice(0, 30000);
  const hints = [];
  const re = /共\s*\d+\s*条|\d+\s*条\/页/g; let m;
  while ((m = re.exec(body)) !== null) hints.push(m[0].replace(/\s+/g, ' '));
  body.split('\n').map(s => s.trim()).filter(s => s && s.length <= 24 &&
    /(成功|失败|请先|请选择|请输入|暂无|无效|锁定|草稿|已删除|已保存)/.test(s)).forEach(s => hints.push(s));
  return {url: location.href, body_text: body, headers, buttons, tabs,
          inputs: inputs.slice(0, 40), selects: selects.slice(0, 20),
          row_actions: rowActions, has_row_menu: hasRowMenu,
          checkbox_count: checkboxCount, hints: uniq(hints)};
}
"""

JS_DIALOG = r"""
() => {
  const vis = el => {
    const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
  };
  const txt = el => (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
  const clean = t => (t || '').replace(/^[\s*＊]+/, '').replace(/\s+/g, ' ').trim();
  const uniq = a => Array.from(new Set(a.filter(Boolean)));
  const d = Array.from(document.querySelectorAll('[role=dialog]')).filter(vis).pop();
  if (!d) return null;
  const t = d.querySelector('[class*=modal__title], [class*=title]');
  const title = t ? clean(txt(t)) : (txt(d).split(' ')[0] || '');
  const headers = uniq(Array.from(d.querySelectorAll('thead th')).map(e => clean(txt(e))));
  const buttons = uniq(Array.from(d.querySelectorAll('button, [role=button]')).filter(vis).map(e => clean(txt(e)))
    .filter(x => x && x.length <= 10 && !/^CREQ\d+$/.test(x)));
  const labelOf = el => {
    const c = el.closest('.hi-v5-form-label__content:not([class*="__control"])');
    if (c) { const line = (c.innerText || '').replace(/\s+/g, ' ').trim(); if (line) return line.split(' ')[0]; }
    return (el.getAttribute('aria-label') || '').trim();
  };
  const inputs = uniq(Array.from(d.querySelectorAll('input, textarea')).filter(vis).map(e =>
    (e.placeholder || '').trim()).filter(Boolean));
  const selects = Array.from(d.querySelectorAll('[role=picker], [role=combobox]')).filter(vis).map(e => {
    const cls = (e.className || '').toString();
    return {label: labelOf(e), control: cls.slice(0, 120), multi: /check-select|multiple/.test(cls)};
  });
  return {title, headers, buttons, inputs, selects,
          text: txt(d).slice(0, 1500),
          checkbox_count: d.querySelectorAll('[role=checkbox], input[type=checkbox]').length};
}
"""


JS_HEADERS = r"""
() => {
  const txt = el => (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
  const out = {};
  Array.from(document.querySelectorAll('thead th')).forEach(th => {
    if (th.closest('[role=dialog]')) return;
    const r = th.getBoundingClientRect(); const s = getComputedStyle(th);
    if (!(r.width > 0 && r.height > 0) || s.visibility === 'hidden' || s.display === 'none') return;
    const t = txt(th).replace(/^[\s*＊]+/, '');
    if (t) out[th.cellIndex] = t;
  });
  return out;
}
"""

JS_HSCROLL = r"""
() => {
  const th = document.querySelector('thead th');
  if (!th) return {found: false};
  let el = th.parentElement;
  while (el) {
    const s = getComputedStyle(el);
    if ((s.overflowX === 'auto' || s.overflowX === 'scroll') &&
        el.scrollWidth > el.clientWidth + 20 && el.clientWidth > 200) {
      el.setAttribute('data-vta-hscroll', '1');
      el.scrollLeft = 0;
      return {found: true, clientWidth: el.clientWidth, scrollWidth: el.scrollWidth};
    }
    el = el.parentElement;
  }
  return {found: false};
}
"""


JS_LINKS = r"""
() => {
  const out = [];
  const seen = new Set();
  document.querySelectorAll('a[href]').forEach(a => {
    let u;
    try { u = new URL(a.href, location.href); } catch (e) { return; }
    if (u.origin !== location.origin) return;
    if (!u.pathname || u.pathname === location.pathname) return;
    const href = u.pathname + u.search;
    if (seen.has(href)) return;
    seen.add(href);
    const text = (a.innerText || a.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 40);
    out.push({href, text});
  });
  return out.slice(0, 60);
}
"""


def _extract_menu_routes(text: str):
    """从登录后的菜单接口响应里抽 {href, text}:这是 SPA 的真实页面地图。

    门户的 /foundation/api/auth/menu 返回整棵菜单树,节点带 menuRoute/menuTitle。
    只认以 / 开头的 menuRoute,递归收集并去重;解析失败返回空列表。
    """
    try:
        payload = json.loads(text)
    except (TypeError, json.JSONDecodeError):
        return []
    routes, seen = [], set()

    def walk(node):
        if isinstance(node, dict):
            route = node.get("menuRoute")
            if isinstance(route, str) and route.startswith("/") and route not in seen:
                seen.add(route)
                routes.append({
                    "href": route,
                    "text": str(node.get("menuTitle") or node.get("resourceName") or "").strip(),
                })
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(payload)
    return routes


def _same_origin(url: str, base: str) -> bool:
    try:
        a, b = urlparse(url), urlparse(base)
    except ValueError:
        return False
    return bool(a.hostname) and a.hostname == b.hostname


def _dedupe_apis(items):
    """按 (method, path, status) 去重接口清单,查询串只留首个样本。"""
    seen = {}
    for item in items or []:
        method = str(item.get("method") or "").upper()
        path = str(item.get("path") or "")
        status = item.get("status")
        key = (method, path, status)
        if key and key not in seen:
            seen[key] = {**item, "method": method, "path": path}
    return sorted(seen.values(), key=lambda x: (x.get("path") or "", x.get("method") or ""))


def _merge_indexed_headers(parts):
    """按列序号合并多次横向滚动看到的表头,固定列重复出现只保留一份。"""
    merged = {}
    for part in parts or []:
        for key, value in (part or {}).items():
            try:
                index = int(key)
            except (TypeError, ValueError):
                continue
            text = str(value or "").strip()
            if text and index not in merged:
                merged[index] = text
    return [merged[index] for index in sorted(merged)]


def _scan_headers(page):
    """横向滚动表格容器,补齐虚拟滚动只渲染首屏列的问题。"""
    scroll = page.evaluate(JS_HSCROLL)
    parts = [page.evaluate(JS_HEADERS)]
    if scroll.get("found"):
        step = max(200, int(scroll["clientWidth"]) - 80)
        position = 0
        while position < int(scroll["scrollWidth"]):
            position = min(position + step, int(scroll["scrollWidth"]))
            page.evaluate(
                "(pos) => { const el = document.querySelector('[data-vta-hscroll=\"1\"]');"
                " if (el) el.scrollLeft = pos; }", position)
            pause(page, WAIT.settle)
            parts.append(page.evaluate(JS_HEADERS))
        page.evaluate(
            "() => { const el = document.querySelector('[data-vta-hscroll=\"1\"]');"
            " if (el) el.scrollLeft = 0; }")
        page.evaluate(
            "() => { const el = document.querySelector('[data-vta-hscroll=\"1\"]');"
            " if (el) el.removeAttribute('data-vta-hscroll'); }")
    return _merge_indexed_headers(parts)


def _check_base(base: str):
    host = urlparse(base).hostname or ""
    if not host.endswith(".test.mioffice.cn"):
        raise SystemExit(f"拒绝执行：base URL 非测试环境（{host}），只允许 *.test.mioffice.cn")


def _close_dialogs(page):
    try:
        page.keyboard.press("Escape")
        pause(page, WAIT.settle)
        if page.locator("[role=dialog]").count():
            btn = page.locator("[role=dialog] button", has_text="取消")
            if btn.count():
                btn.first.click()
                pause(page, WAIT.dropdown)
    except Exception:
        pass


def crawl(urls, auth, base, headed=False):
    result = {}
    now = _dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not headed)
        ctx = browser.new_context(storage_state=auth, viewport={"width": 1700, "height": 1000})
        page = ctx.new_page()
        page.set_default_timeout(12000)
        api_log: list[dict] = []
        menu_routes: list[dict] = []

        def on_response(response):
            # 只收同源 XHR/fetch:页面加载即产生的列表/字典接口,是接口清单的种子。
            try:
                request = response.request
                if request.resource_type not in ("xhr", "fetch"):
                    return
                if not _same_origin(response.url, base):
                    return
                api_log.append({
                    "method": request.method,
                    "url": response.url,
                    "path": urlparse(response.url).path,
                    "status": response.status,
                    "resource_type": request.resource_type,
                })
                # 菜单接口响应=SPA 页面地图;只解析一次,后面再见到直接跳过。
                if (urlparse(response.url).path.endswith("/api/auth/menu")
                        and not menu_routes):
                    try:
                        menu_routes.extend(_extract_menu_routes(response.text()))
                    except Exception:  # noqa: BLE001  菜单响应读不到不影响接口采集
                        pass
            except Exception:  # noqa: BLE001  采集失败不影响页面结构采集
                return

        page.on("response", on_response)
        for page_id, name, url in urls:
            full = url if url.startswith("http") else base + url
            api_log.clear()
            info = {"name": name, "url": full, "kind": "list", "dialogs": [], "collected_at": now}
            try:
                page.goto(full, wait_until="domcontentloaded")
                pause(page, WAIT.crawl_boot)
                data = page.evaluate(JS_PAGE)
                data["headers"] = _scan_headers(page)
                info.update(data)
                info["kind"] = "detail" if ("detail" in full or "编辑" in name or "详情" in name) else "list"
                info["kind"] = "detail" if "/detail" in full else ("edit" if "/edit" in full else "list")
                # 筛选抽屉
                if page.get_by_text("全部筛选", exact=True).count():
                    page.get_by_text("全部筛选", exact=True).first.click()
                    pause(page, WAIT.region)
                    dlg = page.evaluate(JS_DIALOG)
                    if dlg:
                        dlg["kind"] = "filter"
                        info["dialogs"].append(dlg)
                    _close_dialogs(page)
                # 手工测算「新建」选择弹框（只读打开，不提交）
                if page_id.startswith("PG01?tab=manual") and page.get_by_text("新建", exact=True).count():
                    page.get_by_text("新建", exact=True).first.click()
                    pause(page, WAIT.list)
                    dlg = page.evaluate(JS_DIALOG)
                    if dlg:
                        dlg["kind"] = "create-select"
                        info["dialogs"].append(dlg)
                        info["checkbox_count"] = max(int(info.get("checkbox_count") or 0), int(dlg.get("checkbox_count") or 0))
                    _close_dialogs(page)
                # 页面加载期间发出的同源 XHR/fetch + 同源链接候选:识别接口与页面
                pause(page, WAIT.settle)
                info["apis"] = _dedupe_apis(api_log)
                try:
                    info["links"] = page.evaluate(JS_LINKS)
                except Exception:  # noqa: BLE001  链接候选失败不影响主流程
                    info["links"] = []
                print(f"[crawl] {page_id} {full} cols={len(info.get('headers') or [])} "
                      f"btns={len(info.get('buttons') or [])} dialogs={len(info['dialogs'])} "
                      f"apis={len(info['apis'])} links={len(info['links'])}")
            except Exception as exc:
                info["error"] = str(exc)[:300]
                print(f"[crawl] {page_id} 失败：{exc}")
            result[page_id] = info
        ctx.close()
        browser.close()
    return result, now, menu_routes


def _api_inventory(model):
    """汇总各页接口,按 (method, path) 去重,保留首个带查询串的样本与来源页。"""
    inventory, seen = [], set()
    for page_id, info in (model or {}).items():
        for api in info.get("apis") or []:
            key = (api.get("method"), api.get("path"))
            if not key[0] or not key[1] or key in seen:
                continue
            seen.add(key)
            inventory.append({**api, "page_id": page_id})
    return sorted(inventory, key=lambda x: (x.get("path") or "", x.get("method") or ""))


def _page_candidates(model):
    """汇总同源链接候选,供人工确认后补进页面表。"""
    candidates, seen = [], set()
    for page_id, info in (model or {}).items():
        for link in info.get("links") or []:
            href = str(link.get("href") or "")
            if not href or href in seen:
                continue
            seen.add(href)
            candidates.append({"href": href, "text": link.get("text") or "",
                               "from_page": page_id})
    return candidates


def rewrite_sheet(src, dst, model, pages_meta):
    wb = load_workbook(src)
    ws = wb["页面表"]
    header = {c.value: c.column for c in ws[1]}
    for row in range(2, ws.max_row + 1):
        pid = ws.cell(row=row, column=header["页面编号"]).value
        if not pid or pid not in model:
            continue
        m = model[pid]
        top = [b for b in (m.get("buttons") or [])]
        row_actions = [a for a in (m.get("row_actions") or [])]
        btn_text = "、".join(top)
        if row_actions:
            btn_text = (btn_text + "；行内：" if btn_text else "行内：") + "、".join(row_actions)
        inputs = []
        for i in m.get("inputs") or []:
            if i.get("label"):
                inputs.append(f"{i['label']}（{i.get('placeholder') or ''}）")
            elif i.get("placeholder"):
                inputs.append(f"（{i['placeholder']}）")
        for s in m.get("selects") or []:
            kind = "多选" if s.get("multi") else "下拉"
            if s.get("label"):
                inputs.append(f"{s['label']}（{kind}）")
        dialogs = []
        for d in m.get("dialogs") or []:
            bits = []
            if d.get("headers"):
                bits.append("表头 " + "、".join(d["headers"]))
            if d.get("buttons"):
                bits.append("按钮 " + "、".join(d["buttons"]))
            if d.get("inputs"):
                bits.append("输入 " + "、".join(d["inputs"][:6]))
            dialogs.append(f"{d.get('title') or d.get('kind')}（{'；'.join(bits)}）")
        values = {
            "URL": m.get("url", ""),
            "页签": "、".join(m.get("tabs") or []),
            "列名": "、".join(m.get("headers") or []),
            "按钮": btn_text,
            "输入框": "、".join(inputs),
            "弹框": "；".join(dialogs),
            "提示文案": "、".join(m.get("hints") or []),
            "采集时间": m.get("collected_at", ""),
            "快照文件": "page_model.json#" + pid,
        }
        for key, val in values.items():
            if key in header:
                ws.cell(row=row, column=header[key], value=val)
    wb.save(dst)
    return dst


def main():
    ap = argparse.ArgumentParser(description="采集页面结构并重写 casebook 页面表")
    ap.add_argument("--casebook", required=True)
    ap.add_argument("--auth", required=True, help="Playwright storage_state（登录态）")
    ap.add_argument("--base", default="https://migou.test.mioffice.cn")
    ap.add_argument("--out-json", required=True)
    ap.add_argument("--out-xlsx", required=True)
    ap.add_argument("--url", action="append", default=[], help="页面编号=URL 覆盖，如 PG03=/purchase/cost/baseline/edit?id=447")
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()

    _check_base(args.base)
    overrides = {}
    for item in args.url:
        if "=" in item:
            k, v = item.split("=", 1)
            overrides[k.strip()] = v.strip()

    wb = load_workbook(args.casebook)
    ws = wb["页面表"]
    header = [c.value for c in ws[1]]
    idx = {h: i for i, h in enumerate(header)}
    pages = []
    for row in ws.iter_rows(min_row=2, values_only=True):
        pid = row[idx["页面编号"]]
        if not pid:
            continue
        url = overrides.get(str(pid), str(row[idx["URL"]] or ""))
        pages.append((str(pid), str(row[idx["名称"]] or ""), url))

    if not Path(args.auth).exists():
        raise SystemExit(f"登录态文件不存在：{args.auth}")

    model, now, menu_routes = crawl(pages, args.auth, args.base, args.headed)
    payload = {"generated_at": now, "base": args.base, "engine": "casebook-crawl/2", "pages": model,
               "api_inventory": _api_inventory(model),
               "page_candidates": _page_candidates(model),
               "menu_routes": menu_routes}
    Path(args.out_json).parent.mkdir(parents=True, exist_ok=True)
    with open(args.out_json, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    rewrite_sheet(args.casebook, args.out_xlsx, model, pages)
    print(f"[crawl] page_model → {args.out_json}")
    print(f"[crawl] casebook → {args.out_xlsx}")


if __name__ == "__main__":
    main()
