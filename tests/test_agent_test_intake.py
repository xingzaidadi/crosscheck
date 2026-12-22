import re

from core.agent_test_intake import AgentTestRequest, build_agent_plan, validate_request


def test_natural_language_request_builds_executable_plan():
    request = AgentTestRequest(
        url="https://example.test/orders",
        instruction="点击订单管理；打开处理中；确认详情页只读",
    )
    plan = build_agent_plan(request)
    assert plan.actions
    assert any(item["action"] == "click" for item in plan.actions)
    assert plan.source_instruction == request.instruction


def test_agent_request_does_not_require_case_file_or_suite():
    request = AgentTestRequest(url="https://example.test", instruction="检查页面显示首页")
    assert validate_request(request) == []


def test_write_scope_is_required_when_write_is_authorized():
    request = AgentTestRequest(url="https://example.test", instruction="提交订单",
                               risk_policy="authorized_write", allow_write=True,
                               write_scope="")
    assert validate_request(request)[0]["field"] == "write_scope"


def test_instruction_infers_query_and_first_record_actions():
    request = AgentTestRequest(
        url="https://example.test/orders",
        instruction="在客户名称输入框中输入华东并查询；打开第一条记录；确认详情显示",
    )
    plan = build_agent_plan(request)
    assert any(item.get("action") == "text" and item.get("purpose") == "query" for item in plan.actions)
    assert any(item.get("action") == "open_first_record" for item in plan.actions)


def test_high_level_goal_becomes_reachable_page_goal_without_playwright_code():
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test",
        instruction="帮我测试订单中心是否正常",
    ))
    assert {"action": "reach", "target": "订单中心"} in plan.actions


def test_immediate_natural_language_run_does_not_persist_by_default():
    request = AgentTestRequest(url="https://example.test", instruction="检查首页")
    assert request.persist_regression is False


def test_generic_health_request_becomes_observable_plan():
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test/orders",
        instruction="帮我测试订单中心是否正常",
    ))
    assert {"action": "reach", "target": "订单中心"} in plan.actions
    assert any(item["kind"] == "page_health" for item in plan.oracles)
    assert plan.clarifications == []


def test_ambiguous_request_returns_structured_clarification():
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test/orders",
        instruction="帮我看看这个系统",
    ))
    assert plan.clarifications
    assert plan.clarifications[0]["id"] == "target_or_expected_result"


def test_cross_layer_request_declares_unverified_layers():
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test/orders",
        instruction="查询订单1001，确认页面正常，并核对接口和数据库落库",
    ))
    assert plan.requested_layers == ["ui", "api", "db"]


def test_api_status_oracle_is_extracted_from_natural_language():
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test/orders",
        instruction="查询订单1001，确认接口状态码为200",
    ))
    assert plan.requested_layers == ["ui", "api"]
    assert any(item["kind"] == "api_status" and item["value"] == "200" for item in plan.oracles)


def test_http_request_line_becomes_api_request_oracle():
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test/orders",
        instruction="打开列表，确认 POST /sourcing/api/cost-estimation/page 请求参数正确",
    ))
    oracle = next(item for item in plan.oracles if item["kind"] == "api_request")
    assert oracle["method"] == "POST"
    assert oracle["path"] == "/sourcing/api/cost-estimation/page"
    assert oracle["expect_success"] is False


def test_suffix_http_path_is_kept_and_success_requires_2xx():
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test/orders",
        instruction="点击提交，确认 POST cost-estimation/{id}/submit 调用成功",
    ))
    oracle = next(item for item in plan.oracles if item["kind"] == "api_request")
    assert oracle["path"] == "cost-estimation/{id}/submit"
    assert oracle["expect_success"] is True


