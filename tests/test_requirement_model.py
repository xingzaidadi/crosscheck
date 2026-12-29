"""Phase 1 一.3 requirement_model:多源输入、六类条目、溯源 span/hash、覆盖闭环与门禁。"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from core import requirement_model as rm

PRD = """# 订单管理

## 5.2 订单列表
- 角色：销售员，在「订单列表」页面中仅审批中的订单才可展示作废按钮
- 角色：销售员，在「订单列表」页面中禁止删除已完成的订单
- 角色：销售员，若金额超过 1000 则在「订单列表」页面中需经理审批
- 角色：销售员，在「订单列表」页面中应展示订单编号
- 订单状态：草稿，审批中，已完成，已作废
- 点击作废按钮后订单状态变更为已作废
- 订单编号必填，最大长度 20
- 数量 >= 1 且 <= 999
- 优先级枚举值：普通、加急

## 7. 权限说明
- 销售员可以查看自己的订单
- 系统管理员可以查看全部订单
- 审核员和复核员不能删除订单
"""


def test_locate_quote_exact_and_whitespace():
    text = "第一行\n  角色：销售员，在「订单列表」页面中仅审批中的订单才可展示作废按钮  \n"
    exact = rm.locate_quote(text, "仅审批中的订单才可展示作废按钮")
    assert exact is not None
    assert exact["exact"] is True
    assert exact["line"] == 2
    assert text[exact["start"]:exact["end"]] == "仅审批中的订单才可展示作废按钮"
    # 空白归一化:换行/多空格视为一个空格
    spaced = rm.locate_quote("a   b\n c", "a b c")
    assert spaced is not None and spaced["exact"] is False
    assert rm.locate_quote(text, "根本不存在的引用") is None
    assert rm.locate_quote(text, "") is None


def test_locate_quote_prefers_hint_line():
    text = "同一行\n同一行\n"
    first = rm.locate_quote(text, "同一行", line=2)
    assert first["line"] == 2
    assert first["start"] == 4


def test_extract_prd_items_kinds_and_traceability():
    model = rm.extract_items(PRD, source_type="prd", module="order")
    assert model["schema_version"] == 1
    assert model["source_type"] == "prd"
    assert model["total"] == len(model["items"])
    kinds = {item["kind"] for item in model["items"]}
    assert {"rule", "state_machine", "field_constraint", "permission", "action", "entity"} <= kinds
    ids = [item["id"] for item in model["items"]]
    assert len(ids) == len(set(ids))
    assert all(item_id.startswith("REQ-") for item_id in ids)
    for item in model["items"]:
        assert item["source_quote"]
        assert item["source_quote"] in PRD
        span = item["span"]
        assert span["start"] >= 0 and span["end"] > span["start"]
        assert span["line"] >= 1
        assert PRD[span["start"]:span["end"]].strip() == item["source_quote"].strip()
        assert item["hash"] == rm.item_hash(item)
        assert 0.0 <= item["confidence"] <= 1.0
        assert item["status"] in rm.ITEM_STATUSES
        assert rm.validate_item(item) == []
        assert rm.verify_item_quote(item, PRD) is True
    rule_items = [i for i in model["items"] if i["kind"] == "rule"]
    assert len(rule_items) == 4
    assert {i["rules"][0] for i in rule_items} == {
        "only_when", "must_not", "conditional", "must_show"}
    assert all(i["status"] == "ready" for i in rule_items)


def test_extract_prd_state_machine_and_constraints():
    model = rm.extract_items(PRD, source_type="prd", module="order")
    states = [i for i in model["items"]
              if i["kind"] == "state_machine" and i["constraints"]
              and i["constraints"][0].get("type") == "states"]
    assert states, "应抽取状态枚举"
    assert states[0]["constraints"][0]["values"] == ["草稿", "审批中", "已完成", "已作废"]
    transitions = [i for i in model["items"]
                   if i["kind"] == "state_machine" and i["constraints"]
                   and i["constraints"][0].get("type") == "transition"]
    assert any(t["constraints"][0]["to"] == "已作废" for t in transitions)
    constraints = [c for i in model["items"] if i["kind"] == "field_constraint"
                   for c in i["constraints"]]
    by_field = {c["field"]: c for c in constraints if c.get("field")}
    assert by_field["订单编号"]["required"] is True
    assert by_field["订单编号"]["max_length"] == 20
    assert by_field["数量"]["min"] == 1 and by_field["数量"]["max"] == 999
    assert by_field["优先级"]["values"] == ["普通", "加急"]


def test_extract_prd_permission_matrix():
    model = rm.extract_items(PRD, source_type="prd", module="order")
    perms = [i for i in model["items"] if i["kind"] == "permission"]
    assert len(perms) >= 3
    roles = {r for p in perms for r in p["constraints"][0]["roles"]}
    assert {"销售员", "系统管理员", "审核员", "复核员"} <= roles
    assert any("不能" in p["constraints"][0]["effect"] or p["constraints"][0].get("allowed") is False
               for p in perms)


def test_extract_prd_dedup_and_entities():
    model = rm.extract_items(PRD, source_type="prd", module="order")
    texts = [(i["kind"], i["text"]) for i in model["items"]]
    assert len(texts) == len(set(texts))
    entities = [i for i in model["items"] if i["kind"] == "entity"]
    assert any("订单列表" in e["entities"] for e in entities)
    actions = [i for i in model["items"] if i["kind"] == "action"]
    assert any("作废按钮" in a["entities"] for a in actions)


def test_extract_empty_input():
    model = rm.extract_items("", source_type="prd")
    assert model["total"] == 0
    assert model["items"] == []


def test_to_intake_compatible_with_existing_intake_helpers():
    from core.requirement_intake import coverage_report, draft_cases

    model = rm.extract_items(PRD, source_type="prd", module="order")
    intake = rm.to_intake(model)
    assert intake["total"] == len(model["items"])
    assert intake["source"] == "prd"
    rule_ids = {i["id"] for i in model["items"] if i["kind"] == "rule"}
    ready = [i for i in intake["items"] if i["req_id"] in rule_ids]
    assert all(i["status"] == "ready" for i in ready)
    drafts = draft_cases(intake)
    assert drafts and all(d["schema_version"] == 2 for d in drafts)
    report = coverage_report(intake, drafts)
    assert report["total"] == len(intake["items"])
    assert report["ready"] >= 4


def test_from_intake_roundtrip():
    from core.requirement_intake import extract_requirements

    intake = extract_requirements(PRD, module="order")
    model = rm.from_intake(intake, module="order")
    assert model["total"] == intake["total"]
    for item in model["items"]:
        assert rm.validate_item(item) == []
        assert item["kind"] == "rule"
        assert rm.verify_item_quote(item, PRD)


def test_validate_item_reports_errors():
    model = rm.extract_items(PRD, source_type="prd")
    item = dict(model["items"][0])
    assert rm.validate_item(item) == []
    broken = dict(item, kind="unknown")
    assert any("kind" in e for e in rm.validate_item(broken))
    assert any("hash" in e for e in rm.validate_item(dict(item, text="篡改文本")))
    assert any("confidence" in e for e in rm.validate_item(dict(item, confidence=2)))
    assert any("source_quote" in e for e in rm.validate_item(dict(item, source_quote="")))
    assert any("span" in e for e in rm.validate_item(dict(item, span="bad")))
    missing = {k: v for k, v in item.items() if k != "text"}
    assert any("text" in e for e in rm.validate_item(missing))


def test_coverage_traceability_gate_and_remediation():
    model = rm.extract_items(PRD, source_type="prd", module="order")
    rule_items = [i for i in model["items"] if i["kind"] == "rule"]
    cases = []
    for index, item in enumerate(rule_items, 1):
        cases.append({
            "schema_version": 2, "case_id": f"C-{index:03d}", "title": item["text"],
            "traceability": {"requirements": [item["id"]], "rules": [], "risks": []},
            "intent": {"under_test": item["text"]}, "preconditions": [],
            "action": {"capability": "ui_run"},
            "oracles": [{"id": "O-1", "subject": "page", "operator": "contains",
                         "expected": item["source_quote"], "proof": "ui"}],
            "business_oracles": [{"id": "BO-1", "type": "object_state",
                                  "target": {"ref": "${ui.page}"}, "expect": "ok",
                                  "authority": "ui", "strict": True,
                                  "provenance": {"generated_by": "manual"}}],
        })
    report = rm.coverage_traceability(model, cases)
    assert report["total"] == len(model["items"])
    for item in rule_items:
        entry = report["by_requirement"][item["id"]]
        assert entry["status"] == "covered"
        assert entry["cases"] == [f"C-{rule_items.index(item) + 1:03d}"]
        assert entry["oracles"] == 2
        assert set(entry["evidence"]) == {"ui"}
        assert entry["missing"] == []
    gaps = {g["requirement_id"]: g["missing"] for g in report["gaps"]}
    other = [i for i in model["items"] if i["kind"] != "rule"]
    for item in other:
        assert gaps[item["id"]] == ["missing_case", "missing_oracle", "missing_evidence"]
    assert report["covered"] == len(rule_items)
    assert 0 < report["coverage"] < 1
    gate = rm.coverage_gate(report)
    assert gate["passed"] is False
    assert gate["reasons"]
    assert gate["gaps"]
    partial = rm.coverage_gate(report, min_coverage=0.0, allow_partial=True)
    assert partial["passed"] is True
    # 缺口 → remediation task(remediation_generator plan 形态)
    plan = rm.remediation_tasks(report)
    assert plan["schema_version"] == 1
    assert plan["mode"] == "review_only"
    assert plan["task_count"] == len(report["gaps"]) == len(plan["tasks"])
    task = plan["tasks"][0]
    assert task["type"] == "requirement_gap"
    assert task["status"] == "draft"
    assert task["human_confirmation_required"] is True
    assert task["requirement_id"] in gaps
    # 全量覆盖 → 门禁通过
    full_cases = list(cases)
    for index, item in enumerate(other, len(cases) + 1):
        full_cases.append({
            "schema_version": 2, "case_id": f"C-{index:03d}", "title": item["text"],
            "traceability": {"requirements": [item["id"]], "rules": [], "risks": []},
            "intent": {"under_test": item["text"]}, "preconditions": [],
            "action": {"capability": "ui_run"},
            "oracles": [{"id": "O-1", "subject": "page", "operator": "exists",
                         "expected": True, "proof": "api"}],
        })
    full_report = rm.coverage_traceability(model, full_cases)
    assert full_report["coverage"] == 1.0
    assert rm.coverage_gate(full_report)["passed"] is True
    assert rm.remediation_tasks(full_report)["task_count"] == 0


def test_coverage_traceability_empty_model():
    report = rm.coverage_traceability({"items": []}, [])
    assert report["total"] == 0
    assert report["coverage"] == 1.0
    assert report["gaps"] == []
    assert rm.coverage_gate(report)["passed"] is True


def test_remediation_plan_written_with_existing_writer(tmp_path):
    model = rm.extract_items(PRD, source_type="prd", module="order")
    report = rm.coverage_traceability(model, [])
    target = tmp_path / "remediation.json"
    plan = rm.remediation_tasks(report, plan_path=target)
    assert target.is_file()
    saved = json.loads(target.read_text(encoding="utf-8"))
    assert saved["task_count"] == plan["task_count"] == report["total"]


def test_extract_openapi_standard_spec():
    spec = {
        "openapi": "3.0.3",
        "info": {"title": "Order API", "version": "1.0"},
        "paths": {
            "/orders": {
                "post": {
                    "summary": "创建订单",
                    "requestBody": {"content": {"application/json": {"schema": {
                        "type": "object", "required": ["orderNo", "qty"],
                        "properties": {
                            "orderNo": {"type": "string", "minLength": 1, "maxLength": 20},
                            "qty": {"type": "integer", "minimum": 1, "maximum": 99},
                            "priority": {"type": "string", "enum": ["NORMAL", "URGENT"]},
                        }}}}},
                    "responses": {"200": {"description": "ok"}},
                },
                "get": {"summary": "查询订单"},
            }
        },
        "components": {"schemas": {"Order": {"type": "object", "properties": {
            "status": {"type": "string", "enum": ["DRAFT", "DONE"]}}}}},
    }
    model = rm.extract_items(spec, source_type="openapi", module="order")
    source_text = model["source_text"]
    kinds = {item["kind"] for item in model["items"]}
    assert {"action", "field_constraint", "entity"} <= kinds
    actions = [i for i in model["items"] if i["kind"] == "action"]
    assert any("POST /orders" in a["text"] for a in actions)
    assert any("GET /orders" in a["text"] for a in actions)
    fields = {c["field"]: c for i in model["items"] if i["kind"] == "field_constraint"
              for c in i["constraints"]}
    assert fields["orderNo"]["max_length"] == 20 and fields["orderNo"]["required"] is True
    assert fields["qty"]["min"] == 1 and fields["qty"]["max"] == 99
    assert fields["priority"]["values"] == ["NORMAL", "URGENT"]
    assert fields["status"]["values"] == ["DRAFT", "DONE"]
    for item in model["items"]:
        assert item["source_quote"] in source_text
        assert rm.validate_item(item) == []
        assert rm.verify_item_quote(item, source_text) is True


def test_extract_openapi_contract_list():
    contracts = [{
        "http": "POST", "path": "/orders/return", "method_name": "returnOrder",
        "request_dto": "ReturnRequest", "response": "Response<Boolean>",
        "fields": [
            {"name": "orderCode", "type": "String", "required": True,
             "rules": [{"ann": "NotBlank", "arg": "message = \"必填\""}]},
            {"name": "qty", "type": "Integer", "required": False,
             "rules": [{"ann": "Min", "arg": "value = 1"}, {"ann": "Max", "arg": "value = 99"}]},
            {"name": "remark", "type": "String", "required": False, "rules": []},
        ],
    }]
    model = rm.extract_items(contracts, source_type="openapi", module="order")
    actions = [i for i in model["items"] if i["kind"] == "action"]
    assert any("POST /orders/return" in a["text"] for a in actions)
    fields = {c["field"]: c for i in model["items"] if i["kind"] == "field_constraint"
              for c in i["constraints"]}
    assert fields["orderCode"]["required"] is True
    assert fields["qty"]["min"] == 1 and fields["qty"]["max"] == 99
    assert "remark" not in fields  # 无约束字段不产出 field_constraint
    for item in model["items"]:
        assert rm.validate_item(item) == []


def test_extract_db_schema_workspace_shape():
    schema = {
        "orders": {
            "columns": ["id", "order_no", "status", "qty", "amount", "remark"],
            "enums": {"status": ["DRAFT", "DONE", "CANCELLED"]},
            "state_fields": {"status": ["DRAFT", "DONE", "CANCELLED"]},
        },
        "order_items": {
            "columns": [
                {"name": "id", "type": "bigint", "nullable": False, "primary_key": True},
                {"name": "item_name", "type": "varchar(50)", "nullable": False},
                {"name": "price", "type": "decimal(10,2)", "nullable": True},
                {"name": "code", "type": "varchar(8)", "nullable": False, "unique": True},
            ],
            "enums": {},
            "state_fields": {},
        },
    }
    model = rm.extract_items(schema, source_type="db_schema", module="order")
    kinds = {item["kind"] for item in model["items"]}
    assert {"entity", "field_constraint", "state_machine"} <= kinds
    entities = {e["entities"][0] for e in model["items"] if e["kind"] == "entity"}
    assert {"orders", "order_items"} <= entities
    constraints = {c["field"]: c for i in model["items"] if i["kind"] == "field_constraint"
                   for c in i["constraints"]}
    assert constraints["orders.status"]["values"] == ["DRAFT", "DONE", "CANCELLED"]
    assert constraints["orders.status"]["required"] is True
    assert constraints["order_items.item_name"]["max_length"] == 50
    assert constraints["order_items.item_name"]["required"] is True
    assert constraints["order_items.code"]["unique"] is True
    assert constraints["order_items.code"]["max_length"] == 8
    assert constraints["order_items.price"]["type"] == "number"
    sm = [i for i in model["items"] if i["kind"] == "state_machine"]
    assert sm and sm[0]["constraints"][0]["values"] == ["DRAFT", "DONE", "CANCELLED"]
    for item in model["items"]:
        assert rm.validate_item(item) == []
        assert rm.verify_item_quote(item, model["source_text"]) is True


def test_extract_docx_and_xlsx_inputs(tmp_path):
    docx = tmp_path / "spec.docx"
    xml = ("<?xml version=\"1.0\" encoding=\"UTF-8\"?>"
           "<w:document xmlns:w=\"http://schemas.openxmlformats.org/wordprocessingml/2006/main\">"
           "<w:body>"
           "<w:p><w:r><w:t>角色：销售员，在「订单列表」页面中禁止删除已完成的订单</w:t></w:r></w:p>"
           "<w:p><w:r><w:t>订单状态：草稿，已完成</w:t></w:r></w:p>"
           "</w:body></w:document>")
    with zipfile.ZipFile(docx, "w") as archive:
        archive.writestr("word/document.xml", xml)
    model = rm.extract_items(docx, module="order")
    assert model["format"] == "docx"
    assert any(i["kind"] == "rule" for i in model["items"])
    assert any(i["kind"] == "state_machine" for i in model["items"])
    for item in model["items"]:
        assert rm.verify_item_quote(item, model["source_text"]) is True

    from openpyxl import Workbook

    xlsx = tmp_path / "spec.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "规则"
    sheet.append(["角色：销售员，在「订单列表」页面中应展示订单编号"])
    sheet.append(["数量 >= 1 且 <= 999"])
    workbook.save(xlsx)
    xmodel = rm.extract_items(xlsx, module="order")
    assert xmodel["format"] == "xlsx"
    assert any(i["kind"] == "rule" for i in xmodel["items"])
    assert any(i["kind"] == "field_constraint" for i in xmodel["items"])


def test_extract_items_auto_dispatch_and_unknown(tmp_path):
    json_path = tmp_path / "schema.json"
    json_path.write_text(json.dumps({"orders": {"columns": ["id", "status"],
                                                "enums": {"status": ["A", "B"]},
                                                "state_fields": {}}}), encoding="utf-8")
    model = rm.extract_items(str(json_path), source_type="auto")
    assert model["source_type"] == "db_schema"
    with pytest.raises(ValueError):
        rm.extract_items(12345)


def test_write_model(tmp_path):
    model = rm.extract_items(PRD, source_type="prd", module="order")
    target = rm.write_model(model, tmp_path / "model.json")
    assert target.is_file()
    saved = json.loads(target.read_text(encoding="utf-8"))
    assert saved["total"] == model["total"]


TEMPLATE_PRD = """# 订单管理

