"""P1-6:断言强度可见可控 + 人工复核写回 human_verified。

覆盖:
  * casegen report 输出严格断言占比(逐条 + 汇总);
  * oracle_autogen 候选自动挂到用例 open_questions,且能读 generated 用例的 source.expected;
  * crosscheck case-review --accept/--reject 写回 approval(human_verified + content_hash)。
"""
from __future__ import annotations

from pathlib import Path

import yaml

from core.case_review import review_case, review_files
from core.case_source import RawCase
from core.case_v2 import content_hash
from core.casegen import PageProfile, generate_all, report
from scripts import case_review, oracle_autogen
from tests.test_casegen import PROFILE_DATA

RULES_WORKSPACE = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "workspace"


def _profile(tmp_path: Path) -> PageProfile:
    path = tmp_path / "page.yaml"
    path.write_text(yaml.safe_dump(PROFILE_DATA, allow_unicode=True), encoding="utf-8")
    return PageProfile.load(path)


def test_casegen_report_exposes_strict_ratio(tmp_path):
    profile = _profile(tmp_path)
    raws = [
        RawCase(name="TC01-总数", module="列表页", steps_text="1. 点击「查看」",
                expected_text="共 48 条"),
        RawCase(name="TC02-提示", module="列表页", steps_text="1. 点击「查看」",
                expected_text="提示「保存成功」"),
        RawCase(name="TC03-混合", module="列表页", steps_text="1. 点击「查看」",
                expected_text="共 48 条\n提示「保存成功」"),
    ]
    summary = report(generate_all(raws, profile))
    rows = {row["case_id"]: row for row in summary["cases"]}
    assert rows["TC01"]["oracles"] == 1 and rows["TC01"]["strict_oracles"] == 1
    assert rows["TC01"]["strict_ratio"] == 1.0
    # validation_message 已严格化(equals),提示语断言与总数断言一样计入严格oracle。
    assert rows["TC02"]["oracles"] == 1 and rows["TC02"]["strict_oracles"] == 1
    assert rows["TC02"]["strict_ratio"] == 1.0
    assert rows["TC03"]["oracles"] == 2 and rows["TC03"]["strict_oracles"] == 2
    assert rows["TC03"]["strict_ratio"] == 1.0
    assert summary["oracles_total"] == 4
    assert summary["strict_oracles_total"] == 4
    assert summary["strict_ratio"] == 1.0
    assert summary["cases_with_strict_oracles"] == 3


def test_oracle_autogen_attaches_candidates_to_open_questions(tmp_path):
    suite = tmp_path / "mini"
    (suite / "cases").mkdir(parents=True)
    (suite / "cases" / "TC01.yaml").write_text(yaml.safe_dump({
        "schema_version": 2, "case_id": "TC01", "title": "查询",
        "traceability": {"requirements": []}, "intent": {"under_test": "查询"},
        "preconditions": [], "action": {"capability": "ui_run"},
        "steps": [], "oracles": [],
        "source": {"steps": "1. 点击「查看」",
                   "expected": "返回 code=200，requestStatus=DRAFT，version=1"},
        "open_questions": ["原有问题"],
    }, allow_unicode=True, sort_keys=False), encoding="utf-8")

    rep = oracle_autogen.run(str(suite), workspace=str(RULES_WORKSPACE),
                             use_llm=False, promote=["TC01"])
    assert rep["det_hit"] == 1
    row = next(item for item in rep["cases"] if item["case_id"] == "TC01")
    assert row["candidates"] >= 3
    assert row["open_questions"], "候选必须挂到 open_questions 供人审"
    assert any("code" in q for q in row["open_questions"])

    written = yaml.safe_load((suite / "cases" / "TC01.yaml").read_text(encoding="utf-8"))
    assert "原有问题" in written["open_questions"]
    assert len(written["open_questions"]) == 1 + len(row["open_questions"])
    assert written["assertions"]["api"], "promote 仍要写回 assertions"
    assert written["approval"]["status"] == "draft"

    # 幂等:再次 promote 不重复追加 open_questions
    oracle_autogen.run(str(suite), workspace=str(RULES_WORKSPACE),
                       use_llm=False, promote=["TC01"])
    again = yaml.safe_load((suite / "cases" / "TC01.yaml").read_text(encoding="utf-8"))
    assert again["open_questions"] == written["open_questions"]


