"""阶段 D:多环境/多账号 —— 一套用例逐 profile 执行,matrix.json 汇总。

profile 可绑定自己的 workspace 与账号别名;环境切换只换被测 origin,
页面路径原样保留,环境之间登录态与报告互不污染。
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from core.environments import (ensure_profile_available, resolve_environments,
                               retarget_cases, retarget_url)
from core.profile import load_profile
from core.workspace import set_workspace
from scripts import case_run


def _workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "workspace"
    (workspace / "profiles").mkdir(parents=True)
    set_workspace(workspace)
    return workspace


def _write_profile(workspace: Path, name: str, data: dict) -> Path:
    path = workspace / "profiles" / f"{name}.yaml"
    path.write_text(yaml.safe_dump({"site": name, **data}, allow_unicode=True),
                    encoding="utf-8")
    return path


def test_profile_account_and_workspace_bindings(tmp_path: Path):
    workspace = _workspace(tmp_path)
    _write_profile(workspace, "env-a", {"base_url": "http://a.test"})
    _write_profile(workspace, "env-a-ops", {"base_url": "http://a.test", "site": "env-a",
                                            "account": "ops",
                                            "workspace": str(tmp_path / "envw")})

    plain = load_profile("env-a")
    assert plain.account == "" and plain.workspace == ""
    assert Path(plain.session_file).name == "env-a.json"

    multi = load_profile("env-a-ops")
    assert multi.account == "ops"
    assert Path(multi.session_file).name == "env-a.ops.json"

    envs = resolve_environments("env-a,env-a-ops", workspace=workspace)
    assert [env.name for env in envs] == ["env-a", "env-a-ops"]
    ops = envs[1]
    assert ops.workspace == (tmp_path / "envw").resolve()
    assert ops.session_file == str((tmp_path / "envw" / ".auth" / "env-a.ops.json"))


def test_unknown_profile_is_actionable_error(tmp_path: Path):
    workspace = _workspace(tmp_path)
    with pytest.raises(ValueError) as exc:
        resolve_environments("nope", workspace=workspace)
    assert "nope" in str(exc.value)


def test_retarget_swaps_origin_keeps_path_and_copy_is_deep():
    assert retarget_url("http://prod.test/a/b?x=1", "https://uat.test") == \
        "https://uat.test/a/b?x=1"
    assert retarget_url("", "https://uat.test") == ""
    cases = [{"case_id": "TC01",
              "steps": [{"action": "page", "target": "http://prod.test/list"}],
              "action": {"inputs": {"url": "http://prod.test/home"}}}]
    out = retarget_cases(cases, "http://uat.test")
    assert out[0]["steps"][0]["target"] == "http://uat.test/list"
    assert out[0]["action"]["inputs"]["url"] == "http://uat.test/home"
    # 原用例不被修改:报告仍能引用原始 URL
    assert cases[0]["steps"][0]["target"] == "http://prod.test/list"


def test_profile_is_copied_into_bound_workspace(tmp_path: Path):
    workspace = _workspace(tmp_path)
    envw = tmp_path / "envw"
    envw.mkdir()
    _write_profile(workspace, "env-a", {"base_url": "http://a.test",
                                        "workspace": str(envw)})
    env = resolve_environments("env-a", workspace=workspace)[0]
    ensure_profile_available(env, main_workspace=workspace)
    assert (envw / "profiles" / "env-a.yaml").is_file()
    # 幂等:重复调用不报错、不重复写
    ensure_profile_available(env, main_workspace=workspace)


def _compiled_case(case_id: str) -> dict:
    return {
        "schema_version": 2, "case_id": case_id, "title": f"{case_id}-标题",
        "risk": "read_only", "write_risk": False,
        "steps": [{"action": "page", "target": "http://prod.test/list"}],
        "oracles": [{"id": "A-001", "subject": "page", "operator": "equals",
                     "expected": 1, "proof": "ui", "strength": "L1",
                     "kind": "pagination_page",
                     "exec": {"kind": "pagination_page", "value": "1", "expected": True,
                              "source": "分页重置"}}],
    }


def test_matrix_runs_same_cases_per_environment(tmp_path: Path, monkeypatch):
    workspace = _workspace(tmp_path)
    _write_profile(workspace, "env-a", {"base_url": "http://a.test"})
    _write_profile(workspace, "env-b", {"base_url": "http://b.test"})
    cases_file = tmp_path / "compiled.yaml"
    cases_file.write_text(yaml.safe_dump([_compiled_case("TC01")], allow_unicode=True),
                          encoding="utf-8")

    seen: list[tuple[str, str, str]] = []

    def fake_run(request):
        seen.append((Path(request.workspace).resolve().name, request.plan.url,
                     request.session))
        return {"status": "PASSED", "execution": {"status": "PASSED", "assertions": [],
                                                  "actions": [], "duration_s": 0}}

    monkeypatch.setattr(case_run, "run_agent_test", fake_run)
    args = SimpleNamespace(
        cases=str(cases_file), url="", workspace=str(workspace), compiled=True,
        only=None, source=None, role="default", session="", risk_policy="read_only",
        allow_write=False, write_scope="", allow_destructive=False, run_id="matrix",
        workers=1, browser="chromium", profiles="env-a,env-b", max_steps=30,
        headed=False, no_persist=True, no_session_refresh=False,
        interactive_login=False, plan_only=False, allow_unresolved=True,
        confirmations=None)

    report_dir = workspace / "reports" / "matrix"
    result = case_run.execute(args, report_dir=report_dir)

    assert result["status"] == "PASSED" and result["mode"] == "matrix"
    assert result["profiles"] == ["env-a", "env-b"]
    # 同一套用例在两个环境各跑一次,URL 换成各自 origin
    assert sorted(url for _, url, _ in seen) == ["http://a.test/list", "http://b.test/list"]
    # 每个环境独立报告目录
    for name in ("env-a", "env-b"):
        assert (report_dir / f"env-{name}" / "summary.json").is_file()
    matrix = json.loads((report_dir / "matrix.json").read_text(encoding="utf-8"))
    assert [env["name"] for env in matrix["environments"]] == ["env-a", "env-b"]
    assert all(env["status"] == "PASSED" for env in matrix["environments"])
    # 登录态按环境隔离
    assert len({session for _, _, session in seen}) == 2


def test_matrix_with_unknown_profile_returns_needs_input(tmp_path: Path):
    workspace = _workspace(tmp_path)
    args = SimpleNamespace(
        cases=str(tmp_path / "none.yaml"), url="", workspace=str(workspace),
        compiled=True, profiles="ghost", only=None, source=None, role="default",
        session="", risk_policy="read_only", allow_write=False, write_scope="",
        allow_destructive=False, run_id="m2", workers=1, browser="chromium",
        max_steps=30, headed=False, no_persist=True, no_session_refresh=False,
        interactive_login=False, plan_only=False, allow_unresolved=True,
        confirmations=None)
    result = case_run.execute(args, report_dir=workspace / "reports" / "m2")
    assert result["status"] == "NEEDS_INPUT"
    assert "ghost" in result["missing"][0]["message"]
