"""Sprint 1 / PR2: 弱断言与"只看不做"都不得单独把用例判绿。

回归审计场景:用例写着"点击处理中页签",编译退化成 observe + contains,
底部文字一命中就 PASSED。这里从两层堵死:
1) verifier:没有显式 gating 的弱断言(contains/exists/visibility 等)默认 gating=False;
   编译器按 operator 严格算子给出的显式 gating 必须保留(否则验收门禁计 strict、
   运行时却不校验,形成假通过);
2) runtime:整轮没有执行任何页面动作、而用例本身要求动作 → INCONCLUSIVE。
"""
from types import SimpleNamespace

import pytest

from core.agent_test_intake import AgentTestPlan
from core.ui_agent.runtime import (
    AgentRuntime,
    AgentRuntimeResult,
    _executed_page_actions,
    _observe_only_without_action,
)
from core.ui_agent.verifier import WEAK_UI_KINDS, mark_gating


def _result(rows):
    result = AgentRuntimeResult(status="RUNNING")
    result.actions = rows
    return result


def _row(action: str, ok: bool = True):
    return {"step": 1, "action": {"action": action}, "ok": ok}


# ── verifier:弱断言不得门禁 ─────────────────────────────────────────

def test_weak_kinds_are_never_gating():
    rows = mark_gating([{"kind": kind, "passed": True} for kind in WEAK_UI_KINDS])
    assert all(row["gating"] is False for row in rows)


def test_strict_kinds_stay_gating():
    kinds = ["equals", "field_value_equals", "field_text_equals", "count",
             "readonly", "enabled", "page_health", "detail_page", "visible_fields"]
    rows = mark_gating([{"kind": kind, "passed": True} for kind in kinds])
    assert all(row["gating"] is True for row in rows)


def test_explicit_gating_is_preserved():
    # 编译器已按 operator 严格算子给出显式 gating:运行时不得再按 kind 降级,
    # 否则"严格断言"在验收门禁里计数、在运行时却不参与 PASS/FAIL(假通过)。
    rows = mark_gating([{"kind": "text_matches", "passed": True, "gating": True},
                        {"kind": "field_value_equals", "passed": True, "gating": False}])
    assert rows[0]["gating"] is True
    assert rows[1]["gating"] is False


def test_compiled_text_matches_oracle_is_gating():
    from core.case_execution import oracles_to_plan_oracles

    plan_oracles = oracles_to_plan_oracles([{
        "id": "A-1", "subject": "结果总数", "operator": "matches",
        "expected": True, "proof": "ui", "source": "页面分页显示共 228 条",
        "exec": {"kind": "text_matches", "value": r"共\s*228\s*条"},
    }])
    rows = mark_gating([{**plan_oracles[0], "passed": True}])
    assert rows[0]["gating"] is True

    weak = oracles_to_plan_oracles([{
        "id": "A-2", "subject": "可见", "operator": "contains",
        "expected": True, "proof": "ui", "source": "页面出现文案",
        "exec": {"kind": "text_contains", "value": "文案"},
    }])
    assert mark_gating([{**weak[0], "passed": True}])[0]["gating"] is False


def test_kindless_rows_keep_default_gating():
    rows = mark_gating([{"source": "legacy", "passed": True}])
    assert rows[0]["gating"] is True


# ── runtime:observe-only 不得 PASS ──────────────────────────────────

def test_observe_only_with_action_verb_is_flagged():
    plan = SimpleNamespace(actions=[{"action": "observe"}],
                           source_instruction="点击处理中页签，确认状态为待处理")
    assert _observe_only_without_action(_result([_row("observe")]), plan) is True


def test_executed_page_action_is_not_flagged():
    plan = SimpleNamespace(actions=[{"action": "click", "text": "处理中"}],
                           source_instruction="点击处理中页签，确认状态为待处理")
    assert _observe_only_without_action(_result([_row("click")]), plan) is False


def test_declared_action_that_never_executed_is_flagged():
    plan = SimpleNamespace(actions=[{"action": "click", "text": "处理中"}],
                           source_instruction="点击处理中页签")
    assert _observe_only_without_action(_result([_row("observe")]), plan) is True
    # 动作执行失败(ok=False)也不算做过
    assert _observe_only_without_action(_result([_row("click", ok=False)]), plan) is True


def test_compiled_page_check_may_observe_only():
    # 编译用例只声明了 page 步骤:打开页面做严格核验就是用例本身,允许观察判定。
    plan = SimpleNamespace(actions=[{"action": "observe"}],
                           source_instruction="compiled:TC-001")
    assert _observe_only_without_action(_result([_row("observe")]), plan) is False


def test_page_action_counter_ignores_observe_and_failures():
    rows = [_row("observe"), _row("prepare_filter"), _row("click", ok=False),
            _row("select"), _row("page")]
    assert _executed_page_actions(_result(rows)) == 2  # select + page


# ── 端到端:本地页面 ────────────────────────────────────────────────

@pytest.fixture()
def playwright_page():
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        yield page
        browser.close()


def _plan(html, actions, oracles, instruction):
    return AgentTestPlan(
        plan_id="t", title="t", url=html.as_uri(), role="default",
        risk_policy="read_only", actions=actions, oracles=oracles,
        source_instruction=instruction,
    )


def test_observe_only_run_is_inconclusive(tmp_path, playwright_page):
    html = tmp_path / "page.html"
    html.write_text("""<!doctype html><html><body>
      <h1>处理中</h1>
      <input aria-label="状态" value="处理中" readonly>
    </body></html>""", encoding="utf-8")
    plan = _plan(html, [{"action": "observe", "target": "current_page"}],
                 [{"kind": "field_value_equals", "value": "状态",
                   "expected": "处理中", "source": "状态为处理中"}],
                 "点击处理中页签，确认状态为处理中")
    result = AgentRuntime().run(playwright_page, plan, tmp_path / "ev")
    assert result.status == "INCONCLUSIVE"
    assert "observe-only" in result.error
    # 严格断言本身是过的,只是不能被观察冒充结论
    assert result.assertions and result.assertions[0]["passed"] is True


def test_weak_assertion_alone_is_inconclusive(tmp_path, playwright_page):
    html = tmp_path / "page.html"
    html.write_text("""<!doctype html><html><body>
      <button onclick="document.getElementById('x').hidden=false">处理中</button>
      <section id="x" hidden>处理中</section>
    </body></html>""", encoding="utf-8")
    plan = _plan(html, [{"action": "click", "text": "处理中"}],
                 [{"kind": "text_contains", "value": "处理中", "expected": True,
                   "source": "显示“处理中”"}],
                 "点击处理中页签，页面显示处理中")
    result = AgentRuntime().run(playwright_page, plan, tmp_path / "ev")
    assert result.status == "INCONCLUSIVE"
    assert result.assertions and result.assertions[0]["gating"] is False


def test_strict_assertion_after_action_still_passes(tmp_path, playwright_page):
    html = tmp_path / "page.html"
    html.write_text("""<!doctype html><html><body>
      <button onclick="document.querySelector('[aria-label=状态]').value='完成'">刷新状态</button>
      <input aria-label="状态" value="处理中" readonly>
    </body></html>""", encoding="utf-8")
    plan = _plan(html, [{"action": "click", "text": "刷新状态"}],
                 [{"kind": "field_value_equals", "value": "状态",
                   "expected": "完成", "source": "点击后状态为完成"}],
                 "点击刷新状态，确认状态为完成")
    result = AgentRuntime().run(playwright_page, plan, tmp_path / "ev")
    assert result.status == "PASSED", f"status={result.status} error={result.error}"
