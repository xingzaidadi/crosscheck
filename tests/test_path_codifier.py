"""path_codifier(把成功探索固化成候选 spec)单元测试。

锁死 P2 导出器的安全与闭环:
  1. 成功 UI 动作序列 → mode:ui 候选 spec,verify_status=candidate(绝不 human_verified)
  2. 带 selector/xpath/javascript 的动作 → 被丢弃,不进候选
  3. 非白名单动作(如 delete/submit)→ 被丢弃
  4. 动作全被丢光 → 返回 None(不产空候选)
  5. 只保留复现必需的确定性定位字段(text/label/value/page/key)
  6. 候选 spec 能被 promote_reviewed_bindings 的 case_key/verify_status 口径识别,
     且因 candidate 态**不会**被 promote 自动晋级(人审闸不被绕过)

跑:python tests/test_path_codifier.py
"""
from __future__ import annotations

import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.ui_agent.path_codifier import build_explored_spec  # noqa: E402


def test_successful_ui_path_becomes_candidate_spec():
    spec = build_explored_spec(
        goal="打开需求列表并切到待处理",
        actions=[
            {"action": "click", "text": "需求管理", "ok": True},
            {"action": "click", "text": "待处理", "ok": True},
            {"action": "observe"},
        ],
        final_url="https://demo.test/list",
        base_url="https://demo.test",
        session="workspace/.auth/x.json",
        case_id="TC99",
        title="TC99-需求列表-待处理",
    )
    assert spec is not None
    assert spec["mode"] == "ui"
    assert spec["verify_status"] == "candidate", "绝不能导成 human_verified(会绕过人审闸)"
    assert spec["case_id"] == "TC99"
    assert spec["base_url"] == "https://demo.test"
    assert spec["ui"]["page_url"] == "https://demo.test/list"
    steps = spec["ui"]["explored_steps"]
    assert [s["action"] for s in steps] == ["click", "click", "observe"]
    assert steps[0]["text"] == "需求管理"


def test_selector_and_dangerous_actions_dropped():
    spec = build_explored_spec(
        goal="混入脏动作",
        actions=[
            {"action": "click", "text": "查询", "ok": True},
            {"action": "click", "text": "注入", "selector": "#x"},   # 带 selector → 丢
            {"action": "click", "text": "脚本", "javascript": "alert(1)"},  # 带 js → 丢
            {"action": "delete", "text": "删除"},                      # 非白名单 → 丢
            {"action": "submit", "text": "提交"},                      # 非白名单写 → 丢
        ],
        final_url="https://demo.test/p",
    )
    assert spec is not None
    kinds = [s["action"] for s in spec["ui"]["explored_steps"]]
    assert kinds == ["click"], f"只应保留那条干净的 click,实际 {kinds}"
    assert spec["ui"]["explored_steps"][0]["text"] == "查询"


def test_all_dropped_returns_none():
    spec = build_explored_spec(
        goal="全是脏动作",
        actions=[
            {"action": "delete", "text": "删"},
            {"action": "click", "text": "x", "xpath": "//a"},
        ],
    )
    assert spec is None, "没有任何可复现安全步骤时不产空候选"


def test_only_deterministic_locator_fields_kept():
    spec = build_explored_spec(
        goal="填值",
        actions=[
            {"action": "text", "label": "需求名称", "value": "AUTOTEST", "ok": True,
             "strategy": "role", "risk": {"x": 1}},  # strategy/risk 等运行期噪声须被裁掉
        ],
        final_url="https://demo.test/form",
    )
    step = spec["ui"]["explored_steps"][0]
    assert step == {"action": "text", "label": "需求名称", "value": "AUTOTEST"}, step


def test_candidate_not_promotable_by_review_gate():
    # 复核 promote 口径:只认 verify_status == "human_verified";候选恒不满足 → 不被自动晋级。
    spec = build_explored_spec(
        goal="x", actions=[{"action": "click", "text": "a", "ok": True}], case_id="TC01")
    assert spec["verify_status"] != "human_verified"


def main():
    test_successful_ui_path_becomes_candidate_spec()
    test_selector_and_dangerous_actions_dropped()
    test_all_dropped_returns_none()
    test_only_deterministic_locator_fields_kept()
    test_candidate_not_promotable_by_review_gate()
    print("test_path_codifier: ALL PASS")


if __name__ == "__main__":
    main()
