"""Natural-language intake for autonomous, safety-bounded UI tests."""
from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field, fields
from urllib.parse import urlparse

from core.case_source import RawCase
from core.file_expectations import file_oracles, unparsed_file_expectations
from core.ui_test_intake import build_ui_intent
from core.write_policy import DEFAULT_RISK_POLICY, DEFAULT_WRITE_SCOPE


ASSERTION_MARKERS = ("确认", "验证", "检查", "断言", "应当", "应该", "确保", "必须", "assert", "verify", "expect")

# 「页面显示 A001」里真正要观察的是动词**后面**的 A001,不是前面的「页面」。
# 统一改写成「“A001”显示」,下游 build_ui_intent 的引号标签解析才能生成 visibility 断言。
_VISIBILITY = re.compile(r"(?:应当|应该|成功|正确)?(?:显示|展示|可见|出现|存在)")
# 动词后跟这些词是状态描述(交给 page_health/readonly 等专门断言),不是具体值。
_OPAQUE_VALUES = {
    "正常", "正确", "成功", "可用", "健康", "无误", "一致", "符合", "通过",
    "只读", "可编辑", "禁用", "不可用", "异常", "错误", "报错", "失败",
    "提示", "警告", "结果", "数据", "信息", "内容", "界面", "页面", "列表", "状态",
}
_OPAQUE_SUFFIXES = ("页面", "页", "数据", "信息", "结果", "内容", "界面",
                    "提示", "警告", "按钮", "字段")


_GENERIC_PREFIXES = {"页面", "界面", "订单", "详情", "列表", "业务", "交易", "系统"}


def _observable_word(text: str) -> bool:
    """单个词是否承载可观察的字面(而非"正常/状态/页面信息"这类状态描述)。"""
    if not text or text in _OPAQUE_VALUES:
        return False
    if any(token in text for token in ("为", "是", "等于", "是否")):
        return False
    suffix = next((item for item in _OPAQUE_SUFFIXES if text.endswith(item)), "")
    if not suffix:
        return True
    # "申请信息/成本测算信息"是具体区块名;"页面信息/订单数据"这类以泛化词收尾的
    # 短语才是不透明描述。按前缀长度与泛化前缀区分,避免把区块名整条丢掉。
    prefix = text[: -len(suffix)]
    return len(prefix) >= 2 and prefix not in _GENERIC_PREFIXES


def _is_observable_value(text: str) -> bool:
    if not (0 < len(text) <= 40):
        return False
    # "申请信息、成本测算信息" 是逐个可观察的区块名;整串以"信息"收尾不代表
    # 它是不透明词。含顿号/逗号时按逐项判断,任一项具体即可观察。
    parts = [part.strip() for part in re.split(r"[、，,]", text) if part.strip()]
    return any(_observable_word(part) for part in parts)


def _normalize_expected_line(line: str) -> str:
    """把「X显示<值>」改写成「“<值>”显示」,其余子句原样保留。

    一行里的多个子句先按 ``；`` 拆开分别处理:旧实现把整行当成一个主语短语,
    "地址包含 X；页面显示 保存、提交" 会被重写成只剩 "“保存、提交”显示",
    地址断言直接丢失。弹框类主语("弹框已打开并显示 X")本身也是断言,改写后
    保留原主语,不能只留可见文本。
    """
    if re.search(r"[“‘\"《【]", line):
        return line
    clauses = [part.strip() for part in re.split(r"[；;]", line) if part.strip()]
    output: list[str] = []
    for clause in clauses:
        match = _VISIBILITY.search(clause)
        if not match:
            output.append(clause)
            continue
        subject = clause[:match.start()].strip(" ：:，,")
        rest = clause[match.end():].strip(" ：:，,")
        value = re.split(r"[，。；,;\s]", rest, maxsplit=1)[0].strip()
        if value and _is_observable_value(value):
            tail = rest[len(value):]
            rewritten = f"“{value}”显示{tail}".strip("；;")
            if subject and re.search(r"弹框|弹窗|对话框|弹层", subject):
                # 主语描述弹框状态(已打开/仍然显示),与"选择模板可见"是两条断言。
                output.extend([rewritten, subject])
            elif subject and re.search(r"^(?:页面|界面|列表|表头|详情|结果|当前|表单)", subject):
                output.append(rewritten)
            else:
                output.append(clause)
        elif not rest and subject:
            output.append(f"“{subject}”显示")
        else:
            output.append(clause)
    return "；".join(output)


def normalize_expected_text(text: str) -> str:
    """逐行改写预期结果:保留编号与分行,只修正「显示」前后的取值方向。"""
    lines = [line.strip() for line in str(text or "").splitlines()]
    return "\n".join(_normalize_expected_line(line) for line in lines if line)


_STEP_NUMBER = re.compile(r"(?m)^[ \t]*\d{1,2}[.、)）]\s*")


def strip_step_numbers(text: str) -> str:
    """去掉每行开头的「1. / 2、/ 3)」序号,避免序号粘连进控件名或输入值。"""
    return _STEP_NUMBER.sub("", str(text or ""))


@dataclass
class AgentTestRequest:
    url: str
    instruction: str
    # 用例文件自带的两栏原文。给了它们就按栏解析:动作只来自 steps,
    # 断言/未解析只来自 expected,避免"预期结果"里的条目被当成操作。
    steps: str = ""
    expected: str = ""
    role: str = "default"
    # 写操作默认放开(见 core.write_policy);显式 read_only / allow_write=False 关闭。
    risk_policy: str = DEFAULT_RISK_POLICY
    allow_write: bool = True
    write_scope: str = DEFAULT_WRITE_SCOPE
    allow_destructive: bool = False
    persist_regression: bool = False


@dataclass
class AgentTestPlan:
    plan_id: str
    title: str
    url: str
    role: str
    risk_policy: str
    actions: list[dict] = field(default_factory=list)
    oracles: list[dict] = field(default_factory=list)
    unresolved_expectations: list[str] = field(default_factory=list)
    write_risk: bool = False
    source_instruction: str = ""
    clarifications: list[dict] = field(default_factory=list)
    requested_layers: list[str] = field(default_factory=lambda: ["ui"])
    scenario_mode: str = "single"
    role_matrix: list[str] = field(default_factory=list)
    data_strategy: dict = field(default_factory=dict)
    quality_thresholds: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "AgentTestPlan":
        """把已编译的 plan 字典还原成对象,供执行链直连(避免二次解析散文)。"""
        names = {item.name for item in fields(cls)}
        return cls(**{key: value for key, value in (data or {}).items() if key in names})


def validate_request(request: AgentTestRequest) -> list[dict[str, str]]:
    missing: list[dict[str, str]] = []
    parsed = urlparse(request.url or "")
    if parsed.scheme not in {"http", "https", "file"} or not (parsed.netloc or parsed.scheme == "file"):
        missing.append({"field": "url", "message": "请提供有效的 http/https/file 测试地址"})
    if not request.instruction.strip():
        missing.append({"field": "instruction", "message": "请用自然语言描述测试目标"})
    if request.risk_policy not in {"read_only", "authorized_write"}:
        missing.append({"field": "risk_policy", "message": "risk_policy 必须是 read_only 或 authorized_write"})
    if request.allow_write and not request.write_scope.strip():
        missing.append({"field": "write_scope", "message": "允许写操作时必须声明测试数据和清理范围"})
    return missing


