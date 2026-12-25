"""P0-1: 修 R3.1 两类阻断(查询框 fill 写风险误判 / `下一页` 安全语义路径)。

(a) 查询框 fill:
    - v2 步骤「fill 成本测算编号」后接「click 查询」→ steps_to_actions 输出
      purpose=query 的 text 动作,read_only 策略下放行;
    - 真正的写入字段(后接「保存/提交」)仍是 fill → 仍被拦为 write;
    - 输入值里出现"查询/搜索"字样不能把写字段洗白;
    - 散文编译器(casegen)编译「在「X」输入框输入 Y + 点击「查询」」产出 filter 步骤。
(b) `下一页`:
    - 图标分页按钮(无文本、无 aria-label、只有 svg class 方向语义)由观察器推断出
      「下一页」标签 →  planners 能看见并选中它;
    - recovery 能真的点中它(且不会误点 disabled 的「上一页」)。
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from core.case_execution import steps_to_actions
from core.case_v2 import validate_v2
from core.casegen import _compile_steps
from core.ui_agent.capabilities import semantic_map
from core.ui_agent.planner import ObservationPlanner, action_visible
from core.ui_agent.recovery import locator_candidates, recover_and_click
from core.ui_agent.risk_policy import assess_action

ROOT = Path(__file__).resolve().parent.parent
GEN04 = ROOT / "workspace" / "gen_suite" / "read" / "GEN-04.yaml"


class _StubProfile:
    base_url = "https://example.test"

    def __init__(self, controls: set[str]):
        self._controls = set(controls)

    def controls(self, page_kind: str) -> set[str]:
        return self._controls

    def known_texts(self) -> set[str]:
        return set()

    def normalize_path(self, path: str) -> str:
        return path

    def tab_labels(self) -> list[str]:
        return []


def _v2_case(steps: list[dict]) -> dict:
    return {"schema_version": 2, "case_id": "T-1", "title": "t",
            "traceability": {"requirements": [], "rules": [], "risks": []},
            "intent": {"under_test": "list query"}, "preconditions": [],
            "action": {"capability": "ui_run"}, "steps": steps, "oracles": [],
            "issues": [], "risk": "read_only",
            "source": {"steps": "", "expected": ""}}


# ────────────────────────── (a) 查询框 fill ──────────────────────────


def test_gen04_query_fill_becomes_purpose_query_and_passes_read_only():
    case = yaml.safe_load(GEN04.read_text(encoding="utf-8"))
    actions = steps_to_actions(case["steps"])
    text_actions = [item for item in actions if item["action"] == "text"]
    assert text_actions, actions
    assert text_actions[0]["purpose"] == "query", text_actions
    decision = assess_action(text_actions[0], policy="read_only")
    assert decision.allowed is True, decision
    assert decision.level == "read_only"


def test_plain_write_fill_stays_blocked():
    steps = [{"action": "fill", "target": "备注", "value": "客户要求"},
             {"action": "click", "target": "保存"}]
    actions = steps_to_actions(steps)
    assert actions[0]["action"] == "text"
    assert "purpose" not in actions[0], actions
    decision = assess_action(actions[0], policy="read_only")
    assert decision.allowed is False
    assert decision.level == "write"


def test_query_named_field_is_read_input_even_without_submit_click():
    actions = steps_to_actions([{"action": "fill", "target": "搜索关键词", "value": "abc"}])
    assert actions[0]["purpose"] == "query"


def test_write_named_field_is_not_washed_by_following_query_click():
    actions = steps_to_actions([{"action": "fill", "target": "驳回原因", "value": "x"},
                                {"action": "click", "target": "查询"}])
    assert "purpose" not in actions[0], actions
    assert assess_action(actions[0], policy="read_only").allowed is False


def test_query_value_with_read_words_does_not_wash_plain_form_fill():
    decision = assess_action({"action": "text", "label": "备注", "value": "查询结果待确认"},
                             policy="read_only")
    assert decision.allowed is False, decision
    assert decision.level == "write"


def test_filter_step_and_explicit_purpose_fill_preserved():
    actions = steps_to_actions([
        {"action": "filter", "target": "成本测算编号", "value": "X"},
        {"action": "fill", "target": "成本测算编号", "value": "Y", "purpose": "query"},
    ])
    assert actions == [
        {"action": "text", "label": "成本测算编号", "value": "X", "purpose": "query"},
        {"action": "text", "label": "成本测算编号", "value": "Y", "purpose": "query"},
    ]


def test_fill_before_non_query_click_is_not_query():
    actions = steps_to_actions([{"action": "fill", "target": "名称", "value": "v"},
                                {"action": "click", "target": "新建"}])
    assert "purpose" not in actions[0], actions


def test_casegen_compiles_query_phrase_to_filter_step():
    profile = _StubProfile({"查询", "重置", "保存", "成本测算编号", "备注"})
    steps, issues = _compile_steps(
        profile, {"page": "list"},
        "在「成本测算编号」输入框输入「CREQ001」\n点击「查询」", "")
    assert not issues, issues
    fills = [item for item in steps if item.get("target") == "成本测算编号"]
    assert fills == [{"action": "filter", "target": "成本测算编号", "value": "CREQ001"}], steps
    assert validate_v2(_v2_case(steps)) == []
    actions = steps_to_actions(steps)
    assert any(item.get("purpose") == "query"
               and item.get("label") == "成本测算编号" for item in actions), actions


def test_casegen_keeps_write_fill_as_fill():
    profile = _StubProfile({"查询", "保存", "备注"})
    steps, issues = _compile_steps(
        profile, {"page": "list"},
        "在「备注」输入框输入「请尽快处理」\n点击「保存」", "")
    assert not issues, issues
    fills = [item for item in steps if item.get("target") == "备注"]
    assert fills == [{"action": "fill", "target": "备注", "value": "请尽快处理"}], steps


# ────────────────────────── (b) `下一页` 语义路径 ──────────────────────────


PAGINATION_HTML = """
<div class="hi-v5-pagination" role="pagination">
  <ul>
    <li class="hi-v5-pagination__btn hi-v5-pagination__btn--disabled">
      <button disabled type="button" role="button" class="hi-v5-button hi-v5-button--icon-only hi-v5-button--disabled">
        <span class="hi-v5-button__icon"><svg class="hi-v5-icon-left-outlined" role="icon"></svg></span>
      </button>
    </li>
    <li class="hi-v5-pagination__item hi-v5-pagination__item--active" tabindex="0">1</li>
    <li class="hi-v5-pagination__item" tabindex="0">2</li>
    <li class="hi-v5-pagination__btn">
      <button type="button" role="button" class="hi-v5-button hi-v5-button--icon-only"
              onclick="document.getElementById('hit').innerText='next'">
        <span class="hi-v5-button__icon"><svg class="hi-v5-icon-right-outlined" role="icon"></svg></span>
      </button>
    </li>
  </ul>
  <div role="picker" class="hi-v5-picker hi-v5-select hi-v5-pagination__option">20 条/页</div>
