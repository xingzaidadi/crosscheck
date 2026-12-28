"""Phase 1 二.1 clarification_loop:歧义检测 → 导出 → 回填 → 状态机 → 知识闭环 → 审计。"""
from __future__ import annotations

import json

from core import clarification_lists as cll
from core import clarification_loop as cl
from core import requirement_model as rm
from core.knowledge import KnowledgeBase

PRD = """# 订单管理

## 5.2 订单列表
- 角色：销售员，在「订单列表」页面中应展示订单编号
- 在「订单列表」页面中应展示订单金额
- 销售员可以查看自己的订单
- 订单状态：草稿，审批中，已完成
- 点击作废按钮后订单状态变更为已作废
- 若金额超过阈值则需要经理审批
- 订单编号必填，最大长度 20
- 优先级枚举值：普通、加急

## 7. 权限说明
- 审核员不能删除订单
"""


def _model():
    return rm.extract_items(PRD, source_type="prd", module="order")


def _loop(tmp_path):
    return cl.ClarificationLoop(tmp_path / "clarifications",
                                knowledge_root=tmp_path / "kb")


def _by_category(questions, category):
    return [q for q in questions if q["category"] == category]


def test_detect_ambiguities_categories_and_severity():
    model = _model()
    questions = cl.detect_ambiguities(model, module="order")
    assert questions
    categories = {q["category"] for q in questions}
    assert {"missing_subject", "missing_boundary", "missing_data_source",
            "missing_condition", "missing_exception"} <= categories
    for question in questions:
        assert question["category"] in cl.CATEGORIES
        assert question["severity"] in ("blocking", "info")
        expected = "blocking" if question["category"] in cl.BLOCKING_CATEGORIES else "info"
        assert question["severity"] == expected
        assert question["requirement_id"].startswith("REQ-")
        assert question["source_quote"].strip()
        assert question["text"].strip()
        assert question["origin"] == "rule"
        for banned in ("需求", "采购", "受理", "migou", "ebuy", "p2p"):
            assert banned not in question["text"], question["text"]
    items = {item["id"]: item for item in model["items"]}
    for question in questions:
        assert question["requirement_id"] in items
        assert question["source_quote"] == items[question["requirement_id"]]["source_quote"]
    # 无角色条目 → missing_subject(blocking)
    subject_ids = {q["requirement_id"] for q in _by_category(questions, "missing_subject")}
    no_role = {item["id"] for item in model["items"]
               if item["kind"] in ("rule", "action") and not item.get("role")
               and "角色" not in item["text"]}
    assert subject_ids == no_role
    # 阈值无数字 → missing_boundary(blocking)
    boundary = _by_category(questions, "missing_boundary")
    assert any("阈值" in q["source_quote"] for q in boundary)
    # 无落库/来源的状态迁移 → missing_data_source(blocking)
    source = _by_category(questions, "missing_data_source")
    assert any("变更为已作废" in q["source_quote"] for q in source)


def test_detect_ambiguities_direct_items():
    items = [
        {"id": "REQ-001", "kind": "field_constraint", "text": "金额字段",
         "source_quote": "金额字段", "constraints": [{"type": "number", "field": "金额"}]},
        {"id": "REQ-002", "kind": "rule", "text": "系统自动同步数据",
         "source_quote": "系统自动同步数据", "role": "系统", "rules": ["must_show"]},
        {"id": "REQ-003", "kind": "rule", "text": "角色：销售员，若确认则关闭单据",
         "source_quote": "角色：销售员，若确认则关闭单据", "role": "销售员",
         "rules": ["conditional"]},
        {"id": "REQ-004", "kind": "state_machine", "text": "状态变更",
         "source_quote": "状态变更",
         "constraints": [{"type": "transition", "from": "A", "to": "B",
                          "table": "orders", "field": "status"}]},
    ]
    questions = cl.detect_ambiguities(items)
    by_req = {}
    for q in questions:
        by_req.setdefault(q["requirement_id"], set()).add(q["category"])
    assert "missing_boundary" in by_req["REQ-001"]  # number 无 min/max
    assert "missing_data_source" in by_req["REQ-002"]  # 自动/同步无来源
    assert "missing_priority" in by_req["REQ-002"]  # 未给优先级
    assert "missing_exception" in by_req["REQ-003"]  # 写动作(关闭)无异常路径
    assert "missing_condition" not in by_req["REQ-003"]  # 有 若/则
    assert "missing_data_source" not in by_req.get("REQ-004", set())  # 有 table/field
    assert "missing_exception" not in by_req.get("REQ-004", set())


