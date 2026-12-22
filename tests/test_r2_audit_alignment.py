"""R2 审计口径对齐:casegen preconditions 对象化、supplier-risk 角色补齐、金标审计拆分指标。

背景:case-auditor 对 v2 用例要求 preconditions 为 `{"object": ...}` 且必须有 actors,
而 casegen 产出的是字符串列表、supplier-risk 46 条 compiled 夹具缺 actors,导致
golden-regression 的 audit ready_ratio 恒为 0(口径错位,不是质量归零)。
这里锁定三件事:
1. casegen 直接产出对象化 preconditions,且消费端(报告行)兼容 dict / 旧字符串;
2. supplier-risk 46 条夹具补 actors + 对象化 precondition 后审计全部 ready;
3. golden_regression 保留 open_questions 计 error 的严格口径,同时给出
   blocked_by_open_question / ready_ratio_excluding_open_questions 拆分指标。
"""
from __future__ import annotations

import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent

from core import golden_regression  # noqa: E402
from core.case_auditor import audit_case, audit_cases  # noqa: E402
from core.case_execution import to_report_case  # noqa: E402
from core.case_source import RawCase  # noqa: E402
from core.case_v2 import validate_v2  # noqa: E402
from core.casegen import PageProfile, generate_case  # noqa: E402

PROFILE_DATA = {
    "site": "unit-r2",
    "base_url": "https://x.test",
    "routes": [{"module_regex": "列表页", "page": "list", "url": "/list"}],
    "columns": ["编号", "状态"],
    "known_texts": ["查询"],
    "row_actions": ["查看"],
    "controls": {"common": ["确定"], "list": ["查询"]},
    "fixtures": {},
}


def _profile(tmp_path: Path) -> PageProfile:
    path = tmp_path / "page.yaml"
    path.write_text(yaml.safe_dump(PROFILE_DATA, allow_unicode=True), encoding="utf-8")
    return PageProfile.load(path)


def _v2(case_id: str, **overrides) -> dict:
    case = {
        "schema_version": 2,
        "case_id": case_id,
        "title": f"{case_id} 列表展示",
        "traceability": {"requirements": ["REQ-1"], "rules": [], "risks": []},
        "intent": {"target_object": "列表页", "target_action": "view",
                   "scenario": "read_only", "under_test": f"{case_id} 验证列表"},
        "preconditions": [],
        "actors": ["operator"],
        "action": {"capability": "ui", "inputs": {}},
        "steps": [{"action": "page", "target": "https://x.test/list"}],
        "oracles": [{
            "id": "A-001", "subject": "列表", "operator": "equals", "expected": True,
            "proof": "ui", "strength": "L2", "kind": "page_health", "source": "列表展示",
            "exec": {"id": "A-001", "kind": "page_health", "value": "列表",
                     "expected": True, "source": "列表展示", "fields": []},
        }],
        "wait": {},
        "open_questions": [],
        "issues": [],
        "risk": "read_only",
    }
    case.update(overrides)
    return case


def test_casegen_emits_object_preconditions_and_passes_audit(tmp_path):
    profile = _profile(tmp_path)
    raw = RawCase(name="TC-R2-01 列表查询", module="列表页",
                  preconditions="存在测试数据\n用户已登录",
                  steps_text="1. 打开列表页",
                  expected_text="展示「编号」")
    gen = generate_case(raw, profile)

    assert gen.case["preconditions"] == [{"object": "存在测试数据"}, {"object": "用户已登录"}]
    assert validate_v2(gen.case) == []
    report = audit_case(gen.case)
    assert not [item for item in report["issues"] if item["kind"] == "precondition"]


def test_casegen_empty_preconditions_stay_empty_list(tmp_path):
    profile = _profile(tmp_path)
    raw = RawCase(name="TC-R2-02", module="列表页",
                  preconditions="", steps_text="1. 打开列表页", expected_text="展示「编号」")
    gen = generate_case(raw, profile)
    assert gen.case["preconditions"] == []


def test_report_row_renders_object_and_legacy_preconditions():
    case = _v2("TC-R2-03", preconditions=[{"object": "存在测试数据"}, {"object": "用户已登录"}])
    row = to_report_case(case, {"status": "PASSED", "execution": {}})
    assert row["source_preconditions"] == "存在测试数据\n用户已登录"

    # 旧数据里遗留的字符串列表也必须能渲染,不能因为对象化升级崩掉报告
    legacy = _v2("TC-R2-04", preconditions=["存在测试数据", "用户已登录"])
    row_legacy = to_report_case(legacy, {"status": "PASSED", "execution": {}})
    assert row_legacy["source_preconditions"] == "存在测试数据\n用户已登录"


def test_supplier_risk_fixtures_are_audit_ready():
    fixtures = sorted((ROOT / "tests" / "fixtures" / "acceptance" / "supplier-risk").glob("*.yaml"))
    cases = [yaml.safe_load(path.read_text(encoding="utf-8")) for path in fixtures]
    assert len(cases) == 46
    for case in cases:
        assert case.get("actors"), f"{case.get('case_id')} 缺 actors"
        assert validate_v2(case) == [], case.get("case_id")
        for item in case.get("preconditions") or []:
            assert isinstance(item, dict) and item.get("object"), case.get("case_id")
    audit = audit_cases(cases)
    assert audit["ready"] == 46
    assert all(item["ready"] for item in audit["cases"])


def test_golden_regression_splits_open_question_blockers(tmp_path):
    root = tmp_path
    workspace = root / "workspace"
    (workspace / "config").mkdir(parents=True)
    compiled = root / "compiled"
    compiled.mkdir()
    (compiled / "TC-A.yaml").write_text(
        yaml.safe_dump(_v2("TC-A"), allow_unicode=True, sort_keys=False), encoding="utf-8")
    (compiled / "TC-B.yaml").write_text(
        yaml.safe_dump(_v2("TC-B", open_questions=["待确认:文案口径"]),
                       allow_unicode=True, sort_keys=False), encoding="utf-8")
    (compiled / "TC-C.yaml").write_text(
        yaml.safe_dump(_v2("TC-C", open_questions=["待确认:文案口径"], oracles=[]),
                       allow_unicode=True, sort_keys=False), encoding="utf-8")
    (workspace / "config" / "golden_sets.yaml").write_text(yaml.safe_dump({
        "sets": [{"id": "split", "kind": "compiled", "cases": str(compiled)}],
    }, allow_unicode=True), encoding="utf-8")

    out = root / "out"
    payload = golden_regression.run_golden(workspace=workspace, out=out)
    entry = payload["sets"][0]
    audit = entry["audit"]

    # 严格口径保留:open_questions 仍计 error,ready 只认零 error
    assert audit["total"] == 3
    assert audit["ready"] == 1
    assert audit["ready_ratio"] == 0.3333
    # 拆分口径:open_question 单独计数;排除它之后 TC-A/TC-B 可审(TC-C 仍有 oracle error)
    assert audit["blocked_by_open_question"] == 2
    assert audit["ready_excluding_open_questions"] == 2
    assert audit["ready_ratio_excluding_open_questions"] == 0.6667
    assert entry["trend"]["audit_ready_ratio"] == 0.3333
    assert entry["trend"]["audit_ready_ratio_excluding_open_questions"] == 0.6667
    saved = json.loads((out / "golden-regression.json").read_text(encoding="utf-8"))
    assert saved["sets"][0]["audit"]["blocked_by_open_question"] == 2