def _split_instruction(instruction: str) -> tuple[str, str]:
    clauses = [part.strip() for part in re.split(r"[。；;\n]+", instruction) if part.strip()]
    action_clauses: list[str] = []
    expected_clauses: list[str] = []
    for clause in clauses:
        marker = next((item for item in ASSERTION_MARKERS if item.lower() in clause.lower()), "")
        if marker:
            expected_clauses.append(clause.split(marker, 1)[-1].strip("：:，, ") or clause)
        else:
            action_clauses.append(clause)
    if not action_clauses:
        action_clauses = clauses
    return "\n".join(action_clauses), "\n".join(expected_clauses)


def _cmp_text(value: str) -> str:
    """比较用归一:去空白与中英文标点/引号,保留业务字面。"""
    text = re.sub(r"[\s，。；;：:、“”‘’\"'「」『』《》【】()（）]", "", str(value or ""))
    # 预期行常用"页面显示 X"/"表头显示 X"的句式,断言 source 只剩 X;
    # 比对时去掉这类引导词,避免同一句因外壳不同被误判未解析。
    return re.sub(r"(?:页面|界面|表头|列表|表格|当前)(?:中|上|里)?(?:显示|展示|可见|出现)?", "", text)


def _line_resolved(line: str, sources: set[str]) -> bool:
    """一行预期是否已被某个断言的 source 覆盖。

    行内可能用 ``；`` 写多条断言,旧逻辑只做整行精确匹配;只要有一个断言
    的来源片段与子句一致,该子句就算已编译。全部子句都有来源才从
    unresolved 里剔除——既不假通过,也不把已生成断言的文本重复算作未解析。
    """
    text = str(line or "").strip()
    if not text:
        return True
    if text in sources:
        return True
    normalized_sources = [_cmp_text(item) for item in sources if _cmp_text(item)]
    clauses = [part for part in re.split(r"[；;。]", text) if _cmp_text(part)]
    if not clauses:
        return False
    for clause in clauses:
        target = _cmp_text(clause)
        if not any(target and (target in source or source in target)
                   for source in normalized_sources):
            return False
    return True


def _deduplicate_oracles(oracles: list[dict]) -> list[dict]:
    kept: list[dict] = []
    for oracle in sorted(oracles, key=lambda item: len(str(item.get("value") or "")), reverse=True):
        value = str(oracle.get("value") or "")
        duplicate = any(
            oracle.get("kind") == existing.get("kind")
            and value and value in str(existing.get("value") or "")
            and oracle.get("expected") == existing.get("expected")
            for existing in kept
        )
        if not duplicate:
            kept.append(oracle)
    return list(reversed(kept))


def _instruction_actions(instruction: str) -> list[dict]:
    actions: list[dict] = []
    for match in re.finditer(
        r"(?:查询|搜索|查找|筛选)[ \t]*(?:订单|记录|数据|编号|单号)?[ \t]*[‘’“\"]?([A-Za-z0-9_-]{2,64})[’‘”\"]?",
        instruction,
        re.I,
    ):
        value = match.group(1).strip()
        if value and not any(item.get("action") == "search_value" and item.get("value") == value for item in actions):
            actions.append({"action": "search_value", "value": value, "purpose": "query"})
    for match in re.finditer(
        r"(?:在|向)?[‘’“”\"'《》【】「」『』]?([^，。；;\n]{1,24}?)[’‘“”\"'》】」』]?(?:输入框|输入框中|字段|条件)?(?:中)?"
        r"(?:输入|填写|搜索|查询)[ \t]*[‘’“”\"'《》【】「」『』]?([^，。；;\n]{1,40})",
        instruction,
    ):
        label, value = (item.strip(" ：:‘’“”\"《》【】「」『』") for item in match.groups())
        # "，点击「查询」" 会被本正则误读成 label="点击「"、value="」":
        # 输入动词前若已是点击类动词或引号残片,不是输入框标签。
        if re.match(r"^(?:点击|单击|打开|进入|切换到|选择|按下)", label) \
                or label[:1] in "「『“‘\"":
            continue
        label = re.sub(r"输入框$", "", label).strip()
        value = re.sub(r"^(?:框|中|里)\s*", "", value).strip()
        value = re.sub(r"(?:并且|并|然后)(?:查询|搜索|筛选)$", "", value).strip()
        # "名称只输入空格" → 字段"名称"、值一个空格;"名称正常填写后"这类是场景
        # 前提,不是输入动作(值"后"没有任何业务含义),不能冒充成 text 动作。
        label = re.sub(r"(?:只|正常|直接|同时|已经?)$", "", label).strip()
        if value in {"空格", "空白"}:
            value = " "
        if value in {"后", "前", "中", "时", "之后", "之前", "后点击"}:
            continue
        if label and value:
            actions.append({"action": "text", "label": label, "value": value, "purpose": "query"})
    # "设置境内里程=999""油耗=7.333":字段赋值是可执行动作,值保持原样(含小数)。
    for match in re.finditer(
        r"(?:设置|填写|输入)?[ \t]*([一-龥A-Za-z][^，。；;=＝\n]{1,20}?)[ \t]*[=＝][ \t]*"
        r"([0-9]+(?:\.[0-9]+)?)",
        instruction,
    ):
        label = re.sub(r"^(?:设置|填写|输入)", "", match.group(1)).strip()
        # URL/路径里的 "id=123" 不是页面字段名。
        if label and not re.search(r"[/\\?:&=<>]", label):
            actions.append({"action": "text", "label": label, "value": match.group(2)})
    # 「点击待测算单据的『测算』」「点击子表的『锁定』』:真正的控件名在引号里,
    # 引号前的定语不是控件。先按引号精确取,避免通用正则把"待测算单据的"当目标。
    for match in re.finditer(
        r"(?:点击|单击|按下|选择)[ \t]*[^，。；;\n]{0,20}?的?[ \t]*"
        r"[‘’“”\"'《》【】「」『』]([^‘’“”\"'《》【】「」『』\n]{1,30})"
        r"[’‘“”\"'》】」』]",
        instruction,
    ):
        label = match.group(1).strip()
        if label and not any(item.get("action") == "click" and item.get("text") == label for item in actions):
            actions.append({"action": "click", "text": label})
    # "查看「申请信息」区域""检查锁定后的子表"是观察/校验,不是点击。查看详情类
    # 由下面的记录/详情规则处理,所以这里不再把"查看"本身当点击动词。
    # 导航动词也在这里取标签,再经 _normalize_agent_actions 改写成 reach;
    # 空白只允许行内,避免行尾"进入"跨行把下一行的"查看"吞成目标。
    for match in re.finditer(
        r"(?:点击|单击|打开|进入|切换到|选择|按下)[ \t]*[‘’“”\"'《》【】「」『』]?([^，。；;\s‘’“”\"'《》【】「」『』]{1,40})",
        instruction,
    ):
        label = match.group(1).strip()
        # "未点击保存""不勾选"是否定描述(场景/断言),不是要执行的动作。
        if re.search(r"[不未勿别]\s*$", instruction[max(0, match.start() - 2):match.start()]):
            continue
        # 碎片/伪标签:以"的"结尾的定语、单字连接词、纯序号或标点,都不是控件名。
        if label.endswith("的") or label in {"后", "前", "中", "时", "然后", "同时"} \
                or re.fullmatch(r"[\d.、,，)）\s]+", label):
            continue
        if label and not any(item.get("action") == "click" and item.get("text") == label for item in actions):
            actions.append({"action": "click", "text": label})
    # "勾选第一条记录"是选行,不是打开记录详情:只有"打开/查看/进入 + 第一条"
    # 或"第一条的详情"才是记录详情导航。旧正则见到"第一条...记录"就补
    # open_first_record,会在新建弹框用例里多插一次列表跳转。
    if re.search(r"(?:打开|查看|进入)[^。；;\n]{0,20}?(?:第一条|首条|第一行)[^。；;\n]{0,10}?(?:记录|订单|详情)"
                 r"|(?:第一条|首条|第一行)[^。；;\n]{0,6}?(?:详情|明细)", instruction):
        actions.append({"action": "open_first_record"})
    if re.search(r"(?:下一页|第\s*2\s*页)", instruction):
        actions.append({"action": "go_to_page", "page": 2})
    if re.search(r"(?:重置|清空条件|清除筛选)", instruction):
        actions.append({"action": "click", "text": "重置"})
    if re.search(r"(?:筛选|过滤|搜索|查询).*(?:结果|列表|记录)?", instruction):
        if not any(item.get("action") == "click" and item.get("text") in {"搜索", "查询"} for item in actions):
            # 只是"输入名称搜索"这类场景描述时,查询按钮可能不在当前弹框里。
            # 标 optional:点得到就过滤,点不到不阻断后续选择/确定主流程。
            actions.append({"action": "click", "text": "查询", "optional": True})
    if re.search(r"(?:下载|导出|download|export)", instruction, re.I):
        label = "导出" if "导出" in instruction else "下载" if "下载" in instruction else "Download"
        actions.append({"action": "download", "text": label})
    for match in re.finditer(r"(?:悬停|移到|hover)\s*[‘’“”\"'《》【】「」『』]?([^，。；;\s’‘“”\"'《》【】「」『』]{1,40})", instruction, re.I):
        actions.append({"action": "hover", "text": match.group(1).strip()})
    for match in re.finditer(r"(?:勾选|选中|check)\s*[‘’“”\"'《》【】「」『』]?([^，。；;\s’‘“”\"'《》【】「」『』]{1,40})", instruction, re.I):
        label = match.group(1).strip()
        # "勾选同品类的一个/多个报价模板"是占位描述,不是真实行标签:绑成
        # check{label:占位文案} 必然定位失败、整轮 BLOCKED。语义等价地改为
        # 选中弹框里的第一条记录,让写路径能继续走到"确定"。
        if re.search(r"(?:一个/多个|任一|任意|一条|多条|若干)", label):
            actions.append({"action": "select_first_row"})
            continue
        actions.append({"action": "check", "label": label})
    for match in re.finditer(r"(?:取消勾选|取消选中|uncheck)\s*[‘’“”\"'《》【】「」『』]?([^，。；;\s’‘“”\"'《》【】「」『』]{1,40})", instruction, re.I):
        actions.append({"action": "uncheck", "label": match.group(1).strip()})
    return actions


