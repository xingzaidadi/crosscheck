"""通用 UI 状态句式 → oracle 草案(共享给 agent_test_intake 与 casegen)。

这些句式(页签选中态 / 表格行数下限 / 输入框为空 / 地址包含 / 空态文案 / 弹框开合)
是跨业务通用的 UI 可观察状态,原先只在自然语言入参解析器里实现;casegen 也复用
同一份规则,避免两套正则漂移。输出是中性 dict(`kind/value/expected/source/fields`),
由调用方决定挂到哪个 oracle 结构上。这里不写任何业务词。
"""
from __future__ import annotations

import re

# 动词后跟这些词是状态描述(交给 page_health/readonly 等专门断言),不是具体值。
OPAQUE_VALUES = {
    "正常", "正确", "成功", "可用", "健康", "无误", "一致", "符合", "通过",
    "只读", "可编辑", "禁用", "不可用", "异常", "错误", "报错", "失败",
    "提示", "警告", "结果", "数据", "信息", "内容", "界面", "页面", "列表", "状态",
}

# 空态文案:以"数据"等泛化词收尾,旧可见性解析器会当作不透明词丢弃。
EMPTY_STATE = r"(暂无数据|无数据|没有数据|无匹配结果|暂无内容|暂无记录|暂无结果)"

TAB_SELECTED_PATTERNS = (
    r"(?:页签|标签页|选项卡)\s*[「『“\"]([^」』”\"\n]{1,20})[」』”\"]\s*(?:为|是|处于)?\s*"
    r"(?:默认)?(?:选中|激活|高亮)(?:态|状态)?",
    r"[「『“\"]([^」』”\"\n]{1,20})[」』”\"]\s*(?:页签|标签页|选项卡)\s*(?:为|是|处于)?\s*"
    r"(?:默认)?(?:选中|激活|高亮)(?:态|状态)?",
    r"默认\s*(?:展示|显示|停留|进入)\s*[「『“\"]([^」』”\"\n]{1,20})[」』”\"]\s*"
    r"(?:页签|标签页|选项卡)",
)

GRID_ROW_MINIMUM = re.compile(
    r"(?:表格|列表|结果|数据)\s*(?:中|里|页)?\s*(?:至少|不少于|>=|≥)\s*(\d+)\s*(?:行|条)")

FIELD_EMPTY = re.compile(
    r"[「『“\"]([^」』”\"\n]{1,24})[」』”\"]\s*(?:输入框|字段|条件)?\s*(?:中|里)?\s*"
    r"(?:内容|值)?\s*(?:为|是|应)?\s*(?:空|为空|空值|已清空|被清空)")

URL_CONTAINS = re.compile(
    r"(?:地址|URL|url|链接)\s*(?:包含|含有|中带|中包括|为)\s*([^\s，。；;,]+)")

DIALOG_CLOSED = re.compile(
    r"(?:弹框|弹窗|对话框|弹层)[^。；;\n]{0,10}?"
    r"(?:已关闭|已消失|关闭了|不复存在|(?<![不未没])关闭)")

DIALOG_OPENED = re.compile(
    r"(?:弹框|弹窗|对话框|弹层)[^。；;\n]{0,12}?(?:仍然|仍|依然|还)?\s*"
    r"(?:显示|可见|存在|打开|未关闭|不关闭|没有关闭)")


def ui_state_oracles(text: str) -> list[dict]:
    """Compile UI state expectations that the legacy prose parser cannot bind.

    The legacy parser treats "保存、提交" as one visibility target and keeps the
    "输入框" token from "「X」输入框为空".  These intents need dedicated oracle
    kinds so the assertion is bound to the right control instead of matching
    unrelated page text.
    """
    output: list[dict] = []
    # 空态文案:"页面显示 暂无数据" 的值以"数据"结尾,会被可见性改写器当成
    # 不透明词丢弃;空态是明确可观察的表格状态,单独编译成可见性断言。
    for match in re.finditer(
            r"(?:页面|列表|表格|结果|区域)?\s*(?:显示|展示|出现)?\s*" + EMPTY_STATE, text):
        value = match.group(1)
        if not any(item.get("kind") == "visibility" and item.get("value") == value
                   for item in output):
            output.append({"kind": "visibility", "value": value, "expected": True,
                           "source": match.group(0).strip(), "fields": []})
    # "“保存、提交”显示":旧解析器遇同一行还有"地址/URL"时会整行 continue,
    # 可见性断言被吞。这里统一把引号内可见目标拆成逐项 visibility。
    for match in re.finditer(r"[“\"]([^”\"\n]{1,40})[”\"]\s*显示", text):
        raw = match.group(1).strip()
        for label in [part.strip() for part in re.split(r"[、，,]", raw) if part.strip()]:
            if label in OPAQUE_VALUES or len(label) > 24:
                continue
            # "弹框仍然"显示" 是弹框状态(由 dialog_open 承接),不是页面可见文案。
            if re.search(r"弹框|弹窗|对话框|弹层|仍然|依然|已关闭|已打开", label):
                continue
            if not any(item.get("kind") == "visibility" and item.get("value") == label
                       for item in output):
                output.append({"kind": "visibility", "value": label, "expected": True,
                               "source": match.group(0), "fields": []})
    # 页签选中态:"页签「X」为选中态" / "「X」页签默认选中" / "默认展示「X」页签"
    for pattern in TAB_SELECTED_PATTERNS:
        for match in re.finditer(pattern, text):
            label = match.group(1).strip()
            if label and not any(item.get("kind") == "tab_selected" and item.get("value") == label
                                 for item in output):
                output.append({"kind": "tab_selected", "value": label, "expected": True,
                               "source": match.group(0), "fields": []})
    # 列表/表格行数下限:"表格至少 1 行" / "列表至少 10 条"
    for match in GRID_ROW_MINIMUM.finditer(text):
        output.append({"kind": "grid_row_count", "value": int(match.group(1)), "expected": True,
                       "source": match.group(0), "fields": []})
    # 输入框已被清空:"「X」输入框为空"
    for match in FIELD_EMPTY.finditer(text):
        label = match.group(1).strip()
        if label:
            output.append({"kind": "field_value_equals", "value": label, "expected": "",
                           "source": match.group(0), "fields": []})
    # 地址断言:"地址包含 cost/baseline/create?id="
    for match in URL_CONTAINS.finditer(text):
        value = match.group(1).strip("。；;，,）)")
        if value:
            output.append({"kind": "url_contains", "value": value, "expected": True,
                           "source": match.group(0), "fields": []})
    # 弹框开/关:"弹框仍然显示" / "弹框已关闭" / "弹框不关闭"
    if re.search(r"(?:弹框|弹窗|对话框|弹层)", text):
        closed = DIALOG_CLOSED.search(text)
        opened = None if closed else DIALOG_OPENED.search(text)
        matched = closed or opened
        if matched:
            # source 取原文片段:它要能覆盖产生该断言的预期行,否则 _line_resolved
            # 会把同一行又列进 unresolved_expectations,把整条用例拖成 INCONCLUSIVE。
            output.append({"kind": "dialog_open", "value": "dialog",
                           "expected": closed is None,
                           "source": matched.group(0), "fields": []})
    return output
