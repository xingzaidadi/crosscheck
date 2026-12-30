"""Phase 2 真机 profile 验收:状态机驱动用例生成 + live 回放计划 + 回放判定(离线验证)。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import phase2_profile_case_set as case_set  # noqa: E402
import phase2_profile_ui_replay as ui_replay  # noqa: E402

from core.page_state_model import build_state_model  # noqa: E402

PROFILE = {
    "site": "synthetic-live-profile",
    "base_url": "https://synthetic.test",
    "routes": [
        {"page": "list", "url": "/work/list"},
        {"page": "edit", "url": "/work/edit?id={editable_id}"},
        {"page": "detail", "url": "/work/detail?id={missing_id}"},
    ],
    "tabs": ["待处理", "已完成"],
    "controls": {"list": ["新建", "查询"], "common": ["取消", "确定"]},
    "known_texts": ["全部筛选", "取消"],
    "dialogs": [
        {"name": "filter_all", "trigger": "全部筛选", "title": "全部筛选"},
        {"name": "select_data", "trigger": "新建", "title": "选择数据", "before": ["待处理"]},
    ],
    "api_calls": [
        {"method": "POST", "path": "/api/work/selectPage", "status": 200},
        {"method": "GET", "path": "/api/work/list", "status": 200},
    ],
    "fixtures": {
        "editable_id": {"present": True, "value": "7"},
    },
}


def test_generate_cases_from_state_model_covers_three_categories():
    model = build_state_model(PROFILE)
    cases, skipped = case_set.generate_cases(PROFILE, model)
    categories = {case["category"] for case in cases}
    assert categories == {"dialog", "async", "route"}
    ids = [case["id"] for case in cases]
    assert len(ids) == len(set(ids))
    transition_ids = {t["transition_id"] for t in model["transitions"]}
    for case in cases:
        assert case["flow"], case["id"]
        assert set(case["flow"]) <= transition_ids, case["id"]
        assert case["expect"] in ("OK", "BLOCKED"), case["id"]
    # detail 路由带未解析占位符 {missing_id} → 落点用例进 skipped,不臆造 URL
    assert any("missing_id" in str(item.get("reason")) for item in skipped)


def test_run_case_set_all_pass_with_full_binding():
    report = case_set.run_case_set(PROFILE)
    assert report["mode"] == "live_profile_offline_check"
    assert report["profile"] == "synthetic-live-profile"
    assert report["total"] == report["passed"]
    assert set(report["by_category"]) == {"dialog", "async", "route"}
    for case in report["cases"]:
        assert case["binding"]["ratio"] == 1.0, case["id"]
        assert case["binding"]["unbound"] == [], case["id"]
        assert case["passed"] is True, case["id"]
    assert report["state_model"]["coverage"]["ratio"] == 1.0
    assert report["state_model"]["kinds"] == ["async", "dialog", "loading", "normal"]
    kinds = {case["kind"] for case in report["cases"]}
    assert {"dialog_positive", "dialog_blocked_loading", "dialog_blocked_open",
            "async_positive", "route_hop", "route_landing"} <= kinds


def test_case_set_script_main_writes_report(tmp_path, capsys):
    profile_path = tmp_path / "page.yaml"
    profile_path.write_text(yaml.safe_dump(PROFILE, allow_unicode=True), encoding="utf-8")
    out = tmp_path / "case-set.json"
    code = case_set.main(["--profile", str(profile_path), "--out", str(out), "--json"])
    assert code == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["total"] == report["passed"] > 0
    assert json.loads(capsys.readouterr().out)["passed"] == report["passed"]


def test_build_live_plan_covers_dialog_async_route_with_compiled_steps():
    model = build_state_model(PROFILE)
    plan, skipped = ui_replay.build_live_plan(PROFILE, model)
    categories = {item["category"] for item in plan}
    assert categories == {"dialog", "async", "route"}
    dialog_cases = {item["dialog"]: item for item in plan if item["category"] == "dialog"}
    assert set(dialog_cases) == {"filter_all", "select_data"}
    assert dialog_cases["filter_all"]["dialog_title"] == "全部筛选"
    select_steps = dialog_cases["select_data"]["steps"]
    assert [step["action"] for step in select_steps] == ["page", "click", "click", "click"]
    assert ui_replay.clean_target(select_steps[1]["target"]) == "待处理"
    assert ui_replay.clean_target(select_steps[2]["target"]) == "新建"
    assert ui_replay.clean_target(select_steps[3]["target"]) == "取消"
    async_paths = {item["async_path"] for item in plan if item["category"] == "async"}
    assert async_paths == {"/api/work/selectPage", "/api/work/list"}
    route_items = [item for item in plan if item["category"] == "route"]
    assert all(item["expect_route"].startswith("/work/") for item in route_items)
    assert any("missing_id" in str(item.get("reason")) for item in skipped)


def test_evaluate_live_case_dialog_async_route_verdicts():
    model = build_state_model(PROFILE)
    plan, _skipped = ui_replay.build_live_plan(PROFILE, model)
    dialog_case = next(i for i in plan if i["category"] == "dialog"
                       and i["dialog"] == "filter_all")
    obs_pass = [
        {"action": "page", "url": "https://synthetic.test/work/list", "dialog_count": 0,
         "dialog_text": "", "body_length": 100},
        {"action": "click", "url": "https://synthetic.test/work/list", "dialog_count": 1,
         "dialog_text": "全部筛选 共 3 项 取消 确定", "body_length": 100},
        {"action": "click", "url": "https://synthetic.test/work/list", "dialog_count": 0,
         "dialog_text": "", "body_length": 100},
    ]
    passed = ui_replay.evaluate_live_case(dialog_case, obs_pass, [])
    assert passed["status"] == "PASSED"
    obs_open = [obs_pass[0], obs_pass[1], dict(obs_pass[1])]
    failed = ui_replay.evaluate_live_case(dialog_case, obs_open, [])
    assert failed["status"] == "FAILED"
    obs_wrong_title = [obs_pass[0],
                       dict(obs_pass[1], dialog_text="别的弹窗"),
                       obs_pass[2]]
    assert ui_replay.evaluate_live_case(dialog_case, obs_wrong_title, [])["status"] == "FAILED"

    async_case = next(i for i in plan if i["category"] == "async")
    obs_async = [{"action": "page", "url": "https://synthetic.test/work/list",
                  "dialog_count": 0, "dialog_text": "", "body_length": 100},
                 {"action": "click", "url": "https://synthetic.test/work/list",
                  "dialog_count": 0, "dialog_text": "", "body_length": 100}]
    ok = ui_replay.evaluate_live_case(
        async_case, obs_async,
        [{"path": async_case["async_path"], "status": 200}])
    assert ok["status"] == "PASSED"
    missing = ui_replay.evaluate_live_case(async_case, obs_async, [])
    assert missing["status"] == "FAILED"

    route_case = next(i for i in plan if i["category"] == "route")
    obs_route = [{"action": "page", "url": f"https://synthetic.test{route_case['expect_route']}",
                  "dialog_count": 0, "dialog_text": "", "body_length": 50}]
    assert ui_replay.evaluate_live_case(route_case, obs_route, [])["status"] == "PASSED"
    obs_wrong = [dict(obs_route[0], url="https://synthetic.test/other")]
    assert ui_replay.evaluate_live_case(route_case, obs_wrong, [])["status"] == "FAILED"


def test_route_hop_uses_resolved_fixture_urls_and_skips_unresolved():
    model = build_state_model(PROFILE)
    cases, skipped = case_set.generate_cases(PROFILE, model)
    hops = [case for case in cases if case["kind"] == "route_hop"]
    # 仅 edit 路由可解析(editable_id=7): list→edit、edit→list 两条跳转
    assert len(hops) == 2
    assert all("{editable_id}" not in hop["steps_text"] for hop in hops)
    assert any("/work/edit?id=7" in hop["steps_text"] for hop in hops)
    assert all(hop["expect_route"] in ("/work/list", "/work/edit") for hop in hops)
    # detail 路由占位符 {missing_id} 无法解析 → 跳转用例进 skipped,不拿模板 URL 去真机跑
    hop_skips = [item for item in skipped if item.get("kind") == "route_hop"]
    assert hop_skips
    assert all("missing_id" in str(item.get("reason")) for item in hop_skips)


def test_is_login_redirect_detects_cas_login_page():
    base = "https://migou.example.test"
    assert ui_replay.is_login_redirect(
        "https://castest.mioffice.cn/login?service=https%3A%2F%2Fmigou.example.test%2F", base
    ) is True
    assert ui_replay.is_login_redirect(f"{base}/login?service=x", base) is True
    assert ui_replay.is_login_redirect(f"{base}/purchase/cost/baseline?tab=waiting", base) is False
    assert ui_replay.is_login_redirect("about:blank", base) is False


class _FakeLocator:
    first = None

    def __init__(self):
        self.first = self

    def count(self):
        return 0

    def inner_text(self, timeout=0):  # noqa: ARG002
        return ""


class _FakePage:
    """最小 page 桩:on/goto/locator/wait_for_timeout,用于把落点固定成登录页。"""

    def __init__(self, final_url):
        self.url = "about:blank"
        self._final_url = final_url

    def on(self, *_args, **_kwargs):
        return None

    def goto(self, url, **_kwargs):
        self.url = self._final_url
        return None

    def wait_for_timeout(self, _ms):
        return None

    def locator(self, _selector):
        return _FakeLocator()


def test_execute_live_case_marks_session_expired_when_redirected_to_login():
    model = build_state_model(PROFILE)
    plan, _skipped = ui_replay.build_live_plan(PROFILE, model)
    landing = next(i for i in plan if i["kind"] == "route_landing")
    page = _FakePage("https://castest.mioffice.cn/login?service=https%3A%2F%2Fsynthetic.test%2F")
    result = ui_replay._execute_live_case(page, landing, PROFILE["base_url"], 5000)
    assert result["status"] == "SESSION_EXPIRED"
    assert "登录" in result["detail"]
