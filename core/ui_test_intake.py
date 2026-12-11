"""Turn prose UI cases into conservative browser execution intents."""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlparse

from core.exploration_actions import extract_safe_labels
from core.formula_oracle import parse_formula_line


_SEMANTICS_PATH = Path(__file__).resolve().parent.parent / "crosscheck_templates" / "ui_semantics.yaml"


def _semantic_config() -> dict:
    try:
        import yaml
        return yaml.safe_load(_SEMANTICS_PATH.read_text(encoding="utf-8")) or {}
    except (OSError, ValueError, ImportError):
        return {}


_SEMANTICS = _semantic_config()
_WRITE_TERMS = tuple(_SEMANTICS.get("write_terms") or (
    "提交", "保存", "删除", "新增", "新建", "上传", "导入", "审批", "驳回", "关闭", "编辑", "创建", "发布", "作废", "撤回"
))
WRITE_ACTION = re.compile(r"(?:点击|选择|执行|调用|进行|填写|修改|确认|操作|批量)?\s*(?:" + "|".join(map(re.escape, _WRITE_TERMS)) + r")")
_EDIT_PAGE_PHRASES = re.compile(r"编辑页|可编辑|编辑状态|编辑中|编辑栏|编辑模式")
# 打开编辑页的点击式导航:只进入编辑表单,不落库。
_EDIT_NAV_CLICK = re.compile(
    r"(?:点击|单击)\s*[“”\"'「」]?编辑[“”\"'「」]?\s*(?:按钮|链接|图标)?")


def _normalize_quotes(text: str) -> str:
    """直角引号归一到解析器认识的弯引号。"""
    return (str(text or "").replace("「", "“").replace("」", "”")
            .replace("『", "“").replace("』", "”"))


def _write_scan_text(text: str) -> str:
    """“编辑页/可编辑”是页面或状态名,不是写动作;先剔除再判写风险。"""
    return _EDIT_PAGE_PHRASES.sub(" ", str(text or ""))


# 读/导航引导的分句:「打开新建风险评估页面」「查看提交记录」描述的是进入或浏览,
# 其中的"新建/提交"是页面或记录名,不能按整句词表判成写动作。
_READ_CLAUSE = re.compile(r"(?:查看|详情|查询|搜索|返回|打开|进入|前往|跳转)[^，。；\n]{0,40}")
# 但分句里若还有「并/后/再/确认/点击/执行/进行/批量 + 写动词」,那是真正的写,保留。
_WRITE_KEEP = re.compile(
    r"(?:并|后|再|确认|点击|执行|进行|批量)\s*(?:"
    + "|".join(map(re.escape, _WRITE_TERMS)) + r")")


def _strip_read_clauses(text: str) -> str:
    def _keep(match: re.Match) -> str:
        clause = match.group(0)
        return clause if _WRITE_KEEP.search(clause) else " "
    return _READ_CLAUSE.sub(_keep, text)


def _write_risk(text: str) -> bool:
    """按「可执行的动作子句」判写风险,而不是扫整段原文。"""
    scan = _strip_read_clauses(_write_scan_text(text))
    if not WRITE_ACTION.search(scan):
        return False
    # 「点击‘编辑’按钮」只是打开编辑表单的导航(真机 TC08),点击本身不落库。
    # 只有扫描结果中还存在其他写动作(保存/提交/删除…)时才按写保护拦截。
    residual = _EDIT_NAV_CLICK.sub(" ", scan)
    return bool(residual.strip(" \t\r\n；;，,。、"))
VISIBILITY_WORDS = ("显示", "可见", "存在", "出现", "展示", "恢复为", "回到", "处于", "激活",
                    "show", "visible", "display")
ABSENCE_WORDS = ("不显示", "不可见", "不存在", "隐藏", "not visible", "hidden", "absent")
QUOTED = re.compile(r"[“‘\"《【]([^”’\"》】]{1,80})[”’\"》】]")
# 提示语后的文案:「提交后提示保存成功」「提示：名称为必填项」。
# 引号里的文案优先;无引号的用例也常见,按提示词后的连续文本兜底。
MESSAGE_AFTER = re.compile(
    r"(?:提示|报错|错误信息|错误提示|警告)(?:信息|语|消息)?\s*[：:，,]?\s*"
    r"([^\s，,。；;：:]{2,60})")
# 兜底抽取时,以这些词开头的是说明/疑问句式,不是提示文案本身。
_SENTENCE_PREFIXES = ("是否", "后", "时", "则", "即", "就", "应", "需",
                      "正确", "准确", "符合", "无误", "有误", "正常", "异常")
