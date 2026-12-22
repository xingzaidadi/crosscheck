"""源码级 UI 绑定抽取:从前端源码里抽出稳定的控件定位,自动注入编译后的步骤。

抽取优先级(稳定度由高到低):
  1 data-testid / data-test / data-cy / data-qa / data-e2e
  2 id / name
  3 aria-label / placeholder / title
按钮/链接额外用可见文本做标签,与步骤里的 target(中文控件名)对齐。

自定义组件按标签名归类(Element Plus / Ant Design Vue / Naive UI / Vant 等):
  `el-button`、`a-button`、`n-button`、`van-button`、`Button` → button
  `el-link`、`router-link`、`nuxt-link` → link
  `el-input`、`el-select`、`el-checkbox` 等 → 对应原生控件类别
同一可见文本可能同时命中按钮与同名容器(如 `el-dialog` 的 title):匹配按控件
类别优先级取,不依赖文档顺序,避免「新建订单」这类同名文本被绑到弹窗上。
`v-for` / 表格行插槽里的控件标 `scope=row`(DOM 里每行一份):步骤带 `row_text`
时优先绑行内控件并保留行文本,执行器据此按行过滤;否则优先页面级同名控件,
只剩行内候选时标 `row_scope=True` 提示补行文本。

动态值(``{{ }}``、``${ }``、``:attr="expr"``)一律跳过 —— 抽出来也是错锚点。
按钮文本允许包在嵌套标记里(`<el-button><el-icon/><span>提交</span></el-button>`),
按可见文本折叠空白后匹配;`<script>`、`<style>` 与 HTML 注释整段跳过,
注释掉的旧按钮不会变成锚点。
产物只描述"标签 → 选择器",不含任何凭据;找不到时步骤保持原样,不猜测。
"""
from __future__ import annotations

import html
import json
import re
from pathlib import Path
from typing import Any

FRONTEND_SUFFIXES = {".html", ".htm", ".vue", ".jsx", ".tsx", ".js", ".ts", ".wxml"}
TESTID_ATTRS = ("data-testid", "data-test", "data-cy", "data-qa", "data-e2e")
IGNORED_DIRS = {".git", "node_modules", ".venv", "venv", "dist", "build", "target", "__pycache__"}

_TAG_RE = re.compile(r"<([a-zA-Z][\w:-]*)((?:[^<>\"']|\"[^\"]*\"|'[^']*')*?)\s*/?>", re.S)
_ATTR_RE = re.compile(r"([^\s=/>]+)(?:\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+)))?")
# 注释掉的旧代码、script/style 里的伪标签都会抽成错误锚点:扫描前先剔除
_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_SCRIPT_STYLE_RE = re.compile(r"<(script|style)\b[^<>]*>.*?</\1\s*>", re.S | re.I)
# 开/闭标签一起 token 化,才能按祖先链判断"每行一份"的行作用域
_TOKEN_RE = re.compile(
    r"<!--.*?-->|</?([a-zA-Z][\w:-]*)((?:[^<>\"']|\"[^\"]*\"|'[^']*')*?)\s*/?>", re.S)
_V_FOR_ATTR = re.compile(r"(?:^|\s)v-for\s*=")
_SLOT_ATTR = re.compile(r"(?:^|\s)(?:#|v-slot:)([\w-]+)")
_INNER_TAG_RE = re.compile(r"<[^<>]*>")
_WS_RE = re.compile(r"\s+")
_DYNAMIC = ("{{", "}}", "${", "{%", "<%", "{:")
_ID_OK = re.compile(r"^[A-Za-z][\w-]*$")

# i18n:locales/locale/i18n 目录下的 JSON 词典 + `{{ t('key') }}` 形式的纯文案按钮
_LOCALE_DIR = re.compile(r"(?:^|/)(?:locales?|i18n)(?:/|$)", re.I)
_I18N_TEXT = re.compile(
    r"\{\{\s*(?:[\w$]+\.)*\$?t\(\s*['\"]([A-Za-z0-9_.\-]+)['\"]\s*\)\s*\}\}")

# 自定义组件标签名约定:以 -button / -link 结尾(原生 "button"/"a" 同样命中)
_BUTTON_TAG = re.compile(r"(?:^|[-_:])button$")
_LINK_TAG = re.compile(r"(?:^|[-_:])link$")