def _normalize_agent_actions(actions: list[dict], instruction: str) -> list[dict]:
    """Correct ambiguous prose actions before the observation planner sees them.

    ``打开订单中心`` is navigation; ``打开第一条订单`` is record access.  The
    legacy prose intake intentionally supports both, but its conservative
    record heuristic can emit ``open_first_record`` for a navigation label.
    The agent path has the full instruction and can make that distinction
    without requiring selectors or a case file.
    """
    text = str(instruction or "")
    # "不勾选任何模板""未选中"是否定场景(要验空选提交被拦),不能编译成先勾一行
    # 再提交——那恰好制造了正向数据,断言必错。
    if re.search(r"(?:不|未|勿|无需|禁止)\s*(?:勾选|选中)", text) \
            and not re.search(r"(?<![不未勿])\s*(?:勾选|选中)", text):
        actions = [item for item in actions
                   if item.get("action") not in {"check", "uncheck", "select_first_row"}]
    # "勾选第一条记录"是选行(select_first_row),不是"打开第一条记录"。
    # asks_first 只在存在打开/查看/进入语义或"第一条的详情"时才成立,否则
    # 末尾会补一条 open_first_record,在新建弹框用例里把流程带离弹框。
    asks_first = bool(re.search(
        r"(?:打开|查看|进入)[^。；;\n]{0,20}?(?:第一条|首条|第一行)"
        r"|(?:第一条|首条|第一行)[^。；;\n]{0,6}?(?:详情|明细)", text,
    ))
    explicit_detail = bool(re.search(
        r"(?:打开|进入|查看|点击)\s*(?:(?:订单|记录|数据)\s*)?(?:详情|明细)", text,
    ))
    asks_record = asks_first or explicit_detail
    # 纯导航动词(打开/进入/切换到/跳转)后接的页面名视为"到达目标",改走 reach:
    # reach 的 action_visible 兼容语义命中(控件分≥70)且自带网关+退伍逻辑,比 click
    # 更能容忍"用例措辞≠控件名"(如用例'客户资料'、控件'会员档案')而不误判 BLOCKED。
    # 排除详情/记录类(由上面 record 逻辑处理)与显式"点击/单击/按下"的控件交互。
    # 值 = 点击标签(无引号无后缀) → reach 目标(保留"页面/列表页"后缀,planner 靠
    # "页/列表"语义判断"已经在目标列表页,直接 observe 核验到达")。
    nav_targets: dict[str, str] = {}
    for match in re.finditer(
        r"(?:打开|进入|切换到|跳转(?:到|至)?)[ \t]*[‘’“”\"'《》【】「」『』]?"
        r"([^，。；;\s‘’“”\"'《》【】「」『』]{2,40})"
        r"[」』]?(页面|列表页)?",
        text,
    ):
        label = match.group(1).strip()
        if re.search(r"[不未勿别]\s*$", text[max(0, match.start() - 2):match.start()]):
            continue
        if any(term in label for term in ("详情", "明细", "第一条", "首条", "第一行")):
            continue
        if not label or re.search(r"(?:页签|标签页|选项卡|tab)$", label, re.I):
            continue
        suffix = match.group(2) or ""
        nav_targets.setdefault(label, label + suffix)
    # 页签后缀目标也不该保留为裸 click:同样会去点一个不存在的"X页签"控件而失败。
    tab_suffix = re.compile(r"(?:页签|标签页|选项卡|tab)$", re.I)
    normalized: list[dict] = []
    for action in actions:
        # "勾选同品类的一个/多个报价模板"这类占位文案不是真实行标签,绑成 check 必然
        # 定位失败。语义等价地改成选中第一条记录,让弹框写路径能继续走到"确定"。
        if action.get("action") == "check" and re.search(
                r"(?:一个/多个|任一|任意|一条|多条|若干)", str(action.get("label") or "")):
            action = {"action": "select_first_row"}
        if action.get("action") == "click":
            label = str(action.get("text") or "").strip()
            # 旧解析器会把定语碎片("待测算单据的")、序号("2.")、连接词("后")当控件名。
            # 这些不可能命中真实按钮,留着只会让执行在第一步就点击失败。
            if not label or label.endswith("的") \
                    or label in {"后", "前", "中", "时", "然后", "同时"} \
                    or re.fullmatch(r"[\d.、,，)）\s]+", label):
                continue
        if action.get("action") == "click" and str(action.get("text") or "") == "数据" \
                and "选择数据" in text and "点击数据" not in text:
            # "在弹出的「选择数据」弹框…"里的"选择"是名词短语的一部分,不是点击动作。
            continue
        if action.get("action") == "click" and str(action.get("text") or "") in nav_targets:
            goal = {"action": "reach", "target": nav_targets[str(action.get("text") or "")]}
            if goal not in normalized:
                normalized.append(goal)
            continue
        # "切换到X页签"产出的裸 click{text=X页签} 指向不存在的控件(页签名只是"X"),
        # 由上游 switch_tabs 负责切换,这里丢弃该伪 click,避免定位失败拖垮整轮。
        if action.get("action") == "click" and tab_suffix.search(str(action.get("text") or "")):
            continue

        if action.get("action") == "open_first_record" and explicit_detail and not asks_first:
            normalized.append({"action": "click", "text": "详情"})
            continue
        if action.get("action") == "open_first_record" and not (asks_first or asks_record):
            label = str(action.get("column") or "").strip()
            if label:
                replacement = {"action": "click", "text": label}
                if replacement not in normalized:
                    normalized.append(replacement)
            continue
        if action.get("action") == "click" and str(action.get("text") or "") == "详情" \
                and not explicit_detail:
            continue
        if asks_first and action.get("action") == "click" \
                and any(term in str(action.get("text") or "") for term in ("第一条", "首条", "第一行")):
            continue
        if action not in normalized:
            normalized.append(action)
    if asks_record and not any(item.get("action") == "open_first_record" for item in normalized):
        normalized.append({"action": "open_first_record"})
    return normalized


