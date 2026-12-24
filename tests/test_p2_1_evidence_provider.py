"""P2-1: 非功能证据 provider 契约与非功能摄取骨架单测。"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

from core.evidence_provider import (SCHEMA_VERSION, CompatibilityEvidenceProvider,
                                    EvidenceProvider, PerformanceEvidenceProvider,
                                    SecurityEvidenceProvider, assess_evidence_dir,
                                    collect_evidence, default_providers,
                                    normalize_result, sha256_bytes, sha256_file,
                                    write_evidence)

CONTRACT_KEYS = {"schema_version", "kind", "verdict", "metrics", "sha256", "reasons",
                 "command", "report_path", "exit_code"}


def _write_json(path: Path, data: object, *, encoding: str = "utf-8") -> Path:
    path.write_text(json.dumps(data, ensure_ascii=False), encoding=encoding)
    return path


def _perf_report(path: Path, *, encoding: str = "utf-8", **overrides: object) -> Path:
    data: dict[str, object] = {"p95_ms": 120, "p99_ms": 300, "error_rate": 0.002,
                               "throughput_rps": 500}
    data.update(overrides)
    return _write_json(path, data, encoding=encoding)


# --------------------------------------------------------------------------- #
# 摘要与 normalze_result
# --------------------------------------------------------------------------- #
def test_sha256_helpers_match_hashlib(tmp_path: Path):
    payload = b"evidence-provider-check"
    assert sha256_bytes(payload) == hashlib.sha256(payload).hexdigest()

    target = tmp_path / "report.json"
    target.write_bytes(payload)
    assert sha256_file(target) == hashlib.sha256(payload).hexdigest()
    assert len(sha256_file(target)) == 64


def test_sha256_file_missing_raises(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        sha256_file(tmp_path / "not-exist.json")


def test_normalize_result_contract_and_verdict_normalization(tmp_path: Path):
    report = _write_json(tmp_path / "r.json", {"a": 1})
    expected_sha = hashlib.sha256(report.read_bytes()).hexdigest()

    ok = normalize_result("performance", verdict="PASS", metrics={"p95_ms": 1.0},
                          reasons=[], report_path=str(report), command=["echo", "hi"],
                          exit_code=0)
    assert set(ok) == CONTRACT_KEYS
    assert ok["schema_version"] == SCHEMA_VERSION == 1
    assert ok["kind"] == "performance"
    assert ok["verdict"] == "PASS"
    assert ok["sha256"] == expected_sha
    assert ok["command"] == ["echo", "hi"]
    assert ok["exit_code"] == 0
    assert ok["report_path"] == str(report)

    for legal in ("PASS", "FAIL", "INCONCLUSIVE"):
        assert normalize_result("x", verdict=legal, metrics={}, reasons=[])["verdict"] == legal

    odd = normalize_result("x", verdict="MAYBE", metrics={}, reasons=["原始原因"])
    assert odd["verdict"] == "INCONCLUSIVE"
    assert "原始原因" in odd["reasons"]
    assert any("MAYBE" in reason for reason in odd["reasons"])
    # 小写 verdict 不在允许集合内,同样落为 INCONCLUSIVE
    lower = normalize_result("x", verdict="pass", metrics={}, reasons=[])
    assert lower["verdict"] == "INCONCLUSIVE"
    # 传入单条字符串原因时整体保留,不按字符拆开
    single = normalize_result("x", verdict="PASS", metrics={}, reasons="单条原因")
    assert single["reasons"] == ["单条原因"]


def test_normalize_result_defaults_and_invalid_metrics():
    res = normalize_result("x", verdict="FAIL", metrics=[1, 2], reasons=None,
                           report_path="")
    assert res["metrics"] == {}
    assert any("metrics" in r for r in res["reasons"])
    assert res["sha256"] == ""
    assert res["command"] == []
    assert res["exit_code"] is None
    assert res["report_path"] == ""
    # report_path 指向不存在的文件时 sha256 为空串且不抛异常
    res2 = normalize_result("x", verdict="PASS", metrics={}, reasons=[],
                            report_path="no-such-file.json")
    assert res2["sha256"] == ""


# --------------------------------------------------------------------------- #
# 性能 provider
# --------------------------------------------------------------------------- #
def test_performance_pass(tmp_path: Path):
    report = _perf_report(tmp_path / "performance.json")
    res = collect_evidence("performance", report_path=report)
    assert set(res) == CONTRACT_KEYS
    assert res["verdict"] == "PASS"
    assert res["kind"] == "performance"
    assert res["metrics"]["p95_ms"] == 120.0
    assert res["metrics"]["p99_ms"] == 300.0
    assert res["metrics"]["error_rate"] == 0.002
    assert res["metrics"]["throughput_rps"] == 500.0
    assert res["metrics"]["max_p95_ms"] == 800.0
    assert res["metrics"]["max_error_rate"] == 0.01
    assert res["sha256"] == hashlib.sha256(report.read_bytes()).hexdigest()
    assert res["exit_code"] is None


def test_performance_fail_on_p95_and_error_rate(tmp_path: Path):
    slow = _perf_report(tmp_path / "slow.json", p95_ms=801)
    res_slow = PerformanceEvidenceProvider().collect(report_path=slow)
    assert res_slow["verdict"] == "FAIL"
    assert any("p95_ms" in r for r in res_slow["reasons"])

    flaky = _perf_report(tmp_path / "flaky.json", error_rate=0.01 + 1e-9)
    res_flaky = PerformanceEvidenceProvider().collect(report_path=flaky)
    assert res_flaky["verdict"] == "FAIL"
    assert any("error_rate" in r for r in res_flaky["reasons"])

    # 恰好等于阈值不算超阈值
    edge = _perf_report(tmp_path / "edge.json", p95_ms=800, error_rate=0.01)
    assert PerformanceEvidenceProvider().collect(report_path=edge)["verdict"] == "PASS"


def test_performance_config_overrides_thresholds(tmp_path: Path):
    report = _perf_report(tmp_path / "perf.json", p95_ms=900, error_rate=0.03)
    provider = PerformanceEvidenceProvider()
    assert provider.collect(report_path=report)["verdict"] == "FAIL"

    res = provider.collect(report_path=report,
                           config={"max_p95_ms": 1000, "max_error_rate": 0.05})
    assert res["verdict"] == "PASS"
    assert res["metrics"]["max_p95_ms"] == 1000.0
    assert res["metrics"]["max_error_rate"] == 0.05

    # 只覆盖一个阈值,另一个保持默认
    res2 = provider.collect(report_path=report, config={"max_p95_ms": 1000})
    assert res2["verdict"] == "FAIL"
    assert res2["metrics"]["max_error_rate"] == 0.01


def test_performance_inconclusive_when_core_metrics_missing(tmp_path: Path):
    empty = _write_json(tmp_path / "empty.json", {})
    res = PerformanceEvidenceProvider().collect(report_path=empty)
    assert res["verdict"] == "INCONCLUSIVE"
    assert res["metrics"]["p95_ms"] is None
    assert res["metrics"]["error_rate"] is None

    only_p99 = _write_json(tmp_path / "p99.json", {"p99_ms": 500, "throughput_rps": 10})
    res2 = PerformanceEvidenceProvider().collect(report_path=only_p99)
    assert res2["verdict"] == "INCONCLUSIVE"

    bad_type = _write_json(tmp_path / "bad.json", {"p95_ms": "fast", "error_rate": None})
    assert PerformanceEvidenceProvider().collect(report_path=bad_type)["verdict"] == "INCONCLUSIVE"


def test_performance_partial_metrics_still_evaluated(tmp_path: Path):
    provider = PerformanceEvidenceProvider()
    only_p95 = _write_json(tmp_path / "a.json", {"p95_ms": 100})
    assert provider.collect(report_path=only_p95)["verdict"] == "PASS"

    only_err = _write_json(tmp_path / "b.json", {"error_rate": 0.2})
    assert provider.collect(report_path=only_err)["verdict"] == "FAIL"

    p95_high = _write_json(tmp_path / "c.json", {"p95_ms": 999})
    assert provider.collect(report_path=p95_high)["verdict"] == "FAIL"


# --------------------------------------------------------------------------- #
# 安全 provider
# --------------------------------------------------------------------------- #
def test_security_findings_pass(tmp_path: Path):
    report = _write_json(tmp_path / "security.json", {
        "findings": [{"severity": "medium", "title": "m"}, {"severity": "LOW"},
                     {"severity": "low"}, {}],
    })
    res = collect_evidence("security", report_path=report)
    assert res["verdict"] == "PASS"
    assert res["metrics"]["critical"] == 0
    assert res["metrics"]["high"] == 0
    assert res["metrics"]["medium"] == 1
    assert res["metrics"]["low"] == 2
    assert res["metrics"]["unknown"] == 1
    assert res["metrics"]["total"] == 4

    clean = _write_json(tmp_path / "clean.json", {"findings": []})
    assert SecurityEvidenceProvider().collect(report_path=clean)["verdict"] == "PASS"


def test_security_findings_fail_on_critical_or_high(tmp_path: Path):
    crit = _write_json(tmp_path / "crit.json",
                       {"findings": [{"severity": "critical"}, {"severity": "low"}]})
    res = SecurityEvidenceProvider().collect(report_path=crit)
    assert res["verdict"] == "FAIL"
    assert res["metrics"]["critical"] == 1
    assert any("critical" in r for r in res["reasons"])

    high = _write_json(tmp_path / "high.json", {"findings": [{"severity": "High"}]})
    res2 = SecurityEvidenceProvider().collect(report_path=high)
    assert res2["verdict"] == "FAIL"
    assert res2["metrics"]["high"] == 1


def test_security_counts_format(tmp_path: Path):
    provider = SecurityEvidenceProvider()

    failed = _write_json(tmp_path / "f.json", {"critical": 0, "high": 2})
    res_fail = provider.collect(report_path=failed)
    assert res_fail["verdict"] == "FAIL"
    assert res_fail["metrics"]["high"] == 2
    assert res_fail["metrics"]["total"] == 2

    passed = _write_json(tmp_path / "p.json", {"critical": 0, "high": 0, "medium": 3})
    res_pass = provider.collect(report_path=passed)
    assert res_pass["verdict"] == "PASS"
    assert res_pass["metrics"]["medium"] == 3
    assert res_pass["metrics"]["total"] == 3


def test_security_inconclusive_cases(tmp_path: Path):
    provider = SecurityEvidenceProvider()

    missing = _write_json(tmp_path / "m.json", {"summary": "nothing here"})
    assert provider.collect(report_path=missing)["verdict"] == "INCONCLUSIVE"

    bad_findings = _write_json(tmp_path / "b.json", {"findings": "critical"})
    assert provider.collect(report_path=bad_findings)["verdict"] == "INCONCLUSIVE"

    bad_count = _write_json(tmp_path / "c.json", {"critical": -1})
    res = provider.collect(report_path=bad_count)
    assert res["verdict"] == "INCONCLUSIVE"
    bad_count_type = _write_json(tmp_path / "d.json", {"high": "two"})
    assert provider.collect(report_path=bad_count_type)["verdict"] == "INCONCLUSIVE"


# --------------------------------------------------------------------------- #
# 兼容性 provider
# --------------------------------------------------------------------------- #
def test_compatibility_matrix_pass_and_fail(tmp_path: Path):
    provider = CompatibilityEvidenceProvider()
    ok = _write_json(tmp_path / "ok.json", {
        "matrix": {"chrome": "passed", "firefox": "PASSED", "safari": "skipped"},
    })
    res_ok = provider.collect(report_path=ok)
    assert res_ok["verdict"] == "PASS"
    assert res_ok["metrics"] == {"passed": 2, "failed": 0, "total": 3}

    bad = _write_json(tmp_path / "bad.json", {
        "matrix": {"chrome": "passed", "ie": "failed", "edge": {"status": "fail"}},
    })
    res_bad = provider.collect(report_path=bad)
    assert res_bad["verdict"] == "FAIL"
    assert res_bad["metrics"] == {"passed": 1, "failed": 2, "total": 3}


def test_compatibility_results_pass_and_fail(tmp_path: Path):
    provider = CompatibilityEvidenceProvider()
    ok = _write_json(tmp_path / "ok.json", {
        "results": [{"name": "a", "status": "passed"}, {"name": "b", "status": "ok"}],
    })
    res_ok = provider.collect(report_path=ok)
    assert res_ok["verdict"] == "PASS"
    assert res_ok["metrics"] == {"passed": 2, "failed": 0, "total": 2}

    bad = _write_json(tmp_path / "bad.json", {
        "results": [{"name": "a", "status": "passed"}, {"name": "b", "status": "failed"}],
    })
    res_bad = provider.collect(report_path=bad)
    assert res_bad["verdict"] == "FAIL"
    assert res_bad["metrics"] == {"passed": 1, "failed": 1, "total": 2}


def test_compatibility_inconclusive_on_empty_or_missing(tmp_path: Path):
    provider = CompatibilityEvidenceProvider()
    cases = [{}, {"matrix": {}}, {"matrix": []}, {"results": []}, {"results": {}},
             {"other": 1}]
    for index, data in enumerate(cases):
        path = _write_json(tmp_path / f"case_{index}.json", data)
        res = provider.collect(report_path=path)
        assert res["verdict"] == "INCONCLUSIVE", data
        assert res["metrics"] == {"passed": 0, "failed": 0, "total": 0}


# --------------------------------------------------------------------------- #
# 基类收集流程:报告缺失 / 非法 / BOM / 命令
# --------------------------------------------------------------------------- #
def test_collect_missing_and_invalid_report_inconclusive(tmp_path: Path):
    provider = PerformanceEvidenceProvider()

    res_none = provider.collect()
    assert res_none["verdict"] == "INCONCLUSIVE"
    assert res_none["sha256"] == ""

    res_missing = provider.collect(report_path=tmp_path / "missing.json")
    assert res_missing["verdict"] == "INCONCLUSIVE"
    assert res_missing["sha256"] == ""
    assert any("不存在" in r for r in res_missing["reasons"])

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not json", encoding="utf-8")
    res_bad = provider.collect(report_path=bad_json)
    assert res_bad["verdict"] == "INCONCLUSIVE"
    assert res_bad["sha256"] == hashlib.sha256(bad_json.read_bytes()).hexdigest()

    not_object = _write_json(tmp_path / "list.json", [1, 2, 3])
    assert provider.collect(report_path=not_object)["verdict"] == "INCONCLUSIVE"


def test_collect_reads_utf8_bom_report(tmp_path: Path):
    report = _perf_report(tmp_path / "performance_bom.json", p95_ms=50, encoding="utf-8-sig")
    res = collect_evidence("performance", report_path=str(report))
    assert res["verdict"] == "PASS"
    assert res["metrics"]["p95_ms"] == 50.0
    assert report.read_bytes().startswith(b"\xef\xbb\xbf")


def test_collect_with_command_generates_report(tmp_path: Path):
    report = tmp_path / "generated.json"
    script = (
        "import json, pathlib, sys; "
        "pathlib.Path(sys.argv[1]).write_text(json.dumps("
        "{'p95_ms': 120, 'p99_ms': 300, 'error_rate': 0.002, "
        "'throughput_rps': 500}), encoding='utf-8')"
    )
    command = [sys.executable, "-c", script, str(report)]
    res = PerformanceEvidenceProvider().collect(report_path=report, command=command,
                                                timeout_s=30)
    assert report.is_file()
    assert res["verdict"] == "PASS"
    assert res["exit_code"] == 0
    assert res["command"] == command
    assert res["report_path"] == str(report)
    assert res["sha256"] == hashlib.sha256(report.read_bytes()).hexdigest()


def test_collect_command_nonzero_keeps_explicit_fail(tmp_path: Path):
    report = tmp_path / "security.json"
    script = (
        "import json, pathlib, sys; "
        "pathlib.Path(sys.argv[1]).write_text(json.dumps("
        "{'findings': [{'severity': 'critical'}]}), encoding='utf-8'); "
        "sys.exit(2)"
    )
    command = [sys.executable, "-c", script, str(report)]
    res = SecurityEvidenceProvider().collect(report_path=report, command=command,
                                             timeout_s=30)
    assert res["exit_code"] == 2
    assert res["verdict"] == "FAIL"
    assert any("退出码" in r for r in res["reasons"])
    assert any("critical" in r for r in res["reasons"])


def test_collect_command_nonzero_downgrades_pass(tmp_path: Path):
    report = tmp_path / "performance.json"
    script = (
        "import json, pathlib, sys; "
        "pathlib.Path(sys.argv[1]).write_text(json.dumps("
        "{'p95_ms': 100, 'error_rate': 0.001}), encoding='utf-8'); "
        "sys.exit(3)"
    )
    command = [sys.executable, "-c", script, str(report)]
    res = PerformanceEvidenceProvider().collect(report_path=report, command=command,
                                                timeout_s=30)
    assert res["exit_code"] == 3
    assert res["verdict"] == "INCONCLUSIVE"
    assert any("退出码" in r for r in res["reasons"])


def test_collect_command_failure_and_timeout_do_not_raise(tmp_path: Path):
    provider = PerformanceEvidenceProvider()

    res_missing_cmd = provider.collect(
        report_path=tmp_path / "none.json",
        command=[str(tmp_path / "no-such-binary"), "--flag"],
    )
    assert res_missing_cmd["verdict"] == "INCONCLUSIVE"
    assert res_missing_cmd["exit_code"] is None

    report = _perf_report(tmp_path / "pre.json", p95_ms=10)
    res_timeout = provider.collect(
        report_path=report,
        command=[sys.executable, "-c", "import time; time.sleep(5)"],
        timeout_s=0.2,
    )
    # 超时未执行成功,即使已有合格报告也降级为 INCONCLUSIVE
    assert res_timeout["verdict"] == "INCONCLUSIVE"
    assert res_timeout["exit_code"] is None
    assert any("超时" in r for r in res_timeout["reasons"])


# --------------------------------------------------------------------------- #
# 注册表、顶层入口、写盘、目录分派与确定性
# --------------------------------------------------------------------------- #
def test_default_providers_keys_and_kinds():
    providers = default_providers()
    assert set(providers) == {"performance", "security", "compatibility"}
    assert isinstance(providers["performance"], PerformanceEvidenceProvider)
    assert isinstance(providers["security"], SecurityEvidenceProvider)
    assert isinstance(providers["compatibility"], CompatibilityEvidenceProvider)
    for kind, provider in providers.items():
        assert isinstance(provider, EvidenceProvider)
        assert provider.kind == kind


def test_collect_evidence_unknown_kind_raises_value_error(tmp_path: Path):
    report = _perf_report(tmp_path / "performance.json")
    with pytest.raises(ValueError):
        collect_evidence("unknown-kind", report_path=report)
    with pytest.raises(ValueError):
        collect_evidence("", report_path=report)
    # 已知 kind 正常分派
    assert collect_evidence("performance", report_path=report)["kind"] == "performance"


def test_write_evidence_and_determinism(tmp_path: Path):
    report = _write_json(tmp_path / "security.json", {
        "findings": [{"severity": "high"}, {"severity": "low"}],
    })
    first = collect_evidence("security", report_path=report)
    second = collect_evidence("security", report_path=report)
    assert first == second

    out1 = write_evidence(first, tmp_path / "out" / "a.json")
    out2 = write_evidence(second, tmp_path / "out" / "b.json")
    assert isinstance(out1, Path) and out1.is_file()
    assert json.loads(out1.read_text(encoding="utf-8")) == first
    assert out1.read_text(encoding="utf-8") == out2.read_text(encoding="utf-8")

    # 性能证据同样确定性
    perf = _perf_report(tmp_path / "performance.json")
    assert (collect_evidence("performance", report_path=perf)
            == collect_evidence("performance", report_path=perf))


def test_assess_evidence_dir_dispatch(tmp_path: Path):
    _write_json(tmp_path / "performance_smoke.json", {"p95_ms": 100, "error_rate": 0.0})
    _write_json(tmp_path / "anything.json", {"kind": "security", "findings": []})
    _write_json(tmp_path / "compatibility.json", {"matrix": {"a": "passed"}})
    _write_json(tmp_path / "mystery.json", {"foo": 1})
    (tmp_path / "performance_broken.json").write_text("{oops", encoding="utf-8")

    results = assess_evidence_dir(tmp_path)
    by_name = {Path(r["report_path"]).name: r for r in results}
    assert [Path(r["report_path"]).name for r in results] == sorted(by_name)
    assert by_name["performance_smoke.json"]["kind"] == "performance"
    assert by_name["performance_smoke.json"]["verdict"] == "PASS"
    assert by_name["anything.json"]["kind"] == "security"
    assert by_name["anything.json"]["verdict"] == "PASS"
    assert by_name["compatibility.json"]["kind"] == "compatibility"
    assert by_name["compatibility.json"]["verdict"] == "PASS"
    assert by_name["mystery.json"]["verdict"] == "INCONCLUSIVE"
    assert by_name["performance_broken.json"]["kind"] == "performance"
    assert by_name["performance_broken.json"]["verdict"] == "INCONCLUSIVE"

    assert assess_evidence_dir(tmp_path / "no-such-dir") == []
