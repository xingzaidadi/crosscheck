"""回归:运行时动作路由。

背景:验收走 ui_agent.runtime 的调度,而不是直接 replay。expand_row 与带
row_text 的点击曾被落到结构化动作通道,报"不支持的结构化 UI 动作",导致
履历/风险平台用例全部 FAIL。这里锁定路由规则,防止再次回退。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.ui_agent.runtime import action_route  # noqa: E402


def test_expand_row_replays_via_ui_actions():
    assert action_route({"action": "expand_row", "text": "廊坊北诚印刷技术有限公司"}) == "replay"
    assert action_route({"action": "expand_row"}) == "replay"


def test_row_scoped_click_replays_to_keep_row_scope():
    # 限定记录行的点击必须交给 ui_actions,否则会点到同名按钮的第一行。
    assert action_route({"action": "click", "text": "处理", "row_text": "出口管制"}) == "replay"
    assert action_route({"action": "click", "text": "查看", "selector": ".hi-v5-table button"}) == "replay"


def test_plain_click_uses_recovery_click():
    assert action_route({"action": "click", "text": "查询", "role": "button"}) == "click"


def test_other_actions_keep_their_channels():
    assert action_route({"action": "observe"}) == "observe"
    assert action_route({"action": "select", "label": "财务是否处理", "value": "否"}) == "replay"
    assert action_route({"action": "goto", "url": "https://example.test"}) == "replay"
    assert action_route({"action": "switch_tabs", "labels": ["全部"]}) == "structured"
    assert action_route({"action": "go_to_page", "page": 2}) == "structured"
