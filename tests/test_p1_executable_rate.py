"""P1-5: 提升可执行率 —— 受限 oracle 表达 + oracle_patterns 五类高频模式沉淀。

覆盖:
1. MULTI_VIEW_ORACLE(互斥视图列集合)→ 列交集作为受限 visible_fields 断言(仍进 open_questions);
2. "X单据显示:A/B/C" 操作列表 → 控件存在性受限断言;
3. "不会显示#N/A或ERROR" → 缺失文本断言(visibility expected=False);
4. CONDITIONAL_BRANCH 的状态等值 → 只登记到 conditional_oracles,不进入可执行断言;
5. workspace/config/oracle_patterns.yaml 的分页/排序/筛选/导出/校验提示模式可被 oracle_autogen 命中且候选合法。
"""
from __future__ import annotations

from pathlib import Path

import yaml

from core import oracle_autogen
from core.case_source import RawCase
from core.casegen import PageProfile, generate_case

ROOT = Path(__file__).resolve().parent.parent

PROFILE_DATA = {
    "site": "unit-cost-baseline",
    "base_url": "https://migou.test.mioffice.cn",
    "routes": [{"module_regex": "列表页", "page": "list",
                "url": "/purchase/cost/baseline?tab=waiting"}],
    "columns": ["成本测算编号", "状态", "报价模版", "测算对比报表", "操作", "需求单号", "车型"],
    "known_texts": ["保存", "确定", "提交", "新建", "查询"],
    "row_actions": ["查看", "编辑", "转办", "删除", "复制", "无需测算"],
    "controls": {
        "common": ["确定", "取消", "返回", "查询", "重置"],
        "list": ["新建", "复制", "查看", "编辑", "转办", "删除", "无需测算", "搜索"],
    },
    "status_text": {"DEPRECATED": "已废弃", "COMPLETED": "已完成"},
    "fixtures": {},
}


def _profile(tmp_path) -> PageProfile:
    path = tmp_path / "page.yaml"
    path.write_text(yaml.safe_dump(PROFILE_DATA, allow_unicode=True), encoding="utf-8")
    return PageProfile.load(path)


def _codes(gen) -> set[str]:
    return {issue.code for issue in gen.issues}


def test_multi_view_keeps_intersection_as_restricted_oracle(tmp_path):
    gen = generate_case(RawCase(
        name="TC03-多视图列",
        module="列表页",
        steps_text="1. 查看表格列字段\n2. 翻到第2页",
        expected_text=("需求触发模式展示：成本测算编号/状态/报价模版/测算对比报表/操作/需求单号\n"
                       "手工测算模式展示：成本测算编号/状态/报价模版/测算对比报表/操作/车型"),
    ), _profile(tmp_path))
    assert gen.status == "executable", [issue.code for issue in gen.issues]
    assert "MULTI_VIEW_ORACLE" in _codes(gen)
    assert "RESTRICTED_ORACLE" in _codes(gen)
    assert "PARTIAL_COVERAGE" in _codes(gen)
    restricted = [o for o in gen.case["oracles"] if (o.get("exec") or {}).get("restricted")]
    assert len(restricted) == 1
    oracle = restricted[0]
    assert oracle["kind"] == "visible_fields"
    assert oracle["operator"] == "equals"
    assert oracle["restricted"] is True
    assert oracle["exec"]["fields"] == ["成本测算编号", "状态", "报价模版", "测算对比报表", "操作"]
    # 互斥视图的原始行保留在 open_questions 供人审,不被静默吞掉
    assert len(gen.case["open_questions"]) == 2


def test_view_action_list_emits_restricted_visibility_oracles(tmp_path):
    gen = generate_case(RawCase(
        name="TC04-操作列",
        module="列表页",
        steps_text="1. 查看待测算状态的单据操作列\n2. 查看已完成状态的单据操作列",
        expected_text=("待测算单据显示：查看/编辑/转办/无需测算\n"
                       "已完成单据显示：查看/复制"),
    ), _profile(tmp_path))
    assert gen.status == "executable", [issue.code for issue in gen.issues]
    assert "RESTRICTED_ORACLE" in _codes(gen)
    restricted = [o for o in gen.case["oracles"] if (o.get("exec") or {}).get("restricted")]
    assert [o["exec"]["value"] for o in restricted] == ["查看", "编辑", "转办", "无需测算", "复制"]
    assert all(o["kind"] == "visibility" and o["operator"] == "equals"
               and o["expected"] is True for o in restricted)
    assert gen.case["open_questions"] == [
        "待测算单据显示：查看/编辑/转办/无需测算",
        "已完成单据显示：查看/复制",
    ]


