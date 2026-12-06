"""
执行器 —— 一条用例的生命周期编排。控制流写死,不让 AI 驱动。

一条用例从准备到清理的固定 10 步工作流。AI 只在选择器失效自愈时被适配器内部调用。
"""
from __future__ import annotations

import json
import threading
import time
import traceback
from pathlib import Path

from .interfaces import Adapter, CaseResult, TestCase, Verdict
from .knowledge import KnowledgeBase
from .marker import make_marker
from .snapshot import SnapshotGuard
from .verifier import Verifier
from .cleaner import Cleaner
from .reporter import Reporter
from .failure_class import classify_verdict, classify_exception
from .observability import bind_context, reset_context, get_logger
from .run_events import append_event

_ERROR_LOCK = threading.Lock()


class Executor:
    def __init__(
        self,
        kb: KnowledgeBase,
        adapter: Adapter,
        guard: SnapshotGuard,
        verifier: Verifier,
        cleaner: Cleaner,
        reporter: Reporter,
    ):
        self.kb = kb
        self.adapter = adapter
        self.guard = guard
        self.verifier = verifier
        self.cleaner = cleaner
        self.reporter = reporter

    def run_case(self, case: TestCase) -> CaseResult:
        # run_id / case_id 进入上下文,后续任何日志行都自带归属,便于跨线程排障。
        token = bind_context(case_id=case.case_id,
                             run_id=getattr(self.reporter, "run_id", None))
        try:
            return self._run_case(case)
        finally:
            reset_context(token)

    def _record_error(self, case: TestCase, exc: BaseException) -> None:
        """异常原文 + traceback 落盘,报告只留摘要,排障时能追到具体栈。"""
        run_dir = getattr(self.reporter, "run_dir", None)
        failure = classify_exception(exc)
        get_logger("executor").warning("case %s raised %s", case.case_id, type(exc).__name__,
                                       exc_info=exc, structured={"failure_class": failure.value})
        if not run_dir:
            return
        payload = {
            "case_id": case.case_id,
            "type": type(exc).__name__,
            "message": str(exc),
            "failure_class": failure.value,
            "traceback": traceback.format_exc(),
        }
        path = Path(run_dir) / "errors.json"
        try:
            with _ERROR_LOCK:
                existing = []
                if path.exists():
                    try:
                        existing = json.loads(path.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        existing = []
                if not isinstance(existing, list):
                    existing = [existing]
                existing.append(payload)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            get_logger("executor").debug("failed to write errors.json", exc_info=True)

    def _run_case(self, case: TestCase) -> CaseResult:
        t0 = time.time()
        marker = make_marker(case.case_id)

        # 执行前:先扫上次没清掉的残留(清理失败兜底)
        # TODO: self.cleaner.retry_pending()

        self.cleaner.register(case, marker)       # 登记将造数据

        caught_exc: BaseException | None = None
        try:
            # 3. 前置哨兵快照(相关表清单 + max(id) + count)
            self.guard.snapshot_before(case.expected)

            # 1+4. 读知识库 + 按页面模型回放步骤(选择器失效才 AI 自愈)
            self.adapter.setup(case)
            action = self.adapter.perform(case, marker)

            # 6. 三重校验
            verdict, details = self.verifier.verify(case, marker, action)

            # 6c. diff 安全网:实际动的表须 ⊆ allowed_tables,标记外无意外变化
            diff_verdict, diff_details = self.guard.snapshot_after(case.expected, marker)
            if diff_verdict is Verdict.ABORTED:
                verdict, details = Verdict.ABORTED, diff_details
            elif diff_verdict is Verdict.FAIL and verdict is Verdict.PASS:
                verdict, details = Verdict.FAIL, diff_details

        except Exception as e:  # noqa: BLE001  骨架:先兜住,按异常类型细分 failure_class
            caught_exc = e
            verdict, details = Verdict.ENV_ERROR, [f"执行异常: {e}"]
            self._record_error(case, e)

        finally:
            self.adapter.teardown()

        # 8. 清理(失败也清);清不掉标记 pending,不中断
        cleanup_ok = self.cleaner.cleanup(marker)

        # 9. 回写知识库(新发现映射/规则,标记待审) —— TODO
        # self.kb.write_back_pending(...)

        failure = classify_verdict(verdict.value, cleanup_ok=cleanup_ok, exc=caught_exc)
        result = CaseResult(
            case_id=case.case_id,
            verdict=verdict,
            details=details,
            cleanup_ok=cleanup_ok,
            duration_s=round(time.time() - t0, 2),
            failure_class=failure.value if failure else "",
        )
        event_dir = getattr(self.reporter, "run_dir", None)
        if event_dir:
            append_event(event_dir, run_id=str(getattr(self.reporter, "run_id", case.case_id)),
                         case_id=case.case_id,
                         state="succeeded" if verdict is Verdict.PASS else "failed",
                         failure_class=result.failure_class, detail="; ".join(details))
        knowledge_ids = list((getattr(case, "raw", {}) or {}).get("knowledge_dependencies") or [])
        if knowledge_ids:
            self.kb.capture_run_feedback(
                [item.get("knowledge_id") for item in knowledge_ids if item.get("knowledge_id")],
                ok=verdict is Verdict.PASS,
                run_id=case.case_id,
            )
        if verdict is not Verdict.PASS:
            self.kb.learn_failure(case_id=case.case_id, category=verdict.value,
                                  details=details, scope={"feature": getattr(case, "feature", "")},
                                  run_id=case.case_id)
        self.reporter.add(result)
        return result
