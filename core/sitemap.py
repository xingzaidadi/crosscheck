"""
站点发现(通用):给一个根 URL(带登录态),自动爬出同站可测页面 + 各页触发的接口,
产出页面目录喂给建模——少问用户要东西(只给一个根 URL,不用逐页报)。

做法:打开根页 → 收导航候选(a[href]、菜单/页签、SPA 路由)→ 规整成同站绝对路由 →
逐个访问(有上限)→ 复用响应拦截抓每页的 XHR/fetch 接口、采集页面结构(表头/表单字段)→
汇成 {page,url,apis,structure} 目录。
目录落 workspace/knowledge_base/sitemap/<site>.json,供路由/建模取用。
normalize_routes 是纯函数(可离线测);discover 用 Playwright 实爬。
"""
from __future__ import annotations

import json
import time
from core.observability import observe_swallowed
from core.wait_policy import WAIT, pause
from pathlib import Path
from urllib.parse import urljoin, urlparse

_COLLECT_JS = r"""
() => {
  const out = [];
  const push = (text, href) => out.push({text: (text||'').trim().slice(0,40), href: href||''});
  document.querySelectorAll('a[href]').forEach(a => push(a.innerText, a.getAttribute('href')));
  document.querySelectorAll('[role=menuitem],[role=tab],[class*=menu-item],[class*=menu__item],[class*=tab]').forEach(e => {
    const h = e.getAttribute('href') || e.getAttribute('data-href') || e.getAttribute('data-route') || '';
    push(e.innerText, h);
  });
  return out;
}
"""

# SPA 导航多为无 href 的 div/按钮:收"可点的导航项文本"(菜单/侧边/页签,含折叠子菜单),交互式发现用。
# 含当前隐藏的子菜单项(在 DOM 里),过滤"收起/展开"等噪音;点不到的点击时自然跳过。
_NAV_NOISE = ("收起", "展开", "折叠", "全部", "更多", "collapse", "expand", "more")
_NAV_TEXT_JS = r"""
(noise) => {
  const sel = '[role=menuitem],[role=tab],[class*=menu] li,[class*=menu] a,[class*=submenu] li,'
            + '[class*=sider] li,[class*=nav] li,[class*=tab-pane],[class*=tab] [class*=title]';
  const seen = new Set(); const out = [];
  document.querySelectorAll(sel).forEach(e => {
    // 取叶子项文本:优先无子 li 的节点,避免把整组菜单文本连在一起
    if (e.querySelector('li,[class*=submenu]')) return;
    const t = (e.innerText||'').trim();
    if (!t || t.length > 16 || seen.has(t)) return;
    if (noise.some(n => t.includes(n))) return;
    seen.add(t); out.push(t);
  });
  return out.slice(0, 60);
}
"""


def normalize_routes(hrefs: list[str], base_url: str) -> list[str]:
    """候选 href → 同站绝对路由(去外链/锚点/js:,保 SPA #/路由,去重保序)。纯函数。"""
    base_host = urlparse(base_url).netloc
    out, seen = [], set()
    for h in hrefs:
        if not h:
            continue
        h = h.strip()
        low = h.lower()
        if low.startswith(("javascript:", "mailto:", "tel:", "data:")):
            continue
        if h in ("#", "/#", ""):
            continue
        absu = urljoin(base_url, h)
        pu = urlparse(absu)
        if pu.netloc and pu.netloc != base_host:   # 外站
            continue
        if absu in seen:
            continue
        seen.add(absu)
        out.append(absu)
    return out


def same_site_pages(catalog: dict) -> list[dict]:
    """目录里与根同主机(或相对路径)的页面。登录态失效时爬虫会落到外站登录页,那不是被测系统的页面。纯函数。"""
    host = urlparse(str((catalog or {}).get("root") or "")).netloc
    return [p for p in (catalog or {}).get("pages") or []
            if isinstance(p, dict) and urlparse(str(p.get("url") or "")).netloc in ("", host)]


def page_structure(page) -> dict:
    """当前页面的结构:表格表头(组件库表头/表体分表也认)+ 表单字段。复用框架已有探针,零业务。
    采集失败不影响爬页,返回空结构。"""
    from core.discovery.fields import discover_fields
    from core.discovery.page_probe import _DUMP_JS
    out: dict = {"tables": [], "fields": []}
    try:
        for t in page.evaluate(_DUMP_JS) or []:
            heads = [h.strip() for h in (t.get("headers") or []) if (h or "").strip()]
            if heads and heads not in out["tables"]:
                out["tables"].append(heads)
    except Exception as exc:  # noqa: BLE001
        observe_swallowed("sitemap.page_structure", exc)
    try:
        out["fields"] = [{"label": f.get("label", ""), "control": f.get("control", ""),
                          "required": bool(f.get("required"))}
                         for f in discover_fields(page) or [] if f.get("label")]
    except Exception as exc:  # noqa: BLE001
        observe_swallowed("sitemap.page_structure", exc)
    return out


