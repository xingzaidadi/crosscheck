"""Structured browser observation without application-specific selectors."""
from __future__ import annotations

from typing import Any

from core.observability import observe_swallowed


OBSERVE_JS = r"""
() => {
  const visible = (e) => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const labelFor = (e) => {
    const id = e.getAttribute('id');
    const explicit = id && document.querySelector(`label[for="${CSS.escape(id)}"]`);
    const wrapped = e.closest('label');
    return ((explicit && explicit.innerText) || (wrapped && wrapped.innerText) || '').trim();
  };
  // 图标按钮(分页器里只有 svg 的上一页/下一页):innerText 为空,aria-label/title
  // 也常缺失 → 观察结果里控件名称为空,语义层直接把它丢掉。按通用方向语义推断:
  // 控件自身或子 svg/span/i 的 class 里有 left/right/prev/next 等方向词,且位于
  // 分页容器(class/aria-label 含 pagination/pager/paging/分页)内 → 推断出标签。
  // 纯通用规则,不依赖任何业务文案。
  const iconLabel = (e) => {
    // 只对可交互控件(button/a 或导航类 role)推断:内层 svg<span> 本身
    // 不是可点目标,不能让它也冒出"上一页/下一页"名字(会被误当成可点控件)。
    const tag = e.tagName.toLowerCase();
    const role = (e.getAttribute('role') || '').toLowerCase();
    const interactive = tag === 'button' || tag === 'a'
      || ['button', 'link', 'tab', 'menuitem'].includes(role);
    if (!interactive) return '';
    const classes = (n) => (n && n.getAttribute && n.getAttribute('class')) || '';
    const parts = [classes(e)];
    if (e.querySelectorAll) {
      Array.from(e.querySelectorAll('svg,span,i')).slice(0, 8).forEach(n => parts.push(classes(n)));
      if (e.parentElement) parts.push(classes(e.parentElement));
    }
    const lower = parts.join(' ').toLowerCase();
    const inPagination = !!(e.closest && e.closest(
      '[class*="pagination" i],[class*="pager" i],[class*="paging" i],' +
      '[aria-label*="pagination" i],[aria-label*="分页"]'));
    if (!inPagination) return '';
    const right = /(right|next|forward)/.test(lower);
    const left = /(left|prev|previous|back)/.test(lower);
    if (right && !left) return '下一页';
    if (left && !right) return '上一页';
    return '';
  };
  // 穿透 shadow DOM 收集元素:原生 querySelectorAll 不进 shadow root,导致
  // qiankun/web-component 等微前端把业务控件渲染进 shadow DOM 后,观察器只看得到
  // 外壳而看不到真控件。此处递归下探每个 shadowRoot,用同一 selector 汇总(零业务、
  // 纯通用遍历),再按文档顺序去重返回。
  const queryDeep = (selector) => {
    const out = [];
    const seen = new Set();
    const walk = (root) => {
      let nodes;
      try { nodes = root.querySelectorAll(selector); } catch (e) { nodes = []; }
      nodes.forEach(n => { if (!seen.has(n)) { seen.add(n); out.push(n); } });
      const hosts = (root.querySelectorAll ? root.querySelectorAll('*') : []);
      hosts.forEach(h => { if (h.shadowRoot) walk(h.shadowRoot); });
    };
    walk(document);
    return out;
  };
  // 弹框控件优先:背景页控件很多时,固定截断 200 会把弹框里的"确定/取消/筛选"
  // 全部截掉,规划器只能看见背景同名按钮 → 误点背景或 BLOCKED。纯通用排序,
  // 与业务无关:可见弹框内的元素排前面,其余保持文档序(stable sort)。
  // 分页控件同理:长列表(20 行表格≥100 个按钮/role 元素)会把文档末尾的分页
  // 上一页/下一页按钮挤出 200 的上限 → 规划器看不到"下一页"只能 BLOCKED。
  // 分页容器内的控件排在弹框之后、其余控件之前(弹框打开时仍以弹框为先)。
  // 弹框自身带大表格时(如选择数据弹框 40 行模板,每行 5 个控件),弹框内的行内容
  // 同样能把底部「取消/确定」挤出 200 → 弹框内非表格区域(头/表单/底部按钮)最先,
  // 其次是弹框内表格行内容,再次是分页,最后是背景页。纯通用结构排序,与业务无关。
  const dialogRoots = queryDeep('[role="dialog"],dialog,.modal,.drawer').filter(visible);
  const paginationRoots = queryDeep(
    '[role="pagination"],[class*="pagination" i],[class*="pager" i],[class*="paging" i],' +
    '[aria-label*="pagination" i],[aria-label*="分页"]').filter(visible);
  const inDialog = (e) => dialogRoots.some(root => root === e || root.contains(e));
  const inPagination = (e) => paginationRoots.some(root => root === e || root.contains(e));
  const inBulkTable = (e) => !!(e.closest && e.closest('table,[role="table"],[role="grid"],[role="row"]'));
  const prioritizeDialog = (list) => list
    .map((e, order) => ({e, order, d: inDialog(e) ? 1 : 0}))
    .sort((a, b) => (b.d - a.d) || (a.order - b.order))
    .map(item => item.e);
  const prioritizeControls = (list) => list
    .map((e, order) => ({e, order, d: inDialog(e) ? (inBulkTable(e) ? 2 : 3) : (inPagination(e) ? 1 : 0)}))
    .sort((a, b) => (b.d - a.d) || (a.order - b.order))
    .map(item => item.e);
  const controls = prioritizeControls(
      queryDeep('button,a,input,textarea,select,[role],[contenteditable="true"],summary,[tabindex]')
        .filter(visible))
    .slice(0, 200).map((e, index) => {
      const icon = iconLabel(e);
      const shown = ((e.innerText || e.value || '').trim() || icon).slice(0, 120);
      const named = (e.getAttribute('aria-label') || labelFor(e) || e.getAttribute('placeholder') || e.getAttribute('title') || '').trim();
      return {
        index,
        tag: e.tagName.toLowerCase(),
        role: e.getAttribute('role') || '',
        text: shown,
        label: named || icon,
        name: e.getAttribute('name') || e.getAttribute('id') || '',
        type: e.getAttribute('type') || '',
        href: e.getAttribute('href') || '',
        testid: e.getAttribute('data-testid') || e.getAttribute('data-test') || '',
        disabled: !!e.disabled,
        readonly: !!e.readOnly
      };
    });
  const headings = queryDeep('h1,h2,h3,[role="heading"]')
    .filter(visible).slice(0, 50).map(e => (e.innerText || '').trim()).filter(Boolean);
  const rows = prioritizeDialog(queryDeep('table tbody tr,[role="row"]').filter(visible))
    .slice(0, 20).map((e, index) => ({index, text: (e.innerText || '').trim().slice(0, 300)}));
  const fields = prioritizeDialog(queryDeep('input,textarea,select').filter(visible))
    .slice(0, 100).map((e, index) => ({
      index, tag: e.tagName.toLowerCase(), type: e.getAttribute('type') || '',
      label: e.getAttribute('aria-label') || labelFor(e) || e.getAttribute('placeholder') || e.getAttribute('title') || '',
      name: e.getAttribute('name') || e.getAttribute('id') || '',
      type: e.getAttribute('type') || '',
      value: e.value || '', disabled: !!e.disabled, readonly: !!e.readOnly
    }));
  return {
    title: document.title,
    controls,
    headings,
    rows,
    fields,
    dialogs: queryDeep('[role="dialog"],dialog,.modal,.drawer').filter(visible).length,
    tables: queryDeep('table,[role="grid"]').length,
    editable_controls: queryDeep('input:not([type="hidden"]),textarea,select,[contenteditable="true"]')
      .filter(e => visible(e) && !e.disabled && !e.readOnly).length,
    navigation: queryDeep('nav,[role="navigation"],aside').filter(visible).slice(0, 10)
      .map(e => (e.innerText || '').trim().slice(0, 1000)).filter(Boolean),
    breadcrumbs: queryDeep('[aria-label*="breadcrumb" i],.breadcrumb,.breadcrumbs')
      .filter(visible).slice(0, 10).map(e => (e.innerText || '').trim()).filter(Boolean),
    frames: Array.from(document.querySelectorAll('iframe')).slice(0, 20).map((e, index) => ({
      index, name: e.name || '', title: e.title || '', src: e.src || ''
    })),
    shadow_hosts: queryDeep('*').filter(e => e.shadowRoot).slice(0, 20)
      .map((e, index) => ({index, tag: e.tagName.toLowerCase(), label: e.getAttribute('aria-label') || ''}))
  };
}
"""