_GENERIC_MESSAGE_WORDS = {"错误", "提示", "警告", "报错", "信息", "消息", "文案"}
# 提示语里出现的按钮/页签名不是"提示文案"本身,提取消息时剔掉。
_MESSAGE_LABEL_WORDS = {
    "重试", "查询", "搜索", "确定", "取消", "返回", "编辑", "删除", "提交", "保存",
    "导出", "导入", "新增", "查看", "关闭", "刷新", "详情", "确认",
}
URL_PATH = re.compile(r"(?:https?://[^\s，。；]+|/[^\s，。；]+)")
# 步骤里的路由必须是 ASCII 起头的路径段;「成本/基线测算」这类中文文案中的斜杠不算路由。
# 查询串仍允许中文(如 estimationName=测试),所以首字符之后放开截止符。
ROUTE_PATH = re.compile(r"(?:https?://[^\s，。；]+|/[A-Za-z0-9][^\s，。；]*)")
# 步骤要求输入/填写但没给出具体取值:执行层无从操作,应记 NEEDS_INPUT 而不是猜值跑。
# "点击搜索/输入框"不是取值指令,先排除;绑定写法("…为…")或引号内直接给值都算有值。
INPUT_VERB = re.compile(r"(?<!点击)(?:输入(?!框)|填写(?!页)|填入|检索)")
BOUND_VALUE = re.compile(r"(?<![因认行作])为\s*[^\s，。；]|：\s*[^\s，。；]|:\s*[^\s，。；]")
QUOTED_VALUE_AFTER_VERB = re.compile(
    r"(?:输入|填写|填入|检索)\s*[“‘\"'《【][^”’\"'》】]{1,80}[”’\"'》】]")
# 「在“X”输入框输入“Y”/输入 Y」:控件名在输入框前,值在动词后(可带可不带引号)。
INPUT_BOX_INPUT = re.compile(
    r"(?:在)?\s*[“‘\"《【]?([^”’\"》】“‘《【\s：:，,。；;]{1,40})[”’\"》】]?\s*"
    r"(?:输入框|搜索框|文本框)\s*(?:中|里)?\s*"
    r"(?:输入|填写|填入)\s*[“‘\"《【]?([^”’\"》】\n，,。；;]{1,80})")
# 不带引号的「输入测试名称」只是说明要填什么,不是可执行的取值;引号内的才算显式值。
_GENERIC_INPUT_VALUE = re.compile(
    r"^(?:测试|示例|样例|默认)?(?:名称|值|内容|数据|文本|编号|描述|数量|金额|日期|地址)$")


def _input_box_value_is_concrete(match: re.Match, text: str) -> bool:
    """输入框句式里,值是否是可执行的显式取值(带引号或不是泛指的占位说法)。"""
    value = match.group(2).strip()
    if not value:
        return False
    quoted = text[match.start(2) - 1:match.start(2)] in "“‘\"《【'"
    return quoted or not _GENERIC_INPUT_VALUE.match(value)
# 「正常ID但因接口错误失败时…」这类条件性预期,当前用例并没有构造该条件,
# 不能当作无条件断言执行;留在 unresolved 里让结论保持 INCONCLUSIVE。
CONDITIONAL_EXPECTATION = re.compile(r"^(?:正常|若|如果|当|假如|仅当)[^。；\n]{0,40}(?:时|情况下)")
CLICK_LABEL = re.compile(
    r"(?:点击|单击|选择|切换|click|select|switch)(?:到|至)?\s*"
    r"[“‘\"《【]?([^”’\"》】，。；\s]{1,40})", re.I)
# 引号里的控件名紧跟「按钮/开关」才算控件,避免把提示文案也当成按钮。
BUTTON_LABEL = re.compile(r"[“‘\"《【]([^”’\"》】]{1,40})[”’\"》】]\s*(?:按钮|开关|图标|页签)")
BUTTON_PRESENCE = re.compile(r"提供|存在|有|显示|可见|出现")


@dataclass
class UiOracle:
    kind: str
    value: str
    expected: object = True
    source: str = ""
    fields: list[str] = field(default_factory=list)
    formula: str = ""
    precision: int | None = None

    def to_dict(self) -> dict:
        data = asdict(self)
        # 新增字段只在真用到时出现,旧 oracle 的 exec 形状保持不变。
        if not data.get("formula"):
            data.pop("formula", None)
        if data.get("precision") is None:
            data.pop("precision", None)
        return data


@dataclass
class UiIntent:
    case_id: str
    title: str
    page_url: str
    source_steps: str = ""
    source_expected: str = ""
    source_preconditions: str = ""
    source_module: str = ""
    actions: list[dict] = field(default_factory=list)
    oracles: list[UiOracle] = field(default_factory=list)
    write_risk: bool = False
    unresolved_expectations: list[str] = field(default_factory=list)
    missing_inputs: list[str] = field(default_factory=list)
    filled_inputs: list[str] = field(default_factory=list)
    derived_preconditions: list[str] = field(default_factory=list)
    # P0-4 编译告警:文本里能看出操作/断言意图,却没编译出对应动作或断言的条目。
    # 报告必须可枚举,不能静默执行后假装一切正常。
    low_confidence: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        data = asdict(self)
        data["oracles"] = [item.to_dict() for item in self.oracles]
        return data


