"""Prose -> v2 case compiler, checked without a browser.

Runs both as a script (run_tests.py) and under pytest.
"""
from types import SimpleNamespace

from core.case_compile import compile_case, normalize_quotes


def raw(**values):
    defaults = {
        "name": "TC06-URL参数恢复", "case_id": "TC06", "preconditions": "",
        "steps_text": "", "expected_text": "", "module": "列表",
    }
    defaults.update(values)
    return SimpleNamespace(**defaults)


def test_quotes_are_normalized():
    assert normalize_quotes("点击「查询」") == "点击“查询”"
    assert normalize_quotes("『详情』") == "“详情”"


def test_url_path_becomes_navigation_step():
    case, issues = compile_case(
        raw(steps_text="访问 /cost/baseline?tab=manual"), "https://x.test")
    assert case["steps"][0]["action"] == "page"
    assert case["steps"][0]["target"].endswith("/cost/baseline?tab=manual")
    assert not [i for i in issues if i["code"] == "NAVIGATION_UNRESOLVED"]


def test_tab_and_field_and_visibility_compile():
    case, issues = compile_case(
        raw(steps_text="切换到「手工测算」页签",
            expected_text="《手工测算》显示\n《估算名称》为《测试》"),
        "https://x.test")
    assert [o["proof"] for o in case["oracles"]] == ["ui", "ui"]
    assert "equals" in [o["operator"] for o in case["oracles"]]
    assert any(s["action"] == "switch_tabs" for s in case["steps"]), case["steps"]
    assert not issues, issues


def test_composite_pagination_expectation_keeps_page_and_size():
    """「分页恢复为第2页、每页10条」是两个独立断言,不能只留一个。"""
    case, _ = compile_case(
        raw(expected_text="分页恢复为第2页、每页10条"), "https://x.test")
    kinds = {o["kind"]: o["exec"]["value"] for o in case["oracles"]
             if o["proof"] == "ui" and o.get("exec")}
    assert kinds.get("pagination_page") == "2", case["oracles"]
    assert kinds.get("page_size") == "10", case["oracles"]


def test_api_expectation_is_routed_not_ui():
    case, issues = compile_case(
        raw(expected_text="POST /sourcing/api/cost-estimation/page 请求参数正确"),
        "https://x.test")
    assert case["oracles"][0]["proof"] == "api"
    assert any(i["code"] == "ROUTED_API" for i in issues)


def test_missing_value_is_typed_issue():
    case, issues = compile_case(
        raw(steps_text="在查询区输入成本测算编号"), "https://x.test")
    assert any(i["code"] == "NEEDS_VALUE" for i in issues)


def test_edit_page_is_not_a_write_action():
    case, issues = compile_case(
        raw(steps_text="进入测算编辑页"), "https://x.test")
    assert case["risk"] == "read_only", case
    assert not [i for i in issues if i["code"] == "WRITE_CASE"]


def test_compiled_case_passes_v2_validation():
    from core.case_v2 import validate_v2
    case, _ = compile_case(
        raw(steps_text="点击「查询」", expected_text="《订单编号》显示"),
        "https://x.test")
    assert validate_v2(case) == [], validate_v2(case)


def test_relative_route_inherits_entry_deployment_prefix():
    """站内路由 /cost/... 挂在入口的部署前缀 /purchase 下,不能落到域名根(WS-144 TC06)。"""
    case, _ = compile_case(
        raw(steps_text="访问 /cost/baseline?tab=manual&estimationName=测试"),
        "https://x.test/purchase/cost")
    assert case["steps"][0]["target"] == (
        "https://x.test/purchase/cost/baseline?tab=manual&estimationName=测试")


def test_multiple_quoted_tabs_are_all_collected():
    case, _ = compile_case(
        raw(steps_text="依次切换到「已完成」「手工测算」「全部」页签"),
        "https://x.test")
    tabs = [s for s in case["steps"] if s["action"] == "switch_tabs"]
    assert tabs and tabs[0]["targets"] == ["已完成", "手工测算", "全部"], case["steps"]


def test_numeric_oracle_expected_is_a_number():
    case, _ = compile_case(raw(expected_text="分页重置到第1页"), "https://x.test")
    oracle = case["oracles"][0]
    assert oracle["operator"] == "equals" and oracle["expected"] == 1, oracle


def test_list_style_expectation_becomes_weak_contains():
    case, issues = compile_case(
        raw(expected_text="待测算单据显示：查看/编辑/转办/无需测算"), "https://x.test")
    assert len(case["oracles"]) == 4, case["oracles"]
    assert any(i["code"] == "WEAK_SCOPE" for i in issues), issues


def test_backend_state_is_routed_api():
    case, issues = compile_case(
        raw(expected_text="状态变为 PENDING_APPROVAL"), "https://x.test")
    assert case["oracles"][0]["proof"] == "api", case["oracles"]


def test_named_field_value_compiles():
    case, _ = compile_case(
        raw(expected_text="筛选条件恢复估算名称为「测试」"), "https://x.test")
    assert any(o["operator"] == "equals" and o["subject"] == "估算名称"
               for o in case["oracles"]), case["oracles"]


def main():
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
    print("ALL PASS")


if __name__ == "__main__":
    main()
