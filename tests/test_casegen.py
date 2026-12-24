"""casegen: 散文用例 → 可执行 v2 用例的回归测试。

覆盖生成器的三条铁律:
1. 只认页面模型(路由/控件白名单/夹具)里的事实,缺事实就报数据缺失;
2. 预期必须落成执行器真实支持的 typed oracle,弱断言不得冒充可判;
3. 多个 page 步骤必须按序真实导航,不能只取第一条 URL。
"""
from __future__ import annotations

import yaml

from core.case_source import RawCase
from core.casegen import PageProfile, generate_case
from core.case_execution import build_plan_from_case, steps_to_actions

PROFILE_DATA = {
    "site": "unit-cost-baseline",
    "base_url": "https://migou.test.mioffice.cn",
    "path_aliases": {"/cost/baseline": "/purchase/cost/baseline"},
    "routes": [
        {"module_regex": "列表页", "page": "list",
         "url": "/purchase/cost/baseline?tab=waiting"},
        {"module_regex": "编辑页", "page": "edit",
         "url": "/purchase/cost/baseline/edit?id={editable_manual_id}",
         "requires": ["editable_manual"]},
    ],
    "tabs": ["待测算", "已完成", "手工测算", "全部"],
    "columns": ["成本测算编号", "状态", "报价模版", "测算名称"],
    "known_texts": ["保存", "复制", "确定", "批量删除", "编辑", "提交", "新建"],
    "row_actions": ["查看", "编辑", "删除", "复制"],
    "controls": {
        "common": ["确定", "取消"],
        "list": ["复制", "查看", "编辑", "新建"],
        "edit": ["保存", "提交", "批量删除", "添加行"],
    },
    "data_hooks": [
        {"pattern": "pageNum=|pageSize=", "fixture": "paginated_manual_filter"},
    ],
    "fixtures": {
        "editable_manual": {"present": True, "refs": ["CREQ2026112600001"]},
        "editable_manual_id": {"present": True, "value": "471"},
        "paginated_manual_filter": {"present": False,
                                    "description": "≥11 条匹配筛选词的手工测算记录"},
        "rejected_record": {"present": False, "description": "REJECTED 状态测算单"},
    },
}


def _profile(tmp_path) -> PageProfile:
    path = tmp_path / "page.yaml"
    path.write_text(yaml.safe_dump(PROFILE_DATA, allow_unicode=True), encoding="utf-8")
    return PageProfile.load(path)


def _case(**kwargs) -> RawCase:
    kwargs.setdefault("name", "TC01-测试")
    return RawCase(**kwargs)


def _codes(gen) -> set[str]:
    return {issue.code for issue in gen.issues}


def _steps(gen):
    return [(step.get("action"), step.get("target")) for step in gen.case["steps"]]


def test_click_row_action_with_descriptor_between_verb_and_label(tmp_path):
    gen = generate_case(_case(
        module="列表页",
        steps_text="1. 点击某测算单的「复制」按钮\n2. 在弹窗中点击「确定」",
        expected_text="提示「复制成功」",
    ), _profile(tmp_path))
    steps = _steps(gen)
    assert ("click", "复制") in steps
    assert ("click", "确定") in steps
    assert "UNMAPPED_STEP" not in _codes(gen)


def test_every_page_step_reaches_execution_plan(tmp_path):
    gen = generate_case(_case(
        module="列表页",
        steps_text=("1. 访问 /cost/baseline/detail?id=0\n"
                    "2. 访问 /cost/baseline/detail?id=abc\n"
                    "3. 访问 /cost/baseline/detail"),
        expected_text="展示「成本测算ID无效」错误提示",
    ), _profile(tmp_path))
    urls = [step.get("target") for step in gen.case["steps"]
            if step.get("action") == "page"]
    assert urls == [
        "https://migou.test.mioffice.cn/purchase/cost/baseline?tab=waiting",
        "https://migou.test.mioffice.cn/purchase/cost/baseline/detail?id=0",
        "https://migou.test.mioffice.cn/purchase/cost/baseline/detail?id=abc",
        "https://migou.test.mioffice.cn/purchase/cost/baseline/detail",
    ], "path_aliases 归一与顺序必须保留"
    plan = build_plan_from_case(gen.case)
    # 首个 page 由 plan.url 导航,其余逐条 goto,顺序不变。
    assert plan.url.endswith("/purchase/cost/baseline?tab=waiting")
    assert [action.get("url") for action in plan.actions] == urls[1:]


def test_steps_to_actions_keeps_navigation_in_order():
    steps = [
        {"action": "page", "target": "https://x/a"},
        {"action": "click", "target": "复制"},
        {"action": "page", "target": "https://x/b"},
    ]
    actions = steps_to_actions(steps)
    assert actions == [
        {"action": "goto", "url": "https://x/a"},
        {"action": "click", "text": "复制"},
        {"action": "goto", "url": "https://x/b"},
    ]