def _lines(value: str) -> list[str]:
    return [re.sub(r"^\s*(?:\d+[.、)]|[-*])\s*", "", item).strip()
            for item in str(value or "").splitlines() if item.strip()]


def _cue_text(line: str) -> str:
    """去掉引号内目标字面后的"措辞文本",用于判定可见/缺失等语义线索。

    铁律『断言绑定目标字段』:缺失词(不存在/隐藏…)或可见词只应来自用户自己的措辞,
    而非目标文本内容。若引号里的字面恰好含"不存在"之类词(如确认出现文本"…不存在…"),
    不该把断言期望翻成 False——那会造成"目标缺失=预期缺失"的误通过。
    """
    return QUOTED.sub(" ", line or "")


def _labels(value: str) -> list[str]:
    labels = [item.strip() for item in QUOTED.findall(value or "") if item.strip()]
    labels.extend(extract_safe_labels(value))
    return list(dict.fromkeys(labels))


def _action_labels(value: str) -> list[str]:
    """Extract conservative UI labels from compound prose actions."""
    labels: list[str] = []
    for label in extract_safe_labels(value):
        labels.extend(re.split(r"[/、,，]", str(label)))
    for match in CLICK_LABEL.finditer(value):
        labels.extend(re.split(r"[/、,，]", match.group(1)))
    labels.extend(match.group(1).strip() for match in re.finditer(
        r"点击\s*(?:列表)?([^\s、，。；/]+)", value
    ))
    normalized = []
    for label in labels:
        item = label.strip().strip("“”‘’\"'《》【】")
        # 「依次切换到“已完成」这类残句/整句碎片不能当控件;页签名也不当点击目标。
        item = re.sub(r"^(?:到|至)+", "", item)
        item = re.sub(r"(?:页签|模式页签)$", "", item)
        # 「状态(多选)」「部门（必填）」的括号是说明文字,不是控件名。
        item = re.sub(r"[（(][^（）()]{0,12}[）)]$", "", item).strip()
        if not item or any(char in item for char in "“”‘’「」\"《》【】"):
            continue
        if item.endswith("页面"):
            continue
        # 「…进入详情」是记录导航语义,由 open_first_record 统一执行;
        # 其中的「详情」也不是一个独立的点击目标(在已进入的详情页上会再点一次)。
        if "进入详情" in item or "打开详情" in item:
            continue
        if item in {"详情", "明细"} and re.search(r"(?:进入|打开|查看)(?:详情|明细)", value):
            continue
        if len(item) <= 30 and item not in {"页面", "列表"}:
            normalized.append(item)
    return list(dict.fromkeys(normalized))


def _is_first_row_pick(raw: str) -> bool:
    """「勾选第一条记录/首条数据」是表格行选择,不是名叫“第一条记录”的表单复选框。"""
    text = str(raw or "").strip().strip("“”‘’\"'「」《》【】")
    return bool(re.match(r"^(?:数据|模板|记录|行|条目)?(?:第一条|首条|第一行|首个)", text))


