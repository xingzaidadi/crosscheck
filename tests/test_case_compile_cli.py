"""编译 CLI 接线:合同校验拦截坏合同;LLM 开关离线可测。"""
from __future__ import annotations

import json
from pathlib import Path

from scripts.case_compile import run


def _write_cases(path: Path) -> Path:
    payload = {"cases": [{
        "name": "TC9-列表", "level": "P1", "module": "/模块/列表",
        "steps": "进入列表", "expected": "页面提示“保存成功”",
    }]}
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def test_run_writes_only_valid_cases_and_reports_llm_audit(tmp_path):
    source = _write_cases(tmp_path / "cases.json")
    out = tmp_path / "reports"
    cases_out = tmp_path / "compiled"
    fake = lambda messages: json.dumps(  # noqa: E731
        [{"line": "页面提示“保存成功”", "kind": "visibility", "value": "保存成功"}],
        ensure_ascii=False)
    report = run(source, "https://test.example/list", out, cases_out, llm=fake)
    assert report["invalid_cases"] == []
    # 确定性编译器已经覆盖提示行,模型提案不再重复添加,审计要如实分开记账。
    assert report["llm"]["applied"] == 0
    assert report["llm"]["already_resolved"] == 1
    assert report["llm"]["rejected"] == 0
    assert (cases_out / "TC9.yaml").is_file()
    assert json.loads((out / "compile-report.json").read_text(encoding="utf-8"))["cases_total"] == 1


def test_run_records_preexisting_proposals(tmp_path):
    source = _write_cases(tmp_path / "cases.json")
    report = run(source, "https://test.example/list", tmp_path / "reports", tmp_path / "compiled",
                 proposals={"TC9": [{"line": "页面提示“保存成功”", "kind": "telepathy", "value": "x"}]})
    # 非法提案被拒收,但合同仍然有效,不应产生 invalid case
    assert report["invalid_cases"] == []
    assert report["cases"][0]["oracles"] == 1
    assert report["llm"]["applied"] == 0
    assert report["llm"]["already_resolved"] == 1
