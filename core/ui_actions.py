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
import json
import time
from pathlib import Path
from typing import Any

from core import ui_readback, ui_scope
from core.observability import observe_swallowed
from core.discovery.fields import DEFAULT_UI
from core.ui_heal import resolve_input
from core.wait_policy import WAIT, pause


def _item(page, label: str, ui: dict):
    """按标签拿到表单项容器。用 .filter(has_text=) —— 注意 :has-text() 在逗号选择器里只绑最后一个
    分支,会退化成"取第一个 form-item",这里避开那个坑。"""
    return page.locator(ui["form_item"]).filter(has_text=label).first


def _text(page, label, value, ui, llm_resolver=None) -> str:
    """多策略定位输入控件并填;返回命中的策略名(非 form-item = 发生自愈)。"""
    loc, strat = resolve_input(page, label, ui, llm_resolver)
    if loc is None:
        raise RuntimeError(f"找不到字段『{label}』的输入控件(主/备/LLM 策略均失效)")
    loc.fill(str(value), timeout=4000)
    return strat


def _select(page, label, value, ui) -> None:
    it = _item(page, label, ui)
    native = it.locator("select")
    if native.count():
        native.first.select_option(label=str(value))
        return
    it.click(timeout=3000)                    # 自定义下拉:点开
    pause(page, WAIT.tick)
    page.get_by_text(str(value), exact=True).first.click(timeout=3000)


def _search_select(page, a, ui) -> None:
    """搜索型选择器(hi-v5-picker/fn-search-select 等:点开→弹层搜索框→选项列表→点选)。
    通用:选项挂 body 级弹层(非 form-item 内),选项文本常多行('名称\\n编码'),原生 _select 的
    exact 文本匹配够不着。这里:按 label/placeholder 定位触发点→点开→(可选)搜索框输入过滤→
    点第 index 个(或含 value 文本的)选项→等联动。
    a: {label, value?(搜索/匹配文本), index?(默认0)}。"""
    label = a.get("label", "")
    value = a.get("value")
    idx = int(a.get("index", 0) or 0)
    # 定位触发点:优先可见表单项里的 picker/mock-input；同页可能有隐藏/虚拟表单副本。
    candidates = []
    items = page.locator(ui["form_item"]).filter(has_text=label)
    for index in range(items.count()):
        item = items.nth(index)
        try:
            if not item.is_visible():
                continue
        except Exception as exc:  # noqa: BLE001  探测失败按不可见处理，但记账
            observe_swallowed("ui_actions.visible_probe", exc)
            continue
        mock = item.locator("[role=mock-input]")
        if mock.count():
            candidates.append(mock.first)
        picker = item.locator("[role=picker]")
        if picker.count():
            candidates.append(picker.first)
        candidates.append(item.locator('[class*="picker"],[class*="select"],input,button'))
        candidates.append(item)
    trig = page.locator(f'[placeholder*="{label}"]')
    if trig.count():
        candidates.insert(0, trig)
    # 弹框内的 search-select 常把提示文案渲染成 mock-input 里的 span 而不是
    # input.placeholder,用例 target 直接写提示文案时按该文案找触发点。
    mock_by_text = page.locator(f'[role=mock-input]:has-text("{label}")')
    if mock_by_text.count():
        candidates.insert(0, mock_by_text)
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
    # 可见弹层(hi-v5 弹层挂 body);统一走 ui_scope.dropdown 取最后一个可见弹层
    popper = ui_scope.dropdown(page)
    if popper is None:
        raise RuntimeError(f"『{label}』点开后没有可见下拉弹层")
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


def _date(page, label, value, ui, llm_resolver=None) -> str:
    """日期:多策略定位 input,优先直接键入;失败则点开选面板里匹配格。返回命中的策略名。"""
    inp, strat = resolve_input(page, label, ui, llm_resolver)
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


def _radio(page, label, value, ui) -> None:
    """单选组：在目标表单项内按可见文案点选，避免全局同名字符串误点。
    页面可能保留隐藏的表单副本，逐个筛可见容器。"""
    items = page.locator(ui["form_item"]).filter(has_text=label)
    for index in range(items.count()):
        item = items.nth(index)
        try:
            if not item.is_visible():
                continue
        except Exception as exc:  # noqa: BLE001  探测失败按不可见处理，但记账
            observe_swallowed("ui_actions.visible_probe", exc)
            continue
        options = item.get_by_text(str(value), exact=True)
        for opt_index in range(options.count()):
            option = options.nth(opt_index)
            if option.is_visible():
                option.click(timeout=3000)
                return
    options = page.get_by_text(str(value), exact=True)
    for index in range(options.count()):
        option = options.nth(index)
        try:
            if option.is_visible():
                option.click(timeout=3000)
                return
        except Exception as exc:  # noqa: BLE001  探测失败按不可见处理，但记账
            observe_swallowed("ui_actions.visible_probe", exc)
            continue
    raise RuntimeError(f"找不到单选『{label}={value}』")


