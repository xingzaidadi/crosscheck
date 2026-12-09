from core.ui_agent.recovery import recover_and_click
from core.ui_agent.risk_policy import assess_action, assess_reversible_edit
from core.ui_agent.verifier import enrich_oracles
from core.ui_agent.planner import ObservationPlanner
from core.agent_test_intake import AgentTestRequest, build_agent_plan
from core.ui_agent.runtime import AgentRuntime


class Locator:
    def __init__(self, count=0, fail=False):
        self._count = count
        self._fail = fail
        self.first = self

    def count(self):
        return self._count

    def filter(self, **kwargs):
        # 对齐 Playwright:filter 只收窄集合,假页面上保持原有计数语义
        return self

    def scroll_into_view_if_needed(self, **kwargs):
        return None

    def click(self, **kwargs):
        if self._fail:
            raise RuntimeError("covered")


class Page:
    def __init__(self):
        self.calls = 0

    def get_by_role(self, *args, **kwargs):
        self.calls += 1
        return Locator(1, fail=self.calls == 1)

    def get_by_text(self, *args, **kwargs):
        return Locator(1)

    def locator(self, *args, **kwargs):
        return Locator(0)


def test_recovery_switches_locator_strategy_after_failure():
    result = recover_and_click(Page(), "订单管理")
    assert result["ok"] is True
    assert len(result["events"]) >= 2


def test_risk_policy_blocks_write_and_destructive_actions():
    assert assess_action({"action": "click", "text": "查询"}, policy="read_only").allowed
    assert assess_action({"action": "select", "label": "状态筛选", "value": "处理中"}, policy="read_only").allowed
    assert not assess_action({"action": "fill", "label": "备注", "value": "changed"}, policy="read_only").allowed
    assert not assess_action({"action": "click", "text": "提交"}, policy="read_only").allowed
    destructive = {"action": "click", "text": "删除"}
    assert not assess_action(destructive, policy="read_only").allowed
    decision = assess_action(destructive, policy="authorized_write",
                             allow_write=True, write_scope="测试订单")
    assert decision.allowed and decision.level == "authorized_write"


def test_risk_policy_blocks_http_delete_without_keyword():
    # 这正是放过误删 472 的那条缝:spec 驱动的 DELETE 不含"删除"二字,
    # 以前靠 text 关键词判 destructive 完全漏掉 —— 现在按 HTTP 方法也必须硬拦。
    action = {"action": "api", "method": "DELETE", "url": "/sourcing/api/cost-estimation/472"}
    # 即使给到最宽松的授权写策略,DELETE 仍不可逾越。
    decision = assess_action(action, policy="authorized_write", allow_write=True, write_scope="任意")
    assert decision.level == "destructive" and not decision.allowed


def test_risk_policy_allows_safe_http_get():
    # 只读方法不受影响,不能误伤查询链。
    action = {"action": "api", "method": "GET", "url": "/sourcing/api/cost-estimation/471"}
    assert assess_action(action, policy="read_only").allowed


def test_risk_policy_http_post_put_still_gated_as_write():
    # 非破坏但仍是写的方法(POST/PUT)在 read_only 下应被拦为 write,
    # 在 authorized_write + scope 下放行 —— 与破坏性 DELETE 区分开。
    post = {"action": "api", "method": "POST", "url": "/x/save"}
    assert not assess_action(post, policy="read_only").allowed
    ok = assess_action(post, policy="authorized_write", allow_write=True, write_scope="测试")
    assert ok.allowed and ok.level == "authorized_write"


def test_reversible_edit_guard_blocks_unrestorable_original():
    # 这是误删 472 根因链的前半段:原值为空 + 字段必填 → 改后无法还原 → 不可逆写,必须拒绝。
    assert not assess_reversible_edit("", required=True).reversible
    assert not assess_reversible_edit("   ", required=True).reversible
    assert not assess_reversible_edit(None, required=True).reversible


def test_reversible_edit_guard_allows_saveable_original():
    # 原值非空(如 471 的 '111')→ 可还原 → 可逆写安全。
    assert assess_reversible_edit("111", required=True).reversible
    # 字段可空时,空原值也可还原(置空即还原),放行。
    assert assess_reversible_edit("", required=False).reversible


def test_semantic_readonly_assertion_is_generated():
    result = enrich_oracles([], "打开详情并确认页面只读")
    assert result[0]["kind"] == "readonly"


def test_observation_planner_replans_through_safe_gateway():
    planner = ObservationPlanner("打开订单详情", [{"action": "click", "text": "订单详情"}])
    first = planner.decide({"body_text": "订单管理", "controls": [
        {"tag": "button", "text": "订单管理", "role": "", "disabled": False}
    ]})
    assert first.kind == "explore"
    assert first.action["text"] == "订单管理"
    planner.mark_success(first)
    second = planner.decide({"body_text": "订单详情", "controls": [
        {"tag": "button", "text": "订单详情", "role": "", "disabled": False}
    ]})
    assert second.kind == "execute"
    assert second.action["text"] == "订单详情"


def test_observation_planner_reaches_high_level_goal_through_visible_gateway():
    planner = ObservationPlanner("测试订单中心", [{"action": "reach", "target": "订单中心"}])
    decision = planner.decide({"body_text": "工作台", "controls": [
        {"tag": "button", "text": "订单中心", "role": "button", "disabled": False}
    ]})
    assert decision.kind == "execute"
    assert decision.action == {"action": "click", "text": "订单中心"}