def _ensure_detail_navigation(actions: list[dict], instruction: str) -> list[dict]:
    """Make detail-page expectations executable instead of satisfied by a list button."""
    if not re.search(r"详情页|详情页面|进入详情|打开详情|查看详情", instruction):
        return actions
    has_detail_action = any(
        item.get("action") == "click" and str(item.get("text") or "") in {"详情", "查看详情", "明细"}
        for item in actions
    ) or any(item.get("action") == "open_first_record" for item in actions)
    if has_detail_action:
        return actions
    return [*actions, {"action": "click", "text": "详情"}]


def _normalize_execution_order(actions: list[dict], instruction: str = "") -> list[dict]:
    """Compile prose actions into a safe user-visible order.

    Query values must be entered before the query button is clicked; detail
    navigation must happen after the query/record step.  This is a plan
    compiler concern, not a selector concern, so it remains reusable across
    applications.
    """
    unique: list[dict] = []
    for action in actions:
        if action.get("action") == "prepare_filter":
            continue
        if action not in unique:
            unique.append(action)
    query_inputs = [item for item in unique if item.get("action") in {"search_value", "text", "number"}
                    and item.get("purpose") == "query"]
    query_clicks = [item for item in unique if item.get("action") == "click"
                    and str(item.get("text") or "") in {"查询", "搜索", "筛选"}]
    detail_actions = [item for item in unique if item.get("action") == "click"
                      and str(item.get("text") or "") in {"详情", "查看详情", "明细"}]
    record_actions = [item for item in unique if item.get("action") in {"open_first_record", "select_first_row"}]
    # 同一"打开第一条记录"只需执行一次:UI 旧解析会产出带 column 的 open_first_record,
    # 代理解析又补一条不带 column 的,两者 dict 不相等故不被上面的去重消掉。重复执行会在
    # 详情页上对着同一记录再点一次(页面无变化)→ 被 stagnation 误判 BLOCKED、还没走到断言。
    # 这里按 action 名只保留每类首个,去掉冗余的重复导航(不改变语义,只去空转)。
    # 关键:consumed 必须覆盖**全部**原始 record_actions(含被去重丢弃的),否则被丢的那条
    # 会落进 remainder 又被重新拼回去——这正是上一版去重"看似没生效"的根因。
    seen_record_kinds: set[str] = set()
    deduped_records: list[dict] = []
    for item in record_actions:
        kind = str(item.get("action") or "")
        if kind in seen_record_kinds:
            continue
        seen_record_kinds.add(kind)
        deduped_records.append(item)
    consumed = set(map(id, query_inputs + query_clicks + detail_actions + record_actions))
    record_actions = deduped_records
    # "打开第一条记录"与"点击详情"表达同一个"进入记录详情"意图:当已有 open_first_record
    # 时,额外的 click 详情 是对同一目标的重复下发——在已进入的详情页上再找"详情"控件
    # 多半找不到,会把本可 PASS 的只读校验拖成 BLOCKED。故 open_first_record 存在时,
    # 丢弃 click 详情/查看详情/明细(不改变语义,只去重复导航)。
    if any(item.get("action") == "open_first_record" for item in record_actions):
        detail_actions = []
    remainder = [item for item in unique if id(item) not in consumed]
    ordered = query_inputs + [item for item in remainder if item.get("action") not in {"click", "reach"}]
    ordered += query_clicks
    ordered += [item for item in remainder if item.get("action") in {"click", "reach"}]
    ordered += record_actions + detail_actions
    # 同一"到达页面 X"意图可能同时产出 click{text=X} 和 reach{target=X}(上游 intent 解析
    # 与指令推断两路各出一条,文案一致但 dict 不等,前面去重消不掉)。click{text=X} 会先执行,
    # 但页面上并不存在名为"X 列表页"的可点控件 → "no safe semantic path" → stagnation BLOCKED,
    # 还没走到 reach 的到达判定就被判死。二者是同一导航目标,reach 才带网关/退伍/observe 逻辑。
    # 故当存在 reach{target=X} 时,丢弃同文案的裸 click{text=X}(不改变语义,只去空转)。
    reach_targets = {
        str(item.get("target") or "").strip()
        for item in ordered
        if item.get("action") == "reach" and str(item.get("target") or "").strip()
    }
    if reach_targets:
        ordered = [
            item for item in ordered
            if not (item.get("action") == "click"
                    and str(item.get("text") or "").strip() in reach_targets)
        ]
    # 页签切换已由 switch_tabs(带 labels)精确完成,针对同一页签名的裸 click 是冗余动作:
    # 短标签(如"全部")交给模糊匹配会误命中巨型导航块("首页…")而点错/失败,把本已切换
    # 成功(URL 变 tab=all)的用例拖成 FAILED。故存在 switch_tabs 时,丢掉与其标签同名
    # (含"到X"口语前缀)的裸 click。只去冗余导航,不改变语义,不碰业务判定。
    tab_labels: set[str] = set()
    for item in ordered:
        if item.get("action") == "switch_tabs":
            for label in item.get("labels") or []:
                text = str(label).strip()
                if text:
                    tab_labels.add(text)
                    tab_labels.add(f"到{text}")
    if tab_labels:
        ordered = [
            item for item in ordered
            if not (item.get("action") == "click"
                    and str(item.get("text") or "").strip() in tab_labels)
            # "切换到「已完成」页签"会同时产出 switch_tabs 和 reach{已完成}:
            # 页签名不是页面导航目标,reach 指向不存在的"已完成页面"会直接 BLOCKED。
            and not (item.get("action") == "reach"
                     and str(item.get("target") or "").strip() in tab_labels)
        ]
    # 弹框类用例的步骤顺序是「点新建 → 弹框内筛选/勾选 → 确定」。通用排序会把
    # 弹框内的查询动作排到前面,在列表页就点"筛选/搜索"而找不到控件。这里把
    # 打开弹框的按钮提到最前,保持用例的真实操作顺序。
    if any(term in str(instruction or "") for term in ("弹框", "弹窗", "弹层", "对话框")):
        openers = [item for item in ordered
                   if item.get("action") == "click"
                   and str(item.get("text") or "").strip() in {"新建", "新增", "创建", "添加", "添加行"}]
        if openers:
            # 页签切换是"进入正确列表"的前置,必须排在打开弹框之前。
            lead = []
            while ordered and ordered[len(lead)].get("action") == "switch_tabs":
                lead.append(ordered[len(lead)])
            rest = [item for item in ordered if id(item) not in {id(open_item) for open_item in openers}]
            rest = [item for item in rest if id(item) not in {id(lead_item) for lead_item in lead}]
            # 弹框里"先勾选/选行、再点确定":select_first_row 必须排在确认按钮之前。
            selects = [item for item in rest if item.get("action") == "select_first_row"]
            if selects:
                rest = [item for item in rest if item.get("action") != "select_first_row"]
                confirm_at = next((index for index, item in enumerate(rest)
                                   if item.get("action") == "click"
                                   and str(item.get("text") or "").strip() in {"确定", "确认", "保存", "提交"}),
                                  len(rest))
                rest[confirm_at:confirm_at] = selects
            ordered = lead + openers + rest
    # 翻页由结构化 go_to_page 完成;同文案的裸 click「下一页」会再翻一页,
    # 把断言页(第2页)翻成第3页。存在 go_to_page 时丢弃翻页类点击。
    if any(item.get("action") == "go_to_page" for item in ordered):
        ordered = [
            item for item in ordered
            if not (item.get("action") == "click"
                    and str(item.get("text") or "").strip() in {"下一页", "上一页", "首页", "末页"})
        ]
    # "新建 → 勾选第一条记录 → 确定" 的列表顺序:选行必须排在确认类点击之前,
    # 否则确定时还没选中任何记录,弹框报"请选择数据"。通用排序把 record_actions
    # 统一缀在点击之后,这里按语义把 select_first_row 前移到第一个确认点击前。
    if any(item.get("action") == "select_first_row" for item in ordered):
        selects = [item for item in ordered if item.get("action") == "select_first_row"]
        ordered = [item for item in ordered if item.get("action") != "select_first_row"]
        confirm_at = next((index for index, item in enumerate(ordered)
                           if item.get("action") == "click"
                           and str(item.get("text") or "").strip() in {"确定", "确认", "保存", "提交"}),
                          len(ordered))
        ordered[confirm_at:confirm_at] = selects
    return ordered


