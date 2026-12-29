"""Phase 2 二.3 B4 page_state_model:页面状态机(状态/迁移/guard/错序检测/覆盖度)。"""
from __future__ import annotations

from core import page_state_model as psm


PROFILE = {
    "site": "demo",
    "base_url": "https://demo.test",
    "routes": [
        {"page": "list", "url": "/orders/list", "module_regex": "."},
        {"page": "detail", "url": "/orders/detail", "module_regex": "."},
    ],
    "tabs": ["全部", "待处理"],
    "controls": {"list": ["查询", "新建"]},
    "api_calls": [
        {"method": "POST", "path": "/order/api/selectPage", "status": 200},
        {"method": "GET", "path": "/foundation/api/menu", "status": 200},
    ],
    "dialogs": [{"name": "create", "trigger": "新建"}],
}


def test_dom_fingerprint_normalizes_whitespace():
    a = psm.dom_fingerprint("  Order   LIST \n 3 rows ")
    b = psm.dom_fingerprint("Order LIST 3 rows")
    c = psm.dom_fingerprint("Order LIST 4 rows")
    assert a == b and a != c and len(a) == 16
    assert psm.dom_fingerprint("") == ""
    assert psm.dom_fingerprint(None) == ""


def test_observe_state_signature_uses_url_route_and_dom():
    sig = psm.observe_state("https://demo.test/orders/list", "Order LIST 3 rows")
    assert sig["route"] == "/orders/list"
    assert sig["dom_fingerprint"] == psm.dom_fingerprint("Order LIST 3 rows")
    assert sig["state_id"].startswith("/orders/list#")
    empty = psm.observe_state("https://demo.test/orders/list?page=2")
    assert empty["route"] == "/orders/list"
    assert empty["dom_fingerprint"] == ""


def test_build_state_model_generates_states_transitions_and_coverage():
    model = psm.build_state_model(PROFILE)
    assert model["schema_version"] == 1
    states = {s["state_id"]: s for s in model["states"]}
    kinds = {s["kind"] for s in model["states"]}
    assert {"normal", "loading", "async", "dialog"} <= kinds
    list_key = psm.route_key({"url": "/orders/list"})
    assert f"normal:{list_key}" in states
    assert states[f"normal:{list_key}"]["url"] == "/orders/list"
    assert "dialog:create" in states and states["dialog:create"]["kind"] == "dialog"
    assert model["initial_state"] == f"normal:{list_key}"
    assert model["coverage"]["total"] == len(states)
    assert model["coverage"]["ratio"] >= 0.8
    ids = [t["transition_id"] for t in model["transitions"]]
    assert len(ids) == len(set(ids))
    for t in model["transitions"]:
        assert t["kind"] in psm.TRANSITION_TYPES
        assert t["expected_state"] in states
        assert isinstance(t["guard"]["states"], list) and t["guard"]["states"]
        assert isinstance(t["forbidden_state"], list)
        assert isinstance(t["action"], dict) and t["action"].get("action")
    kinds_t = {t["kind"] for t in model["transitions"]}
    assert {"route", "loading", "normal", "dialog", "async"} <= kinds_t


def test_transition_guard_blocks_wrong_order():
    model = psm.build_state_model(PROFILE)
    key = psm.route_key({"url": "/orders/list"})
    normal = f"normal:{key}"
    loading = f"loading:{key}"
    tab = f"tab:{key}:全部"
    ok = psm.transition_allowed(model, tab, normal)
    assert ok["allowed"] is True and ok["verdict"] == "ALLOWED"
    blocked = psm.transition_allowed(model, tab, loading)
    assert blocked["allowed"] is False and blocked["verdict"] == "BLOCKED"
    assert "guard" in blocked["reason"]
    unknown = psm.transition_allowed(model, "tab:nope", normal)
    assert unknown["verdict"] == "BLOCKED"


def test_check_order_allows_full_flow_and_blocks_wrong_order():
    model = psm.build_state_model(PROFILE)
    key = psm.route_key({"url": "/orders/list"})
    flow = [
        f"open:{key}",
        f"ready:{key}",
        f"tab:{key}:全部",
        "dialog_open:create",
        "dialog_close:create",
    ]
    result = psm.check_order(model, flow)
    assert result["verdict"] == "OK", result
    assert result["final_state"] == f"normal:{key}"
    assert result["states"] == [
        f"loading:{key}", f"normal:{key}", f"normal:{key}",
        "dialog:create", f"normal:{key}",
    ]
    wrong = psm.check_order(model, [f"tab:{key}:全部"], initial_state=f"loading:{key}")
    assert wrong["verdict"] == "BLOCKED" and wrong["blocked_at"] == 0
    assert wrong["transition_id"] == f"tab:{key}:全部"
    wrong2 = psm.check_order(model, ["dialog_open:create", "dialog_open:create"])
    assert wrong2["verdict"] == "BLOCKED" and wrong2["blocked_at"] == 1


