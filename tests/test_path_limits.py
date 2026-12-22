"""Windows 长路径预算:深目录必须在开跑前被拦住并给出改法,而不是 WinError 206。

覆盖三件事:
  1. 纯函数的 ok / tight / over 判定(用 platform 注入,跨平台可跑);
  2. 非 Windows 平台是 no-op;
  3. case_run 接线:over 直接拒绝、不启动执行;tight 照常执行并随 summary 留档。
"""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.path_limits import (
    SAFE_MARGIN,
    WINDOWS_MAX_PATH,
    agent_evidence_paths,
    check_path_budget,
)


def _deep_workspace(total_length: int) -> Path:
    """构造总长恰好为 total_length 的工作区路径(纯字符串,不落盘)。"""
    head = "C:/"
    return Path(head + "x" * (total_length - len(head)))


def test_short_workspace_budget_is_ok():
    budget = check_path_budget(Path("C:/vta/ws"),
                               report_dir=Path("C:/vta/ws/reports/case-runs/r1"),
                               run_ids=["r1-001-TC01"], case_ids=["001-TC01"],
                               platform="nt")
    assert budget["status"] == "ok"
    assert budget["message"] == ""
    assert budget["offenders"] == []


def test_budget_is_noop_on_posix():
    budget = check_path_budget(_deep_workspace(400), platform="posix",
                               run_ids=["r1-001-" + "T" * 120])
    assert budget["status"] == "ok"
    assert budget["message"] == ""


def test_budget_flags_evidence_path_over_windows_limit():
    budget = check_path_budget(_deep_workspace(230), platform="nt",
                               run_ids=["r1-001-TC01"])
    assert budget["status"] == "over"
    deepest = max(budget["offenders"], key=lambda item: item["length"])
    assert deepest["length"] > WINDOWS_MAX_PATH
    assert deepest["limit"] == WINDOWS_MAX_PATH
    message = budget["message"]
    assert str(WINDOWS_MAX_PATH) in message
    assert "--workspace" in message and "VTA_WORKSPACE" in message
    assert deepest["path"] in message


def test_budget_warns_when_close_to_limit():
    workspace = Path("C:/")
    # 用模块自己的证据路径布局反推:让最深路径正好落在上限之内、margin 之内。
    template = max(agent_evidence_paths(workspace, "r-001"), key=lambda p: len(str(p)))
    tail = len(str(template)) - len(str(workspace))
    target = WINDOWS_MAX_PATH - SAFE_MARGIN // 2  # 距上限 10 字符 → tight
    workspace = _deep_workspace(target - tail)
    budget = check_path_budget(workspace, platform="nt", run_ids=["r-001"])
    assert budget["status"] == "tight"
    assert str(WINDOWS_MAX_PATH) in budget["message"]


def test_budget_reports_tight_or_over_by_case_id_length():
    short = check_path_budget(_deep_workspace(120), platform="nt",
                              run_ids=["r1-001-TC01"], case_ids=["001-TC01"])
    long = check_path_budget(_deep_workspace(120), platform="nt",
                             run_ids=["r1-001-" + "L" * 120],
                             case_ids=["001-" + "L" * 80])
    assert short["status"] == "ok"
    assert long["status"] == "over"


@pytest.fixture()
def compiled_case_file(tmp_path):
    import yaml

    case = {
        "schema_version": 2,
        "case_id": "TC-1",
        "title": "t",
        "traceability": {"requirements": [], "rules": [], "risks": []},
        "intent": {"under_test": "TC-1"},
        "preconditions": [],
        "action": {"capability": "ui_run", "inputs": {"url": "https://x.test/list"}},
        "oracles": [],
        "steps": [{"action": "page", "target": "https://x.test/list"}],
    }
    compiled = tmp_path / "compiled"
    compiled.mkdir()
    (compiled / "TC-1.yaml").write_text(
        yaml.safe_dump(case, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return compiled


def _compiled_args(tmp_path, compiled):
    return SimpleNamespace(
        cases=str(compiled), url="", workspace=str(tmp_path / "ws"), compiled=True,
        only=None, role="default", risk_policy="read_only", allow_write=False,
        write_scope="", run_id="r1", max_steps=10, headed=False, no_persist=True,
        no_session_refresh=True, session=None, plan_only=False, source=None)


def _fake_agent(seen):
    def run(req):
        seen.append(req)
        return {"status": "PASSED", "run_id": req.run_id, "report_dir": "",
                "execution": {"status": "PASSED", "actions": [],
                              "assertions": [{"gating": False, "passed": True}]}}
    return run


def test_case_run_blocks_over_budget_path_before_execution(tmp_path, compiled_case_file,
                                                           monkeypatch):
    import scripts.case_run as case_run

    def over_budget(*args, **kwargs):
        return {"status": "over", "limit": WINDOWS_MAX_PATH, "entries": [],
                "offenders": [], "message": "工作区路径过长：请改用短目录 C:\\vta"}

    seen = []
    monkeypatch.setattr(case_run, "check_path_budget", over_budget)
    monkeypatch.setattr(case_run, "run_agent_test", _fake_agent(seen))
    out = case_run.execute(_compiled_args(tmp_path, compiled_case_file))

    assert out["status"] == "ENV_ERROR"
    assert "C:\\vta" in out["error"]
    assert out["path_budget"]["status"] == "over"
    assert not seen, "路径越线时不应启动任何用例执行"
    summary = json.loads(
        (Path(out["report_dir"]) / "summary.json").read_text(encoding="utf-8"))
    assert summary["status"] == "ENV_ERROR" and summary["total"] == 0
    assert summary["path_budget"]["status"] == "over"


def test_case_run_keeps_running_when_budget_is_tight(tmp_path, compiled_case_file,
                                                     monkeypatch):
    import scripts.case_run as case_run

    def tight_budget(*args, **kwargs):
        return {"status": "tight", "limit": WINDOWS_MAX_PATH, "entries": [],
                "offenders": [], "message": "路径接近 Windows 长路径上限 260 字符"}

    seen = []
    monkeypatch.setattr(case_run, "check_path_budget", tight_budget)
    monkeypatch.setattr(case_run, "run_agent_test", _fake_agent(seen))
    out = case_run.execute(_compiled_args(tmp_path, compiled_case_file))

    assert out["status"] in {"PASSED", "COMPLETED"}, out
    assert seen, "tight 只提示,不应阻断执行"
    assert out["path_budget"]["status"] == "tight"
    summary = json.loads(
        (Path(out["report_dir"]) / "summary.json").read_text(encoding="utf-8"))
    assert summary["path_budget"]["status"] == "tight"


def test_agent_test_refuses_deep_workspace_before_creating_dirs(tmp_path, monkeypatch):
    import scripts.agent_test as agent_test

    def over_budget(*args, **kwargs):
        return {"status": "over", "limit": WINDOWS_MAX_PATH, "entries": [],
                "offenders": [], "message": "工作区路径过长：请改用短目录 C:\\vta"}

    monkeypatch.setattr(agent_test, "check_path_budget", over_budget)
    workspace = tmp_path / "deep" / ("x" * 60)
    args = SimpleNamespace(url="https://x.test", instruction="打开列表", role="default",
                           workspace=str(workspace), risk_policy="read_only",
                           allow_write=False, write_scope="", no_persist=True,
                           run_id="r1")
    out = agent_test.run(args)
    assert out["status"] == "ENV_ERROR"
    assert "C:\\vta" in out["error"]
    assert out["path_budget"]["status"] == "over"
    assert not workspace.exists(), "越线时连 workspace 目录都不应创建"
