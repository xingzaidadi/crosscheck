"""oracle 就绪判定:required-evidence 受 layers.required 约束(诚实、零业务)。

锁死一条结构性低估的修正:一条用例只为它**在 schema 必填键 layers.required 里声明要跑的层**
负责证明。evidence.required(次级自由文本提示)若多带了用例根本不跑的层(如 api+db 用例误带
screenshot),不得据此把用例判成 partial——那是要求它证明一个从不执行的断言。

口径:
  - 声明 layers=[api,db] 的用例,只有 api 层有 oracle、未证 db → partial(缺的是**声明过**的 db);
  - 同一用例补上 db oracle 后 → ready(api+db 两层都证明),**不因 evidence 里的 screenshot 卡 ui**;
  - 未声明 layers.required 的用例 → 保持旧行为(evidence.required 原样生效),不回归。

跑:python tests/test_oracle_readiness_layers.py
"""
from __future__ import annotations

import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.oracle_readiness import assess_case_oracles  # noqa: E402


def _case(layers, assertions, evidence):
    return {
        "case_id": "mini/T",
        "layers": {"required": layers} if layers is not None else {},
        "assertions": assertions,
        "evidence": {"required": evidence},
    }


def main():
    print("oracle 就绪:required-evidence 受 layers.required 约束 验证:\n")

    api_only = [{"id": "a1", "subject": "code", "operator": "equals",
                 "expected": 200, "proof": "api"}]
    db_oracle = {"id": "d1", "subject": "assign_action", "operator": "equals",
                 "expected": "INITIAL_ASSIGN", "proof": "db"}
    # evidence 过度声明:带了 screenshot(ui),但用例只声明跑 api+db
    over_evidence = ["screenshot", "api_request", "api_response", "db_result"]

    # ① 声明 api+db,只证了 api → partial,缺的是**声明过的 db**(不是 phantom ui)
    r = assess_case_oracles(_case(["api", "db"], {"api": api_only, "db": []}, over_evidence))
    assert r["status"] == "partial", r
    assert r["missing_evidence"] == ["db"], f"应只缺 db(ui 被 layers 约束掉), got {r['missing_evidence']}"
    print("    ✓ 声明 api+db、只证 api → partial 且只缺 db(evidence 里的 screenshot 不再误判缺 ui)")

    # ② 同用例补 db oracle → ready(api+db 都证),screenshot 不再卡 ui
    r = assess_case_oracles(_case(["api", "db"], {"api": api_only, "db": [db_oracle]}, over_evidence))
    assert r["status"] == "ready", r
    assert r["missing_evidence"] == [], r
    print("    ✓ 补 db oracle 后 → ready(api+db 两层都证明,phantom ui 不参与判定)")

    # ③ 未声明 layers.required → 保持旧行为:evidence.required 原样生效,screenshot 缺 ui → partial
    r = assess_case_oracles(_case(None, {"api": api_only, "db": [db_oracle]}, over_evidence))
    assert r["status"] == "partial", r
    assert "ui" in r["missing_evidence"], f"未声明 layers 应回退旧口径(缺 ui), got {r['missing_evidence']}"
    print("    ✓ 未声明 layers.required → 旧行为不回归(evidence 全量生效,缺 ui → partial)")

    # ④ 声明 api+db 且只跑 api 一层也证明了 → 仍 partial(db 是声明过的,确实没证)——不放水
    r = assess_case_oracles(_case(["api", "db"], {"api": api_only}, ["api_response", "db_result"]))
    assert r["status"] == "partial" and r["missing_evidence"] == ["db"], r
    print("    ✓ 声明过的 db 层没证明仍如实 partial(约束只去 phantom 层,不豁免声明过的层)")

    print("\n全部通过 ✅  —— 只为声明过的层负责,既不假通过也不过度扣分,确定性可复算")


if __name__ == "__main__":
    main()
