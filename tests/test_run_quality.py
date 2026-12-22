import json

from core.run_quality import score_run, write_run_quality


def _case(case_id="TC01", *, status="PASSED", verdict="PASS", strict=1, weak=0,
          executed_gate=True, exp_total=1, exp_judgeable=1, layers=None,
          trace=True, actions=True):
    gate = {
        "verdict": verdict,
        "expectations": exp_total,
        "judgeable": exp_judgeable,
        "passed": exp_judgeable if executed_gate and verdict == "PASS" else 0,
        "failed": exp_judgeable if executed_gate and verdict == "FAIL" else 0,
        "pending": 0 if executed_gate else exp_judgeable,
    }
    case = {
        "case_id": case_id,
        "status": status,
        "verdict": verdict,
        "strict_oracles": strict,
        "weak_oracles": weak,
        "acceptance": {
            "verdict": verdict,
            "gate": gate,
            "results": ([{"gating": True, "passed": verdict == "PASS"}]
                        if executed_gate else []),
            "expectations": {"total": exp_total, "judgeable": exp_judgeable,
                             "coverage": 1.0 if exp_total else None},
        },
        "execution": {"actions_replayed": [{"action": "goto"}] if actions else [],
                      "assertions": ([{"gating": True}] if executed_gate else [])},
        "evidence": {"trace": f"cases/{case_id}/trace.json"} if trace else {},
        "layers": layers or {},
    }
    return case


def _summary(cases):
    verdicts = [c.get("verdict") for c in cases]
    return {
        "schema_version": 2,
        "status": "PASSED",
        "total": len(cases),
        "pass": verdicts.count("PASS"),
        "fail": verdicts.count("FAIL"),
        "cases": cases,
    }


def test_perfect_run_scores_full_marks():
    result = score_run(_summary([
        _case("TC01", layers={"api": {"status": "PASSED",
                                      "results": [{"status": "PASSED"}]},
                              "db": {"status": "PASSED",
                                     "results": [{"status": "PASSED"}]}}),
        _case("TC02", layers={"api": {"status": "FAILED",
                                      "results": [{"status": "FAILED"}]}}),
    ]))
    assert result["score"] == 100.0, result
    assert result["grade"] == "A"
    assert result["penalties"] == []
    assert {d["name"] for d in result["dimensions"]} == {
        "execution", "judged", "expectations", "strictness", "cross_layer", "evidence"}


def test_blocked_and_inconclusive_runs_are_penalized():
    cases = [
        _case("TC01", layers={"api": {"status": "PASSED",
                                      "results": [{"status": "PASSED"}]}}),
        _case("TC02", status="NEEDS_INPUT", verdict="DEFERRED", executed_gate=False,
              trace=False, actions=False, layers={"api": {"status": "NEEDS_CONFIG",
                                                          "results": []}}),
        _case("TC03", status="INCONCLUSIVE", verdict="INCONCLUSIVE",
              executed_gate=False, trace=False),
    ]
    result = score_run(_summary(cases))
    assert result["score"] < 85
    assert result["grade"] in {"B", "C", "D"}
    kinds = {p["kind"]: p for p in result["penalties"]}
    assert kinds["needs_input"]["count"] == 1
    assert kinds["inconclusive"]["count"] == 1
    assert result["facts"]["executed_cases"] == 2
    assert result["facts"]["executed_layers"] == 1


def test_weak_only_case_is_not_judged():
    result = score_run(_summary([
        _case("TC01", strict=0, weak=3, executed_gate=False, exp_judgeable=0,
              verdict="PASS", layers={}),
    ]))
    assert result["score"] < 60
    dims = {d["name"]: d for d in result["dimensions"]}
    assert dims["judged"]["ratio"] == 0.0
    assert dims["strictness"]["ratio"] == 0.0


def test_case_without_expectation_ledger_is_judged_by_strict_oracles():
    """没有预期台账时 gate 计数为 0;严格断言已执行且有门禁行,仍应算可判定。"""
    case = _case("TC01", exp_total=0, exp_judgeable=0)
    case["acceptance"]["expectations"] = {}
    result = score_run(_summary([case]))
    assert result["facts"]["judged_cases"] == 1
    dims = {d["name"]: d for d in result["dimensions"]}
    assert dims["judged"]["ratio"] == 1.0