def _deep_text(page) -> str:
    """跨 shadow DOM 汇总可见文本。body.inner_text 不进 shadow root,微前端把内容
    渲染进 shadow DOM 后会漏读;此处递归拼接各 shadowRoot 文本作为补充。"""
    js = r"""
    () => {
      const parts = [];
      const walk = (root) => {
        if (root.body) parts.push(root.body.innerText || '');
        const all = root.querySelectorAll ? root.querySelectorAll('*') : [];
        all.forEach(h => { if (h.shadowRoot) { parts.push(h.shadowRoot.textContent || ''); walk(h.shadowRoot); } });
      };
      walk(document);
      return parts.join('\n');
    }
    """
    try:
        return str(page.evaluate(js) or "")[:20000]
    except Exception:
        return ""


def wait_for_settle(page, *, timeout_ms: int = 12000, stable_ms: int = 600,
                    poll_ms: int = 300, loading_markers: tuple[str, ...] = ("加载中", "Loading", "loading")) -> bool:
    """等页面(含微前端子应用)挂载稳定后再观察。

    确定性、零业务:不认任何业务词,只做两件通用事——
      ① 轮询跨 shadow DOM 的可见文本,连续 stable_ms 内长度不变即判稳定;
      ② 文本里还残留通用"加载中/Loading"占位符时不算稳定(除非超时)。
    超时返回 False(调用方照常观察,不阻断),稳定返回 True。
    """
    import time as _time
    deadline = _time.monotonic() + timeout_ms / 1000.0
    last_len = -1
    stable_since = None
    while _time.monotonic() < deadline:
        text = _deep_text(page)
        cur_len = len(text.strip())
        loading = any(m in text for m in loading_markers)
        if cur_len > 0 and cur_len == last_len and not loading:
            if stable_since is None:
                stable_since = _time.monotonic()
            elif (_time.monotonic() - stable_since) * 1000 >= stable_ms:
                return True
        else:
            stable_since = None
        last_len = cur_len
        page.wait_for_timeout(poll_ms)
    return False