def _natural_language_oracles(instruction: str) -> list[dict]:
    oracles: list[dict] = []
    for match in re.finditer(
        r"(?:字段|状态|结果|文本)?\s*(?:并且?|然后)?\s*(?:确认|验证|检查)?\s*[‘’“\"]?([\u4e00-\u9fffA-Za-z_][\u4e00-\u9fffA-Za-z0-9_-]{1,30})[’‘”\"]?\s*(?:为|是(?!否)|等于|显示为|应为)\s*[‘’“\"]?([^，。；;’‘”\"\n]{1,60})",
        instruction,
    ):
        field, value = match.groups()
        field = field.strip()
        value = value.strip()
        span = match.group(0)
        # 铁律『不假通过』:"是否X""X是否正常"是存活性问句,不是字段断言,抽成
        # field_text_equals 会凭空造出 `字段=否正常` 之类伪断言并在运行时误判。旧实现
        # 靠黑名单(确认/页面/订单/详情)根本挡不住——根因是正则把"是否"里的"是"当等号。
        # 双保险:① 操作符 `是(?!否)` 不吃"是否"的是;② 兜底:匹配跨度含"是否"、字段
        # 以"是否"收尾、或值以"否"开头(被截断残片)一律丢弃。等号两侧必须都是实词才成断言。
        if "是否" in span or field.endswith("是否") or value.startswith("否"):
            continue
        # 状态类谓词(只读/不可编辑/禁用/可用等)是"控件状态"断言,已由专门的
        # readonly / enabled oracle 承接,不该再抽成 field_text_equals——"详情页为只读"
        # 被误抽成『字段=详情页, 期望=只读』后运行时取不到该"字段值",只会常驻 INCONCLUSIVE
        # 拖累整体判定。此类值一律跳过(对应的只读/可编辑断言在别处已生成)。
        state_values = ("只读", "不可编辑", "无编辑", "可编辑", "禁用", "不可用", "灰显")
        if any(sv in value for sv in state_values):
            continue
        # 字段名若本身是"页/详情页/列表页"等页面指代,也不是业务字段,跳过(避免
        # 把"X页为Y"的页面级描述误当字段等值)。
        if field.endswith("页") or field in {"详情页", "列表页", "首页"}:
            continue
        if field in {"确认", "页面", "订单", "详情"} or not field or not value:
            continue
        # 大写下划线常量(DEPRECATED/REVOKED…)是"值"不是"字段";
        # "X为终态"这类句子会把常量误当字段名,产出的断言永远取不到值。
        if re.fullmatch(r"[A-Z][A-Z0-9_]*", field):
            continue
        # "撤回后状态变为X"/"驳回后状态变为X":字段名前带时间/动作状语,
        # 字段组会吞成"撤回后状态变"。收敛到句尾的业务字段名。
        noun = re.search(r"(状态|名称|金额|数量|类型|编码|单号|编号|结果|结论|方式|人)变?$", field)
        if noun:
            field = noun.group(1)
        value = re.sub(r"[）)]+$", "", value).strip()
        if value in {"终态", "终态，", "终态；"}:
            continue
        if not value:
            continue
        oracles.append({"kind": "field_text_equals", "value": field,
                        "expected": value, "source": span, "fields": []})
    return oracles


