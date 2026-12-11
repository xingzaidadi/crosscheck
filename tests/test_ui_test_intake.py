from types import SimpleNamespace

from core.ui_test_intake import build_ui_intent, validate_intake


def raw(**values):
    defaults = {"name": "TC1-查询详情", "case_id": "TC1", "preconditions": "",
                "steps_text": "点击“详情”", "expected_text": "显示“订单编号”", "module": "查询"}
    defaults.update(values)
    return SimpleNamespace(**defaults)


def test_builds_actions_and_visibility_oracle_without_user_binding():
    intent = build_ui_intent(raw(), "https://test.example/list")
    assert intent.actions == [{"action": "click", "text": "详情"}]
    assert intent.oracles[0].kind == "visibility"
    assert intent.oracles[0].value == "订单编号"
    assert not intent.unresolved_expectations


def test_unknown_business_expectation_stays_inconclusive():
    intent = build_ui_intent(raw(expected_text="状态映射符合业务规则"), "https://test.example")
    assert intent.oracles == []
    assert intent.unresolved_expectations == ["状态映射符合业务规则"]


def test_write_case_requires_explicit_permission():
    intent = build_ui_intent(raw(steps_text="填写后点击提交"), "https://test.example")
    assert intent.write_risk


def test_expected_write_words_do_not_block_read_only_query_case():
    intent = build_ui_intent(raw(steps_text="进入列表查看详情", expected_text="不展示已删除单据"),
                             "https://test.example")
    assert not intent.write_risk


def test_api_path_in_prose_is_not_treated_as_browser_route():
    intent = build_ui_intent(raw(steps_text="页面查询触发 /demand/api/demand/item/page"),
                             "https://test.example/purchase/demand/management")
    assert intent.page_url == "https://test.example/purchase/demand/management"


def test_compound_tab_action_is_split_into_real_control_candidates():
    intent = build_ui_intent(
        raw(steps_text="切换待处理/执行中/全部页签", expected_text=""),
        "https://test.example/list",
    )
    assert intent.actions == [
        {"action": "switch_tabs", "labels": ["待处理", "执行中", "全部"]},
        {"action": "click", "text": "全部"},
        {"action": "click", "text": "待处理"},
        {"action": "click", "text": "执行中"},
    ]


def test_intent_keeps_original_case_text_for_formal_report():
    intent = build_ui_intent(raw(preconditions="存在订单", module="订单查询"),
                             "https://test.example/list")
    assert intent.source_steps == "点击“详情”"
    assert intent.source_expected == "显示“订单编号”"
    assert intent.source_preconditions == "存在订单"
    assert intent.source_module == "订单查询"


def test_intake_extracts_common_form_actions_and_business_counts():
    intent = build_ui_intent(
        raw(steps_text="填写‘订单号’为‘REQ001’，选择‘状态’为‘待处理’，日期字段‘申请日期’为‘2026-11-18’",
            expected_text="共 2 条，包含‘REQ001’"),
        "https://test.example/list",
    )
    assert {item["action"] for item in intent.actions} >= {"text", "select", "date"}
    assert [item.kind for item in intent.oracles] == ["count", "text_contains"]


def test_structured_detail_action_and_common_business_oracles():
    intent = build_ui_intent(
        raw(steps_text="从列表点击需求单号进入详情",
            expected_text="详情只读无编辑操作\n分页重置到第 1 页\n清空已勾选行\n前端分页默认 10 条"),
        "https://test.example/list",
    )
    assert intent.actions[0] == {"action": "open_first_record", "column": "需求单号"}
    assert [item.kind for item in intent.oracles] == [
        "readonly", "pagination_page", "selected_row_count", "page_size",
    ]
    assert intent.oracles[0].fields == []


def test_detail_action_uses_generic_column_label():
    intent = build_ui_intent(
        raw(steps_text="从列表点击订单编号进入详情", expected_text="显示‘订单编号’"),
        "https://test.example/list",
    )
    assert intent.actions[0] == {"action": "open_first_record", "column": "订单编号"}


