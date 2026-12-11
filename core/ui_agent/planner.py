"""Observation-driven planner for safe autonomous UI exploration."""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from core.ui_agent.risk_policy import WRITE_TERMS
from core.ui_agent.semantic import ALIASES, equivalent, normalize
from core.ui_agent.provider import SAFE_PROVIDER_ACTIONS, invoke_planner, normalize_proposal


def _is_pure_alias(name: str) -> bool:
    """名字归一后恰好等于某条通用别名(检索/查询/搜索…),不含额外限定词。"""
    value = normalize(name)
    return bool(value) and any(value == normalize(alias)
                               for group in ALIASES for alias in group)


STOP_WORDS = {
    "点击", "打开", "进入", "切换", "查看", "找到", "选择", "页面", "菜单", "模块", "列表",
    "确认", "验证", "检查", "显示", "详情", "第一条", "一条", "click", "open", "view",
}
NAV_ROLES = {"button", "link", "tab", "menuitem", "treeitem"}
# 可点击导航角色:网关必须落在这些角色上。文本输入框(input/textbox/searchbox/picker/
# combobox 等"要填值"的控件)绝不能当"点一下就导航"的目标——它们被点中只会聚焦,
# 既不翻页也不进详情,过去正是搜索框(role=input,placeholder『请输入成本测算编号』)
# 因共享"成本测算"词被当网关点中 → recover_and_click 找不到可点目标而 BLOCKED。
CLICKABLE_ROLES = NAV_ROLES | {"a", "menu", "option", "row", "cell", "gridcell", "listitem"}
# 纯输入/取值控件角色:显式排除出"可点击导航"候选(它们走 fill/select,不走 click 导航)。
INPUT_ROLES = {"input", "textbox", "searchbox", "combobox", "picker", "mock-input",
               "tag-input-mock", "spinbutton", "slider", "textarea"}


def _is_clickable_nav(control: dict[str, Any]) -> bool:
    """该控件是否可作为"点击即导航"的网关候选。

    判据(保守、只认确定性信号):
      - role/tag 落在 CLICKABLE_ROLES → 可点;
      - role/tag 落在 INPUT_ROLES → 明确不可(输入框点了只聚焦,不导航);
      - 其余未知角色:带 href 视为链接可点,否则一律不认(宁缺毋滥,不猜)。
    这堵的是"搜索框被当导航网关点中"这类假路径,不替系统圆场也不凭空放行。
    """
    role = str(control.get("role") or control.get("tag") or "").lower()
    if role in INPUT_ROLES:
        return False
    if role in CLICKABLE_ROLES:
        return True
    return bool(control.get("href"))

# 确定性网关置信度低于此阈值视为"弱匹配"(只有巧合性词重合,无别名/子串命中,
# 对应 _gateway_for 打分 <~45):此时先问一次可选 provider,它没注册才回退弱网关。
WEAK_GATEWAY_CONFIDENCE = 0.6


def _tokens(value: str) -> list[str]:
    text = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", " ", str(value or "")).strip().lower()
    parts = [part for part in text.split() if part and part not in STOP_WORDS]
    expanded: list[str] = []
    for part in parts:
        expanded.append(part)
        if len(part) >= 4 and re.search(r"[\u4e00-\u9fff]", part):
            expanded.extend(part[index:index + 2] for index in range(len(part) - 1))
    return list(dict.fromkeys(expanded))


def _control_name(control: dict[str, Any]) -> str:
    return str(control.get("text") or control.get("label") or control.get("name") or "").strip()


def _is_dangerous(control: dict[str, Any]) -> bool:
    value = _control_name(control).lower()
    return any(term.lower() in value for term in WRITE_TERMS)