def test_cross_layer_dimension_is_na_when_not_requested():
    perfect = score_run(_summary([_case("TC01")]))
    assert perfect["score"] == 100.0
    assert perfect["facts"]["cross_layer_requested"] == 0
    cross = next(d for d in perfect["dimensions"] if d["name"] == "cross_layer")
    assert cross["applicable"] is False
    assert cross["weight"] == 0.0


def test_needs_config_layers_reduce_cross_layer_score():
    result = score_run(_summary([
        _case("TC01", layers={"db": {"status": "NEEDS_CONFIG", "results": []}}),
    ]))
    dim = next(d for d in result["dimensions"] if d["name"] == "cross_layer")
    assert dim["applicable"] is True
    assert dim["ratio"] == 0.0
    assert result["score"] < 100


def test_missing_evidence_reduces_score():
    result = score_run(_summary([
        _case("TC01", trace=False, actions=False, executed_gate=False),
    ]))
    dim = next(d for d in result["dimensions"] if d["name"] == "evidence")
    assert dim["ratio"] == 0.0
    assert result["score"] < 100


def test_empty_summary_has_no_data_grade():
    result = score_run({"total": 0, "cases": []})
    assert result["score"] == 0.0
    assert result["grade"] == "NO_DATA"
    assert result["dimensions"] == []


def test_findings_name_the_gaps():
    result = score_run(_summary([
        _case("TC01", status="NEEDS_INPUT", verdict="DEFERRED", executed_gate=False),
        _case("TC02", layers={"db": {"status": "NEEDS_CONFIG", "results": []}}),
    ]))
    text = "\n".join(result["findings"])
    assert "TC01" in text
    assert "db" in text


def test_write_run_quality_outputs_json_and_markdown(tmp_path):
    summary = _summary([_case("TC01")])
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False), encoding="utf-8")

    result = write_run_quality(run_dir)

    assert result["score"] == 100.0
    payload = json.loads((run_dir / "run_quality.json").read_text(encoding="utf-8"))
    assert payload["score"] == 100.0
    markdown = (run_dir / "run_quality.md").read_text(encoding="utf-8")
    assert "运行质量分" in markdown and "100" in markdown


def _failure_case(case_id, *, status="FAILED", verdict="FAIL", reason="", trace=True,
                  assertions=None, cleanup=None, required=None, layers=None):
    case = _case(case_id, status=status, verdict=verdict, layers=layers or {}, trace=trace)
    case["reason"] = reason
    case["execution"]["error"] = reason
    if assertions is not None:
        case["execution"]["assertions"] = assertions
    if cleanup is not None:
        case["cleanup"] = cleanup
    if required is not None:
        case["required_layers"] = required
    return case


def test_failure_attribution_covers_locator_assertion_env_auth_cleanup():
    result = score_run(_summary([
        _failure_case("TC01", reason="点击失败(所有定位策略落空)"),
        _failure_case("TC02", assertions=[
            {"gating": True, "passed": False, "source": "text_equals"}]),
        _failure_case("TC03", status="ENV_ERROR", verdict="INCONCLUSIVE",
                      reason="TimeoutError: Timeout 20000ms exceeded"),
        _failure_case("TC04", status="AUTH_REQUIRED", verdict="DEFERRED",
                      reason="login page detected", trace=False),
        _failure_case("TC05", reason="residue rows remain",
                      cleanup={"status": "FAILED", "message": "residue"}),
    ]))

    attribution = result["facts"]["failure_attribution"]
    assert attribution["locator"] == 1
    assert attribution["assertion"] == 1
    assert attribution["environment"] == 1
    assert attribution["auth"] == 1
    assert attribution["cleanup"] == 1
    locatable = result["facts"]["failure_locatable"]
    assert locatable["failed_cases"] == 5
    assert locatable["locatable"] == 4, "TC04 没有 trace 证据,不能被算作可定位"
    assert locatable["rate"] == 0.8


def test_coverage_facts_measure_pages_api_db_and_rules():
    cases = [
        _case("TC01", layers={"api": {"status": "PASSED",
                                      "results": [{"status": "PASSED"}]},
                              "db": {"status": "NEEDS_CONFIG", "results": []}}),
        _case("TC02", strict=0, weak=2, executed_gate=False),
    ]
    for case in cases:
        case["required_layers"] = ["ui", "api", "db"]

    coverage = score_run(_summary(cases))["facts"]["coverage"]

    assert coverage["pages"] == {"total": 2, "executed": 2, "rate": 1.0}
    assert coverage["api"] == {"requested": 2, "executed": 1, "passed": 1,
                               "rate": 0.5, "pass_rate": 0.5}
    assert coverage["db"] == {"requested": 2, "executed": 0, "passed": 0,
                              "rate": 0.0, "pass_rate": 0.0}
    assert coverage["rules"] == {"total": 2, "covered": 1, "rate": 0.5}