def test_intake_extracts_field_value_equality_oracle():
    intent = build_ui_intent(
        raw(expected_text="“订单状态”等于“待处理”"),
        "https://test.example/list",
    )
    assert intent.oracles[0].kind == "field_value_equals"
    assert intent.oracles[0].value == "订单状态"
    assert intent.oracles[0].expected == "待处理"


def test_intake_reports_only_user_facing_missing_information():
    missing = validate_intake(cases="cases.xlsx", base_url="")
    assert missing == [{"field": "url", "message": "请提供有效的测试环境地址（http/https）"}]


# --- 入口 URL 解析回归:WS-144 真实用例 TC01/TC05/TC06 暴露的两个缺陷 ---

BASELINE_ENTRY = "https://migou.test.mioffice.cn/purchase/cost/baseline?tab=waiting"


def test_chinese_quoted_slash_text_is_not_treated_as_route():
    """TC01:「成本/基线测算」里的斜杠是中文文案,不能当页面路由。"""
    intent = build_ui_intent(
        raw(name="TC01-基线测算列表-页签切换",
            steps_text="1. 进入「成本/基线测算」页面\n2. 默认展示「待测算」页签\n3. 依次切换到「已完成」「手工测算」「全部」页签"),
        BASELINE_ENTRY,
    )
    assert intent.page_url == BASELINE_ENTRY


def test_relative_route_inherits_entry_deployment_prefix():
    """TC05:/cost/... 是站内部署前缀 /purchase 下的相对路由,不能落到域名根。"""
    intent = build_ui_intent(
        raw(name="TC05-基线测算列表-无效ID进入详情",
            steps_text="1. 访问 /cost/baseline/detail?id=0"),
        BASELINE_ENTRY,
    )
    assert intent.page_url == "https://migou.test.mioffice.cn/purchase/cost/baseline/detail?id=0"


def test_relative_route_keeps_chinese_query_values():
    """TC06:查询串里的中文筛选值必须完整保留。"""
    intent = build_ui_intent(
        raw(name="TC06-基线测算列表-URL参数恢复筛选",
            steps_text="1. 访问 /cost/baseline?tab=manual&pageNum=2&pageSize=10&estimationName=测试"),
        BASELINE_ENTRY,
    )
    assert intent.page_url == (
        "https://migou.test.mioffice.cn/purchase/cost/baseline"
        "?tab=manual&pageNum=2&pageSize=10&estimationName=测试")


def test_route_already_carrying_deployment_prefix_is_not_double_prefixed():
    intent = build_ui_intent(
        raw(steps_text="访问 /purchase/cost/baseline?tab=manual"),
        BASELINE_ENTRY,
    )
    assert intent.page_url == "https://migou.test.mioffice.cn/purchase/cost/baseline?tab=manual"


def test_absolute_url_in_steps_is_used_verbatim():
    intent = build_ui_intent(
        raw(steps_text="访问 https://other.example/entry?x=1"),
        BASELINE_ENTRY,
    )
    assert intent.page_url == "https://other.example/entry?x=1"


# --- 缺值/不可量测语义:输入没给值应记 NEEDS_INPUT;条件性预期不做无条件断言 ---

def test_input_without_value_is_recorded_as_missing_input():
    intent = build_ui_intent(
        raw(steps_text="在查询条件输入估算名称/成本测算编号，点击查询"), BASELINE_ENTRY)
    assert intent.missing_inputs == ["在查询条件输入估算名称/成本测算编号，点击查询"]


def test_input_with_bound_value_is_not_missing():
    assert build_ui_intent(
        raw(steps_text="填写‘订单号’为‘REQ001’，点击查询"), BASELINE_ENTRY).missing_inputs == []
    assert build_ui_intent(
        raw(steps_text="输入“REQ001”后点击查询"), BASELINE_ENTRY).missing_inputs == []


def test_conditional_expectation_is_not_asserted_unconditionally():
    intent = build_ui_intent(
        raw(expected_text="1. 展示「成本测算ID无效」错误提示\n"
                          "2. 正常ID但因接口错误失败时展示错误信息和「重试」按钮"),
        BASELINE_ENTRY,
    )
    assert [oracle.value for oracle in intent.oracles] == ["成本测算ID无效"]
    assert any("重试" in line for line in intent.unresolved_expectations)