class NetworkActivity:
    """跟踪浏览器上下文里在途的 XHR/fetch 请求数。

    wait_for_settle 只看可见文本是否稳定;但保存/删除类动作触发的异步接口
    未返回前,按钮 loading 通常不改变页面文本 → 文本"稳定"过早成立 → 下一步
    在数据回来前就执行(实测:保存接口耗时 ~1.5s,运行在响应到达前已判定失败)。
    本类在 context 级监听 request/requestfinished/requestfailed,只统计
    XHR/fetch,配合 wait_for_network_quiet 等请求归零并保持静默。
    """

    _TRACKED_TYPES = {"xhr", "fetch"}

    def __init__(self) -> None:
        self._inflight: dict[int, Any] = {}
        self._attached = False

    def attach(self, context) -> "NetworkActivity":
        """挂到 Playwright BrowserContext 上;重复调用不会重复注册监听。"""
        if self._attached or context is None:
            return self
        try:
            context.on("request", self._on_request)
            context.on("requestfinished", self._on_done)
            context.on("requestfailed", self._on_done)
            self._attached = True
        except Exception as exc:
            observe_swallowed("ui_agent.observer.NetworkActivity.attach", exc)
        return self

    @staticmethod
    def _kind(request) -> str:
        try:
            return str(getattr(request, "resource_type", "") or "").lower()
        except Exception:
            return ""

    def _on_request(self, request) -> None:
        try:
            if self._kind(request) in self._TRACKED_TYPES:
                # 持有引用直到请求结束:防止对象被回收后 id 复用导致计数错乱。
                self._inflight[id(request)] = request
        except Exception as exc:
            observe_swallowed("ui_agent.observer.NetworkActivity._on_request", exc)

    def _on_done(self, request) -> None:
        try:
            self._inflight.pop(id(request), None)
        except Exception as exc:
            observe_swallowed("ui_agent.observer.NetworkActivity._on_done", exc)

    def pending(self) -> int:
        return len(self._inflight)

    def reset(self) -> None:
        self._inflight.clear()


def wait_for_network_quiet(page, activity: NetworkActivity | None, *, timeout_ms: int = 8000,
                           quiet_ms: int = 400, poll_ms: int = 100) -> bool:
    """等 XHR/fetch 在途请求归零并持续静默 quiet_ms。

    超时返回 False(调用方照常继续,不阻断),静默达成返回 True。
    activity 为 None(未能挂上监听)时直接返回 True,保持与原行为兼容。
    等待用参数化 poll_ms,遵守 tests/test_wait_discipline.py 的等待纪律护栏。
    """
    if activity is None:
        return True
    import time as _time
    deadline = _time.monotonic() + timeout_ms / 1000.0
    quiet_since = None
    while _time.monotonic() < deadline:
        if activity.pending() == 0:
            if quiet_since is None:
                quiet_since = _time.monotonic()
            elif (_time.monotonic() - quiet_since) * 1000 >= quiet_ms:
                return True
        else:
            quiet_since = None
        page.wait_for_timeout(poll_ms)
    return activity.pending() == 0 and quiet_since is not None


def observe(page) -> dict[str, Any]:
    snapshot = dict(page.evaluate(OBSERVE_JS) or {})
    snapshot["url"] = page.url
    try:
        body = page.locator("body").inner_text(timeout=3000)[:20000]
    except Exception:
        body = ""
    deep = _deep_text(page)
    # 合并:body.inner_text 的 light DOM 文本 + shadow DOM 补充文本,去重拼接。
    merged = body
    if deep and deep not in body:
        merged = (body + "\n" + deep)[:20000]
    snapshot["body_text"] = merged
    return snapshot