## 一、需求背景/目标
1. 业务背景
- 若金额超过 1000 则销售员应展示审批入口
- 销售员可以查看自己的订单

## 三、产品方案
### 5.2 订单列表
- 点击作废按钮后订单状态变更为已作废
- 点击关闭后，提示是否关闭当前单据
- 点击转办增加弹窗，选择员工

## 五、参考文献和引用文档
- 销售员可以查看引用文档

## 六、评审记录
填写说明：
- 若评审通过则系统应展示澄清结论
点击图片可查看完整电子表格
点击查看大图

## 八、问题及澄清
- 若评审驳回则系统应展示澄清原因
"""


def test_extract_prd_skips_template_sections_and_records_section():
    model = rm.extract_items(TEMPLATE_PRD, source_type="prd", module="order")
    quotes = [item["source_quote"] for item in model["items"]]
    assert quotes, "业务段应正常抽取"
    assert not any("引用文档" in q for q in quotes)
    assert not any("评审记录" in q for q in quotes)
    assert not any("澄清结论" in q or "澄清原因" in q for q in quotes)
    assert not any("点击图片" in q or "点击查看大图" in q or "填写说明" in q
                   for q in quotes)
    item_ids = {item["id"] for item in model["items"]}
    for question in model["open_questions"]:
        assert question["req_id"] in item_ids
    for item in model["items"]:
        assert "section" in item
        assert rm.validate_item(item) == []
    action = next(i for i in model["items"] if "作废按钮" in i["text"])
    assert "5.2 订单列表" in action["section"]
    assert "三、产品方案" in action["section"]
    rule = next(i for i in model["items"] if i["kind"] == "rule")
    assert "一、需求背景/目标" in rule["section"]
    assert not any("点击后" in i["text"] for i in model["items"])


def test_extract_click_fallback_requires_control_or_context():
    assert rm._extract_click("点击图片可查看完整电子表格") == ""
    assert rm._extract_click("点击查看大图") == ""
    assert rm._extract_click("点击后增加弹窗，提示是否撤回") == ""
    assert rm._extract_click("点击后跳转至详情页面") == ""
    assert rm._extract_click("点击作废按钮后订单状态变更为已作废") == "作废按钮"
    assert rm._extract_click("点击关闭后，提示是否继续") == "关闭"
    assert rm._extract_click("点击导入，弹出导入弹窗") == "导入"
    assert rm._extract_click("点击修改后进入单据修改页面") == "修改"
    assert rm._extract_click("点击转办增加弹窗，选择员工") == "转办"
    assert rm._extract_click("点击下一步进入预览页面") == "下一步"


def test_reject_item_marks_non_business_and_skips_coverage():
    model = rm.extract_items(PRD, source_type="prd", module="order")
    target = next(i for i in model["items"] if i["kind"] == "action")
    rm.reject_item(model, target["id"], reason="模板占位文字", by="刘四星",
                   rejected_at="2026-12-28T03:30:00")
    assert target["status"] == "rejected"
    assert target["rejection"] == {"reason": "模板占位文字", "by": "刘四星",
                                   "ts": "2026-12-28T03:30:00"}
    assert rm.validate_item(target) == []
    assert target["hash"] == rm.item_hash(target)
    assert target["id"] not in model["needs_input"]
    report = rm.coverage_traceability(model, [])
    assert target["id"] not in report["by_requirement"]
    assert report["total"] == model["total"] - 1
    assert target["id"] not in report["uncovered"]
    with pytest.raises(KeyError):
        rm.reject_item(model, "REQ-999", reason="不存在", by="刘四星")


TABLE_BLOCK_PRD = """# 需求管理