def test_add_questions_dedupe_and_persistence(tmp_path):
    loop = _loop(tmp_path)
    added = loop.add_questions(_model(), module="order")
    assert added and all(q["id"].startswith("CLR-") for q in added)
    assert [q["id"] for q in added] == [f"CLR-{i:03d}" for i in range(1, len(added) + 1)]
    assert all(q["status"] == "open" and q["kind"] == "question" for q in added)
    again = loop.add_questions(_model(), module="order")
    assert again == []
    assert len(loop.items) == len(added)
    saved = loop.save()
    assert saved.is_file()
    reloaded = _loop(tmp_path).load()
    assert [q["id"] for q in reloaded.items] == [q["id"] for q in added]
    assert reloaded.blocking_open()


def test_answer_accept_knowledge_closure_and_audit(tmp_path):
    loop = _loop(tmp_path)
    added = loop.add_questions(_model(), module="order")
    blocking = loop.blocking_open()
    assert blocking
    target = blocking[0]
    assert loop.block_reason()
    answered = loop.answer(target["id"], "由销售员在订单列表页执行",
                           answered_by="刘四星", evidence="PRD v2 §5.2")
    assert answered["status"] == "answered"
    assert answered["answer"] == "由销售员在订单列表页执行"
    assert answered["answered_by"] == "刘四星"
    assert answered["answered_at"]
    assert answered["evidence"] == "PRD v2 §5.2"
    assert answered["knowledge_id"].startswith("K-Q-")
    kb = KnowledgeBase(tmp_path / "kb").load()
    pending = kb.get(answered["knowledge_id"])
    assert pending is not None
    assert pending["governance"]["approval_status"] == "pending"
    assert pending["source"]["clarification_id"] == target["id"]
    assert target["id"] not in {q["id"] for q in loop.blocking_open()}

    accepted = loop.accept(target["id"], accepted_by="刘四星", note="确认口径")
    assert accepted["status"] == "accepted"
    assert accepted["accepted_by"] == "刘四星"
    assert accepted["accepted_at"]
    assert accepted["note"] == "确认口径"
    kb2 = KnowledgeBase(tmp_path / "kb").load()
    approved = kb2.get(answered["knowledge_id"])
    assert approved["governance"]["approval_status"] == "approved"
    assert approved["governance"]["approved_by"] == "刘四星"
    assert [h["action"] for h in accepted["history"]] == ["open", "answered", "accepted"]
    entries = loop.audit_entries()
    assert [e["action"] for e in entries] == ["answered", "accepted"]
    assert entries[0]["status_from"] == "open" and entries[0]["status_to"] == "answered"
    assert entries[0]["by"] == "刘四星" and entries[0]["ts"]
    assert entries[1]["status_to"] == "accepted"
    assert entries[1]["clarification_id"] == target["id"]
    # 落盘后重新加载仍保留回填与审计
    reloaded = _loop(tmp_path).load()
    assert reloaded.get(target["id"])["status"] == "accepted"
    assert len(reloaded.audit_entries()) == 2
    assert len(added) >= 1


def test_answer_and_accept_state_guards(tmp_path):
    loop = _loop(tmp_path)
    loop.add_questions(_model(), module="order")
    target = loop.blocking_open()[0]
    try:
        loop.answer(target["id"], "", answered_by="刘四星")
        raise AssertionError("空回答应报错")
    except ValueError:
        pass
    try:
        loop.answer(target["id"], "答复", answered_by="")
        raise AssertionError("空回答人应报错")
    except ValueError:
        pass
    try:
        loop.answer("CLR-999", "答复", answered_by="刘四星")
        raise AssertionError("未知条目应报错")
    except KeyError:
        pass
    try:
        loop.accept(target["id"], accepted_by="刘四星")
        raise AssertionError("open 状态不能直接 accepted")
    except ValueError:
        pass
    loop.answer(target["id"], "答复", answered_by="刘四星")
    try:
        loop.answer(target["id"], "再答一次", answered_by="刘四星")
        raise AssertionError("answered 状态不能重复回答")
    except ValueError:
        pass
    loop.accept(target["id"], accepted_by="刘四星")
    try:
        loop.accept(target["id"], accepted_by="刘四星")
        raise AssertionError("accepted 状态不能重复接受")
    except ValueError:
        pass


def test_blocking_gate_unlocks_after_answers(tmp_path):
    loop = _loop(tmp_path)
    loop.add_questions(_model(), module="order")
    exported = loop.to_clarification_items()
    assert cll.blocking_open_questions(exported)
    assert cll.executable_block_reason(exported)
    for item in list(loop.blocking_open()):
        loop.answer(item["id"], "补充说明", answered_by="刘四星")
    assert loop.blocking_open() == []
    assert loop.block_reason() == ""
    assert cll.blocking_open_questions(loop.to_clarification_items()) == []
    assert cll.executable_block_reason(loop.to_clarification_items()) == ""
    # info 级疑问不阻断,但保留在汇总里
    summary = loop.summary()
    assert summary["blocking_open"] == 0
    assert summary["blocked"] is False
    assert summary["info_total"] >= 1
    assert summary["info"] and all(q["severity"] == "info" for q in summary["info"])
    assert summary["by_category"]