def _ui_state_oracles(text: str) -> list[dict]:
    """Compile UI state expectations that the legacy prose parser cannot bind.

    The legacy parser treats "保存、提交" as one visibility target and keeps the
    "输入框" token from "「X」输入框为空".  These four intents need dedicated
    oracle kinds so the assertion is bound to the right control instead of
    matching unrelated page text.
    """
    output: list[dict] = []
    # 空态文案:"页面显示 暂无数据" 的值以"数据"结尾,会被可见性改写器当成
    # 不透明词丢弃;空态是明确可观察的表格状态,单独编译成可见性断言。
    for match in re.finditer(
            r"(?:页面|列表|表格|结果|区域)?\s*(?:显示|展示|出现)?\s*"
            r"(暂无数据|无数据|没有数据|无匹配结果|暂无内容|暂无记录|暂无结果)", text):
        value = match.group(1)
        if not any(item.get("kind") == "visibility" and item.get("value") == value
                   for item in output):
            output.append({"kind": "visibility", "value": value, "expected": True,
                           "source": match.group(0).strip(), "fields": []})
    # 「“保存、提交”显示」:旧解析器遇同一行还有"地址/URL"时会整行 continue,
    # 可见性断言被吞。这里统一把引号内可见目标拆成逐项 visibility。
    for match in re.finditer(r"[“\"]([^”\"\n]{1,40})[”\"]\s*显示", text):
        raw = match.group(1).strip()
        for label in [part.strip() for part in re.split(r"[、，,]", raw) if part.strip()]:
            if label in _OPAQUE_VALUES or len(label) > 24:
                continue
            # "弹框仍然"显示" 是弹框状态(由 dialog_open 承接),不是页面可见文案。
            if re.search(r"弹框|弹窗|对话框|弹层|仍然|依然|已关闭|已打开", label):
                continue
            if not any(item.get("kind") == "visibility" and item.get("value") == label
                       for item in output):
                output.append({"kind": "visibility", "value": label, "expected": True,
                               "source": match.group(0), "fields": []})
    # 页签选中态:"页签「X」为选中态" / "「X」页签默认选中" / "默认展示「X」页签"
    for pattern in (
        r"(?:页签|标签页|选项卡)\s*[「『“\"]([^」』”\"\n]{1,20})[」』”\"]\s*(?:为|是|处于)?\s*(?:默认)?(?:选中|激活|高亮)",
        r"[「『“\"]([^」』”\"\n]{1,20})[」』”\"]\s*(?:页签|标签页|选项卡)\s*(?:为|是|处于)?\s*(?:默认)?(?:选中|激活|高亮)",
        r"默认\s*(?:展示|显示|停留|进入)\s*[「『“\"]([^」』”\"\n]{1,20})[」』”\"]\s*(?:页签|标签页|选项卡)",
    ):
        for match in re.finditer(pattern, text):
            label = match.group(1).strip()
            if label and not any(item.get("value") == label for item in output):
                output.append({"kind": "tab_selected", "value": label, "expected": True,
                               "source": match.group(0), "fields": []})
    # 列表/表格行数下限:"表格至少 1 行" / "列表至少 10 条"
    for match in re.finditer(r"(?:表格|列表|结果|数据)\s*(?:中|里|页)?\s*(?:至少|不少于|>=|≥)\s*(\d+)\s*(?:行|条)", text):
        output.append({"kind": "grid_row_count", "value": int(match.group(1)), "expected": True,
                       "source": match.group(0), "fields": []})
    # 输入框已被清空:"「X」输入框为空"
    for match in re.finditer(
            r"[「『“\"]([^」』”\"\n]{1,24})[」』”\"]\s*(?:输入框|字段|条件)?\s*(?:中|里)?\s*"
            r"(?:内容|值)?\s*(?:为|是|应)?\s*(?:空|为空|空值|已清空|被清空)", text):
        label = match.group(1).strip()
        if label:
            output.append({"kind": "field_value_equals", "value": label, "expected": "",
                           "source": match.group(0), "fields": []})
    # 地址断言:"地址包含 cost/baseline/create?id="
    for match in re.finditer(r"(?:地址|URL|url|链接)\s*(?:包含|含有|中带|中包括|为)\s*([^\s，。；;,]+)", text):
        value = match.group(1).strip("。；;，,）)")
        if value:
            output.append({"kind": "url_contains", "value": value, "expected": True,
                           "source": match.group(0), "fields": []})
    # 弹框开/关:"弹框仍然显示" / "弹框已关闭"
    if re.search(r"(?:弹框|弹窗|对话框|弹层)", text):
        closed = re.search(
            r"(?:弹框|弹窗|对话框|弹层)[^。；;\n]{0,10}?(?:已关闭|已消失|关闭了|不复存在)", text)
        opened = None if closed else re.search(
            r"(?:弹框|弹窗|对话框|弹层)[^。；;\n]{0,12}?(?:仍然|仍|依然|还)?\s*"
            r"(?:显示|可见|存在|打开|未关闭|不关闭|没有关闭)", text)
        matched = closed or opened
        if matched:
            # source 取原文片段:它要能覆盖产生该断言的预期行,否则 _line_resolved
            # 会把同一行又列进 unresolved_expectations,把整条用例拖成 INCONCLUSIVE。
            output.append({"kind": "dialog_open", "value": "dialog",
                           "expected": closed is None,
                           "source": matched.group(0), "fields": []})
    return output


def _normalize_ui_oracles(oracles: list[dict]) -> list[dict]:
    """Drop/repair oracles the legacy parser binds to prose instead of controls."""
    cleaned: list[dict] = []
    for oracle in oracles:
        kind = str(oracle.get("kind") or "")
        value = str(oracle.get("value") or "")
        expected = oracle.get("expected")
        if kind == "visibility" and expected and re.search(
                r"^(?:弹框|弹窗|对话框|弹层)|仍然|依然|已关闭|已打开", value):
            # 弹框状态由 dialog_open 承接;把"弹框仍然"当可见文本会误判 FAIL。
            continue
        if kind == "visibility" and expected and re.search(r"[、，,]", value):
            parts = [part.strip() for part in re.split(r"[、，,]", value) if part.strip()]
            if len(parts) > 1 and all(len(part) <= 24 for part in parts):
                for part in parts:
                    cleaned.append({"kind": "visibility", "value": part, "expected": True,
                                    "source": oracle.get("source") or "", "fields": []})
                continue
        if kind == "validation_message":
            text = value
            for prefix in ("页面提示", "页面", "提示"):
                if text.startswith(prefix):
                    text = text[len(prefix):]
            text = text.strip(" ：:“”\"「」『』")
            if len(text) < 2:
                continue
            # "弹框仍然/仍然显示"是弹框状态,不是校验提示文案。
            if re.search(r"弹框|弹窗|对话框|弹层|仍然|依然", text):
                continue
            oracle = dict(oracle, value=text)
        if kind == "field_text_equals" and value in {"输入框", "字段", "条件"} \
                and str(expected) in {"空", "为空", "空值"}:
            continue
        cleaned.append(oracle)
    return cleaned


def _instruction_goals(instruction: str) -> list[dict]:
    goals: list[dict] = []
    patterns = (
        r"(?:验证|检查|测试|确认)(?:一下|下)?[‘’“\"《》【】]?([^，。；;]{2,40}?)(?:页面|模块|功能|流程)?(?:是否)?(?:正常|可用|正确|成功)(?:[’‘”\"》】]|$|[，。；;])",
        r"(?:帮我|请)?(?:验证|检查|测试)[‘’“\"《》【】]?([^，。；;]{2,40}?)(?:页面|模块|功能|流程)?(?:是否)?(?:正常|可用|正确|成功)?(?:[’‘”\"》】]|$|[，。；;])",
    )
    for pattern in patterns:
        for match in re.finditer(pattern, instruction, re.I):
            target = match.group(1).strip(" ：:，,‘’“”\"《》【】")
            target = re.sub(r"(?:是否|是不是|能否|可以)?(?:正常|可用|正确|成功)$", "", target).strip()
            if not target or "只读" in target or "不可编辑" in target \
                    or any(marker in target for marker in ASSERTION_MARKERS):
                continue
            goal = {"action": "reach", "target": target}
            if goal not in goals:
                goals.append(goal)
    return goals


def _requested_layers(instruction: str) -> list[str]:
    """Identify cross-layer expectations without pretending they were verified."""
    lowered = instruction.lower()
    layers = ["ui"]
    if any(term in lowered for term in ("接口", "api", "请求", "响应", "网络")):
        layers.append("api")
    if any(term in lowered for term in ("数据库", "db", "落库", "数据表", "持久化")):
        layers.append("db")
    if any(term in lowered for term in ("消息", "mq", "事件", "异步")):
        layers.append("event")
    return list(dict.fromkeys(layers))


def _role_matrix(instruction: str, default_role: str) -> list[str]:
    roles = [default_role or "default"]
    matches = re.findall(r"(?:角色|用户|账号|身份)\s*[：:为是]?\s*([\u4e00-\u9fffA-Za-z0-9_-]{2,24})", instruction)
    roles.extend(matches)
    if any(term in instruction for term in ("权限", "无权限", "越权", "审批")):
        roles.extend(["authorized", "unauthorized"])
    return list(dict.fromkeys(roles))


def _data_strategy(instruction: str, request: AgentTestRequest) -> dict:
    write_terms = ("创建", "新增", "保存", "提交", "审批", "发布", "删除", "上传")
    mutating = any(term in instruction for term in write_terms)
    return {
        "mode": "marker_and_cleanup" if mutating else "read_only_existing_data",
        "marker_required": mutating,
        "cleanup_required": mutating,
        "authorized": bool(request.allow_write and request.write_scope.strip()),
        "write_scope_provided": bool(request.write_scope.strip()),
    }


def _quality_thresholds(instruction: str) -> dict[str, float]:
    thresholds: dict[str, float] = {}
    patterns = {
        "load": r"(?:加载|首屏|页面).{0,12}?(?:不超过|小于|低于|<)\s*(\d+(?:\.\d+)?)\s*(?:ms|毫秒|秒)?",
        "dom_content_loaded": r"DOMContentLoaded.{0,12}?(?:不超过|小于|低于|<)\s*(\d+(?:\.\d+)?)",
    }
    for key, pattern in patterns.items():
        match = re.search(pattern, instruction, re.I)
        if match:
            value = float(match.group(1))
            if "秒" in match.group(0) and key == "load":
                value *= 1000
            thresholds[key] = value
    return thresholds


