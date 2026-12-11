"""run_pipeline 接入运行预算:超线即停,并在 results 里保留已完成部分。"""
import os
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.interfaces import CaseResult, Verdict  # noqa: E402
from core.pipeline_runner import run_pipeline  # noqa: E402
from core.run_budget import RunBudget  # noqa: E402


def _specs(n=4):
    return [SimpleNamespace(case_id=f"B{i}", mode="reconcile") for i in range(n)]


def test_budget_stops_after_failure_limit():
    budget = RunBudget(max_failures=2)
    with tempfile.TemporaryDirectory() as directory:
        out = run_pipeline(_specs(), lambda s: CaseResult(s.case_id, Verdict.FAIL),
                           directory, pilot_size=0, budget=budget)
    assert out.stopped and "run budget exceeded" in out.reason
    assert budget.failures == 2 and len(out.results) == 2


def test_budget_without_limits_runs_everything():
    budget = RunBudget()
    with tempfile.TemporaryDirectory() as directory:
        out = run_pipeline(_specs(), lambda s: CaseResult(s.case_id, Verdict.PASS),
                           directory, pilot_size=0, budget=budget)
    assert not out.stopped and budget.cases == 4 and budget.failures == 0


def test_budget_counts_env_errors_separately():
    budget = RunBudget(max_env_errors=1, max_failures=100)
    with tempfile.TemporaryDirectory() as directory:
        out = run_pipeline(_specs(), lambda s: CaseResult(s.case_id, Verdict.ENV_ERROR),
                           directory, pilot_size=0, env_error_limit=99, budget=budget)
    assert out.stopped and "环境错误" in out.reason
    assert budget.env_errors == 1
