"""点击目标改写:只允许"纯同义词"桥接,绝不把特定控件换成另一个近似控件。

真实回归:搜索后点击"全部筛选",候选里只有"查询"时曾被改写成"查询",
结果点了查询按钮、筛选抽屉根本没打开,断言却按"已打开"判失败。
"""
from __future__ import annotations

from core.ui_agent.planner import ObservationPlanner


def _resolve(text: str, controls: list[str]) -> str:
    planner = ObservationPlanner("compiled:EBY-RO-11", [])
    candidates = [{"name": name, "score": 100.0, "attempted": False,
                   "dangerous": False} for name in controls]
    resolved = planner._resolve_click_target({"action": "click", "text": text}, candidates)
    return resolved["text"]


def test_exact_control_wins_over_synonym():
    assert _resolve("全部筛选", ["查询", "全部筛选"]) == "全部筛选"


def test_specific_label_is_not_rewritten_to_another_synonym():
    assert _resolve("全部筛选", ["查询", "高级查询"]) == "全部筛选"


def test_pure_synonym_is_still_bridged():
    assert _resolve("检索", ["查询"]) == "查询"


def test_non_alias_target_is_not_rewritten():
    assert _resolve("导出明细", ["查询"]) == "导出明细"
