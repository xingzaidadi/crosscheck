# -*- coding: utf-8 -*-
"""第 6 步回归：真实文档接入（casebook-intake/v1）。

覆盖：
- 需求点/页面/数据写入 casebook 模板；
- 原文摘录必须能在文档中逐字找到（去掉零宽字符/空白后）；
- 页面引用、编号唯一性、数据词表校验；
- 非 UI 需求允许无页面；
- 报告输出章节统计与待确认问题。
"""
import json
import sys
from pathlib import Path

import pytest
from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from crosscheck_app.casebook import load_casebook  # noqa: E402
from crosscheck_app.doc_intake import (  # noqa: E402
    IntakeError, build_casebook_from_intake,
)

DOC = """# 供应商风险管理 PRD 讲解纪要

3.1 风险处理员配置
基于组织结构配置各个组织针对洞见接入风险的处理人员。
组织重复校验：已存在则报错"XX组织，风险管理员已配置"
下级组织校验：不关联HR时，未填上级则报错"请先填写上级组织"

4.1 数据同步流程
前一天全量风险表无数据时不拉取并报错至飞书群

5.2 关键字段特殊逻辑
供应商风险等级取待处理+风险监控状态的风险事件最高等级（红灯＞橙灯＞待确认）
"""

PAGES = [
    {"page_id": "PG01", "name": "风险处理员配置", "url": "待采集",
     "roles": "系统管理员", "entry": "基础配置-风险处理员配置", "notes": "含新增/修改/删除弹窗"},
    {"page_id": "PG03", "name": "风险评估", "url": "待采集",
     "roles": "风险处理员", "entry": "风险管理-风险评估", "notes": "含处理/转移弹窗与上报抽屉"},
]

DATAS = [
    {"data_id": "D01", "说明": "供应商（洞见红灯/橙灯/待确认各一条）",
     "数据状态": "缺", "一次性数据": "否", "恢复方式": "—", "负责人": "QA"},
    {"data_id": "D11", "说明": "一次性配置数据（测试后删除）",
     "数据状态": "缺", "一次性数据": "是", "恢复方式": "一次性数据，无需恢复", "负责人": "QA",
     "可写入": "是"},
]

POINTS = [
    {"req_id": "R-SR-001", "case_id": "SR-001", "text": "风险处理员配置：组织重复时报错",
     "type": "规则", "priority": "P0", "section": "3.1", "page": "PG01", "layer": "UI",
     "excerpt": '组织重复校验：已存在则报错"XX组织，风险管理员已配置"'},
    {"req_id": "R-SR-002", "case_id": "SR-002", "text": "洞见接入：前一天全量无数据时不拉取",
     "type": "流程", "priority": "P0", "section": "4.1", "page": "", "layer": "接口",
     "excerpt": "前一天全量风险表无数据时不拉取并报错至飞书群"},
    {"req_id": "R-SR-003", "case_id": "SR-003", "text": "风险评估：风险等级取最高等级",
     "type": "规则", "priority": "P1", "section": "5.2", "page": "PG03", "layer": "UI",
     "excerpt": "供应商风险等级取待处理+风险监控状态的风险事件最高等级（红灯＞橙灯＞待确认）"},
]


def _payload(points=None, pages=None, datas=None):
    return {
        "domain": "供应商风险管理",
        "source": {"title": "供应商风险管理 PRD 讲解纪要", "doc_url": "https://example.invalid/docx/x"},
        "pages": pages if pages is not None else PAGES,
        "datas": datas if datas is not None else DATAS,
        "points": points if points is not None else POINTS,
        "open_questions": ["页面地址与账号待提供", "使用部门的字段取值待补真实数据"],
    }


def _write_doc(tmp_path):
    p = tmp_path / "minutes.md"
    # 混入零宽字符，模拟飞书文档复制
    p.write_text(DOC.replace("组织重复", "组织重​复"), encoding="utf-8")
    return p