def test_no_request_line_with_endpoint_becomes_api_absent():
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test/orders",
        instruction="未勾选记录点击确定，确认不发起 POST /sourcing/api/cost-estimation/create 请求",
    ))
    oracle = next(item for item in plan.oracles if item["kind"] == "api_absent")
    assert oracle["method"] == "POST"
    assert oracle["path"] == "/sourcing/api/cost-estimation/create"


def test_db_scalar_oracle_is_extracted_from_natural_language():
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test/orders",
        instruction="提交订单后核对数据库表 orders 的 status 为 PAID",
    ))
    oracle = next(item for item in plan.oracles if item["kind"] == "db_scalar")
    assert oracle["table"] == "orders"
    assert oracle["column"] == "status"
    assert oracle["value"] == "PAID"


def test_quality_threshold_is_extracted():
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test/orders",
        instruction="打开订单列表，确认页面加载不超过2秒",
    ))
    assert plan.quality_thresholds["load"] == 2000


def test_navigation_sentence_is_not_misclassified_as_record_open():
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test/orders",
        instruction="打开订单中心，确认订单列表显示，并确认详情页只读",
    ))
    # "打开订单中心" 是导航到页面,不是打开第一条记录。导航可表达为 reach{target} 或
    # click{text};二者同指"到达订单中心",规划器去重后只保留带网关/退伍逻辑的 reach,
    # 不再同时产出裸 click{text=订单中心}(否则先执行的 click 找不到同名控件会假 BLOCKED)。
    assert any(
        (item.get("action") == "reach" and item.get("target") == "订单中心")
        or (item.get("action") == "click" and item.get("text") == "订单中心")
        for item in plan.actions
    )
    # 关键红线:导航句绝不能被误判成"打开第一条记录"。
    assert not any(item.get("action") == "open_first_record" for item in plan.actions)
    # 且不再同时存在同名的裸 click(去重后的单一导航动作)。
    assert not (
        any(item.get("action") == "reach" and item.get("target") == "订单中心" for item in plan.actions)
        and any(item.get("action") == "click" and item.get("text") == "订单中心" for item in plan.actions)
    )


def test_explicit_first_record_sentence_keeps_record_action():
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test/orders",
        instruction="打开订单列表的第一条记录，确认详情页只读",
    ))
    assert any(item.get("action") == "open_first_record" for item in plan.actions)


def test_detail_page_expectation_requires_detail_navigation_action():
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test/orders",
        instruction="打开订单中心，确认订单列表显示，并确认详情页只读",
    ))
    assert {"action": "click", "text": "详情"} in plan.actions
    assert any(item["kind"] == "detail_page" for item in plan.oracles)


def test_query_value_precedes_query_button_and_status_is_assertable():
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test/orders",
        instruction="查询订单1001，并确认状态为待处理",
    ))
    query_input = next(index for index, item in enumerate(plan.actions) if item.get("action") == "search_value")
    query_button = next(index for index, item in enumerate(plan.actions)
                        if item.get("action") == "click" and item.get("text") == "查询")
    assert query_input < query_button
    assert any(item["kind"] == "field_text_equals" and item["value"] == "状态"
               for item in plan.oracles)


def test_structured_steps_and_expected_do_not_cross_parse():
    """预期结果里的文字不能被当成操作(勾选/点击)。

    用例文件天然分两栏:步骤描述 + 预期结果。合并成一句散文再切分时,
    只有第一条预期带"确认"标记,后续条目会被误判为动作。结构化入参应
    保证 action 只来自 steps,oracle/未解析只来自 expected。
    """
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test/orders",
        instruction="进入订单列表并切换页签",
        steps="1. 进入订单列表\n2. 切换到全部页签",
        expected="1. 页签切换成功\n2. 切换页签保留筛选条件\n3. 勾选状态清空",
    ))
    assert not any(item.get("action") == "check" for item in plan.actions), plan.actions
    texts = [str(item.get("text") or item.get("label") or "") for item in plan.actions]
    assert not any("筛选条件" in text for text in texts), plan.actions
    # "勾选状态清空"是可判的选中行数断言,既不能被当成 check 动作,
    # 也不该因为没解析而把用例拖成 INCONCLUSIVE。
    assert any(item.get("kind") == "selected_row_count"
               and "勾选状态清空" in str(item.get("source") or "")
               for item in plan.oracles), plan.oracles


