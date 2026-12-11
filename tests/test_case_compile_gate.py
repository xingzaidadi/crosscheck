"""编译门禁:字面量保真 + 带病用例不执行。

锁死两条规则:
  1. 步骤里的业务标识(如 ORD-1003)必须进入可执行步骤/断言,丢失即 LOST_LITERAL;
  2. `case-run --compiled` 遇到阻断级编译诊断时转 NEEDS_INPUT,绝不带着
     "点到别处"的计划跑出一条看似确定的红/绿。
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path
from types import SimpleNamespace

import yaml

from core.case_compile import compile_case


def raw(**values):
    defaults = {
        "name": "TC-ORDER", "case_id": "TC-ORDER", "preconditions": "",
        "steps_text": "", "expected_text": "", "module": "订单",
    }
    defaults.update(values)
    return SimpleNamespace(**defaults)


def _codes(issues) -> set[str]:
    return {item["code"] for item in issues}


# ── 字面量保真 ──────────────────────────────────────────────────────


def test_identifier_lost_by_verb_split_is_reported():
    case, issues = compile_case(
        raw(steps_text="访问 /orders\n点击订单 ORD-1003"), "https://x.test")
    assert "LOST_LITERAL" in _codes(issues), issues
    dumped = json.dumps(case["steps"], ensure_ascii=False)
    assert "ORD-1003" not in dumped, case["steps"]


def test_identifier_kept_when_it_reaches_compiled_step():
    case, issues = compile_case(
        raw(steps_text="访问 /orders\n点击“ORD-1003”"), "https://x.test")
    assert "LOST_LITERAL" not in _codes(issues), issues
    dumped = json.dumps(case["steps"], ensure_ascii=False)
    assert "ORD-1003" in dumped, case["steps"]


def test_identifier_only_in_source_text_is_still_lost():
    """标识只留在溯源行(source)里、没进断言值,等同于没验证。"""
    case, issues = compile_case(
        raw(steps_text="访问 /orders", expected_text="详情显示订单号 ORD-1003"),
        "https://x.test")
    assert "LOST_LITERAL" in _codes(issues), (issues, case["oracles"])
    assert all("ORD-1003" not in str((o.get("exec") or {}).get("value") or "")
               for o in case["oracles"]), case["oracles"]


def test_display_expectation_keeps_identifier_as_weak_visibility():
    case, issues = compile_case(
        raw(steps_text="访问 /orders", expected_text="列表显示 ORD-1002"), "https://x.test")
    assert "NOT_OBSERVABLE" not in _codes(issues), issues
    visibility = [o for o in case["oracles"] if o.get("kind") == "visibility"]
    assert visibility and visibility[0]["exec"]["value"] == "ORD-1002", case["oracles"]
    # 可见性只是弱证据:必须在诊断里明说未限定行/列。
    assert "WEAK_SCOPE" in _codes(issues), issues


# ── 执行门禁 ────────────────────────────────────────────────────────


def _args(cases_dir: Path, workspace: Path, *, allow_unresolved: bool = False):
    return SimpleNamespace(
        cases=str(cases_dir), url="", workspace=str(workspace),
        compiled=True, only=None, role="default", risk_policy="read_only",
        allow_write=False, write_scope="", run_id="gate-run", max_steps=10,
        headed=False, no_persist=True, no_session_refresh=True, session=None,
        plan_only=False, source=None, allow_unresolved=allow_unresolved,
    )


def _write_cases(root: Path, cases: list[dict]) -> Path:
    compiled = root / "compiled"
    compiled.mkdir()
    for case in cases:
        (compiled / f"{case['case_id']}.yaml").write_text(
            yaml.safe_dump(case, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return compiled


def _run(cases: list[dict], *, allow_unresolved: bool = False):
    import scripts.case_run as case_run

    seen: list[dict] = []

    def fake(request):
        seen.append(request)
        return {"status": "PASSED", "run_id": request.run_id,
                "execution": {"status": "PASSED", "actions": [], "assertions": []},
                "report_dir": ""}

    original = case_run.run_agent_test
    case_run.run_agent_test = fake
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            compiled = _write_cases(root, cases)
            out = case_run.execute(_args(compiled, root / "ws",
                                         allow_unresolved=allow_unresolved))
            summary = json.loads(
                (root / "ws" / "reports" / "case-runs" / "gate-run" / "summary.json")
                .read_text(encoding="utf-8"))
    finally:
        case_run.run_agent_test = original
    return out, summary, seen


def test_compiled_case_with_blocking_issue_is_not_executed():
    case, issues = compile_case(
        raw(case_id="TC-LOST", steps_text="访问 /orders\n点击订单 ORD-1003",
            expected_text="列表显示 ORD-1002"), "https://x.test")
    assert "LOST_LITERAL" in _codes(issues), issues

    out, summary, seen = _run([case])
    assert seen == [], "阻断级诊断的用例不应打开浏览器执行"
    assert out["status"] == "COMPLETED", out
    assert summary["needs_input"] == 1
    assert summary["cases"][0]["verdict"] == "DEFERRED"
    assert any(item["code"] == "LOST_LITERAL"
               for item in summary["cases"][0]["compiled_issues"])
    assert "LOST_LITERAL" in summary["results"][0]["error"]


def test_allow_unresolved_bypasses_gate_explicitly():
    case, issues = compile_case(
        raw(case_id="TC-LOST", steps_text="访问 /orders\n点击订单 ORD-1003"),
        "https://x.test")
    assert "LOST_LITERAL" in _codes(issues), issues

    out, summary, seen = _run([case], allow_unresolved=True)
    assert len(seen) == 1, "显式 --allow-unresolved 时应按原计划执行"
    assert summary["needs_input"] == 0


def test_clean_compiled_case_still_runs():
    case, issues = compile_case(
        raw(case_id="TC-OK", steps_text="访问 /orders\n点击“ORD-1003”"),
        "https://x.test")
    assert "LOST_LITERAL" not in _codes(issues), issues
    out, summary, seen = _run([case])
    assert len(seen) == 1
    assert summary["needs_input"] == 0
