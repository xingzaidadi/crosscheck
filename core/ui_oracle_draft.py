"""UI 判定候选起草(通用、零业务):把用例期望散文按条款拆开,按通用 UI 词汇归到
执行器认可的 UI 判定键(expect_validation / visibility_asserts / field_asserts / value_asserts)。

产物只是候选,永远不闭合缺口:写进 gap_resolutions 模板的 value 里,status 仍为 pending,
由人确认或改写后再 approved。目的是把"从零写判定"变成"确认判定"。
"""
from __future__ import annotations

import re

_CLAUSE = re.compile(r'(?:^|\s|[;；])\d+[.、)]\s*')
_QUOTED = re.compile(r'[“"「『]([^”"」』]{2,80})[”"」』]')
# 键 -> 触发词。按顺序匹配,先命中者胜;词汇只描述 UI 现象,不含业务语义。
_RULES = (
    ("expect_validation", ("提示", "报错", "校验", "必填", "必输", "不能为空", "拦截", "拒绝")),
    ("visibility_asserts", ("可见", "显示", "隐藏", "展示", "按钮", "页签", "弹窗", "不可用", "置灰", "入口")),
    ("field_asserts", ("只读", "带出", "回显", "为空", "默认", "可编辑", "字段")),
    ("value_asserts", ("数量", "金额", "总数", "状态", "递增", "一致", "更新")),
)


def _clauses(text: str) -> list[str]:
    parts = [p.strip(" ;；。\n") for p in _CLAUSE.split(text or "")]
    return [p for p in parts if p]


def draft_ui_oracles(expected: str) -> list[dict[str, str]]:
    """期望散文 -> [{key, clause, expected?}]。归不了类的条款不起草(交人工)。"""
    out: list[dict[str, str]] = []
    for clause in _clauses(expected):
        quoted = _QUOTED.findall(clause)
        key = next((k for k, words in _RULES if any(w in clause for w in words)), "")
        if quoted and not key:
            key = "visibility_asserts"
        if not key:
            continue
        item = {"key": f"ui.{key}", "clause": clause}
        if quoted:
            item["expected"] = quoted[0]
        out.append(item)
    return out
