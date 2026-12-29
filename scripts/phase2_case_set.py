"""Phase 2 二.3 B4 专门用例集:弹窗(dialog)/ 异步(async)/ 路由(route) 三类场景。

用一份合成的 PageProfile(含 dialogs / api_calls / routes)作为事实源,把三类场景
写成步骤文本 + 迁移序列,逐条跑:
  * ``compile_scenario`` 的步骤绑定(步骤 target 必须能在 profile 找到落点);
  * ``build_state_model`` + ``check_order`` 的迁移顺序校验(正序 OK,错序 BLOCKED 并定位 blocked_at);
  * ``initial_state_for`` / ``advance_settled`` 的 URL 直达与 loading 落定。

离线、零业务:不访问任何真实系统。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.page_state_model import (advance_settled, build_state_model,  # noqa: E402
                                   check_order, initial_state_for)
from core.scenario_planner import compile_scenario  # noqa: E402

PROFILE: dict = {
    "site": "synthetic-dialog-async",
    "base_url": "https://synthetic.test",
    "routes": [
        {"page": "list", "url": "/work/list"},
        {"page": "edit", "url": "/work/edit?id=1"},
        {"page": "detail", "url": "/work/detail?id=1"},
    ],
    "tabs": ["待处理", "已完成"],
    "controls": {"list": ["新建", "删除", "刷新"], "edit": ["保存", "返回"],
                 "common": ["确定", "取消"]},
    "known_texts": ["确定", "取消", "selectPage 响应完成"],
    "dialogs": [
        {"name": "confirm_delete", "trigger": "删除"},
        {"name": "create", "trigger": "新建"},
    ],
    "api_calls": [
        {"method": "POST", "path": "/api/work/selectPage", "status": 200},
        {"method": "GET", "path": "/api/work/list", "status": 200},
        {"method": "POST", "path": "/api/work/save", "status": 200},
    ],
}

CASES: list[dict] = [
    # ── 弹窗 ────────────────────────────────────────────────
    {"id": "DLG-01", "category": "dialog", "title": "打开确认弹窗后取消关闭",
     "steps_text": "1. 打开 /work/list\n2. 点击「删除」\n3. 点击「取消」",
     "flow": ["dialog_open:confirm_delete", "dialog_close:confirm_delete"],
     "expect": "OK"},
    {"id": "DLG-02", "category": "dialog", "title": "打开新建弹窗后关闭",
     "steps_text": "1. 打开 /work/list\n2. 点击「新建」\n3. 点击「取消」",
     "flow": ["dialog_open:create", "dialog_close:create"],
     "expect": "OK"},
    {"id": "DLG-03", "category": "dialog", "title": "列表加载中不能打开弹窗(错序拦截)",
     "steps_text": "1. 打开 /work/list\n2. 点击「删除」",
     "flow": ["open:work_list", "dialog_open:confirm_delete"],
     "expect": "BLOCKED", "blocked_at": 1},
    {"id": "DLG-04", "category": "dialog", "title": "弹窗打开中不能切换页签(错序拦截)",
     "steps_text": "1. 打开 /work/list\n2. 点击「新建」\n3. 点击「待处理」",
     "flow": ["dialog_open:create", "tab:work_list:待处理"],
     "expect": "BLOCKED", "blocked_at": 1},
    # ── 异步 ────────────────────────────────────────────────
    {"id": "ASY-01", "category": "async", "title": "切页签触发列表查询并等待响应落定",
     "steps_text": "1. 打开 /work/list\n2. 点击「待处理」\n3. 等待 selectPage 响应完成",
     "flow": ["open:work_list", "ready:work_list", "tab:work_list:待处理",
              "async:work_list:/api/work/selectPage", "async_done:work_list"],
     "expect": "OK"},
    {"id": "ASY-02", "category": "async", "title": "异步请求进行中不能打开弹窗(错序拦截)",
     "steps_text": "1. 打开 /work/list\n2. 点击「刷新」\n3. 点击「删除」",
     "flow": ["open:work_list", "ready:work_list",
              "async:work_list:/api/work/list", "dialog_open:confirm_delete"],
     "expect": "BLOCKED", "blocked_at": 3},
    {"id": "ASY-03", "category": "async", "title": "异步请求进行中不能切页签(错序拦截)",
     "steps_text": "1. 打开 /work/list\n2. 点击「待处理」",
     "flow": ["async:work_list:/api/work/selectPage", "tab:work_list:已完成"],
     "expect": "BLOCKED", "blocked_at": 1},
    {"id": "ASY-04", "category": "async", "title": "详情页异步查询落定到稳定态",
     "steps_text": "1. 打开 /work/detail\n2. 等待 selectPage 响应完成",
     "flow": ["open:work_detail", "ready:work_detail",
              "async:work_detail:/api/work/selectPage", "async_done:work_detail"],
     "expect": "OK"},
    # ── 路由 ────────────────────────────────────────────────
    {"id": "RTE-01", "category": "route", "title": "列表页跳转编辑页并完成加载",
     "steps_text": "1. 打开 /work/list\n2. 打开 /work/edit",
     "flow": ["open:work_list", "ready:work_list", "open:work_edit", "ready:work_edit"],
     "expect": "OK"},
    {"id": "RTE-02", "category": "route", "title": "详情页返回列表页并完成加载",
     "steps_text": "1. 打开 /work/detail\n2. 打开 /work/list",
     "flow": ["open:work_detail", "ready:work_detail", "open:work_list", "ready:work_list"],
     "expect": "OK"},
    {"id": "RTE-03", "category": "route", "title": "路由加载中不能切页签(错序拦截)",
     "steps_text": "1. 打开 /work/list\n2. 点击「已完成」",
     "flow": ["open:work_list", "tab:work_list:已完成"],
     "expect": "BLOCKED", "blocked_at": 1},
    {"id": "RTE-04", "category": "route", "title": "编辑页 URL 直达落点与 loading 落定",
     "steps_text": "1. 打开 /work/edit\n2. 点击「保存」",
     "flow": ["open:work_edit", "ready:work_edit"],
     "initial_url": "https://synthetic.test/work/edit?id=9",
     "expect_initial_state": "normal:work_edit",
     "expect_settled": {"from": "loading:work_edit", "to": "normal:work_edit"},
     "expect": "OK"},
]


def run_case_set() -> dict:
    """逐条跑专门用例集,返回可落盘的证据报告。"""
    model = build_state_model(PROFILE)
    cases_out: list[dict] = []
    for case in CASES:
        compiled = compile_scenario(case["steps_text"], PROFILE)
        binding = compiled["binding"]
        initial_state = None
        initial_ok = True
        if case.get("initial_url"):
            initial_state = initial_state_for(model, case["initial_url"])
            initial_ok = initial_state == case.get("expect_initial_state")
        settled_ok = True
        if case.get("expect_settled"):
            settled = case["expect_settled"]
            settled_ok = advance_settled(model, settled["from"]) == settled["to"]
        result = check_order(model, case["flow"], initial_state=initial_state)
        verdict_ok = result["verdict"] == case["expect"]
        blocked_ok = (case.get("blocked_at") is None
                      or result.get("blocked_at") == case.get("blocked_at"))
        passed = bool(binding["ratio"] == 1.0 and verdict_ok and blocked_ok
                      and initial_ok and settled_ok)
        cases_out.append({
            "id": case["id"], "category": case["category"], "title": case["title"],
            "binding": binding, "verdict": result["verdict"],
            "expected_verdict": case["expect"], "blocked_at": result.get("blocked_at"),
            "final_state": result.get("final_state"), "initial_state": initial_state,
            "passed": passed,
        })
    by_category: dict[str, dict] = {}
    for item in cases_out:
        bucket = by_category.setdefault(item["category"], {"total": 0, "passed": 0})
        bucket["total"] += 1
        bucket["passed"] += int(item["passed"])
    passed_count = sum(1 for item in cases_out if item["passed"])
    return {
        "schema_version": 1,
        "generated_at": datetime.now().replace(microsecond=0).isoformat(),
        "mode": "synthetic_profile_offline",
        "scope_note": "离线合成 profile 的弹窗/异步/路由专门用例集;不含真实浏览器回放",
        "profile": PROFILE["site"],
        "total": len(cases_out), "passed": passed_count,
        "by_category": by_category,
        "state_model": {
            "states": len(model["states"]), "transitions": len(model["transitions"]),
            "coverage": model["coverage"], "dialog_ids": model["dialog_ids"],
            "kinds": sorted({state["kind"] for state in model["states"]}),
        },
        "cases": cases_out,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 2 弹窗/异步/路由专门用例集(离线)")
    parser.add_argument("--out", default=None)
    parser.add_argument("--json", action="store_true", help="stdout 输出完整报告")
    args = parser.parse_args(argv)
    report = run_case_set()
    out = Path(args.out) if args.out else (
        ROOT / "workspace" / "reports" / "phase2-acceptance" / "dialog-async-routes.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(json.dumps({"out": str(out), "total": report["total"],
                          "passed": report["passed"],
                          "by_category": report["by_category"]},
                         ensure_ascii=False, indent=2))
    return 0 if report["passed"] == report["total"] else 4


if __name__ == "__main__":
    raise SystemExit(main())