def discover(root_url: str, session_file: str | None = None, *, max_pages: int = 12,
             url_pattern: str = "", headless: bool = True, wait_ms: int = 2500) -> dict:
    """从根 URL 爬一层:收候选路由 → 逐个访问抓接口 → 返回 {root, pages:[{title,url,apis}]}。"""
    from core.browser_session import SessionOptions, open_session

    pages_out, apis_by_url = [], {}
    state = session_file if session_file and Path(session_file).exists() else None
    options = SessionOptions(headless=headless, storage_state=state,
                             viewport={"width": 1440, "height": 900})
    with open_session(options) as session:
        ctx = session.context
        page = session.page

        cur = {"url": None}

        def on_resp(resp):
            try:
                req = resp.request
                if req.resource_type not in ("xhr", "fetch"):
                    return
                if url_pattern and url_pattern not in resp.url:
                    return
                # 连请求体一起抓(对账建模要参数),另留响应 total 线索
                body = None
                try:
                    post = req.post_data
                    body = json.loads(post) if post else None
                except Exception:  # noqa: BLE001
                    body = req.post_data
                apis_by_url.setdefault(cur["url"], [])
                sig = (req.method, urlparse(resp.url).path)
                if sig not in {(a["method"], a["path"]) for a in apis_by_url[cur["url"]]}:
                    apis_by_url[cur["url"]].append(
                        {"method": req.method, "path": urlparse(resp.url).path,
                         "url": resp.url, "request_body": body})
            except Exception as exc:  # noqa: BLE001
                observe_swallowed("sitemap.on_resp", exc)
        ctx.on("response", on_resp)

        cur["url"] = root_url
        try:
            page.goto(root_url, wait_until="networkidle", timeout=30000)
        except Exception:  # noqa: BLE001
            page.goto(root_url, wait_until="domcontentloaded")
        page.wait_for_timeout(wait_ms)
        landed = page.url
        if urlparse(landed).netloc != urlparse(root_url).netloc:
            # 根页被跳到外站(多为统一登录):登录态无效,不把登录页当成被测页面落盘
            return {"root": root_url, "discovered_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "status": "AUTH_REQUIRED", "landed": landed, "pages": []}
        cands = page.evaluate(_COLLECT_JS)
        routes = normalize_routes([c["href"] for c in cands], root_url)[:max_pages]

        for u in routes:
            cur["url"] = u
            try:
                page.goto(u, wait_until="networkidle", timeout=20000)
                page.wait_for_timeout(wait_ms)
                title = page.title()
                structure = page_structure(page)
            except Exception:  # noqa: BLE001
                title, structure = "", {"tables": [], "fields": []}
            pages_out.append({"title": title, "url": u, "apis": apis_by_url.get(u, []),
                              "structure": structure})

        # 交互式发现(SPA 菜单无 href):点每个导航项,记点击后的真实 URL + 触发的接口
        seen = {p["url"] for p in pages_out}
        try:
            navs = page.evaluate(_NAV_TEXT_JS, list(_NAV_NOISE))
        except Exception:  # noqa: BLE001
            navs = []
        for t in navs[:max_pages]:
            try:
                page.goto(root_url, wait_until="domcontentloaded")
                pause(page, WAIT.region)
                cur["url"] = f"nav:{t}"
                page.get_by_text(t, exact=True).first.click(timeout=4000)
                page.wait_for_timeout(wait_ms)
                real = page.url
                apis = apis_by_url.pop(f"nav:{t}", [])
                # 只记"点击后 URL 真变了"的(排除 收起/切tab 这类不导航的噪音)
                if real and real != root_url and real not in seen:
                    seen.add(real)
                    pages_out.append({"title": page.title(), "url": real, "nav": t, "apis": apis,
                                      "structure": page_structure(page)})
            except Exception as exc:  # noqa: BLE001
                observe_swallowed("sitemap.discover", exc)

    catalog = {"root": root_url, "discovered_at": time.strftime("%Y-%m-%d %H:%M:%S"), "pages": pages_out}
    catalog["pages"] = same_site_pages(catalog)
    catalog["status"] = "OK" if catalog["pages"] else "EMPTY"
    return catalog


def save_sitemap(site: str, catalog: dict) -> Path:
    from core.workspace import kb_dir
    path = kb_dir() / "sitemap" / f"{site}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8")
    return path