def _structured_actions(value: str) -> list[dict]:
    actions: list[dict] = []
    text = str(value or "")
    frame_match = re.search(r"(?:在|切换到)\s*(?:iframe|框架)\s*[“‘\"《【]?([^”’\"》】\s]{1,120})[”’\"》】]?", text, re.I)
    if frame_match:
        actions.append({"action": "frame_click", "frame": frame_match.group(1).strip(),
                        "role": "button", "name": "提交"})
    if re.search(r"新窗口|新标签页|打开新页", text):
        actions.append({"action": "wait_for", "selector": "body", "state": "visible"})
    record_match = re.search(r"(?:点击|进入|查看|打开)(?:列表中的|列表首条|首条|第一条)?\s*[“‘\"《【]?([^”’\"》】\s，。；]{2,40}?)(?:进入详情|查看详情|详情)?(?:$|[，。；\s])", text)
    # 「点击X进入详情」是最明确的进详情语义:列名必须取紧跟在动词后的 X,
    # 不能从行首「打开…页面」起匹配页面名;也不该再把「详情」当独立点击目标。
    detail_match = re.search(
        r"(?:点击|单击|打开|进入|查看)\s*(?:列表中的|列表首条|首条|第一条)?\s*[“‘\"《【]?"
        r"([^”’\"》】\s，。；]{2,20}?)[”’\"》】]?\s*(?:进入|查看|打开)(?:详情|明细)", text)
    # 「查看…列表/列表首行」只是观察列表,不是进入记录详情:migou 真机抽检中它把页面
    # 点进详情,列表列断言全判在详情页上 → 假 FAIL。只有显式首条/首行/详情语义才进详情。
    asks_record = bool(
        re.search(r"第一条|首条|第一行|列表首条", text)
        or re.search(r"(?:进入|打开|查看|点击)[^，。；\n]{0,12}详情", text))
    detail_column = detail_match.group(1).strip() if detail_match else ""
    if detail_column in {"记录", "列表", "详情", "明细", "第一条", "首条"}:
        detail_column = ""
    if detail_column:
        actions.append({"action": "open_first_record", "column": detail_column})
    elif record_match and asks_record and re.search(r"列表|首条|第一条|第一行|记录|详情|单据|订单", text):
        column = record_match.group(1).strip()
        actions.append({"action": "open_first_record", "column": column})
    # 「查看筛选区域」只是描述筛选区,不能产出空的 prepare_filter 把只读用例拖成
    # INCONCLUSIVE;只有真正要设置/应用筛选时才准备筛选动作。
    if re.search(r"(?:按|设置|选择|输入|填写|应用|使用)[^，。；\n]{0,30}(?:筛选|过滤)"
                 r"|(?:筛选|过滤)(?:条件|后|并|再|查询|搜索|结果|规则)", text):
        actions.append({"action": "prepare_filter", "preserve": True})
    if re.search(r"分页|翻页|第\s*\d+\s*页", text):
        page = re.search(r"第\s*(\d+)\s*页", text)
        actions.append({"action": "go_to_page", "page": int(page.group(1)) if page else 2})
    if re.search(r"勾选|选中", text) and not re.search(
            r"(?:勾选|选中)\s*(?:数据|模板|记录|行|条目)?\s*[“\"'「《【]", text):
        actions.append({"action": "select_first_row"})
    if re.search(r"状态页签|待处理/执行中/全部|整单/明细", text):
        known_tabs = [label for label in ("待处理", "执行中", "全部") if label in text]
        if "整单/明细" in text:
            known_tabs.extend(["整单查询", "明细查询"])
        actions.append({"action": "switch_tabs", "labels": list(dict.fromkeys(known_tabs))})
    elif ("切换" in text or "选择" in text) and any(
            word in text for word in ("页签", "标签页", "选项卡")):
        # 只从真正表达"切换"的子句收页签:整段文本里引号标签还包括页面名
        # (「进入“成本/基线测算”页面」)和默认态(「默认展示“待测算”页签」),
        # 过去一并当作切换目标,真机上必然"页面未发现控件"。
        tab_labels: list[str] = []
        for line in _lines(text):
            if not any(word in line for word in ("页签", "标签页", "选项卡")):
                continue
            if not re.search(r"切换|选择", line):
                continue
            line_labels = re.findall(r"[“‘\"《【]([^”’\"》】]{1,20})[”’\"》】]", line)
            if not line_labels:
                for tab_match in re.finditer(
                    r"切换到\s*([^，。；;\s]{1,20}?)[‘’“”\"《》【】]?(?:页签|标签页|选项卡|tab)",
                    line, re.I,
                ):
                    line_labels.append(tab_match.group(1).strip())
            tab_labels.extend(label.strip() for label in line_labels)
        tab_labels = [label for label in dict.fromkeys(tab_labels)
                      if label and not label.endswith("页面")]
        actions.append({"action": "switch_tabs", "labels": tab_labels})
    for match in re.finditer(
        r"(?:填写|输入|填入|设置)\s*[“‘\"《【]?([^”’\"》】：:，,\s]{1,40})[”’\"》】]?\s*(?:为|成|:|：)\s*[“‘\"《【]?([^”’\"》】\n，,。；;]{1,80})",
        text,
    ):
        actions.append({"action": "text", "label": match.group(1).strip(),
                        "value": match.group(2).strip()})
    # 「在“成本测算编号”输入框输入“CREQ...”」:控件名在“输入框”前,值在动词之后。
    # 旧规则只认「输入X为Y」,真实用例几乎都写成输入框句式,结果一条动作都编译不出来。
    for match in INPUT_BOX_INPUT.finditer(text):
        label, value = match.group(1).strip(), match.group(2).strip()
        if not label or not value or not _input_box_value_is_concrete(match, text):
            continue
        candidate = {"action": "text", "label": label, "value": value}
        if candidate not in actions:
            actions.append(candidate)
    for match in re.finditer(
        r"(?:选择|选取)\s*[“‘\"《【]?([^”’\"》】：:，,\s]{1,40})[”’\"》】]?\s*(?:为|成|:|：)\s*[“‘\"《【]?([^”’\"》】\n，,。；;]{1,80})",
        text,
    ):
        actions.append({"action": "select", "label": match.group(1).strip(),
                        "value": match.group(2).strip()})
    # 「字段直接选择值」(无"为/成"):风险类型选择工商风险 → select 风险类型=工商风险。
    # 过去只认「选择X为Y」,这种写法退化成点击选项文本,执行时点开即关。
    for match in re.finditer(
        r"([一-龥A-Za-z0-9_]{1,20})\s*(?:字段)?\s*(?:选择|选取)\s*"
        r"[“‘\"《【]?([^”’\"》】\s，,。；;]{1,80}?)(?=[，,。；;\s]|后|并|再|然后|$)",
        text,
    ):
        label, value = match.group(1).strip(), match.group(2).strip()
        # 「在状态字段选择通过」:去掉介词前缀与尾随"字段",还原成可定位的字段名
        label = re.sub(r"^(?:在|把|将|对|给|向|从)", "", label)
        label = re.sub(r"字段$", "", label).strip()
        if not label or not value:
            continue
        if any(word in label for word in ("点击", "打开", "进入", "并", "后", "再", "然后")):
            continue
        if label.endswith(("页面", "页", "列表")):
            continue
        candidate = {"action": "select", "label": label, "value": value}
        if candidate not in actions:
            actions.append(candidate)
    for match in re.finditer(
        r"(?:日期|时间)字段?\s*[“‘\"《【]?([^”’\"》】：:，,\s]{1,40})[”’\"》】]?\s*(?:为|成|:|：)\s*[“‘\"《【]?([^”’\"》】\n，,。；;]{1,40})",
        text,
    ):
        actions.append({"action": "date", "label": match.group(1).strip(),
                        "value": match.group(2).strip()})
    for match in re.finditer(r"(?:按|键入|输入)\s*([A-Za-z]+(?:\+[A-Za-z]+)?)\s*(?:键|提交)?", text, re.I):
        key = match.group(1)
        if key.lower() in {"enter", "tab", "escape", "esc"} or "+" in key:
            actions.append({"action": "press", "key": "Escape" if key.lower() == "esc" else key.title()})
    for match in re.finditer(r"(?:悬停|移到|hover)\s*[“‘\"《【]?([^”’\"》】，。；\s]{1,40})", text, re.I):
        actions.append({"action": "hover", "text": match.group(1).strip()})
    for match in re.finditer(r"(?:勾选|选中|check)\s*([^，。；\n]{1,40})", text, re.I):
        raw = match.group(1).strip()
        # 「勾选第一条记录」是表格首行选择:check 会去按 label 找表单复选框,
        # 带引号的“第一条记录”还会走 select_row 按文本找行,两条路在真机都选不中。
        if _is_first_row_pick(raw):
            candidate = {"action": "select_first_row"}
            if candidate not in actions:
                actions.append(candidate)
            continue
        # 「勾选模板“标准模板”」「选中“标准模板”模板」是弹窗/表格里按文本选一行,
        # 不是表单复选框字段(check 走 resolve_input 找 label 控件,选不中表格行)。
        row_pick = re.match(
            r"(?:数据|模板|记录|行|条目)?\s*[“\"'「《【]([^”\"'」》】\n]{1,40})[”\"'」》】]",
            raw)
        if row_pick and (re.match(r"[“\"'「《【]", raw)
                         or re.match(r"(?:数据|模板|记录|行|条目)", raw)):
            actions.append({"action": "select_row", "text": row_pick.group(1).strip()})
            continue
        label = re.match(r"[“‘\"《【]?([^”’\"》】，。；\s]{1,40})", raw)
        actions.append({"action": "check", "label": label.group(1).strip() if label else raw})
    for match in re.finditer(r"(?:取消勾选|取消选中|uncheck)\s*[“‘\"《【]?([^”’\"》】，。；\s]{1,40})", text, re.I):
        actions.append({"action": "uncheck", "label": match.group(1).strip()})
    return actions


