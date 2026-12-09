"""Safety policy for autonomous browser actions."""
from __future__ import annotations

from dataclasses import dataclass


WRITE_TERMS = (
    "保存", "提交", "删除", "审批", "驳回", "上传", "导入", "发布", "作废", "撤回",
    "save", "submit", "delete", "approve", "reject", "upload", "import", "publish",
)
READ_INPUT_TERMS = ("搜索", "查询", "筛选", "过滤", "search", "query", "filter")
# 筛选输入后紧跟的"只读触发器":查询/搜索/重置都不落业务数据。
READ_TRIGGER_TERMS = READ_INPUT_TERMS + ("重置", "清除", "reset", "clear")
DESTRUCTIVE_TERMS = ("删除", "作废", "delete", "destroy", "drop")
# 行内/弹框点击里明确只读的按钮：查看、履历等不当作写。
READ_CLICK_NAMES = ("查看", "详情", "履历", "查询", "搜索")
# 会改字段值的输入类动作:除显式查询语义外一律按写处理。
INPUT_ACTIONS = {"fill", "text", "select", "search_select", "number",
                 "textarea", "date", "cascader", "grid_cell"}
# lookahead 中允许被跳过、仍属于"同一个筛选区"的输入动作。
FILTER_INPUT_ACTIONS = {"fill", "text", "select", "search_select", "number",
                        "textarea", "date", "cascader", "grid_cell"}
# HTTP 方法里天然不可逆/破坏性的一类:DELETE 直接抹数据,无 text 关键词也必须拦。
# 这正是放过误删的那条缝 —— spec 驱动的 {"method":"DELETE"} 不含"删除"二字,
# 仍要在唯一 gate 里判定为 destructive。
IRREVERSIBLE_METHODS = ("delete",)
# 读安全方法:GET/HEAD/OPTIONS 无副作用,任何策略下都放行。
SAFE_METHODS = ("get", "head", "options")


@dataclass
class RiskDecision:
    allowed: bool
    level: str
    reason: str


def method_is_irreversible(method: str) -> bool:
    """HTTP 方法是否属于不可逆/破坏性(DELETE)。供 HTTP 执行层复用,保持唯一口径。"""
    return str(method or "").strip().lower() in IRREVERSIBLE_METHODS


@dataclass
class ReversibilityDecision:
    reversible: bool
    reason: str


def assess_reversible_edit(original_value, *, required: bool = True) -> ReversibilityDecision:
    """可逆写前置守卫:做"改字段→保存→改回"测试前,先判断原值能否被保存回去。

    自主写测试绝不能让记录卡在无法还原的状态 —— 这正是误删 472 的根因链前半段:
    原值为空、而"名称"是必填,改成测试值后无法再还原为空,回滚不可达,
    才被逼去试破坏性删除。故:当字段必填(required)时,原值为空/纯空白视为不可逆,拒绝写。
    """
    if not required:
        return ReversibilityDecision(True, "字段可空,原值可还原")
    if original_value is None:
        return ReversibilityDecision(False, "原值为 None 且字段必填:保存测试值后无法还原,拒绝可逆写")
    if isinstance(original_value, str) and original_value.strip() == "":
        return ReversibilityDecision(False, "原值为空/纯空白且字段必填:无法还原为空,拒绝可逆写")
    return ReversibilityDecision(True, "原值非空可保存,可逆写安全")


def _filter_input_flow(action: dict, following_actions: list[dict] | None) -> bool:
    """输入动作后面是否直接跟着查询/重置(中间只允许其他筛选输入)。

    只读用例里的「填编号 → 点查询」长期被当成写操作拦掉,逼着所有查询用例开
    --allow-write,把安全边界打穿。语义上:输入框的值只有被提交动作消费才会落库;
    后面紧跟的是查询/搜索/重置,输入就是筛选条件,属于只读交互。
    判定保守:一旦中间出现非输入动作且不是只读触发器(保存/提交/确定…),仍按写处理。
    """
    if str(action.get("action") or "").lower() not in FILTER_INPUT_ACTIONS:
        return False
    for nxt in following_actions or []:
        name = str(nxt.get("action") or "").lower()
        if name in FILTER_INPUT_ACTIONS:
            continue
        if name in {"click", "dialog_click", "row_click"}:
            label = f"{nxt.get('text') or ''} {nxt.get('name') or ''}".lower()
            return any(term in label for term in READ_TRIGGER_TERMS)
        return False
    return False


def assess_action(action: dict, *, policy: str, allow_write: bool = False,
                  write_scope: str = "",
                  following_actions: list[dict] | None = None) -> RiskDecision:
    text = " ".join(str(value) for value in action.values()).lower()
    action_name = str(action.get("action") or "").lower()
    method = str(action.get("method") or "").lower()
    is_read_input = any(term in text for term in READ_INPUT_TERMS)
    filter_flow = _filter_input_flow(action, following_actions)
    click_name = str(action.get("name") or action.get("text") or "")
    read_click = action_name in {"row_click", "dialog_click"} and any(
        term in click_name for term in READ_CLICK_NAMES)
    # 携带 HTTP 方法的动作(action=="api" 或直接给了 method):
    #   - 安全方法只读,放行;其余方法一律视为写。
    method_is_write = bool(method) and method not in SAFE_METHODS
    is_write = (action_name in {"save", "submit", "delete", "upload", "radio"}
                or (action_name in INPUT_ACTIONS and not is_read_input and not filter_flow)
                or (action_name in {"row_click", "dialog_click"} and not read_click)
                or method_is_write
                or (not filter_flow and any(term in text for term in WRITE_TERMS)))
    destructive = (action_name == "delete"
                   or method_is_irreversible(method)
                   or any(term in text for term in DESTRUCTIVE_TERMS))
    authorized = policy == "authorized_write" and allow_write and bool(write_scope.strip())
    if destructive:
        # 删除/作废这类 UI 动作在显式授权测试范围内放行(用户已授权测试环境写操作);
        # HTTP DELETE 仍一律拦截:接口级不可逆操作不交给页面自动化。
        if authorized and not method and action_name != "api":
            return RiskDecision(True, "authorized_write",
                                "destructive UI action covered by explicit scope")
        return RiskDecision(False, "destructive", "destructive actions require explicit external approval")
    if not is_write:
        return RiskDecision(True, "read_only", "safe autonomous action")
    if authorized:
        return RiskDecision(True, "authorized_write", "write action covered by explicit scope")
    return RiskDecision(False, "write", "write action blocked by the active risk policy")
