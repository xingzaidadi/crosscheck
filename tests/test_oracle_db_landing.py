"""oracle 自动抽取:subject_from 捕获组机制 + db 落库模式(确定性、零业务)。

core.oracle_autogen 新增 subject_from: group<N>——subject 直接取预期文本的正则捕获组
(命名表/字段名就在文本里,不必依赖抓包样本),是 expected_from 的对称机制。
用与业务侧同构的最小规则(见 _db_landing_rules)验证:
  - 「写入分配记录 assign_action=INITIAL_ASSIGN」→ db equals(subject=assign_action, expected=INITIAL_ASSIGN)
  - 「落库 amount=50.00」→ db equals(subject=amount, expected=50.00)
  - 「记录提交快照 demand_request_snapshot」→ db exists(subject=命名表)
  - 「数据按请求落库」「字段与落库一致」「自动带出需求部门」→ 一律不抽(宁缺毋滥红线)

业务规则文件在 workspace/config(不入库),测试不依赖本机配置,规则内联自包含。
跑:python tests/test_oracle_db_landing.py
"""
from __future__ import annotations

import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core.oracle_autogen import generate  # noqa: E402


def _db_landing_rules() -> dict:
    """与业务侧同构的最小规则:写入/落库 键=值 → db equals;快照命名表 → db exists。"""
    return {"patterns": [
        {"match": r"(?:写入|落库)\s*[^\n]*?([a-z_][a-z0-9_]*)=([0-9A-Za-z_.-]+)",
         "layer": "db", "operator": "equals",
         "subject_from": "group1", "expected_from": "group2"},
        {"match": r"记录提交快照\s*([a-z_][a-z0-9_]*)",
         "layer": "db", "operator": "exists",
         "subject_from": "group1", "expected_from": "none"},
    ]}


def _db(text, rules):
    return [c for c in generate(text, rules=rules) if c["layer"] == "db"]


def main():
    print("oracle db 落库抽取(subject_from 捕获组)验证:\n")
    rules = _db_landing_rules()

    # subject_from=group1:subject 直接来自文本捕获组,expected 来自 group2
    c = _db("2. 写入分配记录 assign_action=INITIAL_ASSIGN", rules)
    assert len(c) == 1 and c[0]["subject"] == "assign_action" \
        and c[0]["operator"] == "equals" and c[0]["expected"] == "INITIAL_ASSIGN", c
    print("    ✓ 写入 字段=值 → db equals(subject=assign_action, expected=INITIAL_ASSIGN)")

    c = _db("1. 落库 amount=50.00，客户端传入金额不生效", rules)
    assert len(c) == 1 and c[0]["subject"] == "amount" and c[0]["expected"] == "50.00", c
    print("    ✓ 落库 amount=50.00 → db equals(字段名无下划线也能抽,subject=amount)")

    c = _db("2. 记录提交快照 demand_request_snapshot", rules)
    assert len(c) == 1 and c[0]["subject"] == "demand_request_snapshot" \
        and c[0]["operator"] == "exists", c
    print("    ✓ 记录快照 命名表 → db exists(subject=demand_request_snapshot)")

    # 宁缺毋滥红线:无具体键值/无命名表/纯 ui 散文,一律不抽
    for text in ["主表、明细、模板关联、附件数据按请求落库",
                 "展示状态标签与行级聚合信息，字段与落库一致",
                 "选择实际需求人后，自动带出需求部门与提单人"]:
        assert _db(text, rules) == [], f"不该抽出 db 候选: {text!r} -> {_db(text, rules)}"
    print("    ✓ 「按请求落库」「字段与落库一致」「带出…」无具体键值 → 不抽(守宁缺毋滥)")

    # confidence 可解释:文本命中(0.4)+ expected 可确定(0.2),subject 未在样本中 → 不加 0.3
    c = _db("写入 assign_action=INITIAL_ASSIGN", rules)
    assert c and 0.0 < c[0]["confidence"] < 1.0, c
    print("    ✓ 候选带可解释置信度,status 恒为 candidate(不自动过闸)")
    assert all(x["status"] == "candidate" for x in c)

    print("\n全部通过 ✅  —— subject_from 捕获组 + db 落库模式,确定性可复算、守零业务与宁缺毋滥")


if __name__ == "__main__":
    main()
