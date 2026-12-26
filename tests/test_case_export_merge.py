"""三.3 用例/场景/步骤反向导出人工复核:字段补全 + 三方语义合并 + sequence 流程文档。

覆盖:
1. 导出列补全:item_index / scenario_type / preconditions / evidence_required /
   fail_policy / clarifications / approval_* / content_hash / version;
2. Markdown 渲染审批、场景、前置条件、必需证据、澄清清单;空用例仍写占位;
3. xlsx 往返(含新列)与 case_source 再读入;
4. case_semantic_flat / rows_semantic_flat 往返不变式;
5. 三方语义合并(原用例 / 导出文件 / 人工修改后):
   - 无变化 → 原样保留、不重审;
   - 人工改字段 → 应用 + changes + 重算 content_hash + needs_reapproval;
   - 冲突 → 保留原用例 + 进 review,非冲突变更照常应用;
   - 双方同改 → 无冲突;
   - 新增 / 删除行;
   - 未知用例进 review;
   - clarifications 非法 JSON → 冲突;
   - 无 approval 不产生重审批;
   - 旧导出缺新列仍可合并;
   - 重新 review_case(accept) 后哈希一致、stale 标记清除;
6. scripts/case_merge.py::run / main(--apply 写回原文件、报告与复核清单);
7. sequence 导出为流程文档(步骤 / 变量 / 清理),case-export --format flow;
8. CLI case-merge 与 case-export --format flow 的参数转发。
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.case_review import review_case  # noqa: E402
from core.case_v2 import content_hash  # noqa: E402
from core.reporting.case_exporter import (  # noqa: E402
    COLUMNS,
    export_markdown,
    export_sequence_flow,
    export_xlsx,
    flatten_case,
    import_exported_xlsx,
)
from core.success_rule import explain_case  # noqa: E402

NEW_COLUMNS = (
    "item_index", "scenario_type", "preconditions", "evidence_required",
    "fail_policy", "clarifications", "approval_status", "approval_reviewer",
    "approval_hash", "content_hash", "version",
)


# ── 构造数据 ──────────────────────────────────────────────────────────

def _base_case() -> dict:
    return {
        "schema_version": 2,
        "case_id": "TC-MERGE-01",
        "title": "TC-MERGE-01 列表页默认展示",
        "risk": "read_only",
        "scenario_type": "read_only",
        "version": "1.2",
        "preconditions": ["已登录采购员账号", "存在至少 1 条需求单"],
        "fail_policy": "stop",
        "traceability": {"requirements": ["REQ-1"], "rules": [], "risks": []},
        "intent": {"under_test": "列表页默认展示", "scenario": "read_only"},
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
        "evidence": {"required": ["screenshot", "api_call"]},
        "clarifications": [
            {"id": "CL-1", "kind": "question", "text": "分页大小是否为 10?",
             "severity": "info", "source_quote": "默认每页展示 10 条",
             "status": "open", "answer": "", "answered_by": "", "answered_at": ""},
            {"id": "CL-2", "kind": "risk", "text": "导出按钮可能未上线",
             "severity": "info", "source_quote": "", "status": "open",
             "answer": "", "answered_by": "", "answered_at": ""},
        ],
        "source": {
            "steps": "1. 打开列表页\n2. 点击查询按钮\n3. 在名称输入框填写订单A",
            "expected": "列表展示 3 列\n首行状态为待处理\n接口返回至少 1 条",
            "module": "订单/列表",
        },
    }


def _approved(case: dict, reviewer: str = "张三") -> dict:
    """走真实 review_case(accept) 写入 human_verified + content_hash。"""
    return review_case(case, decision="accept", reviewer=reviewer, note="初审")


def _row(rows: list[dict], section: str, item_index: int | None = None,
         oracle_id: str = "") -> dict:
    for row in rows:
        if row["section"] != section:
            continue
        if item_index is not None and row.get("item_index") != str(item_index):
            continue
        if oracle_id and row.get("oracle_id") != oracle_id:
            continue
        return row
    raise AssertionError(f"row not found: section={section} index={item_index} id={oracle_id}")


def _blank_row(case: dict, **values: str) -> dict:
    row = {col: "" for col in COLUMNS}
    row.update({"case_id": case["case_id"], "title": case.get("title", "")})
    row.update(values)
    return row


# ── 1. 导出列补全 ─────────────────────────────────────────────────────

def test_columns_include_new_fields_and_keep_case_source_tail():
    for name in NEW_COLUMNS:
        assert name in COLUMNS, name
    # 与 core.case_source.COLUMN_MAP 对齐的 4 列仍在末尾
    assert COLUMNS[-4:] == ("risk", "steps", "expected", "module")
    assert len(COLUMNS) == len(set(COLUMNS))


def test_flatten_fills_new_fields_on_every_row():
    case = _approved(_base_case())
    rows = flatten_case(case)
    assert len(rows) == 3 + 3 + 2 + 2
    items = json.loads(rows[0]["clarifications"])
    assert [item["id"] for item in items] == ["CL-1", "CL-2"]
    assert items[0]["kind"] == "question" and items[1]["kind"] == "risk"
    for row in rows:
        assert list(row.keys()) == list(COLUMNS)
        assert all(isinstance(value, str) for value in row.values())
        assert row["scenario_type"] == "read_only"
        assert row["preconditions"] == "已登录采购员账号\n存在至少 1 条需求单"
        assert row["fail_policy"] == "stop"
        assert row["version"] == "1.2"
        assert row["approval_status"] == "human_verified"
        assert row["approval_reviewer"] == "张三"
        assert row["approval_hash"] == case["approval"]["content_hash"]
        assert row["content_hash"] == content_hash(case)
        # case 级 evidence.required 在前,oracle 派生的必需证据在后,去重保序
        assert row["evidence_required"] == "screenshot,api_call,dom"
        assert row["clarifications"] == rows[0]["clarifications"]
    # item_index 按 section 从 1 递增
    by_section: dict[str, list[str]] = {}
    for row in rows:
        by_section.setdefault(row["section"], []).append(row["item_index"])
    assert by_section == {"step": ["1", "2", "3"], "oracle": ["1", "2", "3"],
                          "open_question": ["1", "2"], "issue": ["1", "2"]}
    # 步骤行仍保留 step_index(向后兼容)
    assert [row["step_index"] for row in rows if row["section"] == "step"] == ["1", "2", "3"]


def test_flatten_new_fields_fallback_when_missing():
    minimal = {"case_id": "TC-MIN", "schema_version": 2,
               "intent": {"scenario": "read_only"},
               "steps": [{"action": "click", "target": "按钮"}]}
    rows = flatten_case(minimal)
    row = rows[0]
    assert row["scenario_type"] == "read_only"          # 回退 intent.scenario
    assert row["preconditions"] == ""
    assert row["evidence_required"] == ""
    assert row["fail_policy"] == ""
    assert row["clarifications"] == ""
    assert row["approval_status"] == ""
    assert row["approval_reviewer"] == ""
    assert row["approval_hash"] == ""
    assert row["content_hash"] == content_hash(minimal)
    assert row["version"] == "2"                        # 回退 schema_version
    assert row["item_index"] == "1"
    # 显式 scenario_type 优先于 intent.scenario;显式 version 优先于 schema_version
    rows = flatten_case({"case_id": "TC-S", "schema_version": 2, "version": "2.1",
                         "scenario_type": "permission",
                         "intent": {"scenario": "read_only"},
                         "steps": [{"action": "click", "target": "x"}]})
    assert rows[0]["scenario_type"] == "permission"
    assert rows[0]["version"] == "2.1"


# ── 2. Markdown 渲染 ──────────────────────────────────────────────────

def test_export_markdown_renders_approval_semantic_fields_and_clarifications(tmp_path):
    case = _approved(_base_case())
    output = tmp_path / "m.md"
    export_markdown([case], output)
    text = output.read_text(encoding="utf-8")

    assert "审批：human_verified" in text
    assert "张三" in text
    assert case["approval"]["content_hash"] in text
    assert "场景：read_only" in text
    assert "版本：1.2" in text
    assert "失败策略：stop" in text
    assert "必需证据：screenshot,api_call,dom" in text
    assert "前置条件：已登录采购员账号；存在至少 1 条需求单" in text
    assert "### 澄清清单" in text
    assert "CL-1" in text and "分页大小是否为 10?" in text
    assert "CL-2" in text and "导出按钮可能未上线" in text
    # 原有结构未变
    assert "| 序号 | 动作 | 目标 | 值 | 选择器 |" in text
    assert "| id | proof | operator | expected | subject |" in text


def test_export_markdown_empty_case_still_uses_none_marker(tmp_path):
    output = tmp_path / "empty.md"
    export_markdown([{"case_id": "TC-EMPTY", "title": "空用例", "source": {}}], output)
    text = output.read_text(encoding="utf-8")
    assert "场景：（无）" in text
    assert "审批：（无）" in text
    assert "### 澄清清单" in text
    assert "| 序号 |" not in text and "| id |" not in text
    assert text.count("（无）") >= 10


# ── 3. xlsx 往返 ──────────────────────────────────────────────────────

def test_xlsx_roundtrip_keeps_new_columns_and_case_source_import(tmp_path):
    from core import case_source

    case = _approved(_base_case())
    path = tmp_path / "c.xlsx"
    export_xlsx([case], path)
    rows = import_exported_xlsx(path)
    assert rows == flatten_case(case)
    assert rows[0]["approval_status"] == "human_verified"
    assert rows[0]["content_hash"] == content_hash(case)
    assert json.loads(rows[0]["clarifications"])[1]["id"] == "CL-2"

    raws = case_source.read_cases(path)
    assert raws and len(raws) == len(rows)
    assert raws[0].name == case["title"]
    assert raws[0].risk == "read_only"
    assert "已登录采购员账号" in raws[0].preconditions
    assert raws[0].steps_text.startswith("1. 打开列表页")


# ── 4. 语义扁平化往返不变式 ───────────────────────────────────────────

def test_semantic_flat_roundtrip_through_rows():
    from core.case_export_merge import case_semantic_flat, rows_semantic_flat

    case = _approved(_base_case())
    flat = case_semantic_flat(case)
    assert flat["title"] == "TC-MERGE-01 列表页默认展示"
    assert flat["risk"] == "read_only"
    assert flat["scenario_type"] == "read_only"
    assert flat["preconditions"] == "已登录采购员账号\n存在至少 1 条需求单"
    assert flat["fail_policy"] == "stop"
    assert json.loads(flat["clarifications"])[0]["id"] == "CL-1"
    assert flat["steps[0].action"] == "page"
    assert flat["steps[1].target"] == "查询按钮"
    assert flat["steps[1].selector"] == "button.query"
    assert flat["oracles[A-001].expected"] == "true"
    assert flat["oracles[A-003].expected"] == "1"
    assert flat["oracles[A-002].proof"] == "ui"
    assert flat["open_questions[0]"] == "默认每页展示 10 条"
    assert flat["open_questions[1]"] == "是否支持导出"
    assert flat["issues[0].code"] == "WEAK_SCOPE"
    assert flat["issues[0].message"] == "只按页面文字可见判断，未限定行/列"
    assert flat["issues[1].message"] == "无法转成可判定的页面断言"

    # flatten_case → rows_semantic_flat 必须还原出完全相同的语义字典
    assert rows_semantic_flat(flatten_case(case)) == {case["case_id"]: flat}


def test_rows_semantic_flat_supports_multiple_cases_and_old_export_without_item_index():
    from core.case_export_merge import rows_semantic_flat

    first = _base_case()
    second = _base_case()
    second["case_id"] = "TC-MERGE-02"
    rows = flatten_case(first) + flatten_case(second)
    flat = rows_semantic_flat(rows)
    assert list(flat) == ["TC-MERGE-01", "TC-MERGE-02"]
    # 去掉 item_index(旧导出)仍按 step_index / oracle_id / 出现顺序对齐
    old_rows = [{k: v for k, v in row.items() if k != "item_index"} for row in rows]
    old_flat = rows_semantic_flat(old_rows)
    assert old_flat["TC-MERGE-01"]["steps[1].target"] == "查询按钮"
    assert old_flat["TC-MERGE-01"]["oracles[A-002].expected"] == "待处理"
    assert old_flat["TC-MERGE-01"]["open_questions[1]"] == "是否支持导出"
    assert old_flat["TC-MERGE-02"]["issues[1].code"] == "NOT_OBSERVABLE"


# ── 5. 三方语义合并 ───────────────────────────────────────────────────

def test_three_way_merge_no_change_keeps_case_identical():
    from core.case_export_merge import three_way_merge

    case = _approved(_base_case())
    rows = flatten_case(case)
    result = three_way_merge([case], exported_rows=rows,
                             modified_rows=copy.deepcopy(rows))

    assert result["schema_version"] == 1
    assert result["merged"] == []
    assert result["unchanged"] == [case["case_id"]]
    assert result["changes"] == []
    assert result["conflicts"] == []
    assert result["reapproval_required"] == []
    assert result["review"] == []
    assert result["unknown_cases"] == []
    assert result["cases"] == [case]
    assert result["cases"][0] is not case  # 不改入参


def test_three_way_merge_applies_edits_and_flags_reapproval():
    from core.case_export_merge import three_way_merge

    case = _approved(_base_case())
    exported = flatten_case(case)
    modified = copy.deepcopy(exported)
    _row(modified, "step", 2)["target"] = "查询按钮V2"
    _row(modified, "oracle", oracle_id="A-001")["oracle_expected"] = "false"
    _row(modified, "oracle", oracle_id="A-002")["oracle_expected"] = "已处理"
    _row(modified, "open_question", 1)["open_question"] = "默认每页展示 20 条"
    _row(modified, "issue", 1)["issue_message"] = "限定首行与状态列"
    for row in modified:
        row["title"] = "TC-MERGE-01 列表页默认展示（人工修订）"
        row["risk"] = "write"

    result = three_way_merge([case], exported_rows=exported, modified_rows=modified)

    assert result["merged"] == [case["case_id"]]
    assert result["unchanged"] == []
    assert result["conflicts"] == []
    merged = result["cases"][0]
    assert merged["title"] == "TC-MERGE-01 列表页默认展示（人工修订）"
    assert merged["risk"] == "write"
    assert merged["steps"][1]["target"] == "查询按钮V2"
    assert merged["oracles"][0]["expected"] is False
    assert merged["oracles"][1]["expected"] == "已处理"
    assert merged["open_questions"][0] == "默认每页展示 20 条"
    assert merged["issues"][0]["message"] == "限定首行与状态列"
    # 未改的字段保持原值 / 原类型
    assert merged["steps"][0]["target"] == "https://example.test/list"
    assert merged["steps"][1]["selector"] == "button.query"
    assert merged["oracles"][2]["expected"] == 1
    assert merged["open_questions"][1] == case["open_questions"][1]
    # 非导出列的其它字段原样保留
    assert merged["traceability"] == case["traceability"]
    assert merged["source"] == case["source"]
    assert merged["clarifications"] == case["clarifications"]

    fields = {item["field"] for item in result["changes"]}
    assert {"title", "risk", "steps[1].target", "oracles[A-001].expected",
            "oracles[A-002].expected", "open_questions[0]", "issues[0].message"} <= fields
    assert all(item["case_id"] == case["case_id"] for item in result["changes"])

    # 变更后重算 content_hash → 必须重新审批
    new_hash = content_hash(merged)
    old_hash = case["approval"]["content_hash"]
    assert new_hash != old_hash
    assert merged["approval"]["status"] == "needs_reapproval"
    assert merged["approval"]["previous_status"] == "human_verified"
    assert merged["approval"]["content_hash"] == old_hash
    assert merged["approval"]["current_hash"] == new_hash
    assert merged["approval"]["stale"] is True
    assert merged["approval"]["reviewer"] == "张三"
    assert result["reapproval_required"] == [{
        "case_id": case["case_id"], "previous_status": "human_verified",
        "previous_hash": old_hash, "new_hash": new_hash}]
    assert any(item["type"] == "reapproval" and item["case_id"] == case["case_id"]
               for item in result["review"])

    # explain_case: 哈希不一致 + 需要重新审批 warning
    report = explain_case(merged)
    assert report["approval"]["status"] == "needs_reapproval"
    assert report["approval"]["hash_match"] is False
    assert any("需要重新审批" in warning for warning in report["warnings"])

    # 重新人工复核 accept 后: 哈希一致、stale 标记清除、warning 消失
    reapproved = review_case(merged, decision="accept", reviewer="李四", note="复核通过")
    assert reapproved["approval"]["status"] == "human_verified"
    assert reapproved["approval"]["content_hash"] == new_hash
    assert reapproved["approval"]["reviewer"] == "李四"
    for stale_key in ("stale", "current_hash", "previous_status"):
        assert stale_key not in reapproved["approval"]
    after = explain_case(reapproved)
    assert after["approval"]["hash_match"] is True
    assert not any("需要重新审批" in warning for warning in after["warnings"])


def test_three_way_merge_conflict_keeps_original_and_routes_to_review():
    from core.case_export_merge import three_way_merge

    exported_case = _approved(_base_case())
    exported_case["title"] = "TC-MERGE-01 导出时的标题"
    exported_rows = flatten_case(exported_case)

    original = _approved(_base_case())
    original["title"] = "TC-MERGE-01 仓库当前标题"
    original["approval"]["content_hash"] = content_hash(original)

    modified = copy.deepcopy(exported_rows)
    for row in modified:
        row["title"] = "TC-MERGE-01 人工修改标题"   # 与仓库当前冲突
        row["risk"] = "write"                       # 非冲突变更: 原用例与导出基线一致

    result = three_way_merge([original], exported_rows=exported_rows,
                             modified_rows=modified)
    assert len(result["conflicts"]) == 1
    conflict = result["conflicts"][0]
    assert conflict["case_id"] == original["case_id"]
    assert conflict["field"] == "title"
    assert conflict["base"] == "TC-MERGE-01 导出时的标题"
    assert conflict["original"] == "TC-MERGE-01 仓库当前标题"
    assert conflict["modified"] == "TC-MERGE-01 人工修改标题"
    assert conflict["reason"]
    assert any(item["type"] == "conflict" and item["field"] == "title"
               for item in result["review"])

    merged = result["cases"][0]
    assert merged["title"] == "TC-MERGE-01 仓库当前标题"  # 冲突保留原用例
    assert merged["risk"] == "write"                      # 非冲突变更仍应用
    changed = {item["field"] for item in result["changes"]}
    assert "risk" in changed and "title" not in changed
    assert result["reapproval_required"] and result["reapproval_required"][0]["case_id"] == original["case_id"]


def test_three_way_merge_identical_change_on_both_sides_is_not_conflict():
    from core.case_export_merge import three_way_merge

    exported_case = _approved(_base_case())
    exported_case["title"] = "旧标题"
    exported_rows = flatten_case(exported_case)

    original = _approved(_base_case())
    modified = copy.deepcopy(exported_rows)
    for row in modified:
        row["title"] = original["title"]  # 人工改成和仓库当前一致

    result = three_way_merge([original], exported_rows=exported_rows,
                             modified_rows=modified)
    assert result["conflicts"] == []
    assert result["changes"] == []
    assert result["merged"] == []
    assert result["unchanged"] == [original["case_id"]]
    assert result["cases"][0] == original


def test_three_way_merge_keeps_original_when_human_did_not_touch_drifted_field():
    from core.case_export_merge import three_way_merge

    exported_case = _approved(_base_case())
    exported_case["title"] = "导出时的旧标题"
    exported_rows = flatten_case(exported_case)

    original = _approved(_base_case())   # 仓库里 title 已更新
    modified = copy.deepcopy(exported_rows)
    for row in modified:
        row["risk"] = "write"            # 人工只改 risk,没动 title

    result = three_way_merge([original], exported_rows=exported_rows,
                             modified_rows=modified)
    assert result["conflicts"] == []
    merged = result["cases"][0]
    assert merged["title"] == original["title"]   # 保留仓库当前
    assert merged["risk"] == "write"
    changed = {item["field"] for item in result["changes"]}
    assert "risk" in changed and "title" not in changed


def test_three_way_merge_applies_added_and_deleted_rows():
    from core.case_export_merge import three_way_merge

    case = _approved(_base_case())
    rows = flatten_case(case)
    modified = [dict(row) for row in rows]
    modified = [row for row in modified
                if not (row["section"] == "step" and row["item_index"] == "2")]
    modified = [row for row in modified
                if not (row["section"] == "oracle" and row["oracle_id"] == "A-002")]
    modified = [row for row in modified
                if not (row["section"] == "issue" and row["item_index"] == "2")]
    modified.append(_blank_row(case, section="step", item_index="4", step_index="4",
                               action="click", target="导出按钮",
                               selector="button.export"))
    modified.append(_blank_row(case, section="oracle", item_index="4",
                               oracle_id="A-004", oracle_subject="导出文件名",
                               oracle_operator="contains", oracle_expected="订单列表",
                               oracle_proof="ui"))
    modified.append(_blank_row(case, section="open_question", item_index="3",
                               open_question="导出是否异步?"))

    result = three_way_merge([case], exported_rows=rows, modified_rows=modified)
    assert result["conflicts"] == []
    merged = result["cases"][0]
    assert [step.get("target") for step in merged["steps"]] == [
        "https://example.test/list", "名称输入框", "导出按钮"]
    assert [oracle["id"] for oracle in merged["oracles"]] == ["A-001", "A-003", "A-004"]
    assert merged["oracles"][2] == {"id": "A-004", "subject": "导出文件名",
                                    "operator": "contains", "expected": "订单列表",
                                    "proof": "ui"}
    assert merged["open_questions"] == [
        "默认每页展示 10 条",
        {"text": "是否支持导出", "line": "分页控件显示当前第 1 页"},
        "导出是否异步?",
    ]
    assert [issue["code"] for issue in merged["issues"]] == ["WEAK_SCOPE"]
    fields = {item["field"] for item in result["changes"]}
    assert {"steps[1]", "oracles[A-002]", "issues[1]",
            "steps[3]", "oracles[A-004]", "open_questions[2]"} <= fields
    deleted = next(item for item in result["changes"] if item["field"] == "steps[1]")
    assert deleted["merged"] == "" and "查询按钮" in deleted["base"]
    added = next(item for item in result["changes"] if item["field"] == "steps[3]")
    assert added["base"] == "" and "导出按钮" in added["merged"]
    assert result["reapproval_required"]


def test_three_way_merge_reports_unknown_cases_in_review():
    from core.case_export_merge import three_way_merge

    case = _approved(_base_case())
    rows = flatten_case(case)
    ghost = dict(rows[0])
    ghost.update({"case_id": "TC-GHOST", "title": "人工新增用例", "section": "step",
                  "item_index": "1", "step_index": "1", "action": "click", "target": "x"})
    result = three_way_merge([case], exported_rows=rows, modified_rows=rows + [ghost])
    assert result["unknown_cases"] == ["TC-GHOST"]
    assert any(item["type"] == "unknown_case" and item["case_id"] == "TC-GHOST"
               for item in result["review"])
    assert [c["case_id"] for c in result["cases"]] == [case["case_id"]]
    assert result["merged"] == []


def test_three_way_merge_invalid_clarifications_is_conflict():
    from core.case_export_merge import three_way_merge

    case = _approved(_base_case())
    rows = flatten_case(case)

    modified = copy.deepcopy(rows)
    for row in modified:
        row["clarifications"] = "{not-json"
    result = three_way_merge([case], exported_rows=rows, modified_rows=modified)
    assert [c["field"] for c in result["conflicts"]] == ["clarifications"]
    assert result["conflicts"][0]["reason"]
    assert result["cases"][0]["clarifications"] == case["clarifications"]
    assert any(item["type"] == "conflict" and item["field"] == "clarifications"
               for item in result["review"])

    # 合法 JSON 但不是对象数组 → 同样进冲突
    modified2 = copy.deepcopy(rows)
    for row in modified2:
        row["clarifications"] = json.dumps(["不是对象"], ensure_ascii=False)
    result2 = three_way_merge([case], exported_rows=rows, modified_rows=modified2)
    assert [c["field"] for c in result2["conflicts"]] == ["clarifications"]

    # 枚举非法 → 冲突
    modified3 = copy.deepcopy(rows)
    bad_items = json.loads(rows[0]["clarifications"])
    bad_items[0]["kind"] = "unknown-kind"
    for row in modified3:
        row["clarifications"] = json.dumps(bad_items, ensure_ascii=False)
    result3 = three_way_merge([case], exported_rows=rows, modified_rows=modified3)
    assert [c["field"] for c in result3["conflicts"]] == ["clarifications"]


def test_three_way_merge_applies_edited_clarifications():
    from core.case_export_merge import three_way_merge

    case = _approved(_base_case())
    rows = flatten_case(case)
    items = json.loads(rows[0]["clarifications"])
    items[0]["status"] = "answered"
    items[0]["answer"] = "是,默认 10 条"
    items[0]["answered_by"] = "刘四星"
    modified = copy.deepcopy(rows)
    for row in modified:
        row["clarifications"] = json.dumps(items, ensure_ascii=False, sort_keys=True)

    result = three_way_merge([case], exported_rows=rows, modified_rows=modified)
    assert result["conflicts"] == []
    merged = result["cases"][0]
    assert merged["clarifications"][0]["status"] == "answered"
    assert merged["clarifications"][0]["answer"] == "是,默认 10 条"
    assert merged["clarifications"][0]["answered_by"] == "刘四星"
    assert merged["clarifications"][1] == case["clarifications"][1]
    assert any(item["field"] == "clarifications" for item in result["changes"])


def test_three_way_merge_applies_preconditions_and_scenario_and_fail_policy():
    from core.case_export_merge import three_way_merge

    case = _approved(_base_case())
    rows = flatten_case(case)
    modified = copy.deepcopy(rows)
    for row in modified:
        row["preconditions"] = "第一条前置\n第二条前置\n第三条前置"
        row["scenario_type"] = "permission"
        row["fail_policy"] = "continue"
    result = three_way_merge([case], exported_rows=rows, modified_rows=modified)
    assert result["conflicts"] == []
    merged = result["cases"][0]
    assert merged["preconditions"] == ["第一条前置", "第二条前置", "第三条前置"]
    assert merged["scenario_type"] == "permission"
    assert merged["fail_policy"] == "continue"
    assert "preconditions" in {c["field"] for c in result["changes"]}
    assert "scenario_type" in {c["field"] for c in result["changes"]}
    assert "fail_policy" in {c["field"] for c in result["changes"]}


def test_three_way_merge_without_approval_does_not_require_reapproval():
    from core.case_export_merge import three_way_merge

    case = _base_case()  # 没有 approval
    rows = flatten_case(case)
    modified = copy.deepcopy(rows)
    for row in modified:
        row["title"] = "改名了"
    result = three_way_merge([case], exported_rows=rows, modified_rows=modified)
    merged = result["cases"][0]
    assert merged["title"] == "改名了"
    assert "approval" not in merged
    assert result["reapproval_required"] == []
    assert result["review"] == []


def test_three_way_merge_defaults_baseline_to_current_case():
    from core.case_export_merge import three_way_merge

    case = _approved(_base_case())
    modified = copy.deepcopy(flatten_case(case))
    for row in modified:
        row["risk"] = "write"
    result = three_way_merge([case], modified_rows=modified)
    assert result["conflicts"] == []
    assert result["cases"][0]["risk"] == "write"
    assert result["merged"] == [case["case_id"]]


def test_three_way_merge_tolerates_old_export_without_new_columns():
    from core.case_export_merge import three_way_merge

    case = _approved(_base_case())
    rows = flatten_case(case)
    old_rows = [{k: v for k, v in row.items() if k not in NEW_COLUMNS} for row in rows]
    modified = copy.deepcopy(old_rows)
    modified[1]["target"] = "查询按钮V3"

    result = three_way_merge([case], exported_rows=old_rows, modified_rows=modified)
    assert result["conflicts"] == []
    merged = result["cases"][0]
    assert merged["steps"][1]["target"] == "查询按钮V3"
    assert merged["preconditions"] == case["preconditions"]
    assert merged["clarifications"] == case["clarifications"]
    assert merged["scenario_type"] == case["scenario_type"]


# ── 6. scripts/case_merge.py ──────────────────────────────────────────

def test_case_merge_run_exports_merged_cases_report_and_review(tmp_path):
    from scripts import case_export as ce
    from scripts import case_merge as cm

    cases_dir = tmp_path / "cases"
    cases_dir.mkdir()
    case = _approved(_base_case())
    (cases_dir / "TC-MERGE-01.yaml").write_text(
        yaml.safe_dump(case, allow_unicode=True, sort_keys=False), encoding="utf-8")
    plain = _base_case()
    plain["case_id"] = "TC-MERGE-02"
    plain["title"] = "第二条用例"
    (cases_dir / "TC-MERGE-02.yaml").write_text(
        yaml.safe_dump(plain, allow_unicode=True, sort_keys=False), encoding="utf-8")

    # 1) 导出 xlsx → 人工改 xlsx 行 → 合并(不写回原文件)
    export = ce.run(cases_dir, out=tmp_path / "exports", fmt="xlsx", stem="review")
    xlsx = Path(export["written"]["xlsx"])
    modified_rows = import_exported_xlsx(xlsx)
    _row(modified_rows, "step", 2)["target"] = "查询按钮V2"
    for row in modified_rows:
        if row["case_id"] == "TC-MERGE-01" and row["section"] == "step":
            row["target"] = ("查询按钮V2" if row["step_index"] == "2" else row["target"])
    modified_path = tmp_path / "modified.json"
    modified_path.write_text(json.dumps(modified_rows, ensure_ascii=False), encoding="utf-8")

    out = tmp_path / "merge"
    result = cm.run(cases_dir, modified=modified_path, exported=xlsx, out=out, apply=False)
    assert result["schema_version"] == 1
    assert result["merged"] == ["TC-MERGE-01"]
    assert result["unchanged"] == ["TC-MERGE-02"]
    assert result["conflicts"] == []
    assert len(result["reapproval_required"]) == 1
    assert set(result["written"]) == {"cases", "report", "review"}
    merged_dir = Path(result["written"]["cases"])
    merged_case = yaml.safe_load(
        (merged_dir / "TC-MERGE-01.yaml").read_text(encoding="utf-8"))
    assert merged_case["steps"][1]["target"] == "查询按钮V2"
    assert merged_case["approval"]["status"] == "needs_reapproval"
    assert (merged_dir / "TC-MERGE-02.yaml").is_file()
    # 原用例未被改动(--apply 未给)
    original_case = yaml.safe_load(
        (cases_dir / "TC-MERGE-01.yaml").read_text(encoding="utf-8"))
    assert original_case["steps"][1]["target"] == "查询按钮"
    assert original_case["approval"]["status"] == "human_verified"

    report = json.loads(Path(result["written"]["report"]).read_text(encoding="utf-8"))
    assert report["merged"] == ["TC-MERGE-01"]
    assert report["reapproval_required"][0]["case_id"] == "TC-MERGE-01"
    assert "cases" not in report
    review_text = Path(result["written"]["review"]).read_text(encoding="utf-8")
    assert "TC-MERGE-01" in review_text
    assert "重新审批" in review_text
    assert "steps[1].target" in review_text

    # 2) --apply 写回原文件
    cm.run(cases_dir, modified=modified_path, exported=xlsx, out=tmp_path / "merge2",
           apply=True)
    applied = yaml.safe_load((cases_dir / "TC-MERGE-01.yaml").read_text(encoding="utf-8"))
    assert applied["steps"][1]["target"] == "查询按钮V2"
    assert applied["approval"]["status"] == "needs_reapproval"
    # 未改动的用例文件不被重写
    untouched = yaml.safe_load((cases_dir / "TC-MERGE-02.yaml").read_text(encoding="utf-8"))
    assert untouched == plain


def test_case_merge_main_errors_and_json_output(tmp_path, capsys):
    from scripts import case_merge as cm

    cases_dir = tmp_path / "cases"
    cases_dir.mkdir()
    case = _approved(_base_case())
    (cases_dir / "TC-MERGE-01.yaml").write_text(
        yaml.safe_dump(case, allow_unicode=True, sort_keys=False), encoding="utf-8")
    rows = flatten_case(case)
    for row in rows:
        row["title"] = "新标题"
    modified_path = tmp_path / "modified.json"
    modified_path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")

    assert cm.main(["--cases", str(tmp_path / "missing.yaml"),
                    "--modified", str(modified_path)]) == 2
    assert cm.main(["--cases", str(cases_dir),
                    "--modified", str(tmp_path / "missing.json")]) == 2
    assert cm.main(["--cases", str(cases_dir), "--modified", str(modified_path),
                    "--out", str(tmp_path / "out"), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["merged"] == ["TC-MERGE-01"]
    assert payload["reapproval_required"][0]["previous_status"] == "human_verified"
    assert "cases" not in payload


# ── 7. sequence 导出为流程文档 ────────────────────────────────────────

def _suite_dir(tmp_path: Path) -> Path:
    suite_dir = tmp_path / "suite"
    (suite_dir / "cases").mkdir(parents=True)
    suite = {
        "schema_version": 1,
        "suite_id": "demo-flow",
        "suite_name": "示例流程套件",
        "version": "1.0",
        "environment": "test",
        "sequences": [{
            "sequence_id": "refund-flow",
            "goal": "已支付订单→退款→对账",
            "fail_policy": "stop",
            "cleanup_scope": "sequence",
            "preconditions": ["存在一笔已支付订单"],
            "steps": [
                {"step_id": "create", "case_key": "TC01"},
                {"step_id": "pay", "case_key": "TC02",
                 "inputs": {"order_id": "${seq.create.order_id}"}},
                {"case_key": "TC03"},
            ],
        }],
    }
    (suite_dir / "suite.yaml").write_text(
        yaml.safe_dump(suite, allow_unicode=True, sort_keys=False), encoding="utf-8")
    cases = (
        ("TC01", "创建订单",
         {"strategy": "marker", "targets": [{"table": "t_order", "column": "remark"}]}),
        ("TC02", "支付订单", {"strategy": "marker", "targets": []}),
        ("TC03", "对账", None),
    )
    for key, title, cleanup in cases:
        case = {"case_id": f"demo-flow/{key}", "title": title, "version": "1.0",
                "source": {"case_key": key}}
        if cleanup is not None:
            case["cleanup"] = cleanup
        (suite_dir / "cases" / f"{key}.yaml").write_text(
            yaml.safe_dump(case, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return suite_dir


def test_load_sequences_and_export_flow_document(tmp_path):
    from scripts.case_export import load_sequences

    suite_dir = _suite_dir(tmp_path)
    sequences, cases = load_sequences(suite_dir)
    assert [s["sequence_id"] for s in sequences] == ["refund-flow"]
    assert len(cases) == 3

    output = tmp_path / "flow.md"
    written = export_sequence_flow(sequences, cases, output)
    assert written == output
    text = output.read_text(encoding="utf-8")

    assert "流程数：1" in text
    assert "## refund-flow" in text
    assert "已支付订单→退款→对账" in text
    assert "失败策略：stop" in text
    assert "清理范围：sequence" in text
    assert "存在一笔已支付订单" in text
    # 步骤表:step_id / case_key / 用例标题 / 输入 / 依赖
    assert "| 序号 | step_id | case_key | 用例标题 | 输入 | 依赖步骤 |" in text
    assert "| 1 | create | TC01 | 创建订单 | （无） | （无） |" in text
    assert "| 2 | pay | TC02 | 支付订单 | order_id=${seq.create.order_id} | create.order_id |" in text
    assert "| 3 | TC03 | TC03 | 对账 | （无） | （无） |" in text
    # 变量表
    assert "### 变量" in text
    assert "| 变量 | 来源步骤 | 输出名 | 使用步骤 |" in text
    assert "| ${seq.create.order_id} | create | order_id | pay |" in text
    # 清理段
    assert "### 清理" in text
    assert "整条序列结束后统一清理" in text
    assert "strategy=marker" in text
    assert "t_order.remark" in text
    assert "未声明清理" in text

    # 确定性:同一输入两次导出逐字节相同
    second = tmp_path / "flow2.md"
    export_sequence_flow(sequences, cases, second)
    assert second.read_bytes() == output.read_bytes()


def test_export_sequence_flow_empty_input(tmp_path):
    output = tmp_path / "empty.md"
    export_sequence_flow([], [], output)
    text = output.read_text(encoding="utf-8")
    assert "流程数：0" in text
    assert "（无）" in text


def test_case_export_run_flow_format_and_errors(tmp_path):
    from scripts import case_export as ce

    suite_dir = _suite_dir(tmp_path)
    result = ce.run(suite_dir, out=tmp_path / "out", fmt="flow", stem="demo")
    assert result["format"] == "flow"
    assert result["count"] == 1
    assert set(result["written"]) == {"flow"}
    flow_path = Path(result["written"]["flow"])
    assert flow_path.is_file()
    assert "refund-flow" in flow_path.read_text(encoding="utf-8")

    # 没有 sequences 的输入 → 报错而不是静默产出空文档
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "a.yaml").write_text(
        yaml.safe_dump({"case_id": "X", "title": "t"}, allow_unicode=True), encoding="utf-8")
    with pytest.raises(ValueError):
        ce.run(plain, out=tmp_path / "out2", fmt="flow")
    assert ce.main(["--cases", str(plain), "--format", "flow",
                    "--out", str(tmp_path / "out3")]) == 2


# ── 8. CLI 转发 ───────────────────────────────────────────────────────

def test_cli_exposes_case_merge_and_forwards_arguments(monkeypatch):
    import crosscheck_app.cli as cli

    parser = cli.build_parser()
    action = next(a for a in parser._actions if a.dest == "command")
    assert "case-merge" in action.choices

    captured = {}

    def fake_run(name, arguments):
        captured["script"] = name
        captured["arguments"] = arguments
        return 0

    monkeypatch.setattr(cli, "_run", fake_run)
    assert cli.dispatch(parser.parse_args([
        "case-merge", "--cases", "c.yaml", "--modified", "m.xlsx",
        "--exported", "e.xlsx", "--out", "odir", "--apply", "--json"])) == 0
    assert captured["script"] == "scripts/case_merge.py"
    args = captured["arguments"]
    assert args[args.index("--cases") + 1] == "c.yaml"
    assert args[args.index("--modified") + 1] == "m.xlsx"
    assert args[args.index("--exported") + 1] == "e.xlsx"
    assert args[args.index("--out") + 1] == "odir"
    assert "--apply" in args and "--json" in args

    captured.clear()
    assert cli.dispatch(parser.parse_args([
        "case-merge", "--cases", "c.yaml", "--modified", "m.xlsx"])) == 0
    assert "--apply" not in captured["arguments"]
    assert "--exported" not in captured["arguments"]


def test_cli_case_export_forwards_flow_format(monkeypatch):
    import crosscheck_app.cli as cli

    captured = {}

    def fake_run(name, arguments):
        captured["script"] = name
        captured["arguments"] = arguments
        return 0

    monkeypatch.setattr(cli, "_run", fake_run)
    parser = cli.build_parser()
    assert cli.dispatch(parser.parse_args([
        "case-export", "--cases", "suite-dir", "--format", "flow",
        "--out", "odir", "--stem", "demo"])) == 0
    assert captured["script"] == "scripts/case_export.py"
    args = captured["arguments"]
    assert args[args.index("--format") + 1] == "flow"
    assert args[args.index("--cases") + 1] == "suite-dir"
