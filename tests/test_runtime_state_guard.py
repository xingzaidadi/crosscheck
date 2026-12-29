"""Phase 2 二.3 接入:page_state_model 的 guard 在 AgentRuntime 执行主链路生效。

- act 前校验 guard:当前状态不在迁移 guard 内(错序)→ 不执行动作、判 BLOCKED;
- act 后推进 transition:当前状态跟随 expected_state 演进;
- 未建模动作(UNMATCHED)放行但记录;无 state_model 时行为与改造前完全一致。
"""
from __future__ import annotations

import pytest

from core import page_state_model as psm
from core.agent_test_intake import AgentTestPlan
from core.ui_agent.runtime import AgentRuntime


HTML = """<!doctype html><html><body>
  <h1>订单列表</h1>
  <button onclick="openDialog()">新建</button>
  <button onclick="window.__clicks = (window.__clicks || 0) + 1">刷新</button>
  <div id="dialog" role="dialog" hidden>
    <h2>新建订单</h2>
    <input aria-label="名称">
    <button>取消</button>
  </div>
  <script>
    window.__dialogOpens = 0;
    function openDialog() {
      window.__dialogOpens += 1;
      document.getElementById('dialog').hidden = false;
    }
    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape') {
        document.getElementById('dialog').hidden = true;
      }
    });
  </script>
</body></html>"""


@pytest.fixture()
def playwright_page():
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        yield page
        browser.close()


def _html(tmp_path):
    path = tmp_path / "orders.html"
    path.write_text(HTML, encoding="utf-8")
    return path.as_uri()


def _model(url):
    return psm.build_state_model({
        "site": "demo",
        "routes": [{"page": "list", "url": url}],
        "dialogs": [{"name": "create", "trigger": "新建"}],
    })


def _plan(url, actions, state_model=None):
    plan = AgentTestPlan(
        plan_id="t", title="t", url=url, role="default",
        risk_policy="read_only", actions=actions, oracles=[],
        source_instruction="compiled:TC-GUARD",
    )
    if state_model is not None:
        plan.state_model = state_model
    return plan


def test_state_guard_blocks_wrong_order_without_blind_click(tmp_path, playwright_page):
    url = _html(tmp_path)
    key = psm.route_key({"url": url})
    normal = f"normal:{key}"
    # 先 goto 打开页面(loading→normal),再点「新建」开弹框(dialog:create);
    # 弹框已开时再点同一触发按钮 → guard 只允许 normal:* → BLOCKED,绝不盲点。
    plan = _plan(url, [
        {"action": "goto", "url": url},
        {"action": "click", "text": "新建"},
        {"action": "click", "text": "新建"},
    ], _model(url))
    result = AgentRuntime(max_steps=6).run(playwright_page, plan, tmp_path / "ev")

    assert result.status == "BLOCKED"
    assert "guard" in result.error
    # 被拦的动作没有执行:弹框只被打开过一次
    assert playwright_page.evaluate("window.__dialogOpens") == 1
    blocked = [r for r in result.actions
               if isinstance(r.get("state_guard"), dict)
               and r["state_guard"]["verdict"] == psm.BLOCKED]
    assert len(blocked) == 1
    row = blocked[0]
    assert row["ok"] is False
    assert "guard" in row["error"]
    assert row["state_guard"]["state"] == "dialog:create"
    assert row["state_guard"]["transition_id"] == "dialog_open:create"
    assert "not in" in row["state_guard"]["reason"]
    assert normal in row["state_guard"]["reason"]
    # 前两步按状态机推进:goto 后 loading→normal,点击后进入 dialog
    allowed = [r for r in result.actions
               if isinstance(r.get("state_guard"), dict)
               and r["state_guard"]["verdict"] == psm.ALLOWED]
    assert [r["state_after"] for r in allowed] == [normal, "dialog:create"]
    assert result.final_state == "dialog:create"


def test_state_guard_allows_dialog_sequence_and_tracks_state(tmp_path, playwright_page):
    url = _html(tmp_path)
    key = psm.route_key({"url": url})
    normal = f"normal:{key}"
    # 合法顺序:开弹框 → Escape 关闭 → 再开弹框
    plan = _plan(url, [
        {"action": "click", "text": "新建"},
        {"action": "press", "key": "Escape"},
        {"action": "click", "text": "新建"},
    ], _model(url))
    result = AgentRuntime(max_steps=8).run(playwright_page, plan, tmp_path / "ev")

    assert result.status not in {"BLOCKED", "FAILED"}, result.error
    assert playwright_page.evaluate("window.__dialogOpens") == 2
    guarded = [r for r in result.actions if isinstance(r.get("state_guard"), dict)]
    assert [r["state_guard"]["verdict"] for r in guarded] == [psm.ALLOWED] * 3
    assert [r["state_after"] for r in guarded] == [
        "dialog:create", normal, "dialog:create",
    ]
    assert result.final_state == "dialog:create"


def test_unmatched_action_passes_through_without_state_change(tmp_path, playwright_page):
    url = _html(tmp_path)
    key = psm.route_key({"url": url})
    plan = _plan(url, [{"action": "click", "text": "刷新"}], _model(url))
    result = AgentRuntime(max_steps=4).run(playwright_page, plan, tmp_path / "ev")

    row = result.actions[0]
    assert row["ok"] is True
    assert row["state_guard"]["verdict"] == psm.UNMATCHED
    assert "state_after" not in row
    assert playwright_page.evaluate("window.__clicks") == 1
    assert result.final_state == f"normal:{key}"


def test_plan_without_state_model_keeps_old_rows(tmp_path, playwright_page):
    url = _html(tmp_path)
    plan = _plan(url, [{"action": "click", "text": "刷新"}])
    result = AgentRuntime(max_steps=4).run(playwright_page, plan, tmp_path / "ev")

    row = result.actions[0]
    assert row["ok"] is True
    assert "state_guard" not in row
    assert playwright_page.evaluate("window.__clicks") == 1
    assert result.final_state == ""
