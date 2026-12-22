"""导出类散文预期 → 可判定的文件断言(列头/列数/行数)。"""
from types import SimpleNamespace

from core.agent_test_intake import AgentTestRequest, build_agent_plan
from core.case_compile import compile_case
from core.file_expectations import file_oracles, unparsed_file_expectations


def test_explicit_header_list_becomes_columns_equals():
    rows = file_oracles("导出表头：供应商名称、风险等级、处理状态")
    assert len(rows) == 1
    assert rows[0]["check"] == "columns_equals"
    assert rows[0]["expected"] == ["供应商名称", "风险等级", "处理状态"]


def test_column_count_and_page_total_expectation():
    line = "导出字段=界面18个字段（含初筛意见、状态履历链接），行数=查询结果数"
    rows = file_oracles(line)
    checks = {row["check"] for row in rows}
    assert checks == {"columns_count_equals", "columns_contains",
                      "rows_equals_page_total"}
    assert next(row for row in rows if row["check"] == "columns_count_equals")["expected"] == 18
    contains = next(row for row in rows if row["check"] == "columns_contains")
    assert contains["expected"] == ["初筛意见", "状态履历链接"]
    # 行数改成与页面"共 N 条"核对后不再算未解析。
    assert unparsed_file_expectations(line, rows) == []


def test_unparseable_row_expectation_stays_unresolved():
    line = "导出字段=界面18个字段，行数=与业务口径一致"
    rows = file_oracles(line)
    assert unparsed_file_expectations(line, rows) == ["行数"]


def test_excluded_sensitive_columns():
    rows = file_oracles("导出文件不得包含身份证号、手机号")
    assert [(row["check"], row["expected"]) for row in rows] == [
        ("columns_excludes", ["身份证号", "手机号"])]
    labelled = file_oracles("导出不得包含敏感字段：身份证号")
    assert [(row["check"], row["expected"]) for row in labelled] == [
        ("columns_excludes", ["身份证号"])]


def test_negation_does_not_become_contains():
    # "不得包含 X"里的"含 X"不能反编译成 columns_contains。
    rows = file_oracles("导出文件不得包含身份证号、手机号")
    assert not [row for row in rows if row["check"] == "columns_contains"]


def test_vague_exclusion_wording_is_not_a_field():
    # "任何敏感字段"是类别描述,不是具体列名:不生成能用文本匹配的排除断言。
    assert file_oracles("导出文件不包含任何敏感字段") == []


def test_untaxed_column_name_is_not_an_exclusion():
    rows = file_oracles("导出表头：供应商名称、不含税金额、税率")
    by_check = {row["check"]: row for row in rows}
    assert by_check["columns_equals"]["expected"] == ["供应商名称", "不含税金额", "税率"]
    assert "columns_excludes" not in by_check


def test_row_count_and_header_row():
    rows = file_oracles("导出文件表头在第2行，数据行数=240")
    by_check = {row["check"]: row for row in rows}
    assert by_check["rows_equals"]["expected"] == 240
    assert by_check["rows_equals"]["row"] == 2
    assert unparsed_file_expectations("导出文件表头在第2行，数据行数=240", rows) == []


def test_page_action_is_not_a_file_expectation():
    assert file_oracles("点击导出按钮，文件下载成功") == []
    assert unparsed_file_expectations("点击导出按钮，文件下载成功", []) == []


def test_agent_plan_compiles_export_expectations():
    plan = build_agent_plan(AgentTestRequest(
        url="https://example.test/risk",
        instruction="设置组合查询条件后点【导出】。",
        steps="设置组合查询条件后点【导出】。",
        expected="导出字段=界面18个字段（含初筛意见、状态履历链接），行数=查询结果数",
    ))
    file_rows = [item for item in plan.oracles if item.get("kind") == "download_file"]
    assert {item.get("check") for item in file_rows} == {
        "columns_count_equals", "columns_contains", "rows_equals_page_total"}
    # 行数预期已编成与页面总数核对的断言,不应再出现在未解析里。
    assert not any("查询结果数" in str(line) for line in plan.unresolved_expectations)


def test_compile_case_emits_v2_file_oracles():
    raw = SimpleNamespace(
        name="导出18字段", case_id="TC-EXPORT", preconditions="",
        steps_text="点【导出】", expected_text="导出字段=界面18个字段（含初筛意见），行数=查询结果数",
        module="风险评估",
    )
    case, issues = compile_case(raw, "https://x.test")
    file_rows = [item for item in case["oracles"] if item.get("kind") == "download_file"]
    assert {item["operator"] for item in file_rows} == {
        "columns_count_equals", "columns_contains", "rows_equals_page_total"}
    assert all(item["exec"]["kind"] == "download_file" for item in file_rows)
    page_total = next(item for item in file_rows
                      if item["operator"] == "rows_equals_page_total")
    assert page_total["exec"]["check"] == "rows_equals_page_total"
    # 编不出具体值的行数预期要显式报告,不能静默当作已解析。
    assert not [item for item in issues if item["code"] == "NOT_OBSERVABLE"]
