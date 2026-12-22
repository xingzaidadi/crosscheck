"""Suite planning: fingerprints and UI/API/DB coverage gaps."""
from __future__ import annotations

import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.suite_plan import build_suite_plan, classify_case, suite_fingerprint  # noqa: E402


def raw(case_id, name, steps, expected):
    return SimpleNamespace(case_id=case_id, name=name, module="模块/子模块", category="模块/子模块",
                           tags="", preconditions="", notes="", steps_text=steps,
                           expected_text=expected, level="P0")


def main() -> None:
    cases = [raw("TC01", "TC01-列表一致性", "打开页面并调用 POST /api/list，查库", "页面、接口、数据库一致")]
    spec = SimpleNamespace(case_id="TC01", mode="reconcile", ui={}, request={"url": "/api/list"},
                           assertions={"db": [{"table": "items"}]}, verify_status="human_verified",
                           blocked="", needs_review=[])
    plan = build_suite_plan(cases, [spec], "cases.xlsx")
    assert plan["three_layer_required"] == 1
    assert plan["three_layer_ready"] == 0
    assert plan["cases"][0]["missing_layers"] == ["ui"]
    ui_spec = SimpleNamespace(case_id="TC01", mode="ui", ui={"url_pattern": "/api/list"}, request={},
                              assertions={}, db="demo", feature="列表", verify_status="human_verified",
                              blocked="", needs_review=[])
    ui_plan = build_suite_plan(cases, [ui_spec], "cases.xlsx")
    assert ui_plan["three_layer_ready"] == 1
    assert ui_plan["cases"][0]["provided_layers"] == ["ui", "api", "db"]
    changed = [raw("TC01", "TC01-不同语义", "调用接口", "成功")]
    assert suite_fingerprint(cases) != suite_fingerprint(changed)
    print("suite plan passed")


def test_classify_does_not_read_baobiao_as_db_table():
    """“BI 数据报表”里的“表”不是数据库证据,不能给纯 UI 用例多挂一个 db 层。"""
    case = SimpleNamespace(case_id="TC01", name="系统清单配置页列表展示", module="配置/系统清单",
                           category="配置/系统清单", tags="readonly", preconditions="只读检查",
                           notes="", steps_text="查看系统清单配置页面",
                           expected_text="“BI 数据报表”显示\n“系统简称”显示\n列表至少 8 行", level="P0")
    assert classify_case(case)["required_layers"] == ["ui"]
    table_case = SimpleNamespace(case_id="TC02", name="订单表落库", module="", category="", tags="",
                                 preconditions="", notes="", steps_text="查看订单表",
                                 expected_text="订单表有记录", level="P0")
    assert "db" in classify_case(table_case)["required_layers"]


def test_classify_does_not_read_negated_request_as_api_layer():
    """前置条件“不发起保存请求”没有声明 API 层;真正的接口/调用仍要识别。"""
    case = SimpleNamespace(case_id="TC01", name="新增弹窗空表单校验", module="配置/系统清单",
                           category="配置/系统清单", tags="readonly",
                           preconditions="空表单点击确定只触发前端校验，不发起保存请求", notes="",
                           steps_text="点击「新增系统」\n点击「确定」",
                           expected_text="弹窗显示\n页面提示“请输入系统简称”", level="P1")
    assert classify_case(case)["required_layers"] == ["ui"]
    api_case = SimpleNamespace(case_id="TC02", name="保存接口校验", module="", category="", tags="",
                               preconditions="", notes="", steps_text="调用 POST /api/config/sys/save",
                               expected_text="接口返回 200", level="P1")
    assert "api" in classify_case(api_case)["required_layers"]
    missing = SimpleNamespace(case_id="TC03", name="不存在接口", module="", category="", tags="",
                              preconditions="", notes="", steps_text="访问不存在的接口",
                              expected_text="返回 404", level="P1")
    assert "api" in classify_case(missing)["required_layers"]


if __name__ == "__main__":
    main()
