"""
语义 UI 动作回放(通用,UI 深水区):把页面操作记成"按标签/表头语义定位"的步骤,
回放时**重新观察定位**控件再执行(不记坐标,抗 DOM 漂移;借 dsh record→replay 思路)。
专门处理之前超时的复杂控件:级联下拉、可编辑网格单元格、日期选择。

page_model(存 workspace/knowledge_base/page_model/<feature>.json):一串语义步骤
  [{action, label, value, ...}]:
    text|number|textarea : {action, label, value}         标签定位 input/textarea → fill
    select               : {action, label, value}         原生 select 或自定义下拉(点开选项)
    search_select        : {action, label, value?, index?} 搜索型选择器(弹层搜索框+选项,hi-v5 等)
    cascader             : {action, label, path:[l1,l2..]} 级联:点开 → 逐级点选项文本
    date                 : {action, label, value}          直接填 input,失败则点开选当天格
    grid_cell            : {action, column, value, row:0}   可编辑表格:按表头文本定位列、行号定位行 → 激活编辑 → 填
    click                : {action, text|role,name}         语义点击(按钮/链接)
回放纯 Playwright,选择器按 UI 套件配置(复用 DEFAULT_UI),失败逐步返回,供自愈/记账。
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from core.observability import observe_swallowed
from core.discovery.fields import DEFAULT_UI
from core.ui_heal import resolve_input
from core.wait_policy import WAIT, pause


def _item(page, label: str, ui: dict):
    """按标签拿到表单项容器。用 .filter(has_text=) —— 注意 :has-text() 在逗号选择器里只绑最后一个
    分支,会退化成"取第一个 form-item",这里避开那个坑。

    抽屉/弹窗的筛选表单常被预渲染成隐藏副本,且同一字段会命中"外层包装 .xx-form-item > 内层
    .xx-form-label.xx-form-item"两级;外层中心被 .xx-drawer__overlay 遮罩拦截。这里只在可见项里
    选 DOM 最深(最内层)的那个,保证点到的控件在遮罩之上。"""
    items = page.locator(ui["form_item"]).filter(has_text=label)
    try:
        count = items.count()
    except Exception as exc:  # noqa: BLE001
        observe_swallowed("ui_actions._item.count", exc)
        count = 0
    best = None
    best_depth = -1
    for i in range(count):
        item = items.nth(i)
        try:
            if not item.is_visible():
                continue
            depth = item.evaluate(
                "e => { let d = 0, n = e; while (n.parentElement) { d += 1; n = n.parentElement; } return d; }")
        except Exception as exc:  # noqa: BLE001
            observe_swallowed("ui_actions._item.visible", exc)
            continue
        if depth > best_depth:
            best, best_depth = item, depth
    return best if best is not None else items.first


def _text(page, label, value, ui, llm_resolver=None, selector="") -> str:
    """多策略定位输入控件并填;返回命中的策略名(非 form-item = 发生自愈)。

    ``selector`` 来自源码级绑定,命中时策略名为 source-selector。"""
    loc, strat = resolve_input(page, label, ui, llm_resolver, selector=selector)
    if loc is None:
        raise RuntimeError(f"找不到字段『{label}』的输入控件(主/备/LLM 策略均失效)")
    loc.fill(str(value), timeout=4000)
    return strat


def _select(page, label, value, ui, selector="") -> None:
    if selector:
        # 源码绑定命中:先按原生 select 选,再按组件库触发器点开选。
        bound = page.locator(selector).first
        try:
            bound.select_option(label=str(value), timeout=2500)
            return
        except Exception as exc:  # noqa: BLE001  非原生 select:走点开选项
            observe_swallowed("ui_actions._select.bound", exc)
        try:
            bound.click(timeout=3000)
            pause(page, WAIT.tick)
            _pick_option(page, value)
            return
        except Exception as exc:  # noqa: BLE001  绑定失配时退回标签策略
            observe_swallowed("ui_actions._select.bound_click", exc)
    it = _item(page, label, ui)
    native = it.locator("select")
    if native.count():
        native.first.select_option(label=str(value))
        return
    # hi-v5 等组件的表单项包着 label 与 picker:点表单项中心可能落在 label 上(被拦截),
    # 优先点表单项内的实际触发器(role=picker/combobox/mock-input)。
    trigger = it.locator(
        '[role="picker"]:visible, [role="combobox"]:visible, [role="mock-input"]:visible, '
        '[class*="select"]:visible')
    if trigger.count():
        trigger.first.click(timeout=3000)
    else:
        it.click(timeout=3000)                # 自定义下拉:点开
    pause(page, WAIT.tick)
    _pick_option(page, value)


# 下拉弹层的通用特征:选项常 teleport 到 body,不在 form-item 里,文本还可能与表格单元格同名。
_OVERLAY_SEL = (
    '[role="listbox"]:visible, [role="menu"]:visible, '
    '.ant-select-dropdown:visible, .el-select-dropdown:visible, '
    '[class*="picker__popper"]:visible, [class*="select__dropdown"]:visible, '
    '[class*="popper"]:visible, [class*="dropdown"]:visible'
)


def _last_visible(page, selector: str):
    loc = page.locator(selector)
    try:
        count = loc.count()
    except Exception as exc:  # noqa: BLE001
        observe_swallowed("ui_actions._last_visible", exc)
        return None
    return loc.nth(count - 1) if count else None


def _option_text_matches(locator, value: str) -> list:
    """可见选项里文本完全等于 value 的元素(逐项读 inner_text,不按全页文本命中)。"""
    out = []
    try:
        count = locator.count()
    except Exception as exc:  # noqa: BLE001
        observe_swallowed("ui_actions._option_text_matches", exc)
        return out
    for i in range(count):
        item = locator.nth(i)
        try:
            if item.inner_text().strip() == value:
                out.append(item)
        except Exception as exc:  # noqa: BLE001
            observe_swallowed("ui_actions._option_text_matches.item", exc)
    return out


def _pick_option(page, value) -> None:
    """在已展开的下拉弹层里选 value。弹层展开但无此选项时失败,绝不回退去点页面上的同名表格单元格。"""
    value = str(value or "").strip()
    overlay = _last_visible(page, _OVERLAY_SEL)
    if overlay is not None:
        options = overlay.locator('[role="option"]:visible')
        if not options.count():
            options = overlay.locator('li:visible, [class*="option"]:visible, [class*="item"]:visible')
        if value:
            for element in _option_text_matches(options, value):
                element.click(timeout=4000)
                return
            exact = overlay.get_by_text(value, exact=True)
            if exact.count():
                exact.first.click(timeout=4000)
                return
            raise RuntimeError(f"下拉弹层中没有选项『{value}』")
        if options.count():
            options.first.click(timeout=4000)
            return
        raise RuntimeError("下拉弹层已展开但没有可点选项")
    # 没有可识别的弹层:兼容纯自定义下拉(如 <div onclick> 列表),排除表格行里的同名单元格
    if not value:
        raise RuntimeError("下拉已展开但未提供选项值,且无法定位弹层选项")
    matches = page.get_by_text(value, exact=True)
    for i in range(matches.count()):
        element = matches.nth(i)
        try:
            if element.evaluate("e => !!e.closest('tr')"):
                continue
            element.click(timeout=3000)
            return
        except Exception as exc:  # noqa: BLE001
            observe_swallowed("ui_actions._pick_option.fallback", exc)
    raise RuntimeError(f"找不到下拉选项『{value}』(已排除表格单元格)")



def _search_select(page, a, ui) -> None:
    """搜索型选择器(hi-v5-picker/fn-search-select 等:点开→弹层搜索框→选项列表→点选)。
    通用:选项挂 body 级弹层(非 form-item 内),选项文本常多行('名称\\n编码'),原生 _select 的
    exact 文本匹配够不着。这里:按 label/placeholder 定位触发点→点开→(可选)搜索框输入过滤→
    点第 index 个(或含 value 文本的)选项→等联动。
    a: {label, value?(搜索/匹配文本), index?(默认0)}。"""
    label = a.get("label", "")
    value = a.get("value")
    idx = int(a.get("index", 0) or 0)
    # 定位触发点:优先 placeholder 含 label,退回当前可见业务项；同页可能有隐藏/虚拟表单副本。
    trig = page.locator(f'[placeholder*="{label}"]')
    candidates = []
    if a.get("selector"):
        try:
            bound = page.locator(str(a["selector"]))
            if bound.count():
                candidates.append(bound)
        except Exception as exc:  # noqa: BLE001  选择器语法错误时退回标签策略
            observe_swallowed("ui_actions._search_select.bound", exc)
    if trig.count():
        candidates.append(trig)
    try:
        item = _item(page, label, ui)
        if item.count():
            candidates.append(item.locator('[class*="picker"],[class*="select"],input,button:visible'))
            candidates.append(item)
    except Exception as exc:
        observe_swallowed("ui_actions._search_select", exc)
    # HiUI editable grids render the field label in a line-summary cell rather
    # than a form-item; use the nearest visible cell as a last deterministic fallback.
    text_label = page.get_by_text(str(label), exact=True)
    if text_label.count():
        candidates.append(text_label)
        candidates.append(text_label.last.locator("xpath=ancestor::td[1]"))
    last = None
    for candidate in candidates:
        try:
            loc = candidate.last if hasattr(candidate, "last") else candidate
            loc.wait_for(state="visible", timeout=1200)
            loc.scroll_into_view_if_needed(timeout=1000)
            loc.click(timeout=2500)
            break
        except Exception as exc:  # noqa: BLE001
            last = exc
    else:
        raise RuntimeError(f"找不到可见搜索选择器『{label}』: {str(last)[:120]}")
    pause(page, WAIT.expand)
    # 可见弹层(hi-v5 弹层挂 body);取最后一个可见的下拉/picker 弹层
    popper = page.locator(
        '[class*="picker__popper"]:visible, [class*="select__dropdown"]:visible, '
        '.fn-search-select-overlay:visible, [class*="popper"]:visible').last
    # 有搜索框且给了 value → 过滤
    if value:
        si = popper.locator('input:visible').first
        if si.count():
            si.fill(str(value), timeout=3000)
            pause(page, WAIT.animation)
    # 选项:弹层内 option/item/li;给了 value 优先按文本点,否则点第 idx 个
    picked = False
    if value:
        cand = popper.get_by_text(str(value)).first
        if cand.count():
            cand.click(timeout=4000)
            picked = True
    if not picked:
        opts = popper.locator('[class*="option"]:visible, [class*="item"]:visible, li:visible')
        opts.nth(idx).click(timeout=4000)
    pause(page, WAIT.render)   # 等联动带出


def _cascader(page, label, path, ui) -> None:
    """级联:点开控件,按 path 逐级点选项文本(多级类目这类)。"""
    _item(page, label, ui).click(timeout=3000)
    pause(page, WAIT.tick)
    for seg in path:
        page.get_by_text(str(seg), exact=True).first.click(timeout=3000)
        pause(page, WAIT.micro)


def _date(page, label, value, ui, llm_resolver=None, selector="") -> str:
    """日期:多策略定位 input,优先直接键入;失败则点开选面板里匹配格。返回命中的策略名。"""
    inp, strat = resolve_input(page, label, ui, llm_resolver, selector=selector)
    if inp is None:
        raise RuntimeError(f"找不到日期字段『{label}』")
    try:
        inp.fill(str(value), timeout=2500)
        inp.press("Enter")
    except Exception:  # noqa: BLE001
        inp.click(timeout=2500)
        pause(page, WAIT.tick)
        page.get_by_text(str(value), exact=True).first.click(timeout=2500)
    return strat


def _grid_cell(page, column, value, ui, row: int = 0) -> None:
    """可编辑网格:按表头文本定位列号,按行号定位行,点开单元格编辑器填值。
    之前通用 td:nth-child 填不中 HiUI 可编辑格 —— 这里先按表头文本算列,再点单元格激活再填。"""
    table = page.locator("table").first
    headers = table.locator("thead th")
    n = headers.count()
    col_idx = None
    for i in range(n):
        if (headers.nth(i).inner_text() or "").strip() == column:
            col_idx = i
            break
    if col_idx is None:
        raise RuntimeError(f"网格找不到列『{column}』")
    cell = table.locator("tbody tr").nth(row).locator("td").nth(col_idx)
    cell.click(timeout=3000)                  # 激活该格的编辑器
    pause(page, WAIT.micro)
    editor = cell.locator("input, textarea")
    if editor.count():
        editor.first.fill(str(value), timeout=3000)
    else:                                     # 编辑器浮在格外(portal),退回页面级 input
        page.locator("input:focus, textarea:focus").first.fill(str(value), timeout=3000)


def _click(page, step, ui) -> None:
    """按 role+name 或 text 点击;组件库按钮(图标/嵌套 span/空格文案)常让 role/exact 匹配落空,
    故依次自愈:role+name → text 精确 → text 模糊 → `:has-text` 第一个可见可点元素。

    row_text:把同名行内按钮限定到含该文本的表格行(履历页同名『处理/查看』按记录跳转)。
    row_index:没有唯一行文本时按 0 起的行序号定位;row_text 存在时优先用它(文本抗排序变化)。"""
    name = step.get("name") or step.get("text") or ""
    scope = page
    row_text = str(step.get("row_text") or "").strip()
    if row_text:
        rows = page.locator("tbody tr").filter(has_text=row_text)
        if not rows.count():
            raise RuntimeError(f"找不到含『{row_text}』的表格行")
        scope = rows.last              # 展开子表时包装行在前,最内层记录行在后
    elif step.get("row_index") is not None:
        try:
            index = int(step["row_index"])
        except (TypeError, ValueError):
            raise RuntimeError(f"row_index 不是整数: {step['row_index']!r}") from None
        rows = page.locator("tbody tr")
        total = rows.count()
        if index < 0 or index >= total:
            raise RuntimeError(f"第 {index} 行不存在:表格当前共 {total} 行")
        scope = rows.nth(index)
    attempts = []
    if step.get("selector"):
        attempts.append(lambda: scope.locator(str(step["selector"])).first)
    # 行内按钮与表头/正文同名时,role+名称是唯一能限定到按钮的定位方式(名称可来自 text)。
    if step.get("role") and name:
        attempts.append(lambda: scope.get_by_role(step["role"], name=name, exact=True).first)
    if step.get("text"):
        attempts.append(lambda: scope.get_by_text(str(step["text"]), exact=True).first)
    if name:
        attempts.append(lambda: scope.get_by_text(name, exact=False).first)
        # 只认可见的(组件库表格里同名按钮常有隐藏/虚拟行副本,.first 可能命中隐藏的)
        attempts.append(lambda: scope.locator(
            f"button:has-text('{name}'):visible, a:has-text('{name}'):visible, "
            f"[role=button]:has-text('{name}'):visible").first)
    last = None
    for mk in attempts:
        try:
            loc = mk()
            loc.wait_for(state="visible", timeout=2500)
            try:
                loc.scroll_into_view_if_needed(timeout=1500)
            except Exception as exc:  # noqa: BLE001
                observe_swallowed("ui_actions._click", exc)
            loc.click(timeout=2500)
            return
        except Exception as e:  # noqa: BLE001  试下一个定位策略
            last = e
    # 兜底:强制点第一个可见同名元素(越过 antd 遮挡层/动画态)
    if name:
        try:
            scope.locator(f":is(button,a,[role=button]):has-text('{name}'):visible").first.click(timeout=2000, force=True)
            return
        except Exception as exc:  # noqa: BLE001
            observe_swallowed("ui_actions._click", exc)
    raise RuntimeError(f"点击失败(所有定位策略落空): {name!r} · {str(last)[:80]}")


def _expand_row(page, step) -> None:
    """展开表格行(hi-v5 行 switcher 内嵌子表):可选 text 指定行,缺省展开首行。"""
    text = str(step.get("text") or "").strip()
    rows = page.locator("tbody tr")
    if text:
        row = rows.filter(has_text=text).last
        if not row.count():
            raise RuntimeError(f"找不到含『{text}』的表格行")
    else:
        row = rows.first
    switcher = row.locator(
        ".hi-v5-table__switcher:visible, [class*='switcher']:visible, "
        "td:first-child button:visible").first
    if not switcher.count():
        switcher = page.locator(".hi-v5-table__switcher:visible, [class*='switcher']:visible").first
    if not switcher.count():
        raise RuntimeError("找不到可展开的行开关")
    switcher.click(timeout=5000)
    pause(page, WAIT.render)


def replay(page, actions: list[dict], ui: dict | None = None, llm_resolver=None) -> list[dict]:
    """按 page_model 回放一串语义动作,返回每步 {action, target, ok, error}。失败不中断,留给自愈/记账。
    llm_resolver 可选:确定性定位失败时交 LLM 重解析(由 skill 的会话 LLM 注入),命中记 heal=llm。"""
    ui = ui or DEFAULT_UI
    results = []
    for a in actions:
        act = a.get("action", "text")
        target = a.get("label") or a.get("column") or a.get("text") or a.get("name") or ""
        try:
            strat = ""
            if act == "goto":
                # v2 page 步骤:按用例给定的 URL 真实导航。等待 domcontentloaded,
                # 让后续断言在目标页面而不是上一页上评估。
                page.goto(str(a.get("url") or a.get("value") or ""),
                          wait_until="domcontentloaded", timeout=20000)
                target = str(a.get("url") or a.get("value") or "")
            elif act in ("text", "number", "textarea"):
                strat = _text(page, a["label"], a.get("value", ""), ui, llm_resolver,
                              selector=str(a.get("selector") or ""))
            elif act == "select":
                _select(page, a["label"], a.get("value", ""), ui,
                        selector=str(a.get("selector") or ""))
            elif act == "search_select":
                _search_select(page, a, ui)
            elif act == "cascader":
                _cascader(page, a["label"], a.get("path") or [], ui)
            elif act == "date":
                strat = _date(page, a["label"], a.get("value", ""), ui, llm_resolver,
                              selector=str(a.get("selector") or ""))
            elif act == "grid_cell":
                _grid_cell(page, a["column"], a.get("value", ""), ui, int(a.get("row", 0)))
            elif act == "click":
                _click(page, a, ui)
            elif act == "expand_row":
                _expand_row(page, a)
            elif act == "fill":
                # 按 placeholder/selector 直填(搜索框等无 label 的输入);清空后填
                if a.get("placeholder"):
                    loc = page.get_by_placeholder(a["placeholder"], exact=False).first
                else:
                    loc = page.locator(a["selector"]).first
                loc.fill(str(a.get("value", "")), timeout=3000)
            elif act == "upload":
                source = Path(str(a.get("path") or "")).resolve()
                if not source.is_file():
                    raise FileNotFoundError(source)
                if a.get("selector"):
                    loc = page.locator(a["selector"]).first
                elif a.get("label"):
                    loc = _item(page, a["label"], ui).locator('input[type="file"]').first
                else:
                    loc = page.locator('input[type="file"]').first
                loc.set_input_files(str(source), timeout=5000)
                row_extra = {"file": str(source), "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                             "size": source.stat().st_size}
            elif act == "download":
                output_dir = Path(str(a.get("output_dir") or ".")).resolve()
                output_dir.mkdir(parents=True, exist_ok=True)
                with page.expect_download(timeout=int(a.get("timeout_ms") or 15000)) as info:
                    _click(page, a, ui)
                download = info.value
                suggested = download.suggested_filename
                target_path = output_dir / str(a.get("filename") or suggested)
                download.save_as(str(target_path))
                if a.get("expected_name") and str(a["expected_name"]) != suggested:
                    raise AssertionError(f"download filename: {suggested!r}")
                minimum_size = int(a.get("min_size") or 1)
                if target_path.stat().st_size < minimum_size:
                    raise AssertionError(f"download size below {minimum_size}")
                expected_hash = str(a.get("sha256") or "")
                actual_hash = hashlib.sha256(target_path.read_bytes()).hexdigest()
                if expected_hash and expected_hash != actual_hash:
                    raise AssertionError("download sha256 mismatch")
                row_extra = {"file": str(target_path), "sha256": actual_hash,
                             "size": target_path.stat().st_size}
            elif act == "file_edit":
                # 下载 → 编辑 → 回传:编辑的是本地副本,真正的写发生在 upload 动作,
                # 因此这里不做服务端写入,也不受写策略拦截。
                from core.file_ops import edit_file

                source = str(a.get("path") or "").strip()
                if not source or "${" in source:
                    raise RuntimeError(f"file_edit 缺少可用文件路径: {source!r}")
                edited = edit_file(source, a.get("ops") or [], output=a.get("output"))
                row_extra = {"file": str(edited), "edited_from": source,
                             "sha256": hashlib.sha256(edited.read_bytes()).hexdigest(),
                             "size": edited.stat().st_size,
                             "ops": len(a.get("ops") or [])}
            elif act == "frame_click":
                frame = page.frame_locator(str(a["frame"]))
                name = str(a.get("name") or a.get("text") or "")
                locator = frame.get_by_role(str(a.get("role") or "button"), name=name,
                                            exact=bool(a.get("exact", True))).first
                locator.click(timeout=int(a.get("timeout_ms") or 5000))
            elif act == "frame_fill":
                frame = page.frame_locator(str(a["frame"]))
                locator = frame.locator(str(a["selector"])).first
                locator.fill(str(a.get("value") or ""), timeout=int(a.get("timeout_ms") or 5000))
            elif act == "press":
                locator = page.locator(str(a.get("selector") or "body")).first
                locator.press(str(a.get("key") or "Enter"), timeout=int(a.get("timeout_ms") or 5000))
            elif act == "hover":
                if a.get("selector"):
                    page.locator(str(a["selector"])).first.hover(timeout=5000)
                else:
                    page.get_by_text(str(a.get("text") or ""), exact=False).first.hover(timeout=5000)
            elif act in {"check", "uncheck"}:
                locator = resolve_input(page, str(a.get("label") or ""), ui, llm_resolver,
                                        selector=str(a.get("selector") or ""))[0]
                if locator is None:
                    raise RuntimeError(f"找不到复选框字段『{a.get('label')}』")
                if act == "check":
                    locator.check(timeout=5000)
                else:
                    locator.uncheck(timeout=5000)
            elif act == "wait_for":
                if a.get("text"):
                    locator = page.get_by_text(str(a["text"]), exact=bool(a.get("exact", False))).first
                else:
                    locator = page.locator(str(a.get("selector") or "body")).first
                locator.wait_for(state=str(a.get("state") or "visible"),
                                 timeout=int(a.get("timeout_ms") or 10000))
            elif act == "scroll":
                locator = page.locator(str(a.get("selector") or "body")).first
                locator.scroll_into_view_if_needed(timeout=int(a.get("timeout_ms") or 5000))
            elif act == "assert_visible":
                if a.get("text"):
                    loc = page.get_by_text(str(a["text"]), exact=bool(a.get("exact", False))).first
                else:
                    loc = page.locator(str(a["selector"])).first
                loc.wait_for(state="visible", timeout=int(a.get("timeout_ms") or 5000))
            elif act == "wait_ms":
                page.wait_for_timeout(int(a.get("ms") or 1000))
            else:
                raise RuntimeError(f"未知动作 {act}")
            row = {"action": act, "target": target, "ok": True, "error": ""}
            if "row_extra" in locals():
                row.update(row_extra)
                del row_extra
            if strat and strat != "form-item":   # 走了备用策略 = 发生自愈,标出来供回写知识待审
                row["heal"] = strat
            results.append(row)
        except Exception as e:  # noqa: BLE001
            results.append({"action": act, "target": target, "ok": False, "error": str(e)[:120]})
    return results