def _row_click(page, a) -> None:
    """数据行内按钮：按行内文本定位记录，再点该行的按钮（删除/转移/处理等）。"""
    row_text = str(a.get("row_text") or "")
    name = str(a.get("name") or a.get("text") or "")
    row = ui_scope.table_row(page, row_text=row_text)
    if row is None and row_text:
        # 行可能还在渲染:等首行出现后重试一次,避免异步列表的假失败。
        try:
            page.locator("table tbody tr").first.wait_for(state="visible", timeout=5000)
        except Exception as exc:  # noqa: BLE001  等待超时仍按定位失败上报
            observe_swallowed("ui_actions._row_click", exc)
        row = ui_scope.table_row(page, row_text=row_text)
    if row is None:
        raise RuntimeError(f"找不到目标行: {row_text!r}")
    button = row.locator("button, a, [role=button]").filter(has_text=name).first
    button.wait_for(state="visible", timeout=4000)
    button.scroll_into_view_if_needed(timeout=1500)
    button.click(timeout=3000)


def _dialog_click(page, name: str) -> None:
    """在最后一个可见弹框内点确定/取消，避免命中页面同名的顶部按钮。"""
    scope = ui_scope.dialog(page) or page.locator("body")
    button = scope.get_by_role("button", name=str(name), exact=True)
    if not button.count():
        button = scope.locator("button, [role=button]").filter(has_text=str(name))
    button.first.click(timeout=4000)


def json_asset_url(payload: Any) -> str:
    """导出接口常返回 ``{code:200,data:'https://...xlsx'}``，取出预签名地址。"""
    if not isinstance(payload, dict):
        return ""
    if str(payload.get("code")) != "200":
        return ""
    data = payload.get("data")
    return data if isinstance(data, str) and data.startswith(("http://", "https://")) else ""


def _download(page, a, ui) -> dict:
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
    extra = {"file": str(target_path), "sha256": actual_hash, "size": target_path.stat().st_size}
    if a.get("follow_json_url"):
        payload = json.loads(target_path.read_text(encoding="utf-8"))
        url = json_asset_url(payload)
        if not url:
            raise AssertionError(f"download json has no asset url: code={payload.get('code') if isinstance(payload, dict) else '?'}")
        response = page.request.get(url, timeout=int(a.get("asset_timeout_ms") or 30000))
        if not response.ok:
            raise AssertionError(f"asset fetch status {response.status}")
        asset_name = str(a.get("asset_filename") or (target_path.stem + "_asset.xlsx"))
        asset_path = output_dir / asset_name
        asset_path.write_bytes(response.body())
        head = asset_path.read_bytes()[:2]
        if head != b"PK":
            raise AssertionError(f"asset is not xlsx: head={head!r}")
        extra.update({"asset_file": str(asset_path), "asset_size": asset_path.stat().st_size,
                      "asset_url": url.split("?")[0]})
    return extra