采购场景

枚举值：需要通过中间页带入

Y
用户填写，必填

下拉框

实际需求人

默认带出提单人（当前操作用户），支持修改，选择其他员工
Y
默认带出+用户填写，必填
"""


def test_extract_prd_table_block_infers_field_name():
    model = rm.extract_items(TABLE_BLOCK_PRD, source_type="prd", module="demand")
    got = {i["text"]: i["constraints"][0] for i in model["items"] if i["kind"] == "field_constraint"}
    assert got["用户填写，必填"]["field"] == "采购场景"
    assert got["用户填写，必填"]["required"] is True
    assert got["枚举值：需要通过中间页带入"]["field"] == "采购场景"
    assert got["枚举值：需要通过中间页带入"]["restricted"] == "需要通过中间页带入"
    assert got["默认带出提单人（当前操作用户），支持修改，选择其他员工"]["field"] == "实际需求人"
    assert got["默认带出+用户填写，必填"]["field"] == "实际需求人"


def test_extract_prd_ignores_empty_enum_hint_and_keeps_phrase():
    model = rm.extract_items(
        "枚举值：\n品类仅可选择当前采购场景限定的采购品类。导入模板为需求行标准字段的并集。\n",
        source_type="prd", module="demand")
    constraints = [c for i in model["items"] if i["kind"] == "field_constraint"
                   for c in i["constraints"]]
    assert len(constraints) == 1
    assert constraints[0]["restricted"] == "当前采购场景限定的采购品类"


def test_extract_prd_date_hint_does_not_become_field_name():
    model = rm.extract_items("仅可选择>=当前日期的日期。\n", source_type="prd", module="demand")
    constraints = [c for i in model["items"] if i["kind"] == "field_constraint"
                   for c in i["constraints"]]
    assert constraints
    assert constraints[0]["field"] == ""
    assert constraints[0]["type"] == "date" and constraints[0]["min"] == "today"
    assert "restricted" not in constraints[0]


def test_extract_prd_trims_unbalanced_trailing_paren_in_default_and_restricted():
    model = rm.extract_items("③ 结果模式页签（整单查询 / 明细查询 ，默认整单）。\n",
                             source_type="prd", module="demand")
    constraints = [c for i in model["items"] if i["kind"] == "field_constraint"
                   for c in i["constraints"]]
    assert constraints[0]["default"] == "整单"
    model2 = rm.extract_items("且需要仅可选择当前采购场景限制的采购品类）\n",
                              source_type="prd", module="demand")
    c2 = [c for i in model2["items"] if i["kind"] == "field_constraint" for c in i["constraints"]][0]
    assert c2["restricted"] == "当前采购场景限制的采购品类"
