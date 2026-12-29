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
from .knowledge import KnowledgeBase, question_fingerprint
from .marker import make_marker
from .snapshot import SnapshotGuard
from .verifier import Verifier
from .cleaner import Cleaner
from .reporter import Reporter
from .failure_class import FailureClass, classify_verdict, classify_exception
from .heal_evidence import evaluate_heal
from .observability import bind_context, reset_context, get_logger, observe_swallowed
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

    def _heal_events(self) -> list[dict]:
        """适配器在 perform 期间记下的自愈事件(无则空列表)。"""
        raw = getattr(self.adapter, "heal_events", None)
        if not isinstance(raw, (list, tuple)):
            return []
        return [item for item in raw if isinstance(item, dict)]

    def _write_back_heal_events(self, case: TestCase, heal_events: list[dict]) -> None:
        """自愈写回:每个自愈事件写成一条待审知识(binding_patch 草稿,不直接激活)。"""
        if not heal_events:
            return
        feature = str(getattr(case, "feature", "") or "")
        for event in heal_events:
            old = str(event.get("from") or "")
            new = str(event.get("to") or "")
            asset = str(event.get("asset") or event.get("step") or "")
            change = str(event.get("change") or ("selector_replace" if old and new else "strategy_fallback"))
            confidence = float(event.get("confidence") or 0.0)
            strategy = str(event.get("strategy") or "")
            digest = question_fingerprint(case.case_id, asset, change, old, new)
            try:
                self.kb.write_back_pending(feature, {
                    "knowledge_id": f"K-HB-{digest}",
                    "type": "binding_patch",
                    "storage_kind": "decisions",
                    "scope": {"feature": feature, "case_id": case.case_id},
                    "statement": {
                        "asset": asset, "change": change, "from": old, "to": new,
                        "strategy": strategy, "confidence": round(confidence, 4),
                        "status": "draft", "evidence": event.get("evidence"),
                        "behavior_changed": bool(event.get("behavior_changed")),
                    },
                    "source": {"type": "auto_discovered", "case_id": case.case_id},
                    "governance": {"approval_status": "pending", "mandatory": False,
                                   "confidence": round(confidence, 4), "patch_status": "draft"},
                })
            except Exception as exc:  # noqa: BLE001  回写失败不影响本次判定
                observe_swallowed("executor.write_back_heal_events", exc)

    def _run_case(self, case: TestCase) -> CaseResult:
        t0 = time.time()
        marker = make_marker(case.case_id)

        # 执行前:先扫上次没清掉的残留(清理失败兜底),清不掉的只告警不中断
        try:
            pending = self.cleaner.retry_pending()
            if pending:
                get_logger("executor").warning("cleanup retry still pending: %s", pending)
        except Exception as exc:  # noqa: BLE001  登记册读不了不阻塞本次用例
            observe_swallowed("executor.retry_pending", exc)

        self.cleaner.register(case, marker)       # 登记将造数据

        caught_exc: BaseException | None = None
        heal_events: list[dict] = []
        try:
            # 3. 前置哨兵快照(相关表清单 + max(id) + count)
            self.guard.snapshot_before(case.expected)

            # 1+4. 读知识库 + 按页面模型回放步骤(选择器失效才 AI 自愈)
            self.adapter.setup(case)
            action = self.adapter.perform(case, marker)
            heal_events = self._heal_events()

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

        # 6d. 自愈证据判定:自愈成功但行为变化/无证据 → HEALED_SUSPECT,不判 PASS
        heal = evaluate_heal(heal_events, verdict=verdict, details=details)
        verdict, details = heal["verdict"], heal["details"]

        # 8. 清理(失败也清);清不掉标记 pending,不中断
        cleanup_ok = self.cleaner.cleanup(marker)

        # 9. 回写知识库(新发现映射/规则,标记待审):自愈事件 → binding_patch 草稿
        self._write_back_heal_events(case, heal_events)

        failure = classify_verdict(verdict.value, cleanup_ok=cleanup_ok, exc=caught_exc)
        if heal.get("suspected") and failure is not FailureClass.CLEANUP_FAILED:
            failure = FailureClass.HEALED_SUSPECT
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