def test_plain_absence_tokens_compile_to_missing_text_assertions(tmp_path):
    gen = generate_case(RawCase(
        name="TC33-空来源显示",
        module="列表页",
        steps_text="1. 查看计算结果",
        expected_text="来源全部为空时该列显示空（非0）\n不会显示#N/A或ERROR",
    ), _profile(tmp_path))
    assert gen.status == "executable", [issue.code for issue in gen.issues]
    absent = [o for o in gen.case["oracles"]
              if o["kind"] == "visibility" and o["expected"] is False]
    assert [(o["exec"]["value"], o["operator"]) for o in absent] == [
        ("#N/A", "equals"), ("ERROR", "equals")]
    assert gen.case["open_questions"] == ["来源全部为空时该列显示空（非0）"]


def test_conditional_status_branch_is_registered_as_conditional_oracle_only(tmp_path):
    gen = generate_case(RawCase(
        name="TC41-废弃",
        module="列表页",
        steps_text="1. 查看测算单",
        expected_text="首次废弃成功，状态变为 DEPRECATED",
    ), _profile(tmp_path))
    assert "CONDITIONAL_BRANCH" in _codes(gen)
    assert "RESTRICTED_ORACLE" in _codes(gen)
    # 条件分支不能进入可执行断言:步骤未触发该分支,否则必然误报
    assert not any(str(o.get("kind")) == "field_value_equals" for o in gen.case["oracles"])
    conditional = gen.case.get("conditional_oracles") or []
    assert len(conditional) == 1
    assert conditional[0]["kind"] == "field_value_equals"
    assert conditional[0]["operator"] == "equals"
    assert conditional[0]["expected"] == "已废弃"
    assert conditional[0]["line"] == "首次废弃成功，状态变为 DEPRECATED"
    assert "首次废弃成功，状态变为 DEPRECATED" in gen.case["open_questions"]
    # 没有可机判断言 → 仍进人工复核,而不是被受限登记冒充成可执行
    assert gen.status == "needs_review"
    assert "NO_JUDGEABLE_ORACLE" in _codes(gen)


def test_workspace_oracle_patterns_cover_five_high_frequency_categories():
    rules = yaml.safe_load(
        (ROOT / "workspace" / "config" / "oracle_patterns.yaml").read_text(encoding="utf-8"))

    def kept(text: str) -> list[dict]:
        cands = oracle_autogen.generate(text, rules=rules)
        kept_cands, _ = oracle_autogen.sanitize_candidates(cands)
        return kept_cands

    pagination = kept("列表共 128 条，total = 128")
    assert any(c["subject"] == "total" and c["operator"] == "equals" and c["expected"] == 128
               for c in pagination), pagination
    page_size = kept("每页 20 条")
    assert any(c["subject"] == "pageSize" and c["expected"] == 20 for c in page_size), page_size

    sort = kept("列表按 创建时间 降序 排列")
    assert any(c["subject"] == "sortField" and c["expected"] == "创建时间"
               for c in sort), sort
    assert any(c["subject"] == "sortOrder" and c["expected"] == "降序" for c in sort), sort

    filt = kept("按 采购品类 筛选 后列表只保留匹配记录")
    assert any(c["subject"] == "filters" and c["operator"] == "contains"
               and c["expected"] == "采购品类" for c in filt), filt

    export = kept("导出文件名为 cost_baseline_20261218.xlsx")
    assert any(c["subject"] == "filename" and c["expected"] == "cost_baseline_20261218.xlsx"
               for c in export), export

    prompt = kept("必填校验提示「请输入测算名称」")
    assert any(c["layer"] == "ui" and c["subject"] == "message"
               and c["expected"] == "请输入测算名称" for c in prompt), prompt