def test_export_markdown_xlsx_and_feishu(tmp_path):
    loop = _loop(tmp_path)
    loop.add_questions(_model(), module="order")
    target = loop.blocking_open()[0]
    loop.answer(target["id"], "由销售员执行", answered_by="刘四星",
                evidence="PRD v2 §5.2")
    md_path = tmp_path / "clarifications.md"
    loop.export_markdown(md_path)
    md = md_path.read_text(encoding="utf-8")
    assert target["id"] in md and "由销售员执行" in md and "刘四星" in md
    assert "blocking" in md

    from openpyxl import load_workbook
    xlsx_path = tmp_path / "clarifications.xlsx"
    loop.export_xlsx(xlsx_path)
    sheet = load_workbook(xlsx_path).active
    rows = list(sheet.iter_rows(values_only=True))
    header = list(rows[0])
    for column in ("id", "requirement_id", "category", "severity", "status",
                   "text", "source_quote", "answer", "answered_by", "evidence"):
        assert column in header
    assert len(rows) == len(loop.items) + 1
    id_col = header.index("id")
    assert target["id"] in [row[id_col] for row in rows[1:]]

    payload = loop.export_feishu(tmp_path / "clarifications.feishu.json")
    assert payload["platform"] == "feishu"
    assert payload["format"] == "bitable_records"
    assert len(payload["records"]) == len(loop.items)
    stored = json.loads((tmp_path / "clarifications.feishu.json").read_text(encoding="utf-8"))
    assert stored["records"][0]["fields"]["id"] == loop.items[0]["id"]


def test_llm_candidates_guarded_and_audited(tmp_path):
    source = PRD
    model = _model()
    threshold_quote = "- 若金额超过阈值则需要经理审批"
    threshold_id = next(i["id"] for i in model["items"]
                        if "阈值" in i["source_quote"])
    good = {"text": "阈值具体是多少？", "category": "missing_boundary",
            "source_quote": threshold_quote, "requirement_id": threshold_id}
    bad_quote = {"text": "引用不存在", "category": "missing_boundary",
                 "source_quote": "原文里没有这句话"}
    bad_category = {"text": "分类非法", "category": "unknown",
                    "source_quote": "订单状态：草稿，审批中，已完成"}
    extra = {"text": "多余字段", "category": "missing_condition",
             "source_quote": "订单状态：草稿，审批中，已完成", "invented": 1}
    loop = _loop(tmp_path)
    result = loop.add_llm_questions([good, bad_quote, bad_category, extra], source,
                                    module="order")
    assert len(result["accepted"]) == 1
    item = result["accepted"][0]
    assert item["status"] == "open" and item["origin"] == "llm"
    assert item["severity"] == "blocking" and item["category"] == "missing_boundary"
    assert item["requirement_id"] == threshold_id
    assert item["source_quote"] == threshold_quote  # 保留候选给出的精确引用
    assert rm.locate_quote(source, item["source_quote"]) is not None
    codes = sorted(r["code"] for r in result["rejected"])
    assert codes == ["QUOTE_NOT_FOUND", "SCHEMA_INVALID", "SCHEMA_INVALID"]
    # 去重:同一候选重复提交被拒
    dup = loop.add_llm_questions([good], source, module="order")
    assert dup["accepted"] == [] and dup["rejected"][0]["code"] == "DUPLICATE"

    calls = []

    def fake(messages):
        calls.append(messages)
        payload = [{"text": "谁负责审批？", "category": "missing_subject",
                    "source_quote": "若金额超过阈值则需要经理审批"}]
        return json.dumps(payload, ensure_ascii=False)

    audit = tmp_path / "llm_audit.jsonl"
    config = {"llm": {"enabled": True, "model": "claude-test",
                      "features": {"clarification": True},
                      "audit": {"path": str(audit)},
                      "cache_dir": str(tmp_path / "cache")}}
    disabled = loop.detect_with_llm(source, llm=fake, config={"llm": {"enabled": False}},
                                    env={})
    assert disabled["enabled"] is False and calls == []
    feature_off = loop.detect_with_llm(
        source, llm=fake, config={"llm": {"enabled": True, "features": {}}}, env={})
    assert feature_off["enabled"] is False and calls == []
    first = loop.detect_with_llm(source, llm=fake, config=config, env={}, module="order")
    assert first["enabled"] is True and len(first["accepted"]) == 1
    assert first["cache_hit"] is False
    entries = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines()
               if line]
    assert len(entries) == 1
    assert entries[0]["purpose"] == "clarification"
    assert entries[0]["accepted"] == 1 and entries[0]["rejected"] == 0
    assert entries[0]["input_hash"] and entries[0]["output_hash"]
    assert entries[0]["model"] == "claude-test"
    second = loop.detect_with_llm(source, llm=fake, config=config, env={}, module="order")
    assert second["cache_hit"] is True and len(calls) == 1
    assert second["accepted"] == []  # 已存在的疑问不重复添加
    assert any(q["origin"] == "llm" and q["category"] == "missing_subject"
               for q in loop.items)