</div>
"""


def _page_content(html: str):
    from playwright.sync_api import sync_playwright

    pw = sync_playwright().start()
    browser = pw.chromium.launch(headless=True)
    page = browser.new_page()
    page.set_content(f"<!doctype html><html><head><meta charset=utf-8></head>"
                     f"<body>{html}<div id=hit></div></body></html>")
    return pw, browser, page


@pytest.fixture()
def pagination_page():
    pw, browser, page = _page_content(PAGINATION_HTML)
    try:
        yield page
    finally:
        browser.close()
        pw.stop()


def _hit(page) -> str:
    return page.locator("#hit").inner_text()


def test_observer_labels_icon_only_pagination_button(pagination_page):
    from core.ui_agent.observer import observe

    observation = observe(pagination_page)
    page_map = semantic_map(observation)
    names = [item["name"] for item in page_map["controls"]]
    assert "下一页" in names, names
    next_control = next(item for item in page_map["controls"] if item["name"] == "下一页")
    assert next_control["role"] in {"button", ""}
    assert next_control["disabled"] is False
    prev = [item for item in page_map["controls"] if item["name"] == "上一页"]
    assert prev and prev[0]["disabled"] is True


def test_planner_executes_next_page_click_and_refuses_disabled_prev(pagination_page):
    from core.ui_agent.observer import observe

    observation = observe(pagination_page)
    planner = ObservationPlanner("翻到下一页", [{"action": "click", "text": "下一页"}])
    decision = planner.decide(observation)
    assert decision.kind == "execute", decision
    assert decision.action == {"action": "click", "text": "下一页"}
    assert action_visible({"action": "click", "text": "上一页"}, observation) is False


def test_recovery_clicks_icon_only_next_page(pagination_page):
    result = recover_and_click(pagination_page, "下一页")
    assert result["ok"] is True, result
    assert _hit(pagination_page) == "next"


def test_recovery_candidates_include_pagination_only_for_pagination_labels(pagination_page):
    next_strategies = [name for name, _ in locator_candidates(pagination_page, "下一页")]
    assert any("pagination" in name for name in next_strategies), next_strategies
    prev_strategies = [name for name, _ in locator_candidates(pagination_page, "上一页")]
    assert any("pagination" in name for name in prev_strategies), prev_strategies
    plain_strategies = [name for name, _ in locator_candidates(pagination_page, "查询")]
    assert not any("pagination" in name for name in plain_strategies), plain_strategies


def test_observer_keeps_pagination_controls_under_control_cap():
    """R3.1 真机实测:20 行表格+侧栏后可见控件 >200 个,文档末尾的分页按钮被
    slice(0,200) 截掉 → 规划器看不到「下一页」。分页控件必须优先保留在观察结果里。"""
    from core.ui_agent.observer import observe

    filler = "\n".join(
        f'<tr role="row"><td><button type="button" role="button">查看</button>'
        f'<span role="button" tabindex="0">行{i}</span></td></tr>' for i in range(120)
    )
    html = f'<table role="grid"><tbody>{filler}</tbody></table>{PAGINATION_HTML}'
    pw, browser, page = _page_content(html)
    try:
        observation = observe(page)
        names = [item["name"] for item in semantic_map(observation)["controls"]]
        assert "下一页" in names, (len(names), names[-10:])
        assert "上一页" in names, (len(names), names[-10:])
    finally:
        browser.close()
        pw.stop()


def test_recovery_can_reach_pagination_candidate_within_attempt_budget(pagination_page):
    """通用 7 个候选全部落空时,分页候选仍须落在 attempts*3 的预算内被尝试。"""
    candidates = locator_candidates(pagination_page, "下一页")
    names = [name for name, _ in candidates]
    index = next(i for i, name in enumerate(names) if "pagination" in name)
    assert index <= 8, names  # attempts=3 → 最多尝试 9 个候选(下标 0..8)