# 自定义组件的控件类别(只列无歧义的;其余仍按 element 处理)
_COMPONENT_KINDS = {
    "el-input": "input", "el-input-number": "input", "el-textarea": "input",
    "el-date-picker": "input", "el-time-picker": "input",
    "el-select": "select", "el-cascader": "select", "el-tree-select": "select",
    "el-checkbox": "checkbox", "el-radio": "checkbox", "el-switch": "checkbox",
    "a-input": "input", "a-select": "select", "a-checkbox": "checkbox",
    "n-input": "input", "n-select": "select", "n-checkbox": "checkbox",
    "van-field": "input", "van-picker": "select", "van-checkbox": "checkbox",
}

# 同一文本命中多个类别时的优先级:交互控件优先于容器/元素
_KIND_PRIORITY = {"button": 0, "link": 0, "input": 1, "select": 1,
                  "checkbox": 1, "date": 1, "upload": 1, "element": 2}


def _is_button_tag(tag: str) -> bool:
    return bool(_BUTTON_TAG.search(tag))


def _is_link_tag(tag: str) -> bool:
    return tag == "a" or bool(_LINK_TAG.search(tag))


def _is_text_tag(tag: str) -> bool:
    """可见文本可以作为标签的标签:原生与自定义的按钮/链接。"""
    return _is_button_tag(tag) or _is_link_tag(tag)

# 步骤动作 → 可接受的控件类别(注入只在这些组合内发生)。
_STEP_KINDS = {
    "fill": {"input"}, "filter": {"input"}, "date": {"input"},
    "select": {"select"}, "search_select": {"select"},
    "check": {"checkbox"}, "uncheck": {"checkbox"},
    "click": {"button", "link", "element"},
    "hover": {"button", "link", "element", "input", "select"},
    "upload": {"input"},
}
# 自然语言计划的动作名只有输入动作与编译步骤不同(fill → text);其余共用同一张
# 表。两套手写表曾各自漂移:click 在步骤表里有、动作表里漏了,导致「点击查询」
# 不注入源码选择器。派生自 _STEP_KINDS 后新增动作只改一处。
_ACTION_KINDS = {("text" if kind == "fill" else kind): kinds
                 for kind, kinds in _STEP_KINDS.items()}


def _static(value: str) -> bool:
    text = str(value or "").strip()
    return bool(text) and not any(token in text for token in _DYNAMIC)


def _clean_text(inner: str) -> str:
    """内层 HTML → 可见文本:去掉嵌套标签(icon/span),还原实体,折叠空白。"""
    text = _INNER_TAG_RE.sub(" ", inner)
    text = html.unescape(text).replace(" ", " ")
    return _WS_RE.sub(" ", text).strip()