def _click(page, step, ui) -> None:
    """按 role+name 或 text 点击;组件库按钮(图标/嵌套 span/空格文案)常让 role/exact 匹配落空,
    故依次自愈:role+name → text 精确 → text 模糊 → `:has-text` 第一个可见可点元素。"""
    name = step.get("name") or step.get("text") or ""
    attempts = []
    if step.get("selector"):
        attempts.append(lambda: page.locator(str(step["selector"])).first)
    if step.get("role") and step.get("name"):
        attempts.append(lambda: page.get_by_role(step["role"], name=step["name"]).first)
    if step.get("text"):
        attempts.append(lambda: page.get_by_text(str(step["text"]), exact=True).first)
    if name:
        attempts.append(lambda: page.get_by_text(name, exact=False).first)
        # 只认可见的(组件库表格里同名按钮常有隐藏/虚拟行副本,.first 可能命中隐藏的)
        attempts.append(lambda: page.locator(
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
            page.locator(f":is(button,a,[role=button]):has-text('{name}'):visible").first.click(timeout=2000, force=True)
            return
        except Exception as exc:  # noqa: BLE001
            observe_swallowed("ui_actions._click", exc)
    raise RuntimeError(f"点击失败(所有定位策略落空): {name!r} · {str(last)[:80]}")


def _check_cascader(page, a, ui) -> str:
    """级联复选(hi-v5 等):逐级展开,末级优先勾 li 内 checkbox;返回回读状态。

    与 cascader(只点文本)不同,这里明确要把末级勾上,并回读 checked:
    勾中 → verified;节点存在但未勾中 → 抛 AssertionError(判失败);
    找不到可判定 checked 的载体 → unverifiable(诚实标记)。
    """
    label = str(a.get("label") or "")
    path = [str(seg) for seg in (a.get("path") or [])]
    if not path:
        raise RuntimeError("check_cascader 缺少 path")
    _item(page, label, ui).click(timeout=3000)
    pause(page, WAIT.tick)
    node = None
    for depth, seg in enumerate(path):
        scope = ui_scope.dropdown(page) or page
        node = scope.locator('[class*="option"], li, [role=menuitem], [role=treeitem]') \
            .filter(has_text=seg).first
        if not node.count():
            node = scope.get_by_text(seg, exact=True).first
        if not node.count():
            raise RuntimeError(f"级联『{label}』第 {depth + 1} 级找不到选项『{seg}』")
        try:
            node.scroll_into_view_if_needed(timeout=1000)
        except Exception as exc:  # noqa: BLE001
            observe_swallowed("ui_actions._check_cascader", exc)
        if depth == len(path) - 1:
            box = node.locator('input[type="checkbox"]')
            if box.count():
                box.first.check(timeout=3000)
            else:
                node.click(timeout=3000)
        else:
            node.click(timeout=3000)
        pause(page, WAIT.micro)
    # 回读末级节点勾选态(弹层此时可能尚未收起)
    if node is None:
        return "unverifiable"
    box = node.locator('input[type="checkbox"]')
    if box.count():
        if not box.first.is_checked():
            raise AssertionError(f"级联『{label}』末级『{path[-1]}』未勾选")
        return "verified"
    checked = node.locator('[aria-checked="true"], [class*="checked"]')
    if checked.count():
        return "verified"
    return "unverifiable"


_LABEL_STRATEGIES = {"form-item", "label-for", "label-sibling"}


def _resolve_recorded(page, locators: list[dict], ui=None, llm_resolver=None):
    """按录制定位链重定位控件:角色+名称 → label → placeholder → 文本 → CSS。

    返回 (locator, 策略名)。label 只在真正的标签策略命中时算数(resolve_input 内部的
    placeholder 兜底与 placeholder 定位链同源,留到 placeholder 那一级再试)。
    有 label 时 placeholder 不作为回放策略——标签失效时它同样容易误命中,直接退 CSS 兜底。
    """
    ui = ui or DEFAULT_UI
    has_label = any(str(item.get("by")) == "label" for item in locators or [])
    for item in locators or []:
        by = str(item.get("by") or "")
        try:
            if by == "label":
                candidate, strat = resolve_input(page, str(item.get("text") or ""), ui, llm_resolver)
                if candidate is None or strat not in _LABEL_STRATEGIES:
                    continue
                locator = candidate
            elif by == "placeholder":
                if has_label:
                    continue
                locator = page.get_by_placeholder(str(item.get("text") or ""), exact=False).first
            elif by == "role":
                role = str(item.get("role") or "button")
                name = str(item.get("name") or "")
                locator = (page.get_by_role(role, name=name).first if name
                           else page.get_by_role(role).first)
            elif by == "text":
                locator = page.get_by_text(str(item.get("text") or ""), exact=True).first
            elif by == "css":
                selector = str(item.get("selector") or "")
                if not selector:
                    continue
                locator = page.locator(selector).first
            else:
                continue
            if locator.count() and locator.is_visible():
                return locator, by
        except Exception as exc:  # noqa: BLE001  某级策略探测失败,继续下一级
            observe_swallowed("ui_actions._resolve_recorded", exc)
    return None, ""


def _resolve_recorded_check(page, locators: list[dict]):
    """check/uncheck 的兜底:录到的 CSS 常指向组件库里被隐藏的真实 input。

    可见的勾选框是包住 input 的 <label>(或 aria 隐藏 + 自绘方块)。按同一 CSS 找到
    input 后改点它可见的 label,返回 (locator, 策略) 或 (None, "")。
    """
    for item in locators or []:
        if str(item.get("by")) != "css":
            continue
        selector = str(item.get("selector") or "")
        if not selector:
            continue
        try:
            box = page.locator(selector).first
            if not box.count():
                continue
            if box.is_visible():
                return box, "css"
            label = box.locator("xpath=ancestor::label[1]")
            if label.count() and label.first.is_visible():
                return label.first, "css-label"
        except Exception as exc:  # noqa: BLE001  某一级探测失败,继续下一级
            observe_swallowed("ui_actions._resolve_recorded_check", exc)
    return None, ""


def _recorded(page, a, ui=None, llm_resolver=None) -> dict:
    """回放录制动作(click/fill/select/check/uncheck);返回 {"locator": 命中的策略名}。

    录制只记录"当时长什么样";回放时目标可能还没渲染出来(点「新建」后弹窗数据、
    确定后编辑页都是异步的),所以在预算内轮询定位,而不是一次失败就判死。
    """
    op = str(a.get("op") or "click")
    locators = a.get("locators") or []
    deadline = time.time() + 8
    while True:
        locator, by = _resolve_recorded(page, locators, ui, llm_resolver)
        if locator is not None and op not in ("check", "uncheck"):
            break
        if op in ("check", "uncheck"):
            box, box_by = _resolve_recorded_check(page, locators)
            if box is not None:
                locator, by = box, box_by
                break
        if locator is not None or time.time() >= deadline:
            break
        pause(page, WAIT.tick)
    if locator is None:
        target = str(a.get("target") or "")
        if op == "click" and target:
            _click(page, {"text": target}, ui or DEFAULT_UI)
            return {"locator": "text"}
        raise RuntimeError(f"录制动作找不到定位目标：{a.get('locators')!r}"[:160])
    if op == "click":
        locator.click(timeout=5000)
    elif op in ("fill", "text"):
        locator.fill(str(a.get("value") or ""), timeout=5000)
    elif op == "select":
        value = str(a.get("value") or "")
        try:
            locator.select_option(label=value, timeout=5000)
        except Exception:  # noqa: BLE001  可见文本不匹配时按 value 选
            locator.select_option(value=value, timeout=5000)
    elif op in ("check", "uncheck"):
        if by == "css-label":
            locator.click(timeout=5000)
            # 读回隐藏 input 的选中态:点到全选/错误 label 时不能静默假通过。
            for item in locators:
                if str(item.get("by")) != "css" or not item.get("selector"):
                    continue
                try:
                    box = page.locator(str(item["selector"])).first
                    if box.count():
                        checked = box.is_checked()
                        if checked != (op == "check"):
                            raise RuntimeError(f"勾选后状态未生效：{item['selector'][:120]}")
                except RuntimeError:
                    raise
                except Exception as exc:  # noqa: BLE001  读回失败不阻塞回放
                    observe_swallowed("ui_actions.recorded_check_readback", exc)
                break
        elif op == "check":
            locator.check(timeout=5000)
        else:
            locator.uncheck(timeout=5000)
    else:
        raise RuntimeError(f"未知录制操作 {op}")
    return {"locator": by}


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
            if act in ("text", "number", "textarea"):
                strat = _text(page, a["label"], a.get("value", ""), ui, llm_resolver)
            elif act == "select":
                _select(page, a["label"], a.get("value", ""), ui)
            elif act == "radio":
                _radio(page, a["label"], a.get("value", ""), ui)
            elif act == "row_click":
                _row_click(page, a)
            elif act == "dialog_click":
                _dialog_click(page, a.get("name") or a.get("text") or "")
            elif act == "search_select":
                _search_select(page, a, ui)
            elif act == "check_cascader":
                rb = _check_cascader(page, a, ui)
                if rb == "unverifiable":
                    row_extra = {"readback": "unverifiable"}
            elif act == "cascader":
                _cascader(page, a["label"], a.get("path") or [], ui)
            elif act == "date":
                strat = _date(page, a["label"], a.get("value", ""), ui, llm_resolver)
            elif act == "grid_cell":
                _grid_cell(page, a["column"], a.get("value", ""), ui, int(a.get("row", 0)))
            elif act == "click":
                _click(page, a, ui)
            elif act == "recorded":
                row_extra = _recorded(page, a, ui, llm_resolver)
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
                row_extra = _download(page, a, ui)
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
                page.get_by_text(str(a.get("text") or ""), exact=False).first.hover(timeout=5000)
            elif act in {"check", "uncheck"}:
                locator = resolve_input(page, str(a.get("label") or ""), ui, llm_resolver)[0]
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
            # 输入类动作统一回读:控件最终值不一致 → 判失败,不能再「点了就绿」
            if act in ui_readback.READBACK_ACTIONS:
                status, got = ui_readback.readback(page, a, ui, llm_resolver)
                row["readback"] = status
                if status == ui_readback.MISMATCH:
                    row["ok"] = False
                    row["error"] = (f"readback mismatch: expected "
                                    f"{ui_readback.describe(a)!r}, got {str(got)[:80]!r}")[:120]
            if strat and strat != "form-item":   # 走了备用策略 = 发生自愈,标出来供回写知识待审
                row["heal"] = strat
            results.append(row)
        except Exception as e:  # noqa: BLE001
            results.append({"action": act, "target": target, "ok": False, "error": str(e)[:120]})
    return results