def test_build_casebook_from_intake(tmp_path):
    doc = _write_doc(tmp_path)
    intake = tmp_path / "intake.json"
    intake.write_text(json.dumps(_payload(), ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "casebook.xlsx"
    report = tmp_path / "intake_report.json"

    res = build_casebook_from_intake(doc, intake, out)
    res.write_report(str(report))

    assert out.exists() and report.exists()
    wb = load_workbook(out)
    assert wb.sheetnames[:6] == ["需求点", "页面表", "数据表", "用例", "检查结果", "词表"]
    assert wb["需求点"].max_row == 4
    assert wb["页面表"].max_row == 3
    assert wb["数据表"].max_row == 3
    assert wb["用例"].max_row == 1

    cb = load_casebook(str(out))
    assert cb.pages["PG01"].url == "待采集"
    assert cb.datas["D01"]["数据状态"] == "缺"
    assert cb.datas["D11"]["一次性数据"] == "是"
    assert set(cb.reqs) == {"R-SR-001", "R-SR-002", "R-SR-003"}

    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["rules_version"] == "casebook-intake/v1"
    assert data["summary"]["points"] == 3
    assert data["summary"]["pages"] == 2
    assert data["summary"]["by_section"] == {"3.1": 1, "4.1": 1, "5.2": 1}
    assert data["traceability"]["ok"] == 3
    assert data["open_questions"] == ["页面地址与账号待提供", "使用部门的字段取值待补真实数据"]


def test_intake_rejects_excerpt_missing_in_document(tmp_path):
    doc = _write_doc(tmp_path)
    points = [dict(POINTS[0], excerpt="原文里根本不存在的一句话")]
    intake = tmp_path / "intake.json"
    intake.write_text(json.dumps(_payload(points=points), ensure_ascii=False), encoding="utf-8")
    with pytest.raises(IntakeError) as exc:
        build_casebook_from_intake(doc, intake, tmp_path / "cb.xlsx")
    assert "R-SR-001" in str(exc.value) and "原文" in str(exc.value)


def test_intake_rejects_unknown_page_ref(tmp_path):
    doc = _write_doc(tmp_path)
    points = [dict(POINTS[0], page="PG09")]
    intake = tmp_path / "intake.json"
    intake.write_text(json.dumps(_payload(points=points), ensure_ascii=False), encoding="utf-8")
    with pytest.raises(IntakeError) as exc:
        build_casebook_from_intake(doc, intake, tmp_path / "cb.xlsx")
    assert "PG09" in str(exc.value)


def test_intake_requires_page_for_ui_layer(tmp_path):
    doc = _write_doc(tmp_path)
    points = [dict(POINTS[0], page="")]
    intake = tmp_path / "intake.json"
    intake.write_text(json.dumps(_payload(points=points), ensure_ascii=False), encoding="utf-8")
    with pytest.raises(IntakeError) as exc:
        build_casebook_from_intake(doc, intake, tmp_path / "cb.xlsx")
    assert "UI" in str(exc.value)


def test_intake_rejects_duplicate_ids(tmp_path):
    doc = _write_doc(tmp_path)
    points = [POINTS[0], dict(POINTS[1])]  # case_id 重复
    points[1]["case_id"] = POINTS[0]["case_id"]
    points[1]["req_id"] = "R-OTHER"
    intake = tmp_path / "intake.json"
    intake.write_text(json.dumps(_payload(points=points), ensure_ascii=False), encoding="utf-8")
    with pytest.raises(IntakeError) as exc:
        build_casebook_from_intake(doc, intake, tmp_path / "cb.xlsx")
    assert "重复" in str(exc.value)


def test_intake_rejects_bad_data_state(tmp_path):
    doc = _write_doc(tmp_path)
    datas = [dict(DATAS[0], 数据状态="待确认")]
    intake = tmp_path / "intake.json"
    intake.write_text(json.dumps(_payload(datas=datas), ensure_ascii=False), encoding="utf-8")
    with pytest.raises(IntakeError) as exc:
        build_casebook_from_intake(doc, intake, tmp_path / "cb.xlsx")
    assert "数据状态" in str(exc.value)


def test_intake_accepts_chinese_keys_and_whitespace_differences(tmp_path):
    """文档里的换行/空白与摘录不一致时，规范化后仍应命中。"""
    doc = tmp_path / "minutes.md"
    doc.write_text("前置条件：\n已存在\n风险数据", encoding="utf-8")
    points = [{"req_id": "R-1", "case_id": "C-1", "text": "t", "type": "流程",
               "priority": "P1", "section": "1", "page": "", "layer": "接口",
               "excerpt": "已存在 风险数据"}]
    intake = tmp_path / "intake.json"
    intake.write_text(json.dumps({"pages": [], "datas": [], "points": points}), encoding="utf-8")
    res = build_casebook_from_intake(doc, intake, tmp_path / "cb.xlsx")
    assert res.summary["points"] == 1


# ── .docx 直接接入(真实 PRD 常见格式)─────────────────────────────────
def _write_docx(tmp_path, paragraphs):
    import zipfile
    body = "".join(
        '<w:p><w:r><w:t xml:space="preserve">' + text + "</w:t></w:r></w:p>"
        for text in paragraphs)
    xml = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
           '<w:document xmlns:w="http://schemas.openxmlformats.org/'
           'wordprocessingml/2006/main"><w:body>' + body + "</w:body></w:document>")
    p = tmp_path / "prd.docx"
    with zipfile.ZipFile(p, "w") as zf:
        zf.writestr("word/document.xml", xml)
    return p


def test_build_casebook_from_docx(tmp_path):
    """PRD 原文是 .docx 时应直接入库,不要求先人工转 md。"""
    doc = _write_docx(tmp_path, [line for line in DOC.splitlines() if line.strip()])
    intake = tmp_path / "intake.json"
    intake.write_text(json.dumps(_payload(), ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "casebook.xlsx"

    res = build_casebook_from_intake(doc, intake, out)

    assert out.exists()
    assert res.summary["points"] == 3
    assert load_casebook(str(out)).datas["D01"]["数据状态"] == "缺"


def test_docx_without_document_xml_is_rejected(tmp_path):
    import zipfile
    bad = tmp_path / "bad.docx"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("word/other.xml", "<x/>")
    intake = tmp_path / "intake.json"
    intake.write_text(json.dumps(_payload(), ensure_ascii=False), encoding="utf-8")
    with pytest.raises(IntakeError):
        build_casebook_from_intake(bad, intake, tmp_path / "casebook.xlsx")