def _flatten_locale(node: Any, prefix: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    if isinstance(node, dict):
        for key, value in node.items():
            out.update(_flatten_locale(value, f"{prefix}.{key}" if prefix else str(key)))
    elif isinstance(node, str) and prefix:
        out[prefix] = node
    return out


def _load_locales(values: list[str | Path] | None) -> dict[str, str]:
    """扫描 locales/locale/i18n 目录下的 JSON 词典,展平成 `order.create` 形式。

    zh* 文件优先,同名 key 先到先得;解析失败的文件静默跳过(词典只是增强,不是必需)。
    """
    files: list[Path] = []
    for value in values or []:
        root = Path(value).resolve()
        if root.is_file():
            if root.suffix.lower() == ".json":
                files.append(root)
            continue
        if root.is_dir():
            files.extend(
                p for p in root.rglob("*.json")
                if _LOCALE_DIR.search(p.as_posix())
                and not any(part in IGNORED_DIRS for part in p.parts))
    files.sort(key=lambda p: (0 if "zh" in p.name.lower() else 1, str(p)))
    merged: dict[str, str] = {}
    for path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            # 词典只做增强:坏文件跳过,但留观察记录,便于排查"为什么文案没解析出来"
            from core.observability import observe_swallowed
            observe_swallowed("source_bindings._load_locales", exc)
            continue
        for key, value in _flatten_locale(data).items():
            merged.setdefault(key, value)
    return merged


def _i18n_key(text: str) -> str:
    match = _I18N_TEXT.fullmatch(str(text or "").strip())
    return match.group(1) if match else ""


def _text_tag_items(text: str, locales: dict[str, str] | None = None):
    """产出 (tag, attrs, 可见文本|None, 原始文本, 起始位置)。

    文本可以包在嵌套标记里,不要求纯文本子节点;`{{ t('key') }}` 用词典解析,
    词典缺失时标签为 None(由调用方记 unresolved,不猜测)。
    """
    locales = locales or {}
    for match in _TAG_RE.finditer(text):
        raw, tag = match.group(0), match.group(1)
        if not _is_text_tag(tag.lower()) or raw.rstrip().endswith("/>"):
            continue
        close = re.compile(r"</" + re.escape(tag) + r"\s*>", re.I).search(text, match.end())
        if not close:
            continue
        label = _clean_text(text[match.end():close.start()])
        attrs = _parse_attrs(match.group(2))
        if 1 <= len(label) <= 60 and _static(label):
            yield tag, attrs, label, label, match.start()
            continue
        key = _i18n_key(label)
        if key:
            value = str(locales.get(key) or "").strip()
            if value and _static(value):
                yield tag, attrs, value, label, match.start()
            else:
                yield tag, attrs, None, label, match.start()


def _opens_row_scope(tag: str, blob: str, ancestors: set[str]) -> bool:
    """判断这个开标签是否开启"每行一份"的重复作用域。

    - `v-for` 的元素/模板:列表项、表格行;
    - `el-table-column` 内的 `<template #default>`(Element Plus 行插槽);
    - `a-table` 内的 `<template #bodyCell>`(Ant Design Vue 行插槽)。
    `#footer`/`#header` 之类非行插槽不计。
    """
    if _V_FOR_ATTR.search(blob):
        return True
    if tag != "template":
        return False
    slot = _SLOT_ATTR.search(blob)
    slot_name = slot.group(1) if slot else ""
    if slot_name == "default" and "el-table-column" in ancestors:
        return True
    if slot_name == "bodyCell" and "a-table" in ancestors:
        return True
    return False


def _row_scope_ranges(text: str) -> list[tuple[int, int]]:
    """扫描标签栈,返回所有"每行一份"作用域内部区间的 [start, end)。"""
    ranges: list[tuple[int, int]] = []
    stack: list[tuple[str, bool]] = []
    depth = 0
    start: int | None = None
    for match in _TOKEN_RE.finditer(text):
        raw = match.group(0)
        if raw.startswith("<!--"):
            continue
        tag = (match.group(1) or "").lower()
        if raw.startswith("</"):
            while stack:
                open_tag, opens_row = stack.pop()
                if opens_row:
                    depth -= 1
                    if depth == 0 and start is not None:
                        ranges.append((start, match.start()))
                        start = None
                if open_tag == tag:
                    break
            continue
        if raw.rstrip().endswith("/>"):
            continue
        opens_row = _opens_row_scope(tag, match.group(2) or "",
                                     {item[0] for item in stack})
        if opens_row:
            depth += 1
            if depth == 1:
                start = match.end()
        stack.append((tag, opens_row))
    if depth and start is not None:
        ranges.append((start, len(text)))
    return ranges


def _in_row_scope(position: int, ranges: list[tuple[int, int]]) -> bool:
    return any(start <= position < end for start, end in ranges)


def _selector(attr: str, value: str) -> str:
    if attr == "id" and _ID_OK.match(value):
        return f"#{value}"
    escaped = value.replace('"', '\\"')
    return f'[{attr}="{escaped}"]'


def _kind_of(tag: str, attrs: dict[str, str]) -> str:
    tag = tag.lower()
    component = _COMPONENT_KINDS.get(tag)
    if component:
        return component
    if tag == "select":
        return "select"
    if _is_button_tag(tag) or attrs.get("role") == "button":
        return "button"
    if _is_link_tag(tag):
        return "link"
    if tag in {"input", "textarea"}:
        input_type = attrs.get("type", "text").lower()
        return "checkbox" if input_type in {"checkbox", "radio"} else "input"
    return "element"


def _bindings_for_tag(tag: str, attrs: dict[str, str]) -> list[dict[str, Any]]:
    """一个标签可能给出多条候选(data-testid 优先,id/name/aria/placeholder 兜底)。"""
    kind = _kind_of(tag, attrs)
    # 记住每个标签来自哪个属性:title 只能生成 [title=...],不能错配成 placeholder
    label_pairs = [(attrs[key], key) for key in ("aria-label", "placeholder", "title")
                   if _static(attrs.get(key, ""))]
    labels = [value for value, _ in label_pairs]
    for attr in TESTID_ATTRS:
        value = attrs.get(attr, "")
        if _static(value):
            return [{"selector": _selector(attr, value), "labels": labels, "kind": kind,
                     "confidence": 0.95, "attr": attr}]
    if kind == "element" and not labels:
        return []
    out: list[dict[str, Any]] = []
    for attr, confidence in (("id", 0.85), ("name", 0.75)):
        value = attrs.get(attr, "")
        if _static(value):
            out.append({"selector": _selector(attr, value), "labels": labels, "kind": kind,
                        "confidence": confidence, "attr": attr})
    if not out and label_pairs:
        value, attr = label_pairs[0]
        out.append({"selector": _selector(attr, value), "labels": labels, "kind": kind,
                    "confidence": 0.7, "attr": attr})
    return out


def _parse_attrs(blob: str) -> dict[str, str]:
    attrs: dict[str, str] = {}
    for match in _ATTR_RE.finditer(blob):
        name = match.group(1).strip()
        if not name or name.startswith((":", "v-bind:", "@", "v-on:", "v-", "#")):
            continue   # 绑定属性:值不是字面量
        value = match.group(2) or match.group(3) or match.group(4) or ""
        attrs[name.lower()] = value
    return attrs


def _frontend_files(value: str | Path | None) -> list[Path]:
    if not value:
        return []
    root = Path(value).resolve()
    if root.is_file():
        return [root] if root.suffix.lower() in FRONTEND_SUFFIXES else []
    if not root.is_dir():
        return []
    return [p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in FRONTEND_SUFFIXES
            and not any(part in IGNORED_DIRS for part in p.parts)]


def extract_bindings(values: list[str | Path] | None) -> dict[str, Any]:
    """扫描前端源码,产出 {bindings, files_scanned, warnings, unresolved_labels}。只读、无网络。"""
    bindings: list[dict[str, Any]] = []
    by_selector: dict[str, dict[str, Any]] = {}
    warnings: list[dict[str, str]] = []
    unresolved: list[dict[str, str]] = []
    locales = _load_locales(values)
    files = 0
    for value in values or []:
        for path in _frontend_files(value):
            files += 1
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                warnings.append({"file": path.name, "error": str(exc)[:200]})
                continue
            # script/style 与注释里也可能出现标签写法,先剔除,避免抽成错误锚点
            text = _SCRIPT_STYLE_RE.sub(" ", text)
            text = _COMMENT_RE.sub(" ", text)
            row_ranges = _row_scope_ranges(text)
            text_labels: dict[str, list[str]] = {}
            for tag, attrs, label, raw, _pos in _text_tag_items(text, locales):
                items = _bindings_for_tag(tag, attrs)
                if label is None:
                    # i18n key 解析不到:记录缺口,不拿表达式当标签。
                    # 没有 testid/id 的按钮也要记:这种控件恰恰既点不到、又解析不出文案。
                    if not items:
                        unresolved.append({"selector": "", "kind": _kind_of(tag, attrs),
                                           "text": raw, "file": path.name})
                    for item in items:
                        unresolved.append({"selector": item["selector"],
                                           "kind": item["kind"], "text": raw,
                                           "file": path.name})
                    continue
                for item in items:
                    bucket = text_labels.setdefault(item["selector"], [])
                    if label not in bucket:
                        bucket.append(label)
            for match in _TAG_RE.finditer(text):
                tag = match.group(1)
                for item in _bindings_for_tag(tag, _parse_attrs(match.group(2))):
                    # 按钮/链接把可见文本并进标签;自闭合(icon-only)只靠属性
                    if _is_text_tag(tag.lower()):
                        item["labels"] = list(dict.fromkeys(
                            item["labels"] + text_labels.get(item["selector"], [])))
                    row_scoped = _in_row_scope(match.start(), row_ranges)
                    existing = by_selector.get(item["selector"])
                    if existing is not None:
                        # 跨文件同一选择器:标签取并集,保留全部来源,不做先到先得
                        existing["labels"] = list(dict.fromkeys(
                            existing["labels"] + item["labels"]))
                        sources = existing.setdefault("source_files",
                                                      [existing.get("source_file")])
                        if path.name not in sources:
                            sources.append(path.name)
                        if row_scoped:
                            existing["scope"] = "row"
                        continue
                    if row_scoped:
                        item["scope"] = "row"
                    item["source_file"] = path.name
                    by_selector[item["selector"]] = item
                    bindings.append(item)
    return {"bindings": bindings, "files_scanned": files, "warnings": warnings,
            "unresolved_labels": unresolved}


def _row_hint(row_text: str, row_index: Any) -> bool:
    if str(row_text or "").strip():
        return True
    try:
        return int(row_index) >= 0
    except (TypeError, ValueError):
        return False


def _match(bindings: list[dict], label: str, kinds: set[str],
           row_text: str = "", row_index: Any = None) -> dict | None:
    """按可见文本匹配控件;同名时交互控件(button/link)优先于容器(element)。

    同一个词既可能是按钮文本、也可能是弹窗 title 或容器 aria-label。只按文档顺序
    取第一条会把「新建订单」绑到同名 el-dialog 上,所以改为按类别优先级 + 文档
    顺序排序,结果与源码顺序无关。

    模糊匹配只允许"用户目标包含标签"方向(如目标「批量提交订单」命中标签「批量提交」),
    标签比目标更泛时不匹配,避免「提交」误配到「批量提交」;partial 命中返回带
    ``match="partial"`` 标记的副本供审计。

    ``row_text``/``row_index``:步骤是否限定到某一行。给了行提示时行内控件
    (scope=row)优先,否则页面级控件优先——避免工具栏与行内同名按钮互相劫持。
    """
    target = str(label or "").strip().lower()
    if not target:
        return None
    want_row = _row_hint(row_text, row_index)
    exact: tuple[tuple[int, int, int], dict] | None = None
    partial: tuple[tuple[int, int, int], dict] | None = None
    for index, item in enumerate(bindings or []):
        kind = str(item.get("kind") or "")
        if kind not in kinds:
            continue
        scope_penalty = 0 if (str(item.get("scope") or "") == "row") == want_row else 1
        rank = (_KIND_PRIORITY.get(kind, 9), scope_penalty, index)
        for candidate in item.get("labels") or []:
            text = str(candidate or "").strip().lower()
            if not text:
                continue
            if text == target:
                if exact is None or rank < exact[0]:
                    exact = (rank, item)
                break
            if (partial is None or rank < partial[0]) \
                    and min(len(text), len(target)) >= 2 \
                    and text in target:
                partial = (rank, item)
    winner = exact or partial
    if not winner:
        return None
    if winner is partial:
        return dict(winner[1], match="partial")
    return winner[1]


def apply_bindings_to_steps(steps: list[dict] | None, bindings: list[dict]) -> list[dict]:
    """给编译后步骤补 selector(仅当原步骤没有 selector 且控件类别匹配)。

    行内控件(scope=row):步骤带 row_text 时保留它,执行器按行过滤;没带时注入
    selector 并标 ``row_scope=True``,提示这份用例需要补行文本才能点到正确行。
    """
    out: list[dict] = []
    for step in steps or []:
        if not isinstance(step, dict):
            out.append(step)
            continue
        item = dict(step)
        kinds = _STEP_KINDS.get(str(item.get("action") or ""))
        if kinds and not item.get("selector"):
            row_text = str(item.get("row_text") or "").strip()
            row_index = item.get("row_index")
            binding = _match(bindings, str(item.get("target") or item.get("label") or ""),
                             kinds, row_text, row_index)
            if binding and float(binding.get("confidence") or 0) >= 0.6:
                item["selector"] = binding["selector"]
                item["selector_source"] = "frontend_source"
                if binding.get("match"):
                    item["match"] = binding["match"]
                if str(binding.get("scope") or "") == "row" \
                        and not _row_hint(row_text, row_index):
                    item["row_scope"] = True
        out.append(item)
    return out


def apply_bindings_to_actions(actions: list[dict] | None, bindings: list[dict]) -> list[dict]:
    """给自然语言计划里的动作补 selector(与编译步骤同口径)。"""
    out: list[dict] = []
    for action in actions or []:
        if not isinstance(action, dict):
            out.append(action)
            continue
        item = dict(action)
        kinds = _ACTION_KINDS.get(str(item.get("action") or ""))
        if kinds and not item.get("selector") and not item.get("placeholder"):
            row_text = str(item.get("row_text") or "").strip()
            row_index = item.get("row_index")
            binding = _match(bindings, str(item.get("label") or item.get("text") or ""),
                             kinds, row_text, row_index)
            if binding and float(binding.get("confidence") or 0) >= 0.6:
                item["selector"] = binding["selector"]
                item["selector_source"] = "frontend_source"
                if binding.get("match"):
                    item["match"] = binding["match"]
                if str(binding.get("scope") or "") == "row" \
                        and not _row_hint(row_text, row_index):
                    item["row_scope"] = True
        out.append(item)
    return out