# --- 动作标签来源:页签名/默认态/名词短语不能变成可执行目标(WS-144 TC01/TC02) ---

def test_switch_tabs_labels_only_come_from_switching_clauses():
    """TC01:页签名「成本/基线测算」与默认态「待测算」不是切换目标。"""
    intent = build_ui_intent(
        raw(name="TC01-基线测算列表-页签切换",
            steps_text="1. 进入“成本/基线测算”页面\n"
                       "2. 默认展示“待测算”页签\n"
                       "3. 依次切换到“已完成”“手工测算”“全部”页签"),
        BASELINE_ENTRY,
    )
    tabs = [item for item in intent.actions if item["action"] == "switch_tabs"]
    assert tabs and tabs[0]["labels"] == ["已完成", "手工测算", "全部"]


def test_click_labels_do_not_contain_quote_fragments_or_nouns():
    """TC01/TC02:「到“已完成」是残句;「查询区」是名词,都不是控件。"""
    intent = build_ui_intent(
        raw(steps_text="在查询区输入成本测算编号\n依次切换到“已完成”“手工测算”“全部”页签"),
        BASELINE_ENTRY,
    )
    texts = [str(item["text"]) for item in intent.actions if item["action"] == "click"]
    assert all("“" not in text and "”" not in text for text in texts)
    assert "查询" not in texts


def test_generic_word_matches_is_not_compiled_as_regex_oracle():
    """「表格展示匹配结果」只是业务措辞,不是正则断言。"""
    intent = build_ui_intent(raw(expected_text="表格展示匹配结果"), BASELINE_ENTRY)
    assert intent.oracles == []
    assert intent.unresolved_expectations == ["表格展示匹配结果"]


def test_explicit_regex_wording_still_compiles():
    intent = build_ui_intent(raw(expected_text=r"表格内容符合正则：合计\d+条"), BASELINE_ENTRY)
    assert [oracle.kind for oracle in intent.oracles] == ["text_matches"]
    assert intent.oracles[0].value == r"合计\d+条"


def test_annotation_suffix_is_stripped_from_control_label():
    """「选择状态(多选)」的括号是说明,控件名是「状态」。"""
    intent = build_ui_intent(raw(steps_text="选择状态(多选)\n点击搜索"), BASELINE_ENTRY)
    texts = [str(item["text"]) for item in intent.actions if item["action"] == "click"]
    assert "状态(多选)" not in texts
    assert "状态" in texts


def test_open_new_risk_page_is_read_only():
    """「打开新建风险评估页面」是导航语义,不能因为含"新建"判写。"""
    intent = build_ui_intent(raw(steps_text="打开新建风险评估页面"), "https://test.example")
    assert not intent.write_risk


def test_view_submission_history_is_read_only():
    intent = build_ui_intent(raw(steps_text="点击查看提交记录"), "https://test.example")
    assert not intent.write_risk


def test_real_write_verb_still_flagged():
    intent = build_ui_intent(raw(steps_text="对单据执行审批"), "https://test.example")
    assert intent.write_risk


def test_view_then_submit_clause_stays_write():
    intent = build_ui_intent(raw(steps_text="查看并提交"), "https://test.example")
    assert intent.write_risk


def test_field_before_select_value_compiles_to_select_not_click():
    """「风险类型选择工商风险」→ select 风险类型=工商风险,且不重复生成点击。"""
    intent = build_ui_intent(raw(steps_text="风险类型选择工商风险"), "https://test.example")
    assert {"action": "select", "label": "风险类型", "value": "工商风险"} in intent.actions
    assert {"action": "click", "text": "工商风险"} not in intent.actions


def test_select_label_strips_preposition_and_field_suffix():
    """「在状态字段选择通过」→ select label 应清洗成「状态」,可直接定位表单。"""
    intent = build_ui_intent(
        raw(steps_text="在状态字段选择通过，点击查询"), "https://test.example")
    assert {"action": "select", "label": "状态", "value": "通过"} in intent.actions
    assert all(item["label"] != "在状态字段" for item in intent.actions
               if item["action"] == "select")