def test_timeout_wording_not_in_old_pattern_still_attributes_to_environment():
    """回归:旧正则只认 'timeout',真实框架的 '…ms exceeded' 会被误算成断言失败。"""
    result = score_run(_summary([
        _failure_case("TC01", reason="Page.wait_for_selector: 30000ms exceeded"),
        _failure_case("TC02", reason="PwTimeoutError: waiting for locator('#ok')"),
    ]))
    attribution = result["facts"]["failure_attribution"]
    assert attribution["environment"] == 2, attribution
    assert attribution["assertion"] == 0, attribution


def test_failure_attribution_matches_failure_class_buckets():
    from core.failure_class import FailureClass, canonical_failure, failure_bucket

    assert canonical_failure({"status": "FAILED", "verdict": "FAIL",
                              "reason": "Timeout 30000ms exceeded"}) == "environment"
    assert failure_bucket(FailureClass.TIMEOUT) == "environment"
    assert failure_bucket(FailureClass.TARGET_FAIL) == "assertion"
    assert failure_bucket(FailureClass.ASSET_MISSING) == "locator"
    assert failure_bucket(FailureClass.AUTH_FAILED) == "auth"
    assert failure_bucket(FailureClass.CLEANUP_FAILED) == "cleanup"


def test_markdown_reports_coverage_attribution_and_locatable_rate(tmp_path):
    summary = _summary([
        _failure_case("TC01", reason="点击失败(所有定位策略落空)"),
        _case("TC02"),
    ])
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False), encoding="utf-8")

    write_run_quality(run_dir)
    markdown = (run_dir / "run_quality.md").read_text(encoding="utf-8")

    assert "覆盖率" in markdown
    assert "失败归因" in markdown
    assert "失败可定位率" in markdown
    assert "定位失效" in markdown


def test_requirements_coverage_counts_only_executed_and_judged_cases(tmp_path):
    """P2-3:PRD 条目只有落到"已执行且可判定"的用例才算覆盖。"""
    covered = _case("TC01")
    covered["requirements"] = ["PRD-1", "PRD-2"]
    deferred = _case("TC02", status="NEEDS_INPUT", verdict="DEFERRED",
                     executed_gate=False, trace=False, actions=False)
    deferred["requirements"] = ["PRD-3"]
    summary = _summary([covered, deferred])

    result = score_run(summary)
    requirements = result["facts"]["coverage"]["requirements"]
    assert requirements == {"total": 3, "covered": 2, "rate": round(2 / 3, 4),
                            "uncovered": ["PRD-3"]}
    assert any("PRD 条目未覆盖" in item and "PRD-3" in item
               for item in result["findings"])

    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    write_run_quality(run_dir)
    markdown = (run_dir / "run_quality.md").read_text(encoding="utf-8")
    assert "PRD 条目" in markdown


def test_requirements_without_traceability_do_not_add_empty_row():
    result = score_run(_summary([_case("TC01")]))
    assert result["facts"]["coverage"]["requirements"] == {
        "total": 0, "covered": 0, "rate": 0.0, "uncovered": []}


def test_flaky_cases_are_penalized_and_reported():
    summary = _summary([_case("TC01"), _case("TC02")])
    summary["stability"] = {"repeat": 2, "flaky_count": 1,
                            "flaky": [{"case_id": "TC02", "verdicts": ["PASS", "FAIL"]}]}
    result = score_run(summary)

    # 两轮都通过且证据完整的运行 = 100 分;1 条 flaky 扣 3 分。
    assert result["score"] == 97.0
    penalties = {item["kind"]: item for item in result["penalties"]}
    assert penalties["flaky"]["count"] == 1 and penalties["flaky"]["points"] == 3
    assert result["facts"]["flaky_cases"] == 1
    assert any("flaky" in item and "TC02" in item for item in result["findings"])


def test_flaky_penalty_is_capped_at_ten_points():
    cases = [_case(f"TC{i:02d}") for i in range(1, 7)]
    summary = _summary(cases)
    summary["stability"] = {"repeat": 2, "flaky_count": 6, "flaky": []}
    penalties = {item["kind"]: item
                 for item in score_run(summary)["penalties"]}
    assert penalties["flaky"]["points"] == 10
