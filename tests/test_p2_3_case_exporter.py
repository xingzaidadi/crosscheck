"""P2-3 用例导出器单测:xlsx / Markdown 导出与人工复核闭环。

覆盖:
1. flatten_case:行数、section 分布、case 级字段重复填充、缺字段兜底;
2. source line 匹配:步骤原文行 / 预期原文行,匹配不到填空字符串;
3. export_markdown:case_id、步骤动作、oracle expected、open_questions、issues、空段 "（无）";
4. export_xlsx:表头 = COLUMNS、行数正确、冻结首行、表头加粗、空输入只写表头;
5. export_bundle:同时产出 md + xlsx;
6. 确定性:同一输入两次导出 Markdown 文本逐字节相同;
7. 往返:import_exported_xlsx 读回 == flatten_case 行(按字符串比较);
8. 对齐:导出 xlsx 可被 core.case_source 现有导入器再读入(name/risk/steps/expected/module)。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.reporting.case_exporter import (  # noqa: E402
    COLUMNS,
    export_bundle,
    export_markdown,
    export_xlsx,
    flatten_case,
    import_exported_xlsx,
)


def _case() -> dict:
    """构造一条字段齐全的 v2 用例(中文内容 + 原文行可匹配)。"""
    return {
        "schema_version": 2,
        "case_id": "TC-EXP-01",
        "title": "TC-EXP-01 列表页默认展示",
        "risk": "read_only",
        "traceability": {"requirements": ["REQ-1"], "rules": [], "risks": []},
        "intent": {"under_test": "列表页默认展示", "scenario": "read_only"},
        "preconditions": [],
        "action": {"capability": "ui_run", "inputs": {}},
        "steps": [
            {"action": "page", "target": "https://example.test/list"},
            {"action": "click", "target": "查询按钮", "selector": "button.query"},
            {"action": "fill", "target": "名称输入框", "value": "订单A",
             "selector": "input[name=name]"},
        ],
        "oracles": [
            {"id": "A-001", "subject": "列表表头", "operator": "equals",
             "expected": True, "proof": "ui", "source": "列表展示 3 列"},
            {"id": "A-002", "subject": "首行状态", "operator": "equals",
             "expected": "待处理", "proof": "ui", "source": "首行状态为待处理"},
            {"id": "A-003", "subject": "接口返回总数", "operator": "gte",
             "expected": 1, "proof": "api", "source": "接口返回至少 1 条"},
            {"id": "A-004", "subject": "自定义断言", "operator": "exists",
             "expected": "x", "proof": "manual", "source": "原文里没有的断言"},
        ],
        "open_questions": [
            "默认每页展示 10 条",
            {"text": "是否支持导出", "line": "分页控件显示当前第 1 页"},
        ],
        "issues": [
            {"code": "WEAK_SCOPE", "message": "只按页面文字可见判断，未限定行/列",
             "line": "首行状态为待处理"},
            {"code": "NOT_OBSERVABLE", "message": "无法转成可判定的页面断言",
             "line": "来源里没有的一句"},
        ],
        "source": {
            "steps": "1. 打开列表页\n2. 点击查询按钮\n3. 在名称输入框填写订单A",
            "expected": ("列表展示 3 列\n首行状态为待处理\n接口返回至少 1 条\n"
                         "默认每页展示 10 条\n分页控件显示当前第 1 页"),
            "module": "订单/列表",
        },
    }


def _rows_of_section(rows: list[dict], section: str) -> list[dict]:
    return [row for row in rows if row["section"] == section]


# ── flatten_case ──────────────────────────────────────────────────────

def test_flatten_case_row_count_and_section_distribution():
    case = _case()
    rows = flatten_case(case)

    # 3 步 + 4 oracle + 2 open_question + 2 issue
    assert len(rows) == 11
    assert [row["section"] for row in rows] == (
        ["step"] * 3 + ["oracle"] * 4 + ["open_question"] * 2 + ["issue"] * 2
    )
    # 每一行都按 COLUMNS 全键输出,且值为字符串
    for row in rows:
        assert list(row.keys()) == list(COLUMNS)
        assert all(isinstance(value, str) for value in row.values())
    # case 级字段重复填充
    assert all(row["case_id"] == "TC-EXP-01" for row in rows)
    assert all(row["title"] == "TC-EXP-01 列表页默认展示" for row in rows)
    assert all(row["risk"] == "read_only" for row in rows)
    # 步骤行
    step_rows = _rows_of_section(rows, "step")
    assert [row["step_index"] for row in step_rows] == ["1", "2", "3"]
    assert [row["action"] for row in step_rows] == ["page", "click", "fill"]
    assert step_rows[2]["value"] == "订单A"
    assert step_rows[1]["selector"] == "button.query"
    # oracle 行
    oracle_rows = _rows_of_section(rows, "oracle")
    assert [row["oracle_id"] for row in oracle_rows] == ["A-001", "A-002", "A-003", "A-004"]
    assert oracle_rows[0]["oracle_expected"] == "true"
    assert oracle_rows[2]["oracle_expected"] == "1"
    assert oracle_rows[0]["oracle_proof"] == "ui"
    assert oracle_rows[0]["oracle_operator"] == "equals"
    assert oracle_rows[0]["oracle_subject"] == "列表表头"
    # open_question 行(dict 取 text,字符串原样)
    question_rows = _rows_of_section(rows, "open_question")
    assert [row["open_question"] for row in question_rows] == ["默认每页展示 10 条", "是否支持导出"]
    assert all(row["action"] == "" for row in question_rows)
    # issue 行
    issue_rows = _rows_of_section(rows, "issue")
    assert issue_rows[0]["issue_code"] == "WEAK_SCOPE"
    assert issue_rows[0]["issue_message"] == "只按页面文字可见判断，未限定行/列"
    assert issue_rows[1]["issue_code"] == "NOT_OBSERVABLE"


def test_flatten_case_matches_source_step_line():
    rows = flatten_case(_case())
    step_rows = _rows_of_section(rows, "step")

    # page 动作的 URL 不在原文里 → 填空字符串
    assert step_rows[0]["source_step_line"] == ""
    # 目标文案命中步骤原文行
    assert step_rows[1]["source_step_line"] == "2. 点击查询按钮"
    assert step_rows[2]["source_step_line"] == "3. 在名称输入框填写订单A"
    # 步骤行不填预期原文行
    assert all(row["source_expected_line"] == "" for row in step_rows)


def test_flatten_case_matches_source_expected_line_for_oracles_questions_issues():
    rows = flatten_case(_case())
    oracle_rows = _rows_of_section(rows, "oracle")
    assert oracle_rows[0]["source_expected_line"] == "列表展示 3 列"
    assert oracle_rows[1]["source_expected_line"] == "首行状态为待处理"
    assert oracle_rows[2]["source_expected_line"] == "接口返回至少 1 条"
    # 原文里找不到的 oracle 两个 source line 都留空
    assert oracle_rows[3]["source_expected_line"] == ""
    assert oracle_rows[3]["source_step_line"] == ""

    question_rows = _rows_of_section(rows, "open_question")
    assert question_rows[0]["source_expected_line"] == "默认每页展示 10 条"
    assert question_rows[1]["source_expected_line"] == "分页控件显示当前第 1 页"

    issue_rows = _rows_of_section(rows, "issue")
    assert issue_rows[0]["source_expected_line"] == "首行状态为待处理"
    assert issue_rows[1]["source_expected_line"] == ""


def test_flatten_case_missing_fields_do_not_crash_and_fill_defaults():
    # 空 dict:没有任何 section 行
    assert flatten_case({}) == []
    # 缺 source / oracles / open_questions / issues:只按已有步骤出行,其余列为空字符串
    rows = flatten_case({"case_id": "TC-MIN", "steps": [{"action": "click", "target": "按钮"}]})
    assert len(rows) == 1
    row = rows[0]
    assert row["case_id"] == "TC-MIN"
    assert row["title"] == ""
    assert row["section"] == "step"
    assert row["action"] == "click"
    assert row["target"] == "按钮"
    assert row["source_step_line"] == ""
    assert row["source_expected_line"] == ""
    # 缺 steps 但 oracle 里有非字符串 expected(列表)也能确定性转字符串
    rows = flatten_case({
        "case_id": "TC-ORC",
        "oracles": [{"id": "A-1", "subject": "列", "operator": "equals",
                     "expected": ["名称", "状态"], "proof": "ui"}],
        "source": {"expected": "列表展示名称与状态"},
    })
    assert len(rows) == 1
    assert rows[0]["oracle_expected"] == '["名称", "状态"]'
    # 非 dict 的用例条目/非 dict 步骤/非 dict issue 不崩
    assert flatten_case("not-a-dict") == []
    rows = flatten_case({"case_id": "TC-ODD", "steps": ["直接写的一句话"],
                         "issues": ["纯文本问题"]})
    assert rows[0]["action"] == "直接写的一句话"
    assert rows[1]["issue_message"] == "纯文本问题"
    assert rows[1]["issue_code"] == ""


# ── export_markdown ───────────────────────────────────────────────────

def test_export_markdown_contains_case_steps_oracles_questions_issues(tmp_path):
    output = tmp_path / "sub" / "cases.md"
    written = export_markdown([_case()], output)

    assert written == output
    assert output.is_file()
    text = output.read_text(encoding="utf-8")

    assert "TC-EXP-01" in text
    assert "TC-EXP-01 列表页默认展示" in text
    assert "read_only" in text
    # 来源原文
    assert "1. 打开列表页" in text
    assert "首行状态为待处理" in text
    # 每步动作 / 目标
    for action in ("page", "click", "fill"):
        assert action in text
    assert "查询按钮" in text
    assert "名称输入框" in text
    # oracle 表头与内容
    assert "| id | proof | operator | expected | subject |" in text
    for oracle_id in ("A-001", "A-002", "A-003", "A-004"):
        assert oracle_id in text
    assert "待处理" in text
    assert "接口返回总数" in text
    # open_questions / issues 文本
    assert "默认每页展示 10 条" in text
    assert "是否支持导出" in text
    assert "WEAK_SCOPE" in text
    assert "只按页面文字可见判断，未限定行/列" in text
    assert "NOT_OBSERVABLE" in text
    assert "无法转成可判定的页面断言" in text
    # 步骤表格列头
    assert "| 序号 | 动作 | 目标 | 值 | 选择器 |" in text


def test_export_markdown_empty_sections_write_none_marker(tmp_path):
    case = {"case_id": "TC-EMPTY", "title": "空用例", "source": {}}
    output = tmp_path / "empty.md"
    export_markdown([case], output)
    text = output.read_text(encoding="utf-8")

    assert "TC-EMPTY" in text
    # 来源步骤/预期、步骤、oracle、待确认问题、问题都为空 → 均写 "（无）"
    assert text.count("（无）") >= 6
    assert "| 序号 |" not in text
    assert "| id |" not in text


def test_export_markdown_empty_case_list_still_writes_file(tmp_path):
    output = tmp_path / "none.md"
    written = export_markdown([], output)

    assert written == output
    assert output.is_file()
    text = output.read_text(encoding="utf-8")
    assert "用例数：0" in text


def test_export_markdown_is_deterministic(tmp_path):
    first = tmp_path / "a.md"
    second = tmp_path / "b.md"
    export_markdown([_case(), {"case_id": "TC-2", "title": "第二条"}], first)
    export_markdown([_case(), {"case_id": "TC-2", "title": "第二条"}], second)

    assert first.read_bytes() == second.read_bytes()


def test_export_markdown_escapes_table_pipes_and_newlines(tmp_path):
    case = {
        "case_id": "TC-PIPE",
        "title": "特殊字符",
        "steps": [{"action": "fill", "target": "输入|框", "value": "第一行\n第二行"}],
    }
    output = tmp_path / "pipe.md"
    export_markdown([case], output)
    text = output.read_text(encoding="utf-8")

    assert "输入\\|框" in text
    assert "第一行<br>第二行" in text
    # 原文行没给 → 列内不留裸换行破坏表格
    table_lines = [line for line in text.splitlines() if line.startswith("| 1 |")]
    assert table_lines and "\n" not in table_lines[0]


# ── export_xlsx ───────────────────────────────────────────────────────

def test_export_xlsx_header_equals_columns_and_row_count(tmp_path):
    import openpyxl

    output = tmp_path / "cases.xlsx"
    written = export_xlsx([_case()], output)

    assert written == output
    assert output.is_file()
    wb = openpyxl.load_workbook(output)
    ws = wb.worksheets[0]
    assert ws.title == "cases_review"
    header = [cell.value for cell in ws[1]]
    assert header == list(COLUMNS)
    assert ws.max_row == 1 + 11
    # 表头加粗、冻结首行
    assert all(cell.font.bold for cell in ws[1])
    assert ws.freeze_panes == "A2"
    # 抽查一行内容
    col_index = {name: i for i, name in enumerate(COLUMNS)}
    row2 = [cell.value for cell in ws[2]]
    assert row2[col_index["section"]] == "step"
    assert row2[col_index["action"]] == "page"
    assert row2[col_index["case_id"]] == "TC-EXP-01"
    wb.close()


def test_export_xlsx_empty_cases_writes_header_only(tmp_path):
    import openpyxl

    output = tmp_path / "empty.xlsx"
    export_xlsx([], output)
    wb = openpyxl.load_workbook(output)
    ws = wb.worksheets[0]
    assert ws.max_row == 1
    assert [cell.value for cell in ws[1]] == list(COLUMNS)
    wb.close()


def test_export_xlsx_custom_sheet_name(tmp_path):
    import openpyxl

    output = tmp_path / "custom.xlsx"
    export_xlsx([_case()], output, sheet_name="复核")
    wb = openpyxl.load_workbook(output)
    assert wb.worksheets[0].title == "复核"
    wb.close()


def test_export_bundle_returns_existing_markdown_and_xlsx(tmp_path):
    bundle = export_bundle([_case()], tmp_path / "out")

    assert set(bundle.keys()) == {"markdown", "xlsx"}
    assert bundle["markdown"] == str(tmp_path / "out" / "cases.md")
    assert bundle["xlsx"] == str(tmp_path / "out" / "cases.xlsx")
    assert Path(bundle["markdown"]).is_file()
    assert Path(bundle["xlsx"]).is_file()
    assert "TC-EXP-01" in Path(bundle["markdown"]).read_text(encoding="utf-8")

    custom = export_bundle([_case()], tmp_path / "out2", stem="review")
    assert Path(custom["markdown"]).name == "review.md"
    assert Path(custom["xlsx"]).name == "review.xlsx"
    assert Path(custom["xlsx"]).is_file()


# ── import_exported_xlsx 往返 ─────────────────────────────────────────

def test_import_exported_xlsx_roundtrip_equals_flatten_rows(tmp_path):
    case = _case()
    # 加上以 "=" 开头的值,验证不会被当公式写坏
    case["steps"].append({"action": "fill", "target": "公式框", "value": "=1+1"})
    expected_rows = flatten_case(case)

    output = tmp_path / "roundtrip.xlsx"
    export_xlsx([case], output)
    imported = import_exported_xlsx(output)

    assert len(imported) == len(expected_rows)
    assert [{col: str(row[col]) for col in COLUMNS} for row in imported] == expected_rows
    assert any(row["value"] == "=1+1" for row in imported)


def test_import_exported_xlsx_roundtrip_multiple_cases_and_empty(tmp_path):
    cases = [_case(), {"case_id": "TC-2", "title": "第二条", "source": {"steps": "打开页面"}}]
    expected_rows = [row for case in cases for row in flatten_case(case)]

    output = tmp_path / "multi.xlsx"
    export_xlsx(cases, output)
    assert import_exported_xlsx(output) == expected_rows

    empty = tmp_path / "none.xlsx"
    export_xlsx([], empty)
    assert import_exported_xlsx(empty) == []


# ── 中文内容 & 与现有导入器对齐 ───────────────────────────────────────

def test_chinese_content_preserved_in_markdown_and_xlsx(tmp_path):
    case = {
        "case_id": "TC-CN",
        "title": "中文标题复核",
        "steps": [{"action": "click", "target": "提交申请按钮", "selector": "button.submit"}],
        "oracles": [{"id": "A-1", "subject": "提交结果提示", "operator": "contains",
                     "expected": "提交成功", "proof": "ui"}],
        "open_questions": ["同一批次能否重复提交"],
        "issues": [{"code": "WEAK_SCOPE", "message": "仅按可见文字判断"}],
        "source": {"steps": "1. 点击提交申请按钮", "expected": "页面提示提交成功"},
    }
    bundle = export_bundle([case], tmp_path / "cn")

    md_text = Path(bundle["markdown"]).read_text(encoding="utf-8")
    for snippet in ("中文标题复核", "提交申请按钮", "提交成功", "同一批次能否重复提交",
                    "仅按可见文字判断", "页面提示提交成功"):
        assert snippet in md_text

    imported = import_exported_xlsx(bundle["xlsx"])
    joined = "\n".join(value for row in imported for value in row.values())
    for snippet in ("中文标题复核", "提交申请按钮", "提交成功", "同一批次能否重复提交",
                    "仅按可见文字判断", "页面提示提交成功"):
        assert snippet in joined


def test_exported_xlsx_reimportable_by_case_source_importer(tmp_path):
    """导出列名与 core.case_source 现有 xlsx 导入器对齐(title→name 等可再读入)。"""
    from core import case_source

    output = tmp_path / "reimport.xlsx"
    export_xlsx([_case()], output)

    raws = case_source.read_cases(output)
    assert raws, "现有导入器应能读回 (.xlsx 表头含 title 等它认得的列)"
    assert len(raws) == 11
    first = raws[0]
    assert first.name == "TC-EXP-01 列表页默认展示"
    assert first.case_id == "TC-EXP-01"
    assert first.risk == "read_only"
    assert first.steps_text == "1. 打开列表页\n2. 点击查询按钮\n3. 在名称输入框填写订单A"
    assert first.expected_text.startswith("列表展示 3 列")
    assert first.module == "订单/列表"