def test_negated_fill_becomes_precondition_not_missing_input():
    intent = build_ui_intent(raw(steps_text="不填写任何必填项，点击提交"), "https://test.example")
    assert intent.missing_inputs == []
    assert any("不填写" in line for line in intent.derived_preconditions)
    assert {"action": "click", "text": "提交"} in intent.actions


def test_leave_empty_becomes_precondition():
    intent = build_ui_intent(raw(steps_text="备注留空，点击提交"), "https://test.example")
    assert intent.missing_inputs == []
    assert any("留空" in line for line in intent.derived_preconditions)


def test_validation_message_without_quotes_compiles():
    """「提交后提示保存成功」这类无引号用例也要能提取校验文案。"""
    intent = build_ui_intent(
        raw(expected_text="点击提交后提示保存成功"), "https://test.example")
    assert any(o.kind == "validation_message" and o.value == "保存成功"
               for o in intent.oracles), intent.oracles


def test_validation_message_with_colon_without_quotes():
    intent = build_ui_intent(
        raw(expected_text="点击保存，提示：名称为必填项"), "https://test.example")
    assert any(o.kind == "validation_message" and o.value == "名称为必填项"
               for o in intent.oracles), intent.oracles


def test_validation_sentence_not_mistaken_for_message():
    """「验证提示是否正确」是说明句,不能把「是否正确」当提示文案。"""
    intent = build_ui_intent(
        raw(expected_text="验证提示是否正确"), "https://test.example")
    assert not any(o.kind == "validation_message" for o in intent.oracles), intent.oracles


# --- 只读描述不能编译成动作:migou 真机抽检(2026-12-10) ---
# 「查看“待测算”页签下的列表」被 查看 动词误当成点击/进详情,执行后停在详情页,
# 列表列断言在详情页上判 False → 假 FAIL。「查看筛选区域」同理产出空 prepare_filter
# → INCONCLUSIVE。只读浏览语义不能生成任何可执行动作。

def test_readonly_list_view_step_emits_no_actions():
    intent = build_ui_intent(
        raw(name="TC01-待测算列表字段展示",
            steps_text="打开成本测算基线页面；查看“待测算”页签下的列表",
            expected_text="页面展示“成本测算编号”列"), BASELINE_ENTRY)
    assert not any(item["action"] == "open_first_record" for item in intent.actions), intent.actions
    assert not any(item["action"] == "click" for item in intent.actions), intent.actions
    assert not any(item["action"] == "prepare_filter" for item in intent.actions), intent.actions


def test_readonly_first_row_view_does_not_open_detail():
    """「查看列表首行」是观察列表首行,不是进入记录详情。"""
    intent = build_ui_intent(raw(steps_text="查看列表首行"), BASELINE_ENTRY)
    assert not any(item["action"] == "open_first_record" for item in intent.actions), intent.actions


def test_filter_area_mention_is_not_filter_preparation():
    intent = build_ui_intent(raw(steps_text="打开成本测算基线页面；查看筛选区域"), BASELINE_ENTRY)
    assert not any(item["action"] == "prepare_filter" for item in intent.actions), intent.actions


def test_explicit_filter_intent_still_prepares_filters():
    intent = build_ui_intent(raw(steps_text="按“需求部门”筛选后查看列表"), BASELINE_ENTRY)
    assert any(item["action"] == "prepare_filter" for item in intent.actions), intent.actions


def test_detail_phrase_after_listed_column_is_one_record_action():
    """「从列表点击成本测算编号进入详情」只应生成一次进详情动作,列名是成本测算编号。

    旧解析会从行首「打开成本测算基线页面」起匹配,把页面名当列名;同时 进入详情 里的
    「详情」还会被当成一个独立点击目标,在已进入的详情页上再点一次。
    """
    intent = build_ui_intent(
        raw(steps_text="打开成本测算基线页面；从列表点击成本测算编号进入详情",
            expected_text="页面展示“申请信息”；页面展示“采购品类”"), BASELINE_ENTRY)
    records = [item for item in intent.actions if item["action"] == "open_first_record"]
    assert records == [{"action": "open_first_record", "column": "成本测算编号"}], intent.actions
    assert not any(item["action"] == "click" for item in intent.actions), intent.actions


