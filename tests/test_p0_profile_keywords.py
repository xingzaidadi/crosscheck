"""P0-4:业务数据词与状态夹具映射从 core 迁到 workspace profile。"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

from core.case_source import RawCase
from core.casegen import PageProfile, generate_case

ROOT = Path(__file__).resolve().parent.parent
PROFILE = ROOT / "workspace" / "profiles" / "migou-cost-baseline.page.yaml"


def test_core_casegen_has_no_business_keywords():
    import core.casegen as casegen
    assert not hasattr(casegen, "DATA_KEYWORDS")
    source = Path(casegen.__file__).read_text(encoding="utf-8")
    for word in ("跨境汽运", "报价模板", "测算单", "PENDING_APPROVAL", "招采"):
        assert word not in source, f"core/casegen.py 仍含业务词:{word}"


def test_workspace_profile_owns_data_keywords_and_status_fixtures():
    data = yaml.safe_load(PROFILE.read_text(encoding="utf-8"))
    keywords = data.get("data_keywords") or []
    assert len(keywords) >= 20
    for entry in keywords:
        assert set(entry) >= {"pattern", "fixture"}
        re.compile(entry["pattern"])
    status = data.get("status_fixtures") or {}
    assert status["REJECTED"] == "rejected_record"
    assert status["COMPLETED"] == "completed_manual"
    assert status["SYNC_FAILED"] == "sync_failed_manual"


def test_profile_data_keywords_drive_data_requirements(tmp_path):
    # R1.2 起真实 profile 引用 fixture_ledger(demand_editable 可能被标为 available);
    # 本测试验证"夹具缺失→DATA_MISSING"的原始路径,用去掉 ledger 引用的副本保持口径。
    data = yaml.safe_load(PROFILE.read_text(encoding="utf-8")) or {}
    data.pop("fixture_ledger", None)
    path = tmp_path / "page.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    profile = PageProfile.load(path)
    raw = RawCase(name="TC-X", module="列表页",
                  preconditions="estimationType=DEMAND 且可编辑（WAITING_ESTIMATION）的测算单",
                  steps_text="查看列表", expected_text="展示「测算名称」")
    gen = generate_case(raw, profile)
    keys = {item.key: item for item in gen.data}
    assert "demand_editable" in keys
    assert keys["demand_editable"].status == "missing"
    assert "DATA_MISSING" in {issue.code for issue in gen.issues}


def test_status_fixtures_fallback_derived_from_record_fixtures(tmp_path):
    path = tmp_path / "page.yaml"
    path.write_text(yaml.safe_dump({
        "site": "unit", "base_url": "https://x.test",
        "routes": [{"module_regex": "列表页", "page": "list", "url": "/list"}],
        "fixtures": {"rejected_record": {"present": False}},
    }, allow_unicode=True), encoding="utf-8")
    profile = PageProfile.load(path)
    assert profile.status_fixtures() == {"REJECTED": "rejected_record"}
    gen = generate_case(RawCase(name="TC-Y", module="列表页",
                                steps_text="进入 REJECTED 状态的记录",
                                expected_text="展示「已驳回」"), profile)
    assert gen.status == "blocked_by_data"
    assert any(item.key == "rejected_record" and item.status == "missing"
               for item in gen.data)


def test_profile_without_data_keywords_has_none(tmp_path):
    path = tmp_path / "page.yaml"
    path.write_text(yaml.safe_dump({"site": "unit", "base_url": "https://x.test",
                                    "fixtures": {"editable_manual": {"present": True}}},
                                   allow_unicode=True), encoding="utf-8")
    profile = PageProfile.load(path)
    assert profile.data_keywords() == []
    gen = generate_case(RawCase(name="TC-Z", module="列表页",
                                preconditions="estimationType=DEMAND",
                                steps_text="查看列表",
                                expected_text="展示「成本测算编号」"), profile)
    assert gen.data == []