def _compact_control_name(name: str, target: str) -> bool:
    """控件名是否小到可以被当作"目标控件本身",而非包含目标的巨型容器。

    真实按钮/链接名与目标同量级;整页文本块含换行、且远长于目标——这种节点即使
    文本里恰好出现"新建"也不等于"新建按钮"。
    """
    if "\n" in name or "\r" in name:
        return False
    return len(name.strip()) <= max(len(target.strip()) * 3, len(target.strip()) + 8, 24)


def _score_control(control: dict[str, Any], target: str, instruction: str,
                   *, allow_write: bool = False) -> float:
    name = _control_name(control)
    if not name or control.get("disabled"):
        return -1.0
    # 写按钮(新建/提交/保存/删除…)默认不参与自主规划;仅在调用方已拿到写授权、
    # 且目标本身就是该按钮时才允许命中。最终是否真执行仍由 runtime 的
    # risk_policy.assess_action 二次把关,planner 只决定"选哪个控件"。
    dangerous = _is_dangerous(control)
    target_lower = target.lower()
    name_lower = name.lower()
    score = 0.0
    if equivalent(name, target) and (_compact_control_name(name, target)
                                     or normalize(name) == normalize(target)):
        # equivalent 的"包含"关系会让整页容器(文本里恰好出现"新建")也判等价。
        # 只有名称紧凑、或归一后完全相等的控件才是满分控件本身;巨型容器降级
        # 走 token 打分,真实按钮(名短)继续满分。
        score = 100.0
    elif target_lower and name_lower in target_lower:
        score = 70.0
    elif target_lower and target_lower in name_lower and _compact_control_name(name, target):
        score = 70.0
    else:
        target_tokens = set(_tokens(target))
        instruction_tokens = set(_tokens(instruction))
        name_tokens = set(_tokens(name))
        overlap = len(name_tokens & target_tokens)
        context_overlap = len(name_tokens & instruction_tokens)
        role = str(control.get("role") or control.get("tag") or "").lower()
        role_bonus = 4 if role in NAV_ROLES or role in {"a", "button"} else 0
        score = overlap * 20 + context_overlap * 3 + role_bonus
    if dangerous and not allow_write:
        return -1.0
    return score


def action_visible(action: dict[str, Any], observation: dict[str, Any],
                   *, allow_write: bool = False) -> bool:
    kind = str(action.get("action") or "")
    if kind == "reach":
        target = str(action.get("target") or "")
        body = str(observation.get("body_text") or "")
        if target and (target in body or any(
            _score_control(item, target, target, allow_write=allow_write) >= 70
            for item in observation.get("controls") or []
        )):
            return True
        # 已在目标列表页:目标文字含"列表/清单/list/page"等列表语义,且页面已渲染出
        # 数据表格或行记录 → 视为已到达(我们通常直接 goto 列表 URL,无需再点任何控件)。
        # 这堵的是"明明已在列表页、却去点一个同词控件再导航"的空转/误点,
        # 不是放宽判绿:它只决定"该 reach 动作不必再点",后续断言照常独立判定。
        list_terms = ("列表", "清单", "list", "page", "页")
        if target and any(term in target.lower() for term in list_terms) and (
            observation.get("tables") or observation.get("rows")
        ):
            return True
        return False
    if kind in {"observe", "open_first_record", "select_first_row", "prepare_filter"}:
        return kind != "open_first_record" or bool(observation.get("tables") or observation.get("rows"))
    if kind in {"text", "number", "textarea", "select", "search_select", "date"}:
        target = str(action.get("label") or "")
        if not target:
            return True
        return any(
            target in str(field.get("label") or "") or target in str(observation.get("body_text") or "")
            for field in observation.get("fields") or [{}]
        )
    if kind == "search_value":
        return bool(observation.get("fields"))
    if kind == "switch_tabs":
        labels = [str(item) for item in action.get("labels") or []]
        names = {_control_name(item) for item in observation.get("controls") or []}
        return not labels or any(label in names for label in labels)
    target = str(action.get("text") or action.get("label") or action.get("name") or "")
    if not target:
        return True
    return any(_score_control(item, target, target, allow_write=allow_write) >= 70
               for item in observation.get("controls") or [])