# --- 「点击编辑」只是进入编辑页的导航:没有保存/提交不算写(真机 TC08) ---

def test_click_edit_button_to_open_edit_page_is_read_only():
    intent = build_ui_intent(
        raw(steps_text="打开成本测算基线页面；点击“编辑”按钮",
            expected_text="进入编辑页面"), BASELINE_ENTRY)
    assert not intent.write_risk


def test_edit_click_followed_by_save_stays_write():
    intent = build_ui_intent(
        raw(steps_text="点击“编辑”按钮；修改后保存", expected_text="保存成功"), BASELINE_ENTRY)
    assert intent.write_risk


def test_edit_click_alone_is_read_only_navigation():
    """点击编辑只是打开编辑表单/弹窗,不落库;预期字段内容属只读检查。"""
    intent = build_ui_intent(
        raw(steps_text="点击“编辑”按钮", expected_text="弹窗出现"), BASELINE_ENTRY)
    assert not intent.write_risk


# --- 弹窗内按文本勾选模板行(新建多步流程) ---

def test_modal_template_selection_compiles_to_select_row():
    intent = build_ui_intent(
        raw(steps_text="点击“新建”；勾选模板“标准模板”；点击“确定”；"
                       "填写‘名称’为‘AUTO-1215’；点击“保存”",
            expected_text="提示“保存成功”"), BASELINE_ENTRY)
    assert {"action": "select_row", "text": "标准模板"} in intent.actions, intent.actions
    assert not any(item["action"] == "select_first_row" for item in intent.actions), intent.actions
    assert {"action": "click", "text": "确定"} in intent.actions
    assert {"action": "text", "label": "名称", "value": "AUTO-1215"} in intent.actions
    assert intent.write_risk


def test_generic_check_statement_still_selects_first_row():
    intent = build_ui_intent(raw(steps_text="勾选列表首条数据后点击导出"),
                             BASELINE_ENTRY)
    assert {"action": "select_first_row"} in intent.actions, intent.actions
    assert not any(item["action"] == "select_row" for item in intent.actions), intent.actions


def test_input_box_phrasing_compiles_to_text_action():
    # 真机用例常见写法:「在“成本测算编号”输入框输入“CREQ...”」,不是“输入X为Y”。
    intent = build_ui_intent(
        raw(steps_text="在“成本测算编号”输入框输入“CREQ2026120800010”\n点击“查询”",
            expected_text="表格至少 1 行"),
        "https://test.example/list",
    )
    assert {"action": "text", "label": "成本测算编号",
            "value": "CREQ2026120800010"} in intent.actions, intent.actions
    assert not intent.missing_inputs
    # 输入之后仍要真的点“查询”,不能因为步骤里出现“输入框”就把查询点击吞掉。
    assert {"action": "click", "text": "查询"} in intent.actions, intent.actions


def test_input_box_phrasing_accepts_unquoted_value():
    intent = build_ui_intent(
        raw(steps_text="在“名称”输入框输入 AUTOTEST_P0_20261211", expected_text=""),
        "https://test.example/list",
    )
    assert {"action": "text", "label": "名称",
            "value": "AUTOTEST_P0_20261211"} in intent.actions, intent.actions


def test_check_first_record_is_row_selection_not_field_check():
    # “勾选第一条记录”是表格行选择;生成 check(label=第一条记录) 会在真机上找不到控件。
    intent = build_ui_intent(
        raw(steps_text="点击“新建”\n勾选第一条记录\n点击“确定”", expected_text=""),
        "https://test.example/list",
    )
    kinds = [item["action"] for item in intent.actions]
    assert "select_first_row" in kinds, intent.actions
    assert not any(item.get("action") in {"check", "select_row"} for item in intent.actions), intent.actions
