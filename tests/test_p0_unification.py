"""P0-1 统一入口:oracle 词汇单一事实来源 + 新子命令解析/转发。"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import crosscheck_app.cli as cli  # noqa: E402
from core import case_compile, casegen, llm_compile  # noqa: E402
from core import oracle_kinds  # noqa: E402


def test_oracle_vocabulary_is_single_source():
    assert case_compile._KIND_MAP is oracle_kinds.KIND_MAP
    assert llm_compile._KIND_MAP is oracle_kinds.KIND_MAP
    assert case_compile.HTTP is oracle_kinds.HTTP_RE
    assert casegen.HTTP_RE is oracle_kinds.HTTP_RE
    assert casegen.quotes("点击「确定」并看到“保存成功”") == ["确定", "保存成功"]
    assert oracle_kinds.quotes("无引号") == []


def test_parser_exposes_unified_generation_commands():
    parser = cli.build_parser()
    action = next(a for a in parser._actions if a.dest == "command")
    commands = set(action.choices)
    for name in ("case-gen", "oracle-autogen", "adversarial-gen", "case-review",
                 "ai-casegen", "generate-and-run", "golden-regression", "case-feedback"):
        assert name in commands


def _dispatch(monkeypatch, argv):
    captured = {}

    def fake_run(name, arguments):
        captured["script"] = name
        captured["arguments"] = list(arguments)
        return 0

    monkeypatch.setattr(cli, "_run", fake_run)
    assert cli.dispatch(cli.build_parser().parse_args(argv)) == 0
    return captured


def test_case_gen_dispatch(monkeypatch):
    captured = _dispatch(monkeypatch, [
        "case-gen", "--cases", "c.xlsx", "--profile", "p.page.yaml", "--out", "out",
        "--only", "TC01,TC02", "--quiet"])
    assert captured["script"] == "scripts/casegen.py"
    args = captured["arguments"]
    assert args[args.index("--cases") + 1] == "c.xlsx"
    assert args[args.index("--profile") + 1] == "p.page.yaml"
    assert args[args.index("--out") + 1] == "out"
    assert args[args.index("--only") + 1] == "TC01,TC02"
    assert "--quiet" in args


def test_oracle_autogen_dispatch(monkeypatch):
    captured = _dispatch(monkeypatch, [
        "oracle-autogen", "--suite", "s", "--workspace", "w", "--promote", "TC01"])
    assert captured["script"] == "scripts/oracle_autogen.py"
    args = captured["arguments"]
    assert args[args.index("--suite") + 1] == "s"
    assert args[args.index("--workspace") + 1] == "w"
    assert args[args.index("--promote") + 1] == "TC01"


def test_adversarial_gen_dispatch(monkeypatch):
    captured = _dispatch(monkeypatch, [
        "adversarial-gen", "--contract", "c.json", "--out", "neg.json"])
    assert captured["script"] == "scripts/adversarial_gen.py"
    args = captured["arguments"]
    assert args[args.index("--contract") + 1] == "c.json"
    assert args[args.index("--out") + 1] == "neg.json"


def test_case_review_dispatch(monkeypatch):
    captured = _dispatch(monkeypatch, [
        "case-review", "--cases", "d", "--accept", "TC01", "--reject", "TC02",
        "--reviewer", "alice", "--note", "ok"])
    assert captured["script"] == "scripts/case_review.py"
    args = captured["arguments"]
    assert args[args.index("--cases") + 1] == "d"
    assert args[args.index("--accept") + 1] == "TC01"
    assert args[args.index("--reject") + 1] == "TC02"
    assert args[args.index("--reviewer") + 1] == "alice"
    assert args[args.index("--note") + 1] == "ok"


def test_case_review_dispatch_forwards_clarification_backfill(monkeypatch):
    captured = _dispatch(monkeypatch, [
        "case-review", "--cases", "d", "--clarifications", "ws/clarifications",
        "--answer", "q1=按规则A", "--accept-clarification", "r1=alice",
        "--accept-clarification", "r2=alice"])
    assert captured["script"] == "scripts/case_review.py"
    args = captured["arguments"]
    assert args[args.index("--clarifications") + 1] == "ws/clarifications"
    assert args[args.index("--answer") + 1] == "q1=按规则A"
    assert args.count("--accept-clarification") == 2
    assert args[args.index("--accept-clarification") + 1] == "r1=alice"
    assert args[-1] == "r2=alice"


def test_ai_casegen_dispatch(monkeypatch):
    captured = _dispatch(monkeypatch, [
        "ai-casegen", "--cases", "c.xlsx", "--profile", "p.page.yaml", "--out", "out",
        "--llm"])
    assert captured["script"] == "scripts/ai_casegen.py"
    args = captured["arguments"]
    assert args[args.index("--cases") + 1] == "c.xlsx"
    assert args[args.index("--profile") + 1] == "p.page.yaml"
    assert args[args.index("--out") + 1] == "out"
    assert "--llm" in args


def test_generate_and_run_dispatch(monkeypatch):
    captured = _dispatch(monkeypatch, [
        "generate-and-run", "--url", "https://x.test", "--cases", "c.xlsx",
        "--profile", "p.page.yaml", "--workspace", "w", "--source", "src/front",
        "--read-only"])
    assert captured["script"] == "scripts/generate_and_run.py"
    args = captured["arguments"]
    assert args[args.index("--url") + 1] == "https://x.test"
    assert args[args.index("--cases") + 1] == "c.xlsx"
    assert args[args.index("--profile") + 1] == "p.page.yaml"
    assert args[args.index("--workspace") + 1] == "w"
    assert args[args.index("--source") + 1] == "src/front"
    assert "--read-only" in args


def test_golden_regression_dispatch(monkeypatch):
    captured = _dispatch(monkeypatch, [
        "golden-regression", "--workspace", "w", "--out", "r.json", "--execute"])
    assert captured["script"] == "scripts/golden_regression.py"
    args = captured["arguments"]
    assert args[args.index("--workspace") + 1] == "w"
    assert args[args.index("--out") + 1] == "r.json"
    assert "--execute" in args


def test_case_feedback_dispatch(monkeypatch):
    captured = _dispatch(monkeypatch, [
        "case-feedback", "--cases", "d", "--run", "run1"])
    assert captured["script"] == "scripts/case_feedback.py"
    args = captured["arguments"]
    assert args[args.index("--cases") + 1] == "d"
    assert args[args.index("--run") + 1] == "run1"


def test_case_compile_forwards_source_and_llm_flags(monkeypatch):
    captured = _dispatch(monkeypatch, [
        "case-compile", "--cases", "c.xlsx", "--url", "https://x.test",
        "--source", "src/a", "--source", "src/b", "--llm", "--proposals", "p.json"])
    assert captured["script"] == "scripts/case_compile.py"
    args = captured["arguments"]
    assert args.count("--source") == 2
    assert args[args.index("--source") + 1] == "src/a"
    assert "--llm" in args
    assert args[args.index("--proposals") + 1] == "p.json"


def test_ui_onboard_forwards_source(monkeypatch):
    captured = _dispatch(monkeypatch, [
        "ui-onboard", "--system", "Demo", "--url", "https://x.test", "--cases", "c.xlsx",
        "--source", "src/front"])
    assert captured["script"] == "scripts/ui_onboard.py"
    args = captured["arguments"]
    assert args[args.index("--source") + 1] == "src/front"
