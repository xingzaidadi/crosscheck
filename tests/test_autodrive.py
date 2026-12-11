"""步骤3：统一 autodrive 编排器的契约测试（纯函数、零业务、零浏览器的规划期编排）。

autodrive 把已有四块能力串成「给 url+用例 → 识别断言缺口 → 自动补候选断言 → 诚实判定就绪度」：
  - build_agent_plan：自然语言 → 动作 + 既有 oracle；
  - 缺口识别：有动作但无任何可判 oracle / 有未解析预期 → 诚实标注，不假装就绪；
  - oracle_autogen.generate：从预期文本补**候选**断言(status=candidate,绝不自动过闸)；
  - 就绪度判定：只有「至少一条可判 oracle 且无未解析预期」才 READY;否则 NEEDS_ASSERTION/NEEDS_INPUT。

真正的浏览器自驱仍在 AgentRuntime.run(步骤2 已端到端证实);autodrive 是它上游的规划期编排,
不碰浏览器、不连网、确定性可复现。core 零业务铁律不破(领域模式仍只在 workspace)。

跑:python tests/test_autodrive.py
"""
from __future__ import annotations

import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from core.autodrive import autodrive, AutoDriveReport  # noqa: E402
from core.agent_test_intake import AgentTestRequest  # noqa: E402


def test_ready_when_instruction_yields_checkable_oracle():
    """指令同时给了动作与可判预期 → 就绪 READY,且报告里带可判 oracle、无未解析预期。"""
    report = autodrive(AgentTestRequest(
        url="https://example.test/orders",
        instruction="打开订单列表，确认页面正常可用",
    ))
    assert isinstance(report, AutoDriveReport)
    assert report.readiness == "READY", f"readiness={report.readiness} gap={report.gap}"
    assert report.checkable_oracles, "就绪必须至少有一条可判 oracle"
    assert not report.unresolved_expectations


def test_needs_assertion_when_pure_navigation_no_expectation():
    """纯导航、无任何预期措辞 → 识别为断言缺口 NEEDS_ASSERTION,诚实不假就绪。"""
    report = autodrive(AgentTestRequest(
        url="https://example.test/orders",
        instruction="点一下订单管理",
    ))
    assert report.readiness == "NEEDS_ASSERTION", f"readiness={report.readiness}"
    assert report.gap, "缺口必须被说清"
    # autodrive 应尝试补候选断言(candidate);补不出也必须诚实标注,绝不伪造 oracle 充数。
    for cand in report.candidate_oracles:
        assert cand.get("status") == "candidate", "自动补的断言只能是 candidate,绝不自动过闸"


def test_candidate_oracles_never_auto_promoted():
    """自动补的候选断言一律 status=candidate,绝不混进 checkable_oracles 冒充已判。"""
    report = autodrive(AgentTestRequest(
        url="https://example.test/x",
        instruction="验证金额落库 amount=50.00",
    ))
    for cand in report.candidate_oracles:
        assert cand.get("status") == "candidate"
    # 候选不得与 checkable_oracles 混淆(两个列表对象不是同一引用)
    assert report.candidate_oracles is not report.checkable_oracles


def test_needs_input_when_unresolved_expectation_remains():
    """有预期措辞但解析不出可判断言、留下未解析预期 → NEEDS_INPUT,把待确认项如实抛出。"""
    report = autodrive(AgentTestRequest(
        url="https://example.test/x",
        instruction="确认它看起来还行",  # 模糊、无确定性锚点
    ))
    assert report.readiness in {"NEEDS_INPUT", "NEEDS_ASSERTION"}
    if report.readiness == "NEEDS_INPUT":
        assert report.unresolved_expectations, "NEEDS_INPUT 必须列出未解析预期"


def test_invalid_request_reports_blocked_not_crash():
    """非法入参(空 url)→ 报告 BLOCKED 并带原因,不抛未捕获异常。"""
    report = autodrive(AgentTestRequest(url="", instruction="随便"))
    assert report.readiness == "BLOCKED"
    assert report.gap


def test_report_is_serializable():
    """报告可转 dict(供落 artifact / 跨进程),含关键字段。"""
    report = autodrive(AgentTestRequest(
        url="https://example.test/orders", instruction="打开订单列表，确认页面正常可用",
    ))
    data = report.to_dict()
    for key in ("readiness", "gap", "actions", "checkable_oracles",
                "candidate_oracles", "unresolved_expectations"):
        assert key in data, f"报告缺字段 {key}"


def main():
    test_ready_when_instruction_yields_checkable_oracle()
    test_needs_assertion_when_pure_navigation_no_expectation()
    test_candidate_oracles_never_auto_promoted()
    test_needs_input_when_unresolved_expectation_remains()
    test_invalid_request_reports_blocked_not_crash()
    test_report_is_serializable()
    print("test_autodrive: ALL PASS")


if __name__ == "__main__":
    main()