def test_check_action_matches_transition_and_enforces_guard():
    model = psm.build_state_model(PROFILE)
    key = psm.route_key({"url": "/orders/list"})
    normal = f"normal:{key}"
    ok = psm.check_action(model, {"action": "click", "target": "全部"}, normal)
    assert ok["verdict"] == "ALLOWED" and ok["transition_id"] == f"tab:{key}:全部"
    assert ok["expected_state"] == normal
    blocked = psm.check_action(model, {"action": "click", "target": "全部"}, "dialog:create")
    assert blocked["verdict"] == "BLOCKED"
    unmatched = psm.check_action(model, {"action": "click", "target": "不存在"}, normal)
    assert unmatched["verdict"] == "UNMATCHED"
    detail_key = psm.route_key({"url": "/orders/detail"})
    page_ok = psm.check_action(model, {"action": "page", "target": "/orders/detail"}, normal)
    assert page_ok["verdict"] == "ALLOWED" and page_ok["transition_id"] == f"open:{detail_key}"


def test_build_state_model_merges_actionmap_and_envmap():
    actionmap = {"stubs": [{"endpoint": {"method": "POST", "url": "/order/api/submit"},
                            "template_body": {"name": "x"}}]}
    envmap = {"paths": [["A"], ["A", "B"]]}
    model = psm.build_state_model(PROFILE, actionmap=actionmap, envmap=envmap)
    ids = {t["transition_id"] for t in model["transitions"]}
    assert any(tid.startswith("stub:") for tid in ids)
    assert any(tid.startswith("env:") for tid in ids)
    assert model["sources"] == {"actionmap": 1, "envmap": 2}


def test_empty_profile_is_safe():
    model = psm.build_state_model({})
    assert model["states"] == [] and model["transitions"] == []
    assert model["coverage"]["ratio"] == 0.0
    assert model["initial_state"] is None


def test_check_action_matches_runtime_action_shapes():
    """运行时 planner 的点击动作是 {"action":"click","text":...},press 是 {"action":"press","key":...}。"""
    model = psm.build_state_model(PROFILE)
    key = psm.route_key({"url": "/orders/list"})
    normal = f"normal:{key}"
    by_text = psm.check_action(model, {"action": "click", "text": "全部"}, normal)
    assert by_text["verdict"] == "ALLOWED" and by_text["transition_id"] == f"tab:{key}:全部"
    dialog = psm.check_action(model, {"action": "click", "text": "新建"}, normal)
    assert dialog["verdict"] == "ALLOWED" and dialog["transition_id"] == "dialog_open:create"
    other = psm.check_action(model, {"action": "click", "text": "提交"}, normal)
    assert other["verdict"] == "UNMATCHED"
    # 只有 selector、没有任何可读文本的点击无法归类 → 绝不误配任意点击迁移
    blind = psm.check_action(model, {"action": "click", "selector": "#submit"}, normal)
    assert blind["verdict"] == "UNMATCHED"
    escape = psm.check_action(model, {"action": "press", "key": "Escape"}, "dialog:create")
    assert escape["verdict"] == "ALLOWED" and escape["transition_id"] == "dialog_close:create"


def test_check_action_matches_goto_as_page_transition():
    model = psm.build_state_model(PROFILE)
    list_key = psm.route_key({"url": "/orders/list"})
    detail_key = psm.route_key({"url": "/orders/detail"})
    got = psm.check_action(
        model, {"action": "goto", "url": "/orders/detail"}, f"normal:{list_key}")
    assert got["verdict"] == "ALLOWED" and got["transition_id"] == f"open:{detail_key}"
    assert got["expected_state"] == f"loading:{detail_key}"
    other = psm.check_action(
        model, {"action": "goto", "url": "/elsewhere"}, f"normal:{list_key}")
    assert other["verdict"] == "UNMATCHED"


def test_initial_state_for_route_and_advance_settled():
    model = psm.build_state_model(PROFILE)
    list_key = psm.route_key({"url": "/orders/list"})
    detail_key = psm.route_key({"url": "/orders/detail"})
    assert psm.initial_state_for(model, "https://demo.test/orders/detail") == f"normal:{detail_key}"
    assert psm.initial_state_for(model, "https://demo.test/unknown") == f"normal:{list_key}"
    assert psm.advance_settled(model, f"loading:{detail_key}") == f"normal:{detail_key}"
    assert psm.advance_settled(model, f"normal:{detail_key}") == f"normal:{detail_key}"
    assert psm.advance_settled(model, "dialog:create") == "dialog:create"
    assert psm.advance_settled(model, None) is None
