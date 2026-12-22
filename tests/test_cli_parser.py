"""统一 CLI:解析器可单测、命令分发到脚本的映射稳定。"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import crosscheck_app.cli as cli  # noqa: E402


def test_build_parser_exposes_core_commands():
    parser = cli.build_parser()
    action = next(a for a in parser._actions if a.dest == "command")
    commands = set(action.choices)
    for name in ("login", "ui-test", "ui-run", "case-run", "scorecard", "contract-ingest"):
        assert name in commands


@pytest.mark.parametrize("argv,script,startswith", [
    (["doctor"], "scripts/preflight_install.py", []),
    (["init", "ws"], "scripts/init_workspace.py", ["ws"]),
    (["onboard", "https://x.test", "--db", "main"], "run_onboard.py", ["https://x.test"]),
    (["ui-test", "--cases", "c.xlsx", "--url", "https://x.test"], "scripts/ui_test.py",
     ["--cases", "c.xlsx", "--url", "https://x.test"]),
])
def test_dispatch_forwards_to_expected_script(monkeypatch, argv, script, startswith):
    captured = {}

    def fake_run(name, arguments):
        captured["script"] = name
        captured["arguments"] = arguments
        return 0

    monkeypatch.setattr(cli, "_run", fake_run)
    assert cli.dispatch(cli.build_parser().parse_args(argv)) == 0
    assert captured["script"] == script
    for token in startswith:
        assert token in captured["arguments"]


def test_main_accepts_argv_override(monkeypatch):
    captured = {}
    def fake_run(name, args):
        captured["script"] = name
        return 0

    monkeypatch.setattr(cli, "_run", fake_run)
    assert cli.main(["doctor"]) == 0
    assert captured["script"] == "scripts/preflight_install.py"


def test_case_run_forwards_min_strict_ratio_and_repeat(monkeypatch):
    """case-run 新加的 --min-strict-ratio/--repeat 必须原样转发给 scripts/case_run.py。"""
    captured = {}

    def fake_run(name, arguments):
        captured["script"] = name
        captured["arguments"] = arguments
        return 0

    monkeypatch.setattr(cli, "_run", fake_run)
    argv = ["case-run", "--cases", "c.yaml", "--url", "https://x.test",
            "--min-strict-ratio", "0.85", "--repeat", "3"]
    assert cli.dispatch(cli.build_parser().parse_args(argv)) == 0
    assert captured["script"] == "scripts/case_run.py"
    args = captured["arguments"]
    assert args[args.index("--min-strict-ratio") + 1] == "0.85"
    assert args[args.index("--repeat") + 1] == "3"

    captured.clear()
    argv = ["case-run", "--cases", "c.yaml", "--url", "https://x.test"]
    assert cli.dispatch(cli.build_parser().parse_args(argv)) == 0
    assert "--min-strict-ratio" not in captured["arguments"]
    assert "--repeat" not in captured["arguments"]
