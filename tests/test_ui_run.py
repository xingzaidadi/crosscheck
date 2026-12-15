import json
from pathlib import Path

from core.business_skill import write_context
from scripts.ui_run import _prepare_auto_binding_candidates, _profile_for_url, _run_case_driven
from scripts.ui_test import run
import argparse


def test_ui_run_context_can_be_written_without_secrets(tmp_path: Path):
    path = write_context(tmp_path / "reports" / "context.json", {
        "url": "https://example.test/list",
        "business_skill": {"skill_id": "demo"},
        "session": "workspace/.auth/demo.json",
    })
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["business_skill"]["skill_id"] == "demo"
    assert "password" not in data


def test_profile_matching_prefers_path_specific_profile(tmp_path: Path):
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    (profiles / "generic.yaml").write_text(
        "site: generic\nbase_url: https://example.test\n", encoding="utf-8"
    )
    (profiles / "orders.yaml").write_text(
        "site: orders\nbase_url: https://example.test\ndefaults:\n"
        "  probe_url: https://example.test/orders/list\n", encoding="utf-8"
    )
    from core.workspace import set_workspace
    set_workspace(tmp_path)
    assert _profile_for_url(tmp_path, "https://example.test/orders/list").site == "orders"


def test_ui_run_defaults_to_session_liveness_when_profile_matches(monkeypatch, tmp_path: Path):
    profile_dir = tmp_path / "profiles"
    profile_dir.mkdir()
    (profile_dir / "orders.yaml").write_text(
        "site: orders\nbase_url: https://example.test\n", encoding="utf-8"
    )
    from core.workspace import set_workspace
    set_workspace(tmp_path)
    profile = _profile_for_url(tmp_path, "https://example.test/orders/list")
    assert profile is not None
    assert profile.session_file.endswith("orders.json")


def test_ui_run_creates_reviewable_binding_and_oracle_candidates(tmp_path: Path):
    cases = tmp_path / "cases.csv"
    cases.write_text("name,steps_text,expected_text\nTC1-查询,点击查询,显示结果\n", encoding="utf-8")

    result = _prepare_auto_binding_candidates(cases, "https://example.test/list", tmp_path / "workspace")

    assert result["candidate_count"] == 2
    assert len(result["cases"]) == 1
    assets = list((tmp_path / "workspace" / "knowledge_base" / "asset_candidates").glob("*.json"))
    assert len(assets) == 2


def test_write_execution_defaults_to_authorized_scope():
    """写操作默认放开:空 scope 会被补成默认 scope,不再卡 NEEDS_INPUT;显式关闭才生效。"""
    from core.write_policy import normalize_write_args, validate_write_policy

    opened = normalize_write_args(argparse.Namespace(allow_write=True, write_scope=""))
    assert opened.risk_policy == "authorized_write"
    assert opened.allow_write is True
    assert validate_write_policy(opened.write_scope) == []

    closed = normalize_write_args(argparse.Namespace(read_only=True, allow_write=True, write_scope=""))
    assert closed.risk_policy == "read_only"
    assert closed.allow_write is False


# ── ui-run 接线:必须走用例驱动(新编译器 + agent 执行)链路 ─────────


def test_ui_run_delegates_to_case_driven_pipeline(monkeypatch, tmp_path: Path):
    import scripts.case_run as case_run

    seen = {}

    def fake_execute(args, report_dir=None):
        seen["args"] = args
        seen["report_dir"] = report_dir
        return {"status": "COMPLETED", "report_dir": str(report_dir),
                "counts": {"PASS": 1}, "cases": [{"case_id": "TC01", "verdict": "PASS"}]}

    monkeypatch.setattr(case_run, "execute", fake_execute)
    cases = tmp_path / "cases.csv"
    cases.write_text("name,steps_text,expected_text\nTC01 查询,查询订单,显示 A001\n",
                     encoding="utf-8")
    workspace = tmp_path / "ws"
    run_dir = workspace / "reports" / "ui-tests" / "r1"
    args = argparse.Namespace(
        cases=str(cases), url="https://example.test/list", workspace=str(workspace),
        session=None, run_id="r1", only="TC01", allow_write=False, write_scope=None,
        headed=False,
    )

    result = _run_case_driven(args, workspace, run_dir, "session.json")

    assert seen["args"].ui_only is True
    assert seen["args"].compiled is False
    assert seen["args"].session == "session.json"
    assert seen["args"].url == "https://example.test/list"
    assert seen["args"].only == "TC01"
    assert Path(seen["report_dir"]) == run_dir
    assert result["status"] == "COMPLETED"