def test_status_tokens_in_steps_require_matching_fixture(tmp_path):
    gen = generate_case(_case(
        module="列表页",
        steps_text="进入 REJECTED 状态的测算单查看操作列",
        expected_text="状态列展示「已驳回」",
    ), _profile(tmp_path))
    assert gen.status == "blocked_by_data"
    assert any(item.key == "rejected_record" and item.status == "missing"
               for item in gen.data)


def test_pagination_url_needs_dataset_not_just_url(tmp_path):
    gen = generate_case(_case(
        module="列表页",
        steps_text="访问 /cost/baseline?tab=manual&pageNum=2&pageSize=10",
        expected_text="分页恢复为第2页，每页10条",
    ), _profile(tmp_path))
    assert gen.status == "blocked_by_data"
    assert any(item.key == "paginated_manual_filter" for item in gen.data)


def test_question_form_expectation_is_not_a_prompt_oracle(tmp_path):
    gen = generate_case(_case(
        module="列表页",
        steps_text="点击某测算单的「复制」按钮",
        expected_text="弹窗提示「复制后生成的测算单是否正常」",
    ), _profile(tmp_path))
    assert "UNMAPPED_EXPECTATION" in _codes(gen)
    assert all(oracle["exec"]["kind"] != "validation_message"
               for oracle in gen.case["oracles"])
    assert gen.status == "needs_review"


def test_row_action_absence_cannot_use_page_visibility(tmp_path):
    gen = generate_case(_case(
        module="列表页",
        steps_text="查看列表",
        expected_text="非 MANUAL 类型不显示「删除」按钮",
    ), _profile(tmp_path))
    assert "NEEDS_ACTIVE_STATE_ORACLE" in _codes(gen)
    assert all(oracle["exec"]["value"] != "删除" for oracle in gen.case["oracles"])


def test_absence_vs_disabled_are_different_oracles(tmp_path):
    gen = generate_case(_case(
        module="编辑页",
        steps_text="进入编辑页",
        expected_text="编辑页不显示「保存」按钮\n「批量删除」按钮不可用",
    ), _profile(tmp_path))
    by_kind = {oracle["exec"]["kind"]: oracle["exec"] for oracle in gen.case["oracles"]}
    assert by_kind["visibility"]["value"] == "保存"
    assert by_kind["visibility"]["expected"] is False
    assert by_kind["enabled"]["value"] == "批量删除"
    assert by_kind["enabled"]["expected"] is False


def test_state_quote_does_not_become_visibility(tmp_path):
    gen = generate_case(_case(
        module="列表页",
        steps_text="切换「已完成」页签",
        expected_text="页签恢复为「手工测算」",
    ), _profile(tmp_path))
    assert "NEEDS_ACTIVE_STATE_ORACLE" in _codes(gen)
    assert all(oracle["exec"]["value"] != "手工测算" for oracle in gen.case["oracles"])


def test_data_requirements_ignore_expected_text(tmp_path):
    gen = generate_case(_case(
        module="列表页",
        preconditions="",
        expected_text="需求触发模式展示已完成单据",
    ), _profile(tmp_path))
    assert gen.data == []


def test_vague_prose_never_becomes_executable(tmp_path):
    gen = generate_case(_case(
        module="列表页",
        steps_text="查看列表",
        expected_text="页签切换成功，列表数据对应刷新",
    ), _profile(tmp_path))
    assert gen.status == "needs_review"
    assert "NO_JUDGEABLE_ORACLE" in _codes(gen)


def test_total_count_line_compiles_to_numeric_list_total(tmp_path):
    """「共 N 条」是数字断言,不是"页面存在字符串『共 N 条』"。

    真实回归:用例写 148 条、页面 149 条,旧生成器产出 visibility(value='共 148 条'),
    失败证据只有 {'共 148 条': False},既看不出实际值,也无法区分数据漂移。
    """
    gen = generate_case(_case(
        module="列表页",
        steps_text="点击「复制」",
        expected_text="分页显示共 149 条",
    ), _profile(tmp_path))
    oracles = [oracle["exec"] for oracle in gen.case["oracles"]]
    assert any(item["kind"] == "list_total" for item in oracles)
    total = next(item for item in oracles if item["kind"] == "list_total")
    assert total["value"] == "149"
    assert all(not (item["kind"] == "visibility" and item["value"] == "共 149 条")
               for item in oracles)


def test_select_step_without_binding_word_is_compiled(tmp_path):
    """「在‘X’选择‘Y’」没有"为/："连接,也是明确的筛选动作。"""
    gen = generate_case(_case(
        module="列表页",
        steps_text="在“报价模版”选择“标准模板”\n在搜索框输入小米",
        expected_text="列出匹配记录",
    ), _profile(tmp_path))
    actions = [(step.get("action"), step.get("target"), step.get("value"))
               for step in gen.case["steps"]]
    assert ("select", "报价模版", "标准模板") in actions
    # 「在搜索框输入」是读取输入(查询框),P0-1 起编译为 filter → 回放时带 purpose=query,
    # 不再被 read_only 风险策略误判为"改表单"的写动作。
    assert ("filter", "搜索框", "小米") in actions
    assert "UNMAPPED_STEP" not in _codes(gen)