def test_observation_planner_fills_query_value_before_query_click():
    planner = ObservationPlanner(
        "查询订单1001",
        [{"action": "search_value", "value": "1001", "purpose": "query"},
         {"action": "click", "text": "查询"}],
    )
    decision = planner.decide({"body_text": "订单列表 查询", "fields": [
        {"label": "订单号", "name": "", "disabled": False, "readonly": False}
    ], "controls": [{"text": "查询", "tag": "button", "disabled": False}]})
    assert decision.action == {"action": "text", "label": "订单号", "value": "1001", "purpose": "query"}


def test_blocked_runtime_still_captures_final_quality_evidence(tmp_path):
    html = tmp_path / "blocked.html"
    html.write_text("<button>订单中心</button><h1>工作台</h1>", encoding="utf-8")
    plan = build_agent_plan(AgentTestRequest(
        url=html.as_uri(), instruction="打开第一条订单记录并确认详情页只读"
    ))
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        result = AgentRuntime(max_steps=3).run(page, plan, tmp_path / "evidence")
        browser.close()
    assert result.status in {"BLOCKED", "FAILED"}
    assert result.observations
    assert result.accessibility
    assert result.quality
    assert (tmp_path / "evidence" / "after.png").is_file()


# ── 筛选输入 lookahead:输入后紧跟查询/重置 = 只读交互 ─────────────────
def test_filter_input_followed_by_query_is_read_only():
    action = {"action": "text", "label": "成本测算编号", "value": "CREQ2026120800010"}
    decision = assess_action(
        action, policy="read_only",
        following_actions=[{"action": "click", "text": "查询"}])
    assert decision.allowed and decision.level == "read_only", decision


def test_filter_input_followed_by_reset_is_read_only():
    action = {"action": "fill", "label": "采购品类", "value": "IT服务"}
    decision = assess_action(
        action, policy="read_only",
        following_actions=[{"action": "click", "text": "重置"}])
    assert decision.allowed, decision


def test_consecutive_filter_inputs_then_query_is_read_only():
    action = {"action": "text", "label": "名称", "value": "x"}
    decision = assess_action(
        action, policy="read_only",
        following_actions=[{"action": "select", "label": "状态", "value": "草稿"},
                           {"action": "click", "text": "搜索"}])
    assert decision.allowed, decision


def test_filter_input_then_submit_is_still_write():
    action = {"action": "fill", "label": "名称", "value": "x"}
    decision = assess_action(
        action, policy="read_only",
        following_actions=[{"action": "click", "text": "保存"}])
    assert not decision.allowed and decision.level == "write", decision


def test_filter_input_without_following_action_is_still_write():
    action = {"action": "fill", "label": "名称", "value": "x"}
    decision = assess_action(action, policy="read_only")
    assert not decision.allowed, decision


def test_filter_input_before_query_then_save_still_allows_input_only():
    """输入→查询→保存:输入本身是筛选;保存动作会在自己的 gate 上被拦。"""
    action = {"action": "fill", "label": "名称", "value": "x"}
    decision = assess_action(
        action, policy="read_only",
        following_actions=[{"action": "click", "text": "查询"},
                           {"action": "click", "text": "保存"}])
    assert decision.allowed, decision


def test_submitter_named_filter_input_is_read_only():
    """标签含「提交人」不应被 WRITE_TERMS 误判为写;后面是查询即只读。"""
    action = {"action": "text", "label": "提交人", "value": "张三"}
    decision = assess_action(
        action, policy="read_only",
        following_actions=[{"action": "click", "text": "查询"}])
    assert decision.allowed and decision.level == "read_only", decision


def test_filter_input_followed_by_dialog_confirm_is_still_write():
    action = {"action": "text", "label": "成本测算编号", "value": "CREQ1"}
    decision = assess_action(
        action, policy="read_only",
        following_actions=[{"action": "click", "text": "确定"}])
    assert not decision.allowed, decision


# ── 写判定按动作/目标语义,不再扫整句 ──────────────────────────────
def test_open_new_risk_page_click_is_read_only():
    """「打开新建风险评估页面」是导航,不是写。"""
    assert assess_action({"action": "click", "text": "打开新建风险评估页面"},
                         policy="read_only").allowed


def test_view_submission_history_is_read_only():
    """「查看提交记录」里的"提交"是记录名,不是写动作。"""
    decision = assess_action({"action": "click", "text": "查看提交记录"}, policy="read_only")
    assert decision.allowed and decision.level == "read_only", decision


def test_new_risk_button_is_still_gated_as_write():
    decision = assess_action({"action": "click", "text": "新建风险评估"}, policy="read_only")
    assert not decision.allowed and decision.level == "write", decision
    allowed = assess_action({"action": "click", "text": "新建风险评估"},
                            policy="authorized_write", allow_write=True, write_scope="测试环境")
    assert allowed.allowed and allowed.level == "authorized_write"


def test_view_and_submit_is_still_write():
    decision = assess_action({"action": "click", "text": "查看并提交"}, policy="read_only")
    assert not decision.allowed and decision.level == "write", decision


def test_dialog_cancel_is_read_only_but_confirm_is_write():
    assert assess_action({"action": "dialog_click", "name": "取消"}, policy="read_only").allowed
    assert not assess_action({"action": "dialog_click", "name": "确定"},
                             policy="read_only").allowed