_TEST_DATA_PAIR = re.compile(r"^\s*([^=:：]+?)\s*[=:：]\s*(.+?)\s*$")


def parse_test_data(text: str) -> dict[str, str]:
    """把「测试数据」列解析成 {字段: 值}。

    支持 JSON/YAML 风格对象,或逐行/分号分隔的 `字段=值`、`字段：值`。
    解析不出来的片段直接忽略——宁可留 NEEDS_VALUE,也不猜值。
    """
    raw = str(text or "").strip()
    if not raw:
        return {}
    if raw.startswith("{"):
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        if isinstance(data, dict):
            return {str(key).strip(): str(value).strip()
                    for key, value in data.items() if str(key).strip()}
    out: dict[str, str] = {}
    for chunk in re.split(r"[\n;；]+", raw):
        match = _TEST_DATA_PAIR.match(chunk)
        if not match:
            continue
        key = match.group(1).strip().strip("“”‘’\"'")
        value = match.group(2).strip().strip("“”‘’\"'")
        if key and value:
            out[key] = value
    return out


_BIND_HINT = re.compile(r"输入|填写|填入|设置|选择|检索")


def _bind_test_data(intent: UiIntent, test_data: dict[str, str], steps_text: str) -> None:
    """用测试数据把缺值步骤绑成可执行动作;绑上的行不再算 missing_input。"""
    if not test_data:
        return
    candidates = [line for line in _lines(steps_text)
                  if _BIND_HINT.search(line)
                  and not (BOUND_VALUE.search(line) or QUOTED_VALUE_AFTER_VERB.search(line))]
    missing = set(intent.missing_inputs)
    for line in candidates:
        key = next((name for name in test_data if name and name in line), None)
        if key is None:
            continue
        action = "select" if "选择" in line else "text"
        candidate = {"action": action, "label": key, "value": test_data[key]}
        if candidate not in intent.actions:
            intent.actions.append(candidate)
        if action == "select":
            # 「选择X」原被当成点击;有值后由 select 完成,避免重复交互。
            intent.actions = [item for item in intent.actions
                              if item != {"action": "click", "text": key}]
        intent.filled_inputs.append(line)
        missing.discard(line)
    intent.missing_inputs = [line for line in intent.missing_inputs if line in missing]