def test_structured_expected_only_feeds_oracles():
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test/orders",
        instruction="打开订单列表",
        steps="打开订单列表",
        expected="页面显示 A001",
    ))
    assert any(item.get("kind") == "visibility" and item.get("value") == "A001"
               for item in plan.oracles), plan.oracles
    assert not any(item.get("action") == "click" and "A001" in str(item.get("text") or "")
                   for item in plan.actions), plan.actions


# ── 散文控件名:真正的标签在引号里,场景描述不是动作 ──────────────────


def test_quoted_control_after_possessive_keeps_the_quoted_label():
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test/orders",
        instruction="从列表页点击待测算单据的「测算」进入",
        steps="从列表页点击待测算单据的「测算」进入",
        expected="进入测算编辑页",
    ))
    clicks = [item.get("text") for item in plan.actions if item.get("action") == "click"]
    assert "测算" in clicks, plan.actions
    assert "待测算单据的" not in clicks, plan.actions


def test_view_region_is_not_compiled_as_a_click():
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test/orders",
        instruction="从列表页点击待测算单据的「测算」进入；查看「申请信息」区域",
        steps="从列表页点击待测算单据的「测算」进入\n查看「申请信息」区域",
        expected="展示申请信息",
    ))
    clicks = [item.get("text") for item in plan.actions if item.get("action") == "click"]
    assert "查看" not in clicks and "申请信息" not in clicks, plan.actions


def test_numbered_steps_do_not_become_control_targets():
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test/orders",
        instruction="打开订单列表",
        steps="1. 打开订单列表\n2. 查看申请信息",
        expected="显示订单列表",
    ))
    for item in plan.actions:
        if item.get("action") == "click":
            assert not re.fullmatch(r"[\d.、,，)）\s]+", str(item.get("text") or "")), plan.actions


def test_scenario_prose_is_not_compiled_into_text_actions():
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test/orders",
        instruction="名称留空，点击提交；名称只输入空格，点击提交；名称正常填写后，点击提交",
        steps="名称留空，点击提交\n名称只输入空格，点击提交\n名称正常填写后，点击提交",
        expected="提示请输入名称",
    ))
    text_actions = [(item.get("label"), item.get("value")) for item in plan.actions
                    if item.get("action") == "text"]
    assert ("名称", " ") in text_actions, plan.actions
    assert not any(label == "名称只" or value == "后" for label, value in text_actions), plan.actions


def test_negated_check_scenario_does_not_select_a_row():
    """"不勾选任何模板"是要验空选被拦,不能编译成先勾一行再提交。"""
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test/orders",
        instruction="不勾选任何模板，点击确定；确认提示请先选择数据",
        steps="不勾选任何模板\n点击「确定」",
        expected="提示请先选择数据",
    ))
    assert not any(item.get("action") in {"check", "uncheck", "select_first_row"}
                   for item in plan.actions), plan.actions
    assert any(item.get("action") == "click" and item.get("text") == "确定"
               for item in plan.actions), plan.actions


def test_negated_click_is_not_compiled_as_action():
    """"未点击保存"是场景描述,只有"点击「返回」"该被执行。"""
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test/orders",
        instruction="修改申请信息（但未点击保存）；点击返回",
        steps="修改申请信息（但未点击保存）\n点击「返回」按钮",
        expected="提示申请信息尚未保存",
    ))
    clicks = [item.get("text") for item in plan.actions if item.get("action") == "click"]
    assert "返回" in clicks, plan.actions
    assert not any(str(text).endswith("）") or "保存" in str(text) for text in clicks), plan.actions