def _layer_oracles(instruction: str) -> list[dict]:
    """Extract safe, evidence-bound API expectations from plain language."""
    lowered = instruction.lower()
    output: list[dict] = []
    db_match = re.search(
        r"(?:表|数据表)\s*([A-Za-z_][A-Za-z0-9_]*)\s*(?:的|字段)?\s*([A-Za-z_][A-Za-z0-9_]*)\s*(?:为|是|等于|=)\s*[‘’“\"]?([^，。；;‘’”\"]+)",
        instruction,
        re.I,
    )
    if db_match and any(term in lowered for term in ("数据库", "落库", "数据表", "db")):
        output.append({
            "kind": "db_scalar",
            "table": db_match.group(1),
            "column": db_match.group(2),
            "value": db_match.group(3).strip(),
            "expected": True,
            "source": db_match.group(0),
            "fields": [],
        })
    # 用例里最可执行的接口预期是「METHOD /path」:直接绑到采集到的 XHR/fetch 事件上。
    # 路径常省略前缀(如 POST cost-estimation/{id}/submit),判定端按后缀匹配。
    request_pairs: list[tuple[str, str]] = []
    for match in re.finditer(
            r"\b(GET|POST|PUT|DELETE|PATCH)\s+(/[^\s，。；;、）（()”“\"]+|[A-Za-z0-9_.-]+/[^\s，。；;、）（()”“\"]+)",
            instruction, re.I):
        method = match.group(1).upper()
        path = match.group(2).rstrip(".,）)")
        if "/" not in path:
            continue
        if (method, path) not in request_pairs:
            request_pairs.append((method, path))
    if not request_pairs and not any(
            term in lowered for term in ("接口", "api", "请求", "响应", "网络")):
        return output
    absence = bool(re.search(
        r"(?:不发起|不触发|不调用|不会发起|不会触发)[^\n。；;]{0,60}?(?:接口|请求|调用)",
        instruction))
    if absence:
        for method, path in request_pairs:
            output.append({
                "kind": "api_absent", "method": method, "path": path,
                "value": "", "expected": True,
                "source": f"no {method} {path} request expected", "fields": [],
            })
        return output
    # "调用成功/请求成功" → 该请求必须出现且为 2xx;只是出现也记录,不虚报成功。
    for method, path in request_pairs:
        clause = re.search(
            rf"{re.escape(method)}\s+{re.escape(path)}[^\n。；;]{{0,40}}?(调用成功|请求成功|返回成功|成功)",
            instruction, re.I)
        output.append({
            "kind": "api_request", "method": method, "path": path,
            "value": "request", "expect_success": bool(clause), "expected": True,
            "source": clause.group(0) if clause else f"observed {method} {path}",
            "fields": [],
        })
    status_match = re.search(r"(?:状态码|status|响应码|返回码)\s*(?:为|是|等于|=)?\s*(\d{3})", instruction, re.I)
    field_match = re.search(
        r"(?:接口|api).{0,30}?(?:字段|返回|响应)\s*[‘’“\"]?([A-Za-z_][A-Za-z0-9_.]*)[’‘”\"]?\s*(?:为|是|等于|=)\s*[‘’“\"]?([^，。；;’‘”\"]+)",
        instruction,
        re.I,
    )
    if field_match:
        output.append({
            "kind": "api_field",
            "path": field_match.group(1),
            "value": field_match.group(2).strip(),
            "expected": True,
            "source": field_match.group(0),
            "fields": [],
        })
    if not status_match:
        # 已经绑到 METHOD /path 的用例不再补弱证据 api_observed;完全没有具体
        # 接口预期时才记录一条"接口层被要求但无断言",供报告如实展示配置缺口。
        if not request_pairs:
            output.append({
                "kind": "api_observed",
                "value": "response",
                "expected": True,
                "source": "API layer requested without a concrete status oracle",
                "fields": [],
            })
        return output
    output.append({
        "kind": "api_status",
        "value": status_match.group(1),
        "expected": True,
        "source": status_match.group(0),
        "fields": [],
    })
    return output


def _clarifications(instruction: str, *, oracles: list[dict], actions: list[dict]) -> list[dict]:
    """Return questions only when the request cannot produce objective evidence."""
    questions: list[dict] = []
    if not actions or all(item.get("action") == "observe" for item in actions):
        if not oracles:
            questions.append({
                "id": "target_or_expected_result",
                "question": "请说明要测试的页面/功能，以及可观察的成功标准。",
                "examples": ["打开订单中心并确认列表可见", "查询订单1001并确认状态为待处理"],
            })
    return questions