NEGATED_INPUT = re.compile(
    r"(?:不|无需|不要|未|勿)\s*(?:填写|填|输入|录入|选择|选取|选中|勾选)")
EMPTY_INPUT = re.compile(r"留空|置空|清空|保持为空|不填(?:写)?")


def is_negative_input_line(line: str) -> bool:
    """「不填写/留空」是"前置留空"的构造,不是缺值:不能让上层判 NEEDS_INPUT。"""
    text = str(line or "")
    return bool(NEGATED_INPUT.search(text) or EMPTY_INPUT.search(text))


def _negated_lines(text: str) -> list[str]:
    return [line for line in _lines(text) if is_negative_input_line(line)]


def _missing_inputs(text: str) -> list[str]:
    """挑出"要求输入/填写却未给值"的步骤行,交给上层判 NEEDS_INPUT。"""
    missing = []
    for line in _lines(text):
        if is_negative_input_line(line):
            continue        # 否定/留空是刻意构造的前置,不算缺输入
        if not INPUT_VERB.search(line):
            continue
        if BOUND_VALUE.search(line) or QUOTED_VALUE_AFTER_VERB.search(line) \
                or any(_input_box_value_is_concrete(match, line)
                       for match in INPUT_BOX_INPUT.finditer(line)):
            continue
        missing.append(line)
    return missing


def _deployment_prefix(base_url: str, route: str) -> str:
    """入口 URL 的部署前缀:站点常挂在 /purchase 这类前缀下,站内路由却只写 /cost/...。

    以路由第一段在入口路径中的位置为界:入口 /purchase/cost/baseline + 路由 /cost/...
    → 前缀 /purchase。路由本身已带前缀时返回空串;不猜则原样放到域名根。
    """
    base_path = urlparse(base_url or "").path or ""
    segments = [seg for seg in route.split("?", 1)[0].split("#", 1)[0].split("/") if seg]
    if not base_path or not segments:
        return ""
    index = base_path.find("/" + segments[0])
    return base_path[:index] if index > 0 else ""


def _page_url(base_url: str, text: str) -> str:
    match = ROUTE_PATH.search(text or "")
    if not match:
        return base_url
    value = match.group(0)
    if value.startswith(("http://", "https://")):
        return value
    if not value.startswith("/") or value.startswith("/api") or "/api/" in value:
        return base_url
    parsed = urlparse(base_url)
    if not parsed.scheme or not parsed.netloc:
        return urljoin(base_url.rstrip("/") + "/", value)
    return f"{parsed.scheme}://{parsed.netloc}{_deployment_prefix(base_url, value)}{value}"


_ACTION_CUE = re.compile(
    r"点击|单击|输入|填写|填入|录入|选择|切换|勾选|选中|取消勾选|翻页|分页|进入详情|打开详情|查看详情")


def _action_matches_line(action: dict, line: str) -> bool:
    """该动作是否就是这一步骤行编译出来的(用于识别「有意图但没动作」)。"""
    kind = str(action.get("action") or "")
    if kind == "click":
        return bool(action.get("text")) and str(action["text"]) in line
    if kind in {"text", "select", "date", "radio", "search_select", "grid_cell",
                "cascader", "check_cascader", "check", "uncheck", "upload", "frame_fill"}:
        label = str(action.get("label") or action.get("column") or "")
        return bool(label) and label in line
    if kind == "open_first_record":
        return ("详情" in line or "首条" in line or "第一条" in line
                or (bool(action.get("column")) and str(action["column"]) in line))
    if kind in {"select_row", "select_first_row"}:
        return "勾选" in line or "选中" in line
    if kind == "go_to_page":
        return "翻页" in line or "分页" in line or "页" in line
    if kind == "switch_tabs":
        return ("页签" in line or "选项卡" in line
                or any(str(label) in line for label in action.get("labels") or []))
    if kind == "prepare_filter":
        return "筛选" in line or "过滤" in line
    return False


