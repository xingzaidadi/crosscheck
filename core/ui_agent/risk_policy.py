"""Safety policy for autonomous browser actions."""
from __future__ import annotations

from dataclasses import dataclass


WRITE_TERMS = (
    "保存", "提交", "删除", "审批", "驳回", "上传", "导入", "发布", "作废", "撤回",
    "save", "submit", "delete", "approve", "reject", "upload", "import", "publish",
)
READ_INPUT_TERMS = ("搜索", "查询", "筛选", "过滤", "search", "query", "filter")
DESTRUCTIVE_TERMS = ("删除", "作废", "delete", "destroy", "drop")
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


def assess_action(action: dict, *, policy: str, allow_write: bool = False,
                  write_scope: str = "", allow_destructive: bool = False) -> RiskDecision:
    text = " ".join(str(value) for value in action.values()).lower()
    action_name = str(action.get("action") or "").lower()
    method = str(action.get("method") or "").lower()
    # 显式 purpose=query/filter 的输入(搜索框/筛选条件)是读取动作,不是改数据。
    # 只对输入类动作生效,且不豁免 WRITE_TERMS / destructive 判定。
    purpose = str(action.get("purpose") or "").strip().lower()
    declared_read_input = (purpose in {"query", "filter"}
                           and action_name in {"fill", "text", "select"})
    # 输入值是用户要检索的数据,可能恰好含"驳回/删除"等业务词(如需求名称)。
    # 对声明为查询的输入,只看控件标签与动作名判断写语义,不扫描填入的值;
    # 控件本身若叫"驳回原因",仍会命中 WRITE_TERMS / destructive 而被拦下。
    scanned = action
    if declared_read_input:
        scanned = {key: value for key, value in action.items() if key != "value"}
    text = " ".join(str(value) for value in scanned.values()).lower()
    # 输入类动作是否是"读取输入"(搜索框/筛选条件):只看控件自身的标签,不看填入的值——
    # 值里恰好带"查询/搜索"字样(如备注写"查询结果待确认")不能把写字段洗白成只读。
    label_keys = ("label", "name", "placeholder", "title")
    if action_name != "text":
        label_keys += ("text",)
    label_text = " ".join(str(action.get(key) or "") for key in label_keys).lower()
    is_read_input = declared_read_input or (
        any(term in label_text for term in READ_INPUT_TERMS)
        if action_name in {"fill", "text", "select"}
        else any(term in text for term in READ_INPUT_TERMS)
    )
    # 携带 HTTP 方法的动作(action=="api" 或直接给了 method):
    #   - 安全方法只读,放行;其余方法一律视为写。
    method_is_write = bool(method) and method not in SAFE_METHODS
    # 本地文件动作(下载保存 / 编辑本地副本)不触达服务端数据;真正的服务端写入
    # 发生在 upload,仍按写策略拦截。故这里直接放行,避免操作值里的业务词误判。
    if action_name in {"download", "file_edit"}:
        return RiskDecision(True, "local_file", "local file operation")
    is_write = (action_name in {"save", "submit", "delete", "upload"}
                or (action_name in {"fill", "text", "select"} and not is_read_input)
                or method_is_write
                or any(term in text for term in WRITE_TERMS))
    destructive = (action_name == "delete"
                   or method_is_irreversible(method)
                   or any(term in text for term in DESTRUCTIVE_TERMS))
    if destructive:
        # 破坏性动作默认永不放行;只有调用方在写授权之上再显式加上
        # allow_destructive(独立旗标 + 非空 scope)才放行。测试环境里用于
        # 删除用例本身,生产/共享环境不应打开这个旗标。
        if policy == "authorized_write" and allow_write and write_scope.strip() and allow_destructive:
            return RiskDecision(True, "authorized_destructive",
                                "destructive action covered by explicit destructive scope")
        return RiskDecision(False, "destructive", "destructive actions require explicit external approval")
    if not is_write:
        return RiskDecision(True, "read_only", "safe autonomous action")
    if policy == "authorized_write" and allow_write and write_scope.strip():
        return RiskDecision(True, "authorized_write", "write action covered by explicit scope")
    return RiskDecision(False, "write", "write action blocked by the active risk policy")
