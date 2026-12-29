"""Phase 2 一.4 scenario_planner:场景描述 → step 序列编译 + 拆成 N 条用例 + 1 个 sequence 草稿。"""
from __future__ import annotations

import re

from core import scenario_planner as sp
from core import scenario_taxonomy as st
from core.case_v2 import validate_v2
from core.suite_sequence import validate_sequences


PROFILE = {
    "site": "order-demo",
    "base_url": "https://demo.test",
    "routes": [{"page": "list", "url": "/orders/list", "module_regex": "."}],
    "tabs": ["全部", "待处理"],
    "controls": {"list": ["查询", "新建"]},
    "columns": ["单号", "状态"],
    "row_actions": [],
    "known_texts": ["共 10 条"],
}

TWENTY_STEPS = """1. 打开 /orders/list
2. 点击 新建
3. 填写 名称: 回归测试单
4. 选择 类型: 标准
5. 填写 备注: 自动化创建
6. 点击 提交
7. 校验 列表出现 回归测试单
8. 点击 查询
9. 校验 状态 为 待审核
10. 切换角色为 审核人
11. 打开 /orders/list
12. 点击 查询
13. 点击 审核通过
14. 校验 状态 为 已通过
15. 切换角色为 管理员
16. 打开 /orders/list
17. 点击 查询
18. 点击 废弃
19. 校验 状态 为 已废弃
20. 校验 列表 出现 已废弃"""

VARIABLE_STEPS = """1. 打开 /orders/list
2. 点击 新建
3. 填写 名称: 回归单
4. 点击 提交
5. 记录 单号 为 {{created_id}}
6. 打开 /orders/list
7. 填写 单号: {{created_id}}
8. 点击 查询
9. 校验 列表出现 回归单"""


def test_parse_steps_classifies_actions_and_extracts_targets():
    parsed = sp.parse_steps("1. 打开 /orders/list\n2. 点击 查询\n3. 填写 备注\n4. 提交保存\n5. 校验列表出现新记录")
    assert [item["action"] for item in parsed] == ["page", "click", "fill", "commit", "verify"]
    assert parsed[0]["target"] == "/orders/list"
    assert parsed[1]["target"] == "查询"
    assert parsed[2]["target"] == "备注"
    assert parsed[4]["target"] == "列表出现新记录"
    assert sp.classify_step("切换角色为 审核人") == "role"
    assert sp.classify_step("记录 单号 为 {{id}}") == "capture"


def test_compile_scenario_steps_and_binding_report():
    text = "\n".join([
        "1. 打开 /orders/list",
        "2. 点击 全部",
        "3. 点击 查询",
        "4. 填写 不存在的字段: x",
        "5. 点击 不存在的按钮",
    ])
    compiled = sp.compile_scenario(text, PROFILE)
    assert [s["action"] for s in compiled["steps"]] == ["page", "click", "click", "fill", "click"]
    assert compiled["steps"][0]["target"] == "/orders/list"
    fill = compiled["steps"][3]
    assert fill["action"] == "fill" and fill["target"] == "不存在的字段" and fill["value"] == "x"
    assert fill["checkpoint"] == {"checks": ["page_health", "url", "dialog"]}
    binding = compiled["binding"]
    assert binding["total"] == 5 and binding["bound"] == 3
    assert abs(binding["ratio"] - 0.6) < 1e-9
    assert binding["unbound"] == ["不存在的字段", "不存在的按钮"]

    plain = sp.compile_scenario(text, PROFILE, default_checkpoints=False)
    assert all("checkpoint" not in step for step in plain["steps"])


def test_plan_scenarios_splits_20_step_flow_into_cases_and_valid_sequence():
    plan = sp.plan_scenarios(TWENTY_STEPS, module="order", scenario_id="order-flow", profile=PROFILE)
    assert plan["steps_total"] == 20
    cases = plan["cases"]
    assert len(cases) == 5
    ids = [c["case_id"] for c in cases]
    assert len(ids) == len(set(ids))
    for case in cases:
        assert validate_v2(case) == [], validate_v2(case)
        assert case["scenario_type"] in st.SCENARIO_TYPES
        assert case["status"] == "draft"
        assert case["steps"] or case["oracles"]
        assert all("checkpoint" in s for s in case["steps"])
    assert any(case["oracles"] for case in cases)
    assert any(case.get("cleanup_required") for case in cases)
    seq = plan["sequence"]
    assert validate_sequences({"sequences": [seq]}, case_keys=set(ids)) == []
    assert [s["case_key"] for s in seq["steps"]] == ids
    assert seq["fail_policy"] == "stop" and seq["cleanup_scope"] == "sequence"
    assert plan["cleanup_suggestion"]["scope"] == "sequence"
    assert plan["cleanup_suggestion"]["marker"].startswith("AUTOTEST_")
    # 角色变更成为后续用例的前置
    assert any(case.get("role") == "审核人" for case in cases)
    assert any(case.get("role") == "管理员" for case in cases)
    # 绑定率如实给出(本 profile 里没有「新建」「审核通过」「废弃」等按钮)
    assert plan["binding"]["total"] > 0
    assert 0.0 <= plan["binding"]["ratio"] <= 1.0


def test_plan_scenarios_derives_sequence_variables():
    plan = sp.plan_scenarios(VARIABLE_STEPS, module="order")
    assert len(plan["cases"]) == 2
    assert plan["variables"] == [
        {"name": "created_id", "from_step": "S1", "placeholder": "${seq.S1.created_id}"}]
    seq = plan["sequence"]
    assert seq["steps"][1]["inputs"] == {"created_id": "${seq.S1.created_id}"}
    assert validate_sequences({"sequences": [seq]},
                              case_keys={c["case_id"] for c in plan["cases"]}) == []
    assert plan["unresolved_variables"] == []

    unresolved = sp.plan_scenarios("1. 打开 /orders/list\n2. 填写 单号: {{unknown_var}}\n3. 点击 查询",
                                   module="order")
    assert unresolved["unresolved_variables"] == ["unknown_var"]
    assert unresolved["variables"] == []


def test_plan_scenarios_short_readonly_flow_and_empty_input():
    plan = sp.plan_scenarios("1. 打开 /orders/list\n2. 点击 查询\n3. 校验 列表出现 记录", module="order")
    assert len(plan["cases"]) == 1
    seq = plan["sequence"]
    assert seq["fail_policy"] == "continue" and seq["cleanup_scope"] == "case"
    assert plan["cleanup_suggestion"] is None
    assert seq["sequence_id"] == "order-SEQ-01"
    assert seq["steps"][0]["step_id"] == "S1"

    empty = sp.plan_scenarios("", module="order")
    assert empty["cases"] == [] and empty["sequence"] is None
    assert empty["steps_total"] == 0 and empty["binding"]["ratio"] == 0.0


def test_sequence_ids_are_ascii_safe_for_non_ascii_module():
    plan = sp.plan_scenarios("1. 打开 /a\n2. 点击 查询", module="中文模块")
    seq = plan["sequence"]
    assert re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}", seq["sequence_id"])
    assert validate_sequences({"sequences": [seq]},
                              case_keys={c["case_id"] for c in plan["cases"]}) == []
