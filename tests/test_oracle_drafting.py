"""阶段 D:oracle 草稿 —— xlsx/csv 行 + 抓包/DOM → draft oracle。

草稿只作人审起点:verify_status=draft、带 traceability、落不下的行记 NEEDS_REVIEW,
敏感字段不进草稿,产物路径与正式用例分开。
"""
from __future__ import annotations

import json
from pathlib import Path

import yaml

from core.case_source import read_cases
from core.oracle_drafting import (DRAFT_SUFFIX, draft_case_oracles, draft_cases,
                                  draft_path, flatten_scalars)
from scripts.oracle_draft import main as cli_main

HEADER = "用例名称,步骤描述,预期结果,模块,优先级\n"


def _write_csv(tmp_path: Path, rows: list[list[str]]) -> Path:
    path = tmp_path / "cases.csv"
    body = "\n".join(",".join(f'"{cell}"' for cell in row) for row in rows)
    path.write_text(HEADER + body + "\n", encoding="utf-8")
    return path


EXPECTED = (
    "POST /cost-estimation/page 返回200\n"
    "页面字段 requestStatus 取值与列表一致\n"
    "字段 requestStatus 等于“DRAFT”\n"
    "页面展示：成本测算编号/状态\n"
    "审批完成后状态回到可编辑态\n"
    "完全无法映射的预期描述"
)

CAPTURE = [{
    "case_id": "TC01", "method": "POST", "path": "/cost-estimation/page", "status": 200,
    "body": {"data": {"records": [{"requestStatus": "DRAFT", "password": "p-secret"}]}},
}]

DOM = "<html><body><div>审批完成后状态回到可编辑态</div></body></html>"


def test_lines_route_to_typed_capture_and_dom_drafts():
    draft = draft_case_oracles("TC01", EXPECTED, capture=CAPTURE, dom_text=DOM)
    kinds = [(o["proof"], (o.get("exec") or {}).get("kind")) for o in draft["oracles"]]

    assert ("api", "api_request") in kinds
    # 抓包字段:无提示词的行按响应 JSON 路径起草,引号值用等值
    field_rows = [o for o in draft["oracles"] if o.get("exec", {}).get("kind") == "api_field"]
    assert [row["exec"]["field_path"] for row in field_rows] == [
        "data.records[0].requestStatus", "data.records[0].requestStatus"]
    assert field_rows[0]["exec"]["present_only"] is True
    assert field_rows[1]["exec"]["value"] == "DRAFT"
    # 清单式预期拆成页面文字包含
    assert {"subject": "成本测算编号", "operator": "contains"} == {
        key: next(o for o in draft["oracles"]
                  if o.get("subject") == "成本测算编号")[key]
        for key in ("subject", "operator")}
    # DOM 里的整句 → 页面文字包含草稿
    dom_ui = [o for o in draft["oracles"]
              if (o.get("exec") or {}).get("value") == "审批完成后状态回到可编辑态"]
    assert dom_ui and dom_ui[0]["proof"] == "ui"


def test_unmapped_line_is_reviewed_not_invented():
    draft = draft_case_oracles("TC01", EXPECTED, capture=CAPTURE, dom_text=DOM)

    assert draft["verify_status"] == "draft"
    assert any("完全无法映射的预期描述" in item for item in draft["_needs_review"])
    assert not any("完全无法映射的预期描述" in str(o.get("subject") or "")
                   for o in draft["oracles"])
    assert (draft["covered_lines"], draft["expectation_lines"]) == (5, 6)


def test_traceability_and_sensitive_data():
    draft = draft_case_oracles("TC01", EXPECTED, capture=CAPTURE, dom_text=DOM)

    for oracle in draft["oracles"]:
        trace = oracle.get("traceability") or {}
        assert trace.get("case_id") == "TC01" and trace.get("expected_line")
    text = json.dumps(draft, ensure_ascii=False)
    assert "p-secret" not in text
    assert all("password" not in str(o) for o in draft["oracles"])


def test_flatten_skips_sensitive_and_depths():
    rows = flatten_scalars({"token": "t", "data": {"a": 1, "rows": [{"b": 2}]}})
    paths = [path for path, _ in rows]
    assert "data.a" in paths and "data.rows[0].b" in paths
    assert all("token" not in path for path in paths)


def test_draft_path_is_separate_from_canonical(tmp_path: Path):
    path = draft_path(tmp_path, "TC01/恶意:名字")
    assert path.name.endswith(DRAFT_SUFFIX) and path.parent == tmp_path
    assert "/" not in path.name and ":" not in path.name


def test_cli_writes_draft_yaml_and_keeps_canonical_untouched(tmp_path: Path):
    cases_file = _write_csv(tmp_path, [["TC01-抓包字段", "进入列表", EXPECTED, "模块/列表", "P0"]])
    capture = tmp_path / "capture.json"
    capture.write_text(json.dumps({"captures": CAPTURE}, ensure_ascii=False), encoding="utf-8")
    dom = tmp_path / "page.html"
    dom.write_text(DOM, encoding="utf-8")
    outdir = tmp_path / "drafts"

    code = cli_main(["--cases", str(cases_file), "--capture", str(capture),
                     "--dom", str(dom), "--outdir", str(outdir)])
    assert code == 0

    written = sorted(outdir.glob(f"*{DRAFT_SUFFIX}"))
    assert [path.name for path in written] == ["TC01.draft.yaml"]
    draft = yaml.safe_load(written[0].read_text(encoding="utf-8"))
    assert draft["verify_status"] == "draft" and draft["case_id"] == "TC01"
    assert draft["source"]["module"] == "模块/列表"
    assert any(o["proof"] == "api" for o in draft["oracles"])
    assert not list(tmp_path.glob("*.yaml")), "CLI 不得写正式用例"


def test_draft_cases_matches_capture_by_case_id(tmp_path: Path):
    cases_file = _write_csv(tmp_path, [
        ["TC01-抓包字段", "进入列表", "页面字段 requestStatus 取值与列表一致", "模块/列表", "P0"],
        ["TC02-另一用例", "进入列表", "页面展示：序号/名称", "模块/列表", "P1"],
    ])
    cases = read_cases(cases_file)
    capture = CAPTURE + [{"case_id": "TC02", "method": "GET", "path": "/x",
                          "body": {"data": {"requestStatus": "DRAFT"}}}]
    drafts = draft_cases(cases, capture=capture)

    first = next(d for d in drafts if d["case_id"] == "TC01")
    second = next(d for d in drafts if d["case_id"] == "TC02")
    assert any(o.get("exec", {}).get("field_path") for o in first["oracles"])
    # TC02 的抓包事件不串到 TC01 之外的用例判断上:它自己的行没提 requestStatus
    assert not any(o.get("exec", {}).get("field_path") for o in second["oracles"])