def test_oracle_autogen_accepts_generated_dir_layout(tmp_path):
    generated = tmp_path / "cost-baseline"
    generated.mkdir()
    (generated / "TC01.yaml").write_text(yaml.safe_dump({
        "schema_version": 2, "case_id": "TC01", "title": "查询",
        "traceability": {"requirements": []}, "intent": {"under_test": "查询"},
        "preconditions": [], "action": {"capability": "ui_run"},
        "steps": [], "oracles": [],
        "source": {"steps": "1. 点击「查看」", "expected": "返回 code=200"},
    }, allow_unicode=True, sort_keys=False), encoding="utf-8")
    rep = oracle_autogen.run(str(generated), workspace=str(RULES_WORKSPACE),
                             use_llm=False, promote=[])
    assert rep["cases_total"] == 1
    assert rep["det_hit"] == 1


def test_review_case_accept_sets_human_verified_and_content_hash():
    case = {"schema_version": 2, "case_id": "TC01", "title": "查询",
            "traceability": {"requirements": []}, "intent": {"under_test": "查询"},
            "preconditions": [], "action": {"capability": "ui_run"},
            "oracles": [], "approval": {"status": "draft"}}
    before = content_hash(case)
    accepted = review_case(case, decision="accept", reviewer="alice", note="ok")
    approval = accepted["approval"]
    assert approval["status"] == "human_verified"
    assert approval["reviewer"] == "alice"
    assert approval["approved_at"]
    assert approval["content_hash"] == before
    assert content_hash(accepted) == before, "approval 不参与内容哈希"
    rejected = review_case(case, decision="reject", reviewer="bob", note="预期不清")
    assert rejected["approval"]["status"] == "rejected"
    assert rejected["approval"]["reviewer"] == "bob"
    assert "content_hash" not in rejected["approval"]
    assert case["approval"]["status"] == "draft", "不改入参"
    try:
        review_case(case, decision="maybe")
    except ValueError:
        pass
    else:
        raise AssertionError("未知 decision 必须被拒绝")


def test_case_review_run_writes_back_files(tmp_path):
    cases_dir = tmp_path / "cases"
    cases_dir.mkdir()
    for cid in ("TC01", "TC02"):
        (cases_dir / f"{cid}.yaml").write_text(yaml.safe_dump({
            "schema_version": 2, "case_id": cid, "title": "查询",
            "traceability": {"requirements": []}, "intent": {"under_test": "查询"},
            "preconditions": [], "action": {"capability": "ui_run"},
            "oracles": [], "approval": {"status": "draft"},
        }, allow_unicode=True, sort_keys=False), encoding="utf-8")

    rep = case_review.run(cases_dir, accept=["TC01", "TC99"], reject=["TC02"],
                          reviewer="alice", note="人工复核")
    assert rep["accepted"] == ["TC01"]
    assert rep["rejected"] == ["TC02"]
    assert rep["unmatched"] == ["TC99"]
    tc01 = yaml.safe_load((cases_dir / "TC01.yaml").read_text(encoding="utf-8"))
    tc02 = yaml.safe_load((cases_dir / "TC02.yaml").read_text(encoding="utf-8"))
    assert tc01["approval"]["status"] == "human_verified"
    assert tc01["approval"]["reviewer"] == "alice"
    assert tc01["approval"]["content_hash"] == content_hash(tc01)
    assert tc02["approval"]["status"] == "rejected"


def test_review_files_accepts_single_file(tmp_path):
    path = tmp_path / "TC01.yaml"
    path.write_text(yaml.safe_dump({
        "schema_version": 2, "case_id": "TC01", "title": "查询",
        "traceability": {"requirements": []}, "intent": {"under_test": "查询"},
        "preconditions": [], "action": {"capability": "ui_run"},
        "oracles": [], "approval": {"status": "draft"},
    }, allow_unicode=True, sort_keys=False), encoding="utf-8")
    rep = review_files([path], accept=["TC01"], reject=[], reviewer="alice")
    assert rep["accepted"] == ["TC01"]
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert loaded["approval"]["status"] == "human_verified"