def test_detect_ambiguities_skips_rejected_items():
    model = _model()
    target = next(item for item in model["items"]
                  if item["kind"] in ("rule", "action") and not item.get("role")
                  and "角色" not in item["text"])
    assert target["id"] in {q["requirement_id"] for q in cl.detect_ambiguities(model)}
    rm.reject_item(model, target["id"], reason="模板占位文字", by="刘四星")
    after = {q["requirement_id"] for q in cl.detect_ambiguities(model)}
    assert target["id"] not in after


def test_reject_terminal_state_history_audit_knowledge_and_export(tmp_path):
    loop = _loop(tmp_path)
    loop.add_questions(_model(), module="order")
    target = loop.blocking_open()[0]
    rejected = loop.reject(target["id"], rejected_by="刘四星", reason="模板占位文字",
                           evidence="PRD §六", now="2026-12-28T03:30:00")
    assert rejected["status"] == "rejected"
    assert rejected["rejected_by"] == "刘四星"
    assert rejected["rejected_at"] == "2026-12-28T03:30:00"
    assert rejected["rejection_reason"] == "模板占位文字"
    assert rejected["rejection_evidence"] == "PRD §六"
    assert [h["action"] for h in rejected["history"]] == ["open", "rejected"]
    entries = loop.audit_entries()
    assert entries[-1]["action"] == "rejected"
    assert entries[-1]["status_from"] == "open" and entries[-1]["status_to"] == "rejected"
    assert entries[-1]["by"] == "刘四星" and entries[-1]["note"] == "模板占位文字"
    assert target["id"] not in {q["id"] for q in loop.blocking_open()}
    summary = loop.summary()
    assert summary["rejected"] == 1
    assert summary["by_status"]["rejected"] == 1
    md = loop.export_markdown()
    assert "已驳回" in md and "模板占位文字" in md and "刘四星" in md
    exported = loop.to_clarification_items()
    assert any(item["status"] == "rejected" for item in exported)
    assert target["id"] not in {item["id"] for item in cll.blocking_open_questions(exported)}

    # info 级条目驳回后不再作为 info 汇总展示
    info_item = next(item for item in loop.items
                     if item["severity"] == "info" and item["status"] == "open")
    loop.reject(info_item["id"], rejected_by="刘四星", reason="非业务条目")
    assert info_item["id"] not in {q["id"] for q in loop.summary()["info"]}

    # 已答复条目驳回:待审知识标记 stale,不进入可用状态
    second = loop.blocking_open()[0]
    answered = loop.answer(second["id"], "答复", answered_by="刘四星")
    loop.reject(second["id"], rejected_by="刘四星", reason="答复不成立")
    stale = KnowledgeBase(tmp_path / "kb").load().get(answered["knowledge_id"])
    assert stale["governance"]["stale"] is True
    assert stale["governance"]["approval_status"] == "pending"

    # 状态机守卫:终态不可重复驳回/未知 id 报错/accepted 不可驳回/必填参数
    for call, expected in (
        (lambda: loop.reject(target["id"], rejected_by="刘四星", reason="重复驳回"),
         ValueError),
        (lambda: loop.reject("CLR-999", rejected_by="刘四星", reason="未知"), KeyError),
    ):
        try:
            call()
            raise AssertionError("应报错")
        except expected:
            pass
    third = loop.blocking_open()[0]
    loop.answer(third["id"], "答复", answered_by="刘四星")
    loop.accept(third["id"], accepted_by="刘四星")
    try:
        loop.reject(third["id"], rejected_by="刘四星", reason="已接受不能驳回")
        raise AssertionError("accepted 终态不能驳回")
    except ValueError:
        pass
    for kwargs in ({"rejected_by": "", "reason": "缺驳回人"},
                   {"rejected_by": "刘四星", "reason": ""}):
        try:
            loop.reject(loop.blocking_open()[0]["id"], **kwargs)
            raise AssertionError("必填参数缺失应报错")
        except ValueError:
            pass
    reloaded = _loop(tmp_path).load()
    assert reloaded.get(target["id"])["status"] == "rejected"
    assert reloaded.get(target["id"])["rejection_reason"] == "模板占位文字"
