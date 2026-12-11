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