def _is_detail_goal(action: dict[str, Any]) -> bool:
    value = " ".join(str(item) for item in action.values())
    return any(term in value for term in ("详情页", "详情页面", "进入详情", "查看详情", "open_first_record"))


def _norm_goal(action: dict[str, Any]) -> str:
    """导航目标的稳定指纹:动词 + 目标文字,用于标记/查"该导航已被语义解析过"。"""
    kind = str(action.get("action") or "")
    target = str(action.get("text") or action.get("label") or action.get("target") or "")
    return f"{kind}:{normalize(target)}"


@dataclass
class PlannerState:
    pending_actions: list[dict[str, Any]]
    attempted_gateways: set[str] = field(default_factory=set)
    completed_actions: list[dict[str, Any]] = field(default_factory=list)
    stagnant_rounds: int = 0
    last_fingerprint: str = ""
    seen_fingerprints: set[str] = field(default_factory=set)
    # 已被"有把握的语义网关"(provider/强确定性)解析过的导航目标指纹:若随后仍找不到
    # 更具体的目标控件而 blocked,说明网关本身就是目的地,该导航目标可退伍(不误判 BLOCKED)。
    resolved_navigations: set[str] = field(default_factory=set)


@dataclass
class PlannerDecision:
    kind: str
    action: dict[str, Any] | None
    reason: str
    confidence: float
    desired_action: dict[str, Any] | None = None
    candidates: list[dict[str, Any]] = field(default_factory=list)
    source: str = ""  # "provider"=可选插件/LLM 解析;空=确定性层

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ObservationPlanner:
    def __init__(self, instruction: str, actions: list[dict[str, Any]], resolver=None,
                 *, allow_write: bool = False):
        self.instruction = instruction
        self.resolver = resolver
        self.allow_write = allow_write
        self.state = PlannerState(pending_actions=[dict(item) for item in actions])

    def update_observation(self, observation: dict[str, Any]) -> None:
        fingerprint = "|".join([
            str(observation.get("url") or ""),
            str(observation.get("body_text") or "")[:1000],
            ",".join(_control_name(item) for item in observation.get("controls") or []),
        ])
        if fingerprint == self.state.last_fingerprint:
            self.state.stagnant_rounds += 1
        else:
            self.state.stagnant_rounds = 0
            self.state.last_fingerprint = fingerprint
        self.state.seen_fingerprints.add(fingerprint)

    def decide(self, observation: dict[str, Any], *, assertions_passed: bool = False) -> PlannerDecision:
        self.update_observation(observation)
        if assertions_passed and not self.state.pending_actions:
            return PlannerDecision("complete", None, "all goals and assertions are satisfied", 1.0)
        if self.state.pending_actions and all(
            str(item.get("action") or "") == "observe" for item in self.state.pending_actions
        ):
            desired = self.state.pending_actions[0]
            return PlannerDecision(
                "verify",
                {"action": "observe", "target": desired.get("target", "current_page")},
                "the requested check only needs the current page observation",
                .95,
                desired_action=desired,
            )
        if self.state.pending_actions:
            desired = self.state.pending_actions[0]
            if desired.get("action") == "reach" and action_visible(
                    desired, observation, allow_write=self.allow_write):
                target = str(desired.get("target") or "")
                # 铁律『不假通过』——审计 #2a:菜单名出现在 body_text ≠ 已到达目标页。
                # 旧逻辑 `target in body_text` 就只发 observe(不点击),把"看见菜单名"误当
                # "已经到了"。到达必须有真导航证据:① 该导航目标此前已被有把握地点击解析过
                # (resolved_navigations,=发生过真实点击/页面转移)且目标现于当前页出现 → 才
                # 发 observe 核验到达;② 否则只要目标对应一个可见的导航控件就点它(真导航)。
                # 既没导航证据、又无可点控件(只是正文里有这串字)→ 不在此短路成"到达",
                # 落到下方网关/provider 语义探索,退伍只在确有导航证据时发生。
                if _norm_goal(desired) in self.state.resolved_navigations \
                        and target in str(observation.get("body_text") or ""):
                    return PlannerDecision("execute", {"action": "observe", "target": target},
                                           "navigation completed; verifying arrival on the target page", .95,
                                           desired_action=desired)
                if any(_score_control(item, target, target) >= 70
                       for item in observation.get("controls") or []):
                    return PlannerDecision("execute", {"action": "click", "text": target},
                                           "requested goal is a visible navigation control", .9,
                                           desired_action=desired)
                # 已在目标列表页:目标含列表语义且页面已渲染数据表格/行 → 直接发 observe
                # 核验"已到达",不再去点任何同词控件(历史上这里会错点搜索框而 BLOCKED)。
                # 这是"已经在页面上了"的到达,不是假通过:后续只读断言仍独立评估。
                list_terms = ("列表", "清单", "list", "page", "页")
                if any(term in target.lower() for term in list_terms) and (
                    observation.get("tables") or observation.get("rows")
                ):
                    return PlannerDecision("execute", {"action": "observe", "target": target},
                                           "already on the target list page; a data table is rendered", .9,
                                           desired_action=desired)
            if desired.get("action") == "search_value" and observation.get("fields"):
                field = next((item for item in observation.get("fields") or []
                              if not item.get("disabled") and not item.get("readonly")), None)
                if field:
                    label = field.get("label") or field.get("name") or ""
                    return PlannerDecision(
                        "execute",
                        {"action": "text", "label": label,
                         "value": desired.get("value"), "purpose": "query"},
                        "using the first editable query field for the requested value", .78,
                        desired_action=desired,
                    )
            if desired.get("action") == "click" and desired.get("optional") \
                    and int(observation.get("dialogs") or 0) > 0 \
                    and str(desired.get("text") or "") in {"查询", "搜索", "筛选", "重置"}:
                # 弹框开着时,背景页面的"查询"点不得:mask 会把弹框关掉,后续选择/确定
                # 全部落空。可选查询本就是场景补全,弹框内没有就不再点。
                return PlannerDecision(
                    "execute", {"action": "observe", "target": "current_page"},
                    "optional background query skipped while a modal is open", .8,
                    desired_action=desired)
            if action_visible(desired, observation, allow_write=self.allow_write) \
                    and desired.get("action") != "reach":
                candidates = self._rank_candidates(desired, observation)
                if desired.get("action") == "click" and str(desired.get("text") or "") in {"详情", "查看详情", "明细"}:
                    return PlannerDecision("execute", desired, "detail navigation control is visible", .95,
                                           desired_action=desired, candidates=candidates)
                resolved_action = self._resolve_click_target(desired, candidates)
                return PlannerDecision("execute", resolved_action,
                                       "desired action is visible in current observation", .95,
                                       desired_action=desired, candidates=candidates)
            # 停滞闸只拦"看不见、只能靠探索"的目标;待办动作本身可见可执行时
            # (如弹框里的"确定")不受前几轮页面签名未变影响,否则会把正常写流程误判 BLOCKED。
            if self.state.stagnant_rounds >= 3:
                return PlannerDecision("blocked", None,
                                       "page state did not change after bounded exploration", 1.0)
            gateway = self._gateway_for(desired, observation)
            # Provider 通电:确定性网关**弱匹配**(只有巧合性词重合、无别名/子串命中)时,
            # 先问一次可选 provider(默认未注册→None→仍走确定性网关)。强匹配不浪费调用。
            # 这样"刁钻措辞"(用例'客户资料'、控件'会员档案',无共享 token)才真能靠 LLM 桥接。
            if not gateway or gateway["confidence"] < WEAK_GATEWAY_CONFIDENCE:
                resolved = self._resolve_with_provider(desired, observation)
                if resolved:
                    return resolved
            if gateway:
                return PlannerDecision(
                    "explore", {"action": "click", "text": gateway["name"], "exploration": True},
                    "target is hidden; opening the best safe semantic gateway", gateway["confidence"],
                    desired_action=desired,
                    candidates=self._rank_candidates(desired, observation),
                )
            if desired.get("action") == "open_first_record":
                fallback = self._instruction_gateway(observation)
                if fallback:
                    return PlannerDecision(
                        "explore", {"action": "click", "text": fallback["name"], "exploration": True},
                        "record container is absent; using the explicit instruction target", fallback["confidence"],
                        desired_action=desired,
                    )
            if observation.get("tables") and self._requests_first_record(desired):
                return PlannerDecision("execute", {"action": "open_first_record"},
                                       "instruction requests a record and a table is available", .85,
                                       desired_action=desired)
            return PlannerDecision("blocked", None, "no safe semantic path to the pending action", .9,
                                   desired_action=desired)
        if assertions_passed:
            return PlannerDecision("complete", None, "assertions are satisfied", 1.0)
        return PlannerDecision("verify", None, "no pending actions; evaluate assertions", 1.0)

    def _resolve_with_provider(self, desired: dict[str, Any], observation: dict[str, Any]) -> PlannerDecision | None:
        if self.resolver is None:
            return None
        try:
            proposal = normalize_proposal(invoke_planner(self.resolver,
                instruction=self.instruction,
                desired_action=dict(desired),
                observation=dict(observation),
                attempted_gateways=sorted(self.state.attempted_gateways),
            ) or {})
        except Exception:
            return None
        action = proposal.get("action") if isinstance(proposal, dict) else None
        if not isinstance(action, dict) or action.get("action") not in SAFE_PROVIDER_ACTIONS:
            return None
        if not self._provider_action_is_safe(action, observation):
            return None
        return PlannerDecision(
            "explore", action,
            str(proposal.get("reason") or "semantic planner selected a safe observable action"),
            float(proposal.get("confidence") or .65), desired_action=desired,
            source="provider",
        )

    def _provider_action_is_safe(self, action: dict[str, Any], observation: dict[str, Any]) -> bool:
        kind = str(action.get("action") or "")
        if action.get("selector") or action.get("xpath") or action.get("javascript"):
            return False
        if kind == "observe":
            return True
        if kind == "open_first_record":
            return bool(observation.get("tables") or observation.get("rows"))
        if kind == "go_to_page":
            target = str(action.get("page") or "")
            return bool(target and any(target in _control_name(item) for item in observation.get("controls") or []))
        if kind == "press":
            return str(action.get("key") or "").lower() in {"enter", "escape", "tab", "arrowdown", "arrowup"}
        if kind in {"text", "number", "textarea", "select", "search_select", "date"}:
            label = str(action.get("label") or "")
            return bool(label and any(
                label in str(field.get("label") or "")
                or label in str(field.get("name") or "")
                for field in observation.get("fields") or []
            ))
        target = str(action.get("text") or action.get("label") or "")
        if not target:
            return False
        visible_names = {_control_name(item) for item in observation.get("controls") or []}
        return any(
            target == name or equivalent(target, name)
            for name in visible_names
        ) and target not in self.state.attempted_gateways

    def mark_success(self, decision: PlannerDecision) -> None:
        if decision.kind == "explore" and decision.action:
            target = str(decision.action.get("text") or decision.action.get("label") or "")
            if target:
                self.state.attempted_gateways.add(target)
            desired = decision.desired_action or {}
            gateway_text = str(decision.action.get("text") or "")
            if desired.get("action") == "open_first_record" and any(
                term in gateway_text for term in ("详情", "记录", "明细", "detail", "record")
            ) and self.state.pending_actions:
                self.state.completed_actions.append(self.state.pending_actions.pop(0))
                return
            # 记下该网关是**有把握的语义解析**(provider 认定 / 强确定性命中),供随后
            # mark_blocked 判定"导航已成功、目标可退伍"。不在这里立即退伍:网关可能只是
            # 中转站,真正的目标控件要到下一页才出现(那时应真点它,而非提前算完成)。
            if desired.get("action") in {"click", "reach"} and (
                decision.source == "provider" or decision.confidence >= WEAK_GATEWAY_CONFIDENCE
            ):
                self.state.resolved_navigations.add(_norm_goal(desired))
            return
        desired = decision.desired_action
        if desired and self.state.pending_actions and desired == self.state.pending_actions[0]:
            self.state.completed_actions.append(self.state.pending_actions.pop(0))

    def mark_blocked(self, decision: PlannerDecision, observation: dict[str, Any]) -> bool:
        """Drop an already-observed no-op and allow the next goal to run.

        A navigation label may already be rendered as a heading while the
        corresponding button is the only executable control.  Treating that
        goal as completed avoids repeatedly blocking on a textual target.
        """
        desired = decision.desired_action or {}
        # 审计 #2a 曾在此处第二次假通过:reach 目标只要字面出现在 body_text 就退伍放行,
        # 把"看见菜单名"误当"已到达"。已删除该正文短路——退伍只认下方"有把握的语义网关
        # 真点开过"(resolved_navigations)这一真导航证据,不凭正文里出现菜单名冒充到达。
        # 该导航目标此前被"有把握的语义网关"(provider/强确定性)解析并点开过,如今却仍
        # 找不到更具体的目标控件而 blocked:说明网关本身就是目的地(用例措辞≠落地页标题,
        # 如用例"客户资料"落在"会员档案"页),导航其实已成功,退伍放行而非误判 BLOCKED。
        if desired.get("action") in {"click", "reach"} \
                and _norm_goal(desired) in self.state.resolved_navigations \
                and self.state.pending_actions and desired == self.state.pending_actions[0]:
            self.state.completed_actions.append(self.state.pending_actions.pop(0))
            return True
        return False

    def _resolve_click_target(self, desired: dict[str, Any],
                              candidates: list[dict[str, Any]]) -> dict[str, Any]:
        """把 click 动作的目标文字改写为实际命中的同义控件名。

        ``action_visible`` 可能因**同义词**(用例"检索"、控件"查询")判定目标可见,
        但原动作仍写着用例原词;若不改写,runtime 会拿原词去点、找不到控件。这里
        在确定性候选里取最高分(且安全)的控件名回填,让同义目标真能点中。非 click
        动作或已精确同名时原样返回。

        改写只允许"纯同义词"桥接:候选名必须本身是别名组的成员(如 检索/查询)。
        带限定词的特定控件(如"全部筛选")不能退化成组内另一个控件("查询")——
        那会点错对象,把"打开筛选抽屉"执行成"再次查询"。原词不在候选里时保留原词,
        由 runtime 的文本定位兜底;真找不到就如实失败,而不是点一个近似控件。
        """
        if str(desired.get("action") or "") != "click":
            return dict(desired)
        original = str(desired.get("text") or "")
        eligible = [item for item in candidates
                    if item.get("score", 0) >= 70
                    and (not item.get("dangerous") or self.allow_write)
                    and not item.get("attempted")]
        if not eligible:
            return dict(desired)
        # 1) 完全同名控件优先,不受同分/最短名影响。
        exact = [item for item in eligible
                 if normalize(item.get("name")) == normalize(original)]
        if exact:
            name = min(exact, key=lambda item: len(str(item.get("name"))))["name"]
        else:
            # 2) 只有原词本身是纯别名成员时才允许桥接到另一个纯别名成员。
            if not _is_pure_alias(original):
                return dict(desired)
            alias_hits = [item for item in eligible
                          if _is_pure_alias(str(item.get("name") or ""))]
            if not alias_hits:
                return dict(desired)
            name = max(alias_hits, key=lambda item: (
                item.get("score", 0), -len(str(item.get("name")))))["name"]
        if name != original:
            action = dict(desired)
            action["text"] = name
            return action
        return dict(desired)

    def _rank_candidates(self, desired: dict[str, Any], observation: dict[str, Any]) -> list[dict[str, Any]]:
        """全量候选控件及其确定性打分(供决策复盘落盘,不影响选择逻辑)。"""
        target = str(desired.get("text") or desired.get("label") or desired.get("name")
                     or desired.get("target") or "")
        ranked: list[dict[str, Any]] = []
        for control in observation.get("controls") or []:
            name = _control_name(control)
            if not name:
                continue
            score = _score_control(control, target, self.instruction,
                                   allow_write=self.allow_write)
            ranked.append({
                "name": name,
                "score": round(float(score), 2),
                "attempted": name in self.state.attempted_gateways,
                "dangerous": _is_dangerous(control),
            })
        ranked.sort(key=lambda item: (item["score"], -len(item["name"])), reverse=True)
        return ranked[:12]

    def _gateway_for(self, desired: dict[str, Any], observation: dict[str, Any]) -> dict[str, Any] | None:
        target = str(desired.get("text") or desired.get("label") or desired.get("name")
                     or desired.get("target") or "")
        ranked: list[tuple[float, str]] = []
        for control in observation.get("controls") or []:
            name = _control_name(control)
            if not name or name in self.state.attempted_gateways:
                continue
            # 网关必须可点击导航:排除搜索框/输入框等"点了只聚焦"的控件,
            # 否则会把 placeholder 当导航目标点中 → BLOCKED(历史真实故障)。
            if not _is_clickable_nav(control):
                continue
            score = _score_control(control, target, self.instruction)
            if score >= 7:
                ranked.append((score, name))
        if not ranked:
            return self._safe_navigation_gateway(observation)
        score, name = max(ranked, key=lambda item: (item[0], -len(item[1])))
        return {"name": name, "confidence": min(.9, .45 + score / 100)}

    def _safe_navigation_gateway(self, observation: dict[str, Any]) -> dict[str, Any] | None:
        """Choose one bounded, non-mutating navigation step when the target is hidden."""
        ranked: list[tuple[float, str]] = []
        for control in observation.get("controls") or []:
            name = _control_name(control)
            role = str(control.get("role") or control.get("tag") or "").lower()
            if not name or name in self.state.attempted_gateways or _is_dangerous(control):
                continue
            if role not in NAV_ROLES and role not in {"a", "button"}:
                continue
            score = 0.0
            if control.get("href"):
                score += 2
            if role in {"link", "button", "tab", "menuitem"}:
                score += 3
            score += min(4, len(set(_tokens(name)) & set(_tokens(self.instruction))))
            if score >= 4:
                ranked.append((score, name))
        if not ranked:
            return None
        score, name = max(ranked, key=lambda item: (item[0], -len(item[1])))
        return {"name": name, "confidence": min(.72, .42 + score / 20)}

    def _instruction_gateway(self, observation: dict[str, Any]) -> dict[str, Any] | None:
        ranked = []
        for control in observation.get("controls") or []:
            name = _control_name(control)
            if not name or name in self.state.attempted_gateways or _is_dangerous(control):
                continue
            if not _is_clickable_nav(control):
                continue
            if name in self.instruction:
                ranked.append((len(name), name))
        if not ranked:
            return None
        _, name = max(ranked)
        return {"name": name, "confidence": .8}

    @staticmethod
    def _requests_first_record(action: dict[str, Any]) -> bool:
        value = " ".join(str(item) for item in action.values())
        return any(term in value for term in ("第一条", "首条", "第一行", "详情"))
