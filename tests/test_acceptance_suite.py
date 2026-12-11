"""ebuy-demand 只读验收用例集:20 条 UI + 10 条跨层,离线可自检。

这组 fixture 是 Sprint 1 的首个验收系统用例集:结构必须同时满足 v2 合同与
发布版 JSON Schema 校验器;每条业务预期都必须落在严格(UI)或跨层(API/DB)
断言上,不允许出现无法判定的预期;只读用例的可判定覆盖率必须达到 100%。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from core.acceptance_gate import evaluate_acceptance
from core.case_contract import validate_contract
from core.case_execution import load_compiled_cases, strict_oracles, weak_oracles
from core.case_v2 import STEP_ACTIONS, validate_v2
from core.expectation_ledger import build_expectation_ledger

SUITE_DIR = Path(__file__).resolve().parent / "fixtures" / "acceptance" / "ebuy-demand"


@pytest.fixture(scope="module")
def cases():
    loaded = load_compiled_cases(SUITE_DIR)
    assert len(loaded) == 30, f"验收用例必须是 30 条,实际 {len(loaded)}"
    return loaded


def test_suite_split_is_20_ui_plus_10_cross_layer(cases):
    ui_only = [c for c in cases if str(c["case_id"]).startswith("EBY-RO-")]
    cross = [c for c in cases if str(c["case_id"]).startswith("EBY-XL-")]
    assert len(ui_only) == 20
    assert len(cross) == 10
    assert len({c["case_id"] for c in cases}) == 30


def test_every_case_passes_v2_and_contract_validation(cases):
    for case in cases:
        assert validate_v2(case) == [], (case["case_id"], validate_v2(case))
        assert validate_contract(case) == [], (case["case_id"], validate_contract(case))
        assert case["risk"] == "read_only", case["case_id"]
        for step in case["steps"]:
            assert step["action"] in STEP_ACTIONS, (case["case_id"], step)


def test_every_case_has_strict_oracles_and_no_weak_only_gate(cases):
    for case in cases:
        assert strict_oracles(case), f"{case['case_id']} 缺少严格断言"
        assert not weak_oracles(case), f"{case['case_id']} 含弱断言,无法支撑结论"


def test_every_expected_line_is_judgeable(cases):
    for case in cases:
        ledger = build_expectation_ledger(case)
        assert ledger["total"] == len(case["oracles"]), case["case_id"]
        assert ledger["unresolved"] == 0, (case["case_id"], ledger["rows"])
        assert ledger["coverage"] == 1.0, (case["case_id"], ledger["rows"])
        assert ledger["judgeable"] == ledger["total"], (case["case_id"], ledger["rows"])
        assert ledger["strict_covered"] >= 1, case["case_id"]


def test_cases_exercise_real_actions(cases):
    # 这两条是首屏契约核验,只需要声明打开页面。
    page_only = {"EBY-RO-01", "EBY-XL-02"}
    for case in cases:
        if case["case_id"] in page_only:
            continue
        assert any(step["action"] != "page" for step in case["steps"]), case["case_id"]


def test_acceptance_gate_passes_when_all_judgeable_oracles_pass(cases):
    for case in cases:
        assertions = []
        layers: dict[str, dict] = {}
        for oracle in case["oracles"]:
            row = {"v2_id": oracle["id"], "source": oracle["source"], "status": "PASSED"}
            if oracle["proof"] == "ui":
                assertions.append({**row, "passed": True, "gating": True})
            else:
                layers.setdefault(oracle["proof"], {"status": "PASSED", "results": []})
                layers[oracle["proof"]]["results"].append(row)
        result = {"status": "PASSED", "execution": {"assertions": assertions},
                  "layers": layers}
        verdict = evaluate_acceptance(case, result)
        assert verdict["verdict"] == "PASS", (case["case_id"], verdict)
        assert verdict["judgeable_ratio"] == 1.0, case["case_id"]


def test_acceptance_gate_fails_on_a_single_failed_judgeable_oracle(cases):
    case = next(c for c in cases if c["case_id"] == "EBY-XL-01")
    assertions, layers = [], {}
    for oracle in case["oracles"]:
        passed = oracle["id"] != "A-007"  # 列表接口总条数判失败
        row = {"v2_id": oracle["id"], "source": oracle["source"],
               "status": "PASSED" if passed else "FAILED"}
        if oracle["proof"] == "ui":
            assertions.append({**row, "passed": passed, "gating": True})
        else:
            layers.setdefault(oracle["proof"], {"status": "PASSED", "results": []})
            layers[oracle["proof"]]["results"].append(row)
    verdict = evaluate_acceptance(
        case, {"status": "PASSED", "execution": {"assertions": assertions},
               "layers": layers})
    assert verdict["verdict"] == "FAIL"
    assert verdict["failed"] == 1