def test_nav_verb_at_line_end_does_not_swallow_next_line():
    """行尾"进入"不能跨行把下一行的"查看"吞成导航目标。"""
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test/orders",
        instruction="从列表页点击待测算单据的「测算」进入；查看「申请信息」区域",
        steps="从列表页点击待测算单据的「测算」进入\n查看「申请信息」区域",
        expected="展示申请信息",
    ))
    assert not any(item.get("action") == "reach" and "查看" in str(item.get("target") or "")
                   for item in plan.actions), plan.actions


def test_implicit_query_click_is_optional():
    """场景里"输入名称搜索"补出的查询点击必须可选,点不到不阻断选择/确定。"""
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test/orders",
        instruction="点击新建；输入报价模板名称搜索；勾选一个模板；点击确定",
        steps="点击「新建」按钮\n输入报价模板名称搜索\n勾选一个报价模板\n点击「确定」",
        expected="创建成功",
    ))
    query = next(item for item in plan.actions
                 if item.get("action") == "click" and item.get("text") == "查询")
    assert query.get("optional") is True, plan.actions


def test_field_equals_value_is_compiled_to_text_action():
    """边界值步骤"设置境内里程=1001"必须变成可填值动作,否则整条用例只剩 observe。"""
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test/orders",
        instruction="设置境内里程=999；设置境内里程=1000；设置境内里程=1001",
        steps="设置境内里程=999 → 查看司机数量\n设置境内里程=1000 → 查看司机数量\n设置境内里程=1001 → 查看司机数量",
        expected="里程=1001 → 司机数量=2",
    ))
    fills = [(item.get("label"), item.get("value")) for item in plan.actions
             if item.get("action") == "text"]
    assert ("境内里程", "999") in fills and ("境内里程", "1001") in fills, plan.actions
    assert not plan.clarifications, plan.clarifications


def test_uppercase_constant_is_not_treated_as_field_name():
    """“DEPRECATED为终态”里的常量是值,不能编译成字段断言。"""
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test/orders",
        instruction="废弃测算单",
        steps="废弃测算单",
        expected="状态变为 DEPRECATED（DEPRECATED为终态）",
    ))
    fields = [item.get("value") for item in plan.oracles
              if item.get("kind") == "field_text_equals"]
    assert "DEPRECATED" not in fields, plan.oracles


def test_adverbial_prefix_before_status_is_trimmed():
    """“撤回后状态变为REVOKED”应断言字段“状态”,不是“撤回后状态变”。"""
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test/orders",
        instruction="撤回测算单",
        steps="撤回测算单",
        expected="撤回后状态变为 REVOKED",
    ))
    oracle = next((item for item in plan.oracles
                   if item.get("kind") == "field_text_equals"
                   and item.get("expected") == "REVOKED"), None)
    assert oracle is not None, plan.oracles
    assert oracle["value"] == "状态", plan.oracles


def test_dialog_closed_line_is_resolved_by_its_dialog_oracle():
    """弹框开合断言的 source 必须覆盖原预期行,否则同一行又被列入 unresolved。"""
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test/systems",
        instruction="点击「新增系统」；点击「取消」",
        steps="点击「新增系统」\n点击「取消」",
        expected="弹窗已关闭",
    ))
    dialog = [item for item in plan.oracles if item.get("kind") == "dialog_open"]
    assert dialog and dialog[0]["expected"] is False, plan.oracles
    assert plan.unresolved_expectations == [], plan.unresolved_expectations


def test_dialog_still_open_line_is_resolved_by_its_dialog_oracle():
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test/systems",
        instruction="点击「新增系统」",
        steps="点击「新增系统」",
        expected="弹窗显示",
    ))
    dialog = [item for item in plan.oracles if item.get("kind") == "dialog_open"]
    assert dialog and dialog[0]["expected"] is True, plan.oracles
    assert plan.unresolved_expectations == [], plan.unresolved_expectations