def build_agent_plan(request: AgentTestRequest) -> AgentTestPlan:
    errors = validate_request(request)
    if errors:
        raise ValueError("; ".join(item["message"] for item in errors))
    # 用例文件的两栏原文优先:步骤只产出动作,预期只产出断言/未解析。
    # 没有结构化入参时(CLI 自由文本)沿用旧口径,整句拆分。
    structured = bool(str(getattr(request, "steps", "") or "").strip()
                      or str(getattr(request, "expected", "") or "").strip())
    if structured:
        steps = str(request.steps or "").strip()
        expected = str(request.expected or "").strip()
        if not steps:
            steps, _ = _split_instruction(request.instruction)
        if not expected:
            _, expected = _split_instruction(request.instruction)
        # 预期栏也常带 "1. / 2." 编号:编号留在行首会让"2. 页面显示 X"的主语
        # 变成"2. 页面",可见性改写与弹框/页签规则全部失配。先去掉序号再改写。
        expected = strip_step_numbers(expected)
        # 逐行修正「页面显示 A001」的取值方向,否则引号标签解析拿不到 A001。
        expected = normalize_expected_text(expected)
    else:
        steps, expected = _split_instruction(request.instruction)
    action_text = strip_step_numbers(steps) if structured else request.instruction
    oracle_text = strip_step_numbers(expected) if structured else request.instruction
    full_text = request.instruction
    raw_case = RawCase(
        name="NL-UI-" + hashlib.sha256(request.instruction.encode("utf-8")).hexdigest()[:8],
        # 去掉"1. / 2."序号再交给旧解析器:编号本身会被记录/点击正则当成控件名
        # ("open_first_record column=2."),进而编译出点击不存在的"2."。
        steps_text=action_text,
        expected_text=expected,
    )
    intent = build_ui_intent(raw_case, request.url)
    if structured:
        # 结构化用例的动作只认步骤栏的精确解析(_instruction_actions)与结构性动作
        # (页签/翻页/选行)。旧散文解析器对步骤做的 click/open_first_record 推断会把
        # "查看申请信息区域""点击待测算单据的测算"编译成伪控件点击,叠加后拖垮执行。
        intent.actions = [
            item for item in intent.actions
            if item.get("action") in {"switch_tabs", "go_to_page", "select_first_row"}
        ]
    inferred = _instruction_actions(action_text)
    if not inferred:
        inferred = _instruction_goals(action_text)
    inferred = _normalize_agent_actions(inferred, action_text)
    intent.actions = _normalize_agent_actions(intent.actions, action_text)
    # Prefer the agent-specific plan whenever it has a concrete query/value;
    # the legacy UI intake otherwise adds a generic prepare_filter/click pair
    # before the value can be entered.
    if any(item.get("action") in {"search_value", "text", "number"} and item.get("purpose") == "query"
           for item in inferred):
        intent.actions = [item for item in intent.actions if item.get("action") not in {"prepare_filter"}]
    for action in inferred:
        if action not in intent.actions:
            intent.actions.append(action)
    intent.actions = _ensure_detail_navigation(intent.actions, action_text)
    intent.actions = _normalize_execution_order(intent.actions, action_text)
    if not intent.actions:
        intent.actions.append({"action": "observe", "target": "current_page"})
    goals = [item for item in intent.actions if item.get("action") == "reach"]
    existing_oracle_kinds = {
        item.kind if hasattr(item, "kind") else item.get("kind") for item in intent.oracles
    }
    # reach 目标是否只是"途经的中转页":若计划随后还要进入记录详情(open_first_record /
    # click 详情),那么到达列表页只是路过,终态会离开列表页。此时**不要**为列表页目标
    # 自动生成 visibility 断言——否则"列表页文字仍可见"会与"已进入详情页"直接冲突,
    # 把本应 PASS 的只读校验拖成 FAIL(stale oracle)。这是修 oracle 绑定,不是放宽判定。
    navigates_deeper = any(
        item.get("action") == "open_first_record"
        or (item.get("action") == "click" and str(item.get("text") or "") in {"详情", "查看详情", "明细"})
        for item in intent.actions
    )
    if goals and not navigates_deeper and not existing_oracle_kinds.intersection({"page_health", "visibility"}):
        target = str(goals[0].get("target") or "").strip()
        if target:
            # reach 目标是**导航落点**,其文字(如"成本测算基线测算列表页")往往是规划器
            # 合成的短语,未必逐字出现在页面上。对它做 exact-text visibility 断言不可靠——
            # 页面真实标题是"成本测算(全球易购)"时就会 false,把成功的页签切换/到达误判 FAIL。
            # 导航到达的可靠可观察标准是 page_health:URL 有效 + 正文非空 + 无错误页。
            # 这不是放宽(错误页/白屏照样 FAIL),是把断言绑到真正稳定的到达信号上。
            intent.oracles.append({
                "kind": "page_health", "value": "page", "expected": True,
                "source": "navigation target should load into a usable page", "fields": [],
            })
    if any(word in full_text for word in ("正常", "可用", "健康", "成功打开", "能打开")):
        # 这条 page_health 由指令里的"正常/可用/健康…"健康语义触发。若某条未解析预期行
        # 正是这类健康措辞(如"列表正常展示、页面可用"),就把该行原文作为 source,使下面的
        # resolved_sources 去重能把它从 unresolved 里剔除——否则"同一句话既生成了可判的
        # page_health 断言、又被判为未解析"会把本可判定的只读校验误拖成 INCONCLUSIVE。
        health_source = "natural-language health expectation"
        for line in intent.unresolved_expectations:
            text = str(line).strip()
            if text and any(word in text for word in ("正常", "可用", "健康", "成功打开", "能打开")):
                health_source = text
                break
        intent.oracles.append({
            "kind": "page_health", "value": "page", "expected": True,
            "source": health_source, "fields": [],
        })
    if re.search(r"详情页|详情页面|进入详情|打开详情|查看详情", full_text):
        intent.oracles.append({
            "kind": "detail_page", "value": "详情", "expected": True,
            "source": "natural-language detail-page expectation", "fields": [],
        })
    intent.oracles.extend(_layer_oracles(oracle_text))
    intent.oracles.extend(_natural_language_oracles(oracle_text))
    # 旧解析器把"保存、提交"当一个可见目标、把"输入框"当字段名;先修正这些
    # 误绑定,再补页签选中/行数下限/输入框清空/地址包含/弹框开合这类专用断言。
    merged_oracles = [item.to_dict() if hasattr(item, "to_dict") else item
                      for item in intent.oracles]
    merged_oracles = _normalize_ui_oracles(merged_oracles)
    merged_oracles.extend(_ui_state_oracles(oracle_text))
    # 导出类预期:列头/列数/行数在原文写清时编成文件断言,写不清就留给 unresolved。
    for line in str(oracle_text or "").splitlines():
        merged_oracles.extend(file_oracles(line))
    intent.oracles = merged_oracles
    requested_layers = _requested_layers(full_text)
    # 编译出了可判的接口/库断言,就必须声明对应层,否则执行端不会评估它们。
    oracle_kinds = {str(item.get("kind") if isinstance(item, dict) else getattr(item, "kind", ""))
                    for item in intent.oracles}
    if oracle_kinds & {"api_request", "api_status", "api_field", "api_absent"}             and "api" not in requested_layers:
        requested_layers.append("api")
    if oracle_kinds & {"db_scalar", "db_row_exists"} and "db" not in requested_layers:
        requested_layers.append("db")
    # 修复自相矛盾:一条预期若已在上面生成了可判断言(page_health / visibility /
    # detail_page / 自然语言断言等,其 source 原样保留了这行文字),就不该再被列为
    # "未解析"而把整轮硬卡在 NEEDS_INPUT。按断言的 source 文本把这些行从 unresolved
    # 里剔除——既不假通过(断言仍要真判),也不因"同一句话又生成断言又判未解析"误拦。
    resolved_sources: set[str] = set()
    for oracle in intent.oracles:
        src = oracle.source if hasattr(oracle, "source") else oracle.get("source")
        if src:
            resolved_sources.add(str(src).strip())
    unresolved = [line for line in intent.unresolved_expectations
                  if not _line_resolved(str(line), resolved_sources)]
    # 一行里只有部分文件预期可判定(如"导出18个字段，行数=查询结果数")时,不能
    # 因为有了一条列数断言就把整行视为已解析:剩余的行数预期必须仍列在未解析里。
    for line in str(oracle_text or "").splitlines():
        missing = unparsed_file_expectations(line, file_oracles(line))
        if missing and not any(_cmp_text(line) and _cmp_text(line) in _cmp_text(item)
                               for item in unresolved):
            unresolved.append(str(line).strip())
    clarifications = _clarifications(full_text, oracles=intent.oracles, actions=intent.actions)
    data_strategy = _data_strategy(full_text, request)
    # 只有步骤里真的识别到写动作(write_risk)才需要写授权。预期结果里出现
    # "保存/提交"等词(如"校验保存按钮可见")是只读断言,不能因此把只读用例
    # 整轮拦成 NEEDS_INPUT。
    if intent.write_risk and not data_strategy["authorized"]:
        clarifications.append({
            "id": "write_scope",
            "question": "该测试包含写操作。请确认测试数据范围、允许动作和清理/补偿策略，或改为只读验证。",
            "examples": ["允许创建 AUTOTEST 订单并在完成后删除", "只验证页面，不执行提交"],
        })
    return AgentTestPlan(
        plan_id=raw_case.name,
        title=request.instruction[:80],
        url=intent.page_url,
        role=request.role,
        risk_policy=request.risk_policy,
        actions=list(intent.actions),
        oracles=_deduplicate_oracles([
            item.to_dict() if hasattr(item, "to_dict") else item for item in intent.oracles
        ]),
        unresolved_expectations=list(unresolved),
        write_risk=bool(intent.write_risk),
        source_instruction=request.instruction,
        clarifications=clarifications,
        requested_layers=requested_layers,
        scenario_mode="matrix" if any(term in request.instruction for term in ("全部场景", "边界", "异常", "回归", "权限")) else "single",
        role_matrix=_role_matrix(request.instruction, request.role),
        data_strategy=data_strategy,
        quality_thresholds=_quality_thresholds(full_text),
    )