def _low_confidence(intent: UiIntent) -> list[dict]:
    """枚举可疑编译结果:动作没解析出来、输入缺值、预期没变成断言。"""
    warnings: list[dict] = []
    for line in _lines(intent.source_steps):
        if not _ACTION_CUE.search(line):
            continue
        if any(_action_matches_line(action, line) for action in intent.actions):
            continue
        warnings.append({"kind": "action_unmatched", "line": line,
                         "message": "步骤含操作意图，但未编译出对应动作"})
    for line in intent.missing_inputs:
        warnings.append({"kind": "missing_input", "line": line,
                         "message": "输入步骤缺少取值，回放不会执行"})
    for line in intent.unresolved_expectations:
        warnings.append({"kind": "expectation_unresolved", "line": line,
                         "message": "预期未解析成可执行断言"})
    return warnings


def build_ui_intent(raw_case, base_url: str) -> UiIntent:
    steps = _normalize_quotes(raw_case.steps_text)
    expected = _normalize_quotes(raw_case.expected_text)
    combined = f"{raw_case.name}\n{raw_case.preconditions}\n{steps}\n{expected}"
    intent = UiIntent(
        case_id=str(raw_case.case_id),
        title=str(raw_case.name),
        page_url=_page_url(base_url, steps),
        source_steps=steps,
        source_expected=expected,
        source_preconditions=str(raw_case.preconditions or ""),
        source_module=str(raw_case.module or ""),
        write_risk=_write_risk(steps),
        missing_inputs=_missing_inputs(steps),
        derived_preconditions=_negated_lines(steps),
    )
    intent.actions.extend(_structured_actions(steps))
    consumed_values = {str(item.get("value")) for item in intent.actions
                       if item.get("action") in {"select", "text", "date", "radio", "search_select"}
                       and item.get("value")}
    for label in _action_labels(steps):
        # 跳过的是“查询”作为输入控件名的情况(点它会聚焦输入框),不是查询按钮:
        # 输入后照常点击查询,否则真实查询用例永远不触发检索。
        if label in {"搜索", "查询"} and re.search(
                rf"[“‘\"《【]{re.escape(label)}[”’\"》】]\s*(?:输入框|搜索框|文本框)", steps):
            continue
        if label in consumed_values:
            continue        # 已作为下拉/输入值消费,不再重复生成点击
        if any(token in label for token in ("与", "以及", "并且")):
            continue
        candidate = {"action": "click", "text": label}
        if not any(item == candidate for item in intent.actions):
            intent.actions.append(candidate)
    for line in _lines(expected):
        if CONDITIONAL_EXPECTATION.search(line):
            intent.unresolved_expectations.append(line)
            continue
        labels = _labels(line)
        url_match = URL_PATH.search(line) if any(word in line for word in ("跳转", "地址", "URL", "url")) else None
        if url_match:
            intent.oracles.append(UiOracle("url_contains", url_match.group(0), True, line))
            continue
        cue = _cue_text(line)
        if labels and any(word in cue for word in ABSENCE_WORDS):
            intent.oracles.extend(UiOracle("visibility", label, False, line) for label in labels)
            continue
        equals_match = re.search(r"[“‘\"《【]([^”’\"》】]{1,80})[”’\"》】]\s*(?:等于|为|是)\s*[“‘\"《【]([^”’\"》】]{1,120})[”’\"》】]", line)
        if equals_match:
            intent.oracles.append(UiOracle("field_value_equals", equals_match.group(1), equals_match.group(2), line))
            continue
        named_match = re.search(r"([^，。；:：]{1,16}?名称)\s*为\s*[“‘\"《【]([^”’\"》】]{1,40})[”’\"》】]", line)
        if named_match:
            field = re.sub(r"^.*?恢复", "", named_match.group(1)).strip() or named_match.group(1).strip()
            intent.oracles.append(UiOracle("field_value_equals", field, named_match.group(2), line))
            continue
        formula = parse_formula_line(line)
        if formula:
            # 等号 + 算术表达式 + 字段操作数:可算出期望值,作为严格数值断言执行。
            intent.oracles.append(UiOracle("formula_equals", formula["target"], True, line,
                                           formula=formula["formula"],
                                           precision=formula["precision"]))
            continue
        button_labels = BUTTON_LABEL.findall(line)
        if button_labels and BUTTON_PRESENCE.search(cue):
            intent.oracles.extend(UiOracle("visibility", label, True, line)
                                  for label in dict.fromkeys(button_labels))
            continue
        status_words = tuple(_SEMANTICS.get("status_terms") or ())
        if any(word in line for word in status_words) and any(word in cue for word in VISIBILITY_WORDS):
            intent.oracles.append(UiOracle("status_groups", "status", True, line,
                                           fields=list(_SEMANTICS.get("status_groups") or [])))
            continue
        if any(word in line for word in ("提示", "报错", "错误信息", "错误提示", "警告")):
            messages = [text.strip() for text in
                        re.findall(r"[“‘\"《【]([^”’\"》】]{2,60})[”’\"》】]", line)]
            if not messages:
                # 无引号的常见写法:取提示词后的连续文案,过滤说明/疑问句式与泛词。
                for match in MESSAGE_AFTER.finditer(line):
                    text = match.group(1).strip().rstrip("，,。；;.!！?？")
                    if (not text or text in _MESSAGE_LABEL_WORDS
                            or text in _GENERIC_MESSAGE_WORDS
                            or text.startswith(_SENTENCE_PREFIXES)):
                        continue
                    messages.append(text)
            messages = [text for text in messages if text and text not in _MESSAGE_LABEL_WORDS]
            if messages:
                intent.oracles.extend(
                    UiOracle("validation_message", text, True, line)
                    for text in dict.fromkeys(messages[:3]))
                continue
        if labels and any(word in cue for word in VISIBILITY_WORDS):
            intent.oracles.extend(UiOracle("visibility", label, True, line) for label in labels)
            continue
        if re.search(r"(?:模糊匹配|交集过滤|多选.*生效|筛选准确)", line):
            intent.oracles.append(UiOracle("filter_controls", "query", True, line,
                                           fields=list(_SEMANTICS.get("filter_fields") or [])))
            continue
        if re.search(r"只读|不可编辑|无编辑|readonly", line, re.I) or (
                "编辑" in line and "不可用" in cue):
            intent.oracles.append(UiOracle("readonly", "page", True, line))
            continue
        if re.search(r"恢复可编辑|可重新编辑|可编辑状态|可编辑模式|解锁后", line):
            intent.oracles.append(UiOracle("readonly", "page", False, line))
            continue
        # 分页预期可能把"第 N 页"和"每页 M 条"写在同一行。旧逻辑第二条规则
        # 命中后直接 continue,同行的页码断言被整条丢弃;这里一次拆成两个 Oracle。
        page_no = re.search(r"第\s*(\d+)\s*页", line)
        size_hit = re.search(r"(?:每页|分页默认)(?:显示|展示|为|是)?\s*(\d+)|(\d+)\s*条\s*/\s*页", line)
        if page_no or size_hit or "分页重置" in line:
            page_value = page_no.group(1) if page_no else ("1" if "分页重置" in line else "")
            size_value = (size_hit.group(1) or size_hit.group(2)) if size_hit else ""
            if page_value:
                intent.oracles.append(UiOracle("pagination_page", page_value, True, line))
            if size_value:
                intent.oracles.append(UiOracle("page_size", size_value, True, line))
            continue
        if re.search(r"清空.*勾选|勾选.*清空|没有勾选", line):
            intent.oracles.append(UiOracle("selected_row_count", "0", True, line))
            continue
        attr_match = re.search(r"[“‘\"《【]([^”’\"》】]{1,80})[”’\"》】].*(?:禁用|不可用|disabled)", line, re.I)
        if attr_match:
            intent.oracles.append(UiOracle("enabled", attr_match.group(1), False, line))
            continue
        # 只认显式正则措辞;「表格展示匹配结果」「模糊匹配」是业务用语,
        # 过去会被当成正则断言,产生必然误判的 Oracle。
        regex_match = re.search(
            r"(?:正则表达式|正则|regex)\s*[：:]?\s*[“‘\"《【]?([^”’\"》】]{1,120})",
            line, re.I)
        if regex_match:
            intent.oracles.append(UiOracle("text_matches", regex_match.group(1), True, line))
            continue
        total_match = re.search(r"total\s*=\s*(\d+)", line, re.I)
        if total_match:
            intent.oracles.append(UiOracle("count", total_match.group(1), True, line))
            continue
        count_match = re.search(r"(?:共|数量为|条数为)\s*(\d+)\s*(?:条|个)?", line)
        if count_match:
            intent.oracles.append(UiOracle("count", count_match.group(1), True, line))
        contains_match = re.search(r"(?:包含|含有)\s*[“‘\"《【]?([^”’\"》】]{1,80})[”’\"》】]?", line)
        if contains_match:
            intent.oracles.append(UiOracle("text_contains", contains_match.group(1), True, line))
            continue
        if count_match:
            continue
        intent.unresolved_expectations.append(line)
    _bind_test_data(intent, parse_test_data(getattr(raw_case, "test_data", "") or ""), steps)
    intent.low_confidence = _low_confidence(intent)
    return intent


def validate_intake(*, cases: str, base_url: str, session: str = "") -> list[dict[str, str]]:
    missing = []
    if not cases:
        missing.append({"field": "cases", "message": "请提供 UI 用例文件"})
    parsed = urlparse(base_url or "")
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        missing.append({"field": "url", "message": "请提供有效的测试环境地址（http/https）"})
    if session and not session.strip():
        missing.append({"field": "session", "message": "登录态路径不能为空"})
    return missing
