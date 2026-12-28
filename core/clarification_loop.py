"""Phase 1 二.1 clarification_loop:歧义检测 → 结构化疑问 → 导出 → 回填 → 状态机 → 知识闭环 → 审计。

流程:
  1. detect_ambiguities(model):规则库识别 6 类歧义(缺主体/条件/边界/优先级/异常路径/数据来源),
     每条带 requirement_id + source_quote + severity(blocking/info);
  2. ClarificationLoop.add_questions / add_llm_questions / detect_with_llm:生成 CLR-xxx
     结构化疑问并落盘 clarifications.json;
  3. export_markdown / export_xlsx / export_feishu:导出疑问清单;
  4. answer(open→answered,记录回答人/时间/证据引用) → accept(answered→accepted,同时
     审批 core.knowledge 中的待审知识);
  5. blocking_open() 未清空时阻断 case-review/compile;info 级进 summary 汇总;
  6. 每次状态变更写 clarification_audit.jsonl 审计链。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

from core import llm_requirement as lr
from core.knowledge import KnowledgeBase
from core.observability import observe_swallowed
from core.requirement_model import normalize_ws

SCHEMA_VERSION = 1
PROMPT_VERSION = "clarification:v1"
STORE_NAME = "clarifications.json"
AUDIT_NAME = "clarification_audit.jsonl"

CATEGORIES = ("missing_subject", "missing_condition", "missing_boundary",
              "missing_priority", "missing_exception", "missing_data_source")
BLOCKING_CATEGORIES = ("missing_subject", "missing_boundary", "missing_data_source")
SEVERITIES = ("blocking", "info")
STATUSES = ("open", "answered", "accepted", "rejected")

_CATEGORY_LABEL = {
    "missing_subject": "缺主体",
    "missing_condition": "缺条件",
    "missing_boundary": "缺边界",
    "missing_priority": "缺优先级",
    "missing_exception": "缺异常路径",
    "missing_data_source": "缺数据来源",
}
_CATEGORY_QUESTION = {
    "missing_subject": "条目缺少执行主体或角色，请明确由谁执行/查看：{text}",
    "missing_condition": "条目缺少触发条件，请明确在什么条件下生效：{text}",
    "missing_boundary": "条目缺少数量/长度/范围等边界，请明确上下限或取值集合：{text}",
    "missing_priority": "条目缺少优先级或冲突时的取舍规则，请明确：{text}",
    "missing_exception": "条目缺少异常路径（失败/超时/无权限/无数据时如何处理），请明确：{text}",
    "missing_data_source": "条目缺少数据来源或落库位置，请明确来自哪张表/接口：{text}",
}

_ROLE_HINT = re.compile(
    r"角色|作为|用户|管理员|审核员|复核员|操作员|系统|销售员|客服|财务")
_CONDITION_HINT = re.compile(r"若|如果|当|时|后|仅|除非|条件|则|才")
_COMPARE_HINT = re.compile(
    r"超过|大于|小于|不少于|不超过|至少|至多|达到|多于|少于|不低于|不高于|>=|<=|≥|≤|>|<")
_DIGIT = re.compile(r"\d")
_VAGUE_QUANTITY = re.compile(r"多个|若干|部分|批量|之类|大约|左右|较多|较少")
_EXCEPTION_HINT = re.compile(r"失败|异常|错误|超时|回滚|重试|校验|拒绝|不允许|不能|禁止|报错|提示")
_WRITE_HINT = re.compile(
    r"新增|创建|提交|保存|修改|删除|审批|转办|退回|关闭|撤回|下单|发起|支付|退款|暂存|"
    r"导入|编辑|复制|作废|取消|变更|流转")
_DATA_SOURCE_HINT = re.compile(r"表|数据库|接口|字段|来源|页面|列表|缓存|日志|第三方|库表")
_AUTO_HINT = re.compile(r"自动|定时|异步|同步|批量|实时|回写")
_BOUNDARY_KEYS = ("min", "max", "values", "max_length", "min_length", "enum")
_PRIORITIES = ("P0", "P1", "P2", "P3")

LLM_REQUIRED_FIELDS = ("text", "category", "source_quote")
LLM_ALLOWED_FIELDS = ("text", "category", "source_quote", "requirement_id")

SYSTEM_PROMPT = (
    "你是测试澄清助手。阅读给定材料，找出会阻塞测试设计或导致预期不明确的歧义点。"
    "只输出 JSON 数组；每个元素字段固定为 text、category、source_quote，可选 requirement_id。"
    "category 只能是 missing_subject、missing_condition、missing_boundary、"
    "missing_priority、missing_exception、missing_data_source 之一。"
    "source_quote 必须逐字摘自材料原文；不得编造材料之外的信息；每条疑问只针对一个歧义点。"
)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _truncate(text: Any, limit: int = 120) -> str:
    value = str(text or "").strip()
    return value if len(value) <= limit else value[:limit - 1] + "…"


def _iter_items(source: Any) -> list[dict[str, Any]]:
    raw = source.get("items") if isinstance(source, dict) else source
    return [item for item in (raw or []) if isinstance(item, dict)]


def _first_constraint(item: dict[str, Any]) -> dict[str, Any]:
    constraints = item.get("constraints") or []
    return constraints[0] if constraints and isinstance(constraints[0], dict) else {}


def _question_text(category: str, item: dict[str, Any]) -> str:
    return _CATEGORY_QUESTION[category].format(text=_truncate(item.get("text")))


def detect_ambiguities(source: Any, *, module: str = "") -> list[dict[str, Any]]:
    """规则库歧义检测:返回带 requirement_id / source_quote / severity 的候选疑问。"""
    out: list[dict[str, Any]] = []
    for item in _iter_items(source):
        if str(item.get("status") or "") == "rejected":
            continue  # 已驳回的非业务条目不再产出疑问
        req_id = str(item.get("id") or "")
        kind = str(item.get("kind") or "")
        text = str(item.get("text") or "").strip()
        if not req_id or not text:
            continue
        constraint = _first_constraint(item)
        ctype = str(constraint.get("type") or "")
        resolved_module = module or str(item.get("module") or "")
        categories: list[str] = []
        # 1) 缺主体:规则/动作没有角色字段,文本里也无角色线索
        if kind in ("rule", "action") and not str(item.get("role") or "").strip() \
                and not _ROLE_HINT.search(text):
            categories.append("missing_subject")
        # 2) 缺边界:有比较/模糊量词但无数字与显式上下限;数值字段无 min/max
        has_bound = any(constraint.get(key) is not None for key in _BOUNDARY_KEYS)
        if kind in ("rule", "field_constraint") and not has_bound:
            if _COMPARE_HINT.search(text) and not _DIGIT.search(text):
                categories.append("missing_boundary")
            elif kind == "rule" and _VAGUE_QUANTITY.search(text) and not _DIGIT.search(text):
                categories.append("missing_boundary")
            elif kind == "field_constraint" and ctype in ("number", "integer"):
                categories.append("missing_boundary")
        # 3) 缺数据来源:无落点的状态迁移;自动/同步类规则未说明来源
        if kind == "state_machine" and ctype == "transition":
            if not (item.get("entities") or constraint.get("table") or constraint.get("field")):
                categories.append("missing_data_source")
        if kind in ("rule", "action") and _AUTO_HINT.search(text) \
                and not _DATA_SOURCE_HINT.search(text):
            categories.append("missing_data_source")
        # 4) 缺条件(info):规则未写明触发条件
        if kind == "rule" and not _CONDITION_HINT.search(text):
            categories.append("missing_condition")
        # 5) 缺优先级(info):未给出 P0-P3
        if str(item.get("priority") or "").strip().upper() not in _PRIORITIES:
            categories.append("missing_priority")
        # 6) 缺异常路径(info):写动作规则未说明失败/异常处理
        if kind in ("rule", "action") and _WRITE_HINT.search(text) \
                and not _EXCEPTION_HINT.search(text):
            categories.append("missing_exception")
        span = item.get("span") if isinstance(item.get("span"), dict) else {}
        for category in categories:
            out.append({
                "requirement_id": req_id,
                "category": category,
                "severity": "blocking" if category in BLOCKING_CATEGORIES else "info",
                "text": _question_text(category, item),
                "source_quote": str(item.get("source_quote") or ""),
                "source_line": int(span.get("line") or 1),
                "module": resolved_module,
                "origin": "rule",
                "confidence": 1.0,
            })
    return out


def _make_question(qid: str, *, requirement_id: str, category: str, text: str,
                   source_quote: str, source_line: int = 1, module: str = "",
                   origin: str = "rule", confidence: float = 1.0,
                   ts: str | None = None) -> dict[str, Any]:
    return {
        "id": qid,
        "kind": "question",
        "requirement_id": str(requirement_id or ""),
        "category": category,
        "severity": "blocking" if category in BLOCKING_CATEGORIES else "info",
        "status": "open",
        "text": str(text or "").strip(),
        "source_quote": str(source_quote or ""),
        "source_line": int(source_line or 1),
        "module": module,
        "origin": origin,
        "confidence": float(confidence),
        "answer": "",
        "answered_by": "",
        "answered_at": "",
        "evidence": "",
        "accepted_by": "",
        "accepted_at": "",
        "rejected_by": "",
        "rejected_at": "",
        "rejection_reason": "",
        "rejection_evidence": "",
        "note": "",
        "knowledge_id": "",
        "history": [{"ts": ts or _now(), "action": "open", "by": origin}],
    }


def _dedupe_key(question: dict[str, Any]) -> tuple[str, str, str]:
    return (str(question.get("requirement_id") or ""), str(question.get("category") or ""),
            normalize_ws(question.get("text") or ""))


def validate_llm_candidate(candidate: Any) -> list[str]:
    """G1 严格 schema:缺字段/多余字段/非法枚举一律拒绝。"""
    if not isinstance(candidate, dict):
        return ["candidate must be an object"]
    errors: list[str] = []
    for field in LLM_REQUIRED_FIELDS:
        if field not in candidate:
            errors.append(f"missing field: {field}")
    for field in candidate:
        if field not in LLM_ALLOWED_FIELDS:
            errors.append(f"unexpected field: {field}")
    if "text" in candidate and (not isinstance(candidate["text"], str)
                                or not candidate["text"].strip()):
        errors.append("text must be a non-empty string")
    if "category" in candidate and candidate["category"] not in CATEGORIES:
        errors.append(f"invalid category: {candidate['category']!r}")
    if "source_quote" in candidate and (not isinstance(candidate["source_quote"], str)
                                        or not candidate["source_quote"].strip()):
        errors.append("source_quote must be a non-empty string")
    if "requirement_id" in candidate and not isinstance(candidate["requirement_id"], str):
        errors.append("requirement_id must be a string")
    return errors


def ingest_llm_candidates(candidates: list[Any], source_text: Any, *, module: str = "",
                          existing: list[dict[str, Any]] | None = None,
                          start_index: int = 1, ts: str | None = None) -> dict[str, Any]:
    """G1/G2/G3:LLM 候选逐条校验 schema + source_quote 精确子串 + 去重,通过者一律 open 待人工处理。"""
    from core.requirement_model import locate_quote

    source = str(source_text or "")
    seen = {_dedupe_key(q) for q in (existing or []) if isinstance(q, dict)}
    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    next_index = int(start_index)
    for index, candidate in enumerate(candidates or []):
        errors = validate_llm_candidate(candidate)
        if errors:
            rejected.append({"index": index, "code": "SCHEMA_INVALID", "errors": errors,
                             "candidate": candidate})
            continue
        located = locate_quote(source, candidate["source_quote"])
        if located is None:
            rejected.append({"index": index, "code": "QUOTE_NOT_FOUND",
                             "errors": ["source_quote 不是源文档的精确子串"],
                             "candidate": candidate})
            continue
        question = _make_question(
            f"CLR-{next_index:03d}",
            requirement_id=str(candidate.get("requirement_id") or ""),
            category=str(candidate["category"]),
            text=str(candidate["text"]).strip(),
            source_quote=str(candidate["source_quote"]),
            source_line=int(located.get("line") or 1),
            module=module, origin="llm", confidence=0.7, ts=ts)
        key = _dedupe_key(question)
        if key in seen:
            rejected.append({"index": index, "code": "DUPLICATE",
                             "errors": ["相同疑问已存在"], "candidate": candidate})
            continue
        seen.add(key)
        accepted.append(question)
        next_index += 1
    return {"accepted": accepted, "rejected": rejected}


def build_clarification_prompt(source_text: Any, *, module: str = "",
                               max_chars: int = 20000) -> list[dict[str, str]]:
    """G8 脱敏 + 截断,构造受限 LLM 澄清提示词。"""
    redacted = lr.redact_text(str(source_text or ""))
    truncated = len(redacted) > max_chars
    body = redacted[:max_chars] + ("\n…(truncated)" if truncated else "")
    user_payload = json.dumps({
        "module": module,
        "source_text": body,
        "truncated": truncated,
        "allowed_categories": list(CATEGORIES),
        "required_fields": list(LLM_REQUIRED_FIELDS),
        "optional_fields": ["requirement_id"],
    }, ensure_ascii=False, sort_keys=True)
    return [{"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_payload}]


def _sha256(text: Any) -> str:
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()


class ClarificationLoop:
    """疑问清单持久化 + 状态机(open→answered→accepted)+ 知识闭环 + 审计。"""

    def __init__(self, root: str | Path, *, knowledge_root: str | Path | None = None,
                 audit_path: str | Path | None = None):
        self.root = Path(root)
        self.store_path = self.root / STORE_NAME
        self.audit_path = Path(audit_path) if audit_path else self.root / AUDIT_NAME
        self.knowledge_root = Path(knowledge_root) if knowledge_root else self.root
        self.items: list[dict[str, Any]] = []

    # ── 持久化 ─────────────────────────────────────────────────────────
    def load(self) -> "ClarificationLoop":
        if not self.store_path.is_file():
            self.items = []
            return self
        try:
            data = json.loads(self.store_path.read_text(encoding="utf-8"))
        except (ValueError, OSError) as exc:
            observe_swallowed("clarification_loop.load", exc)
            self.items = []
            return self
        raw = data.get("items") if isinstance(data, dict) else data
        self.items = [item for item in (raw or [])
                      if isinstance(item, dict) and item.get("id")]
        return self

    def save(self) -> Path:
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"schema_version": SCHEMA_VERSION, "total": len(self.items),
                   "items": self.items}
        self.store_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return self.store_path

    def get(self, item_id: str) -> dict[str, Any] | None:
        for item in self.items:
            if item.get("id") == item_id:
                return item
        return None

    def _require(self, item_id: str) -> dict[str, Any]:
        item = self.get(item_id)
        if item is None:
            raise KeyError(item_id)
        return item

    # ── 审计 ───────────────────────────────────────────────────────────
    def _audit(self, action: str, item: dict[str, Any], *, status_from: str,
               status_to: str, by: str, note: str = "", evidence: str = "",
               ts: str | None = None) -> dict[str, Any]:
        record = {
            "ts": ts or _now(), "action": action,
            "clarification_id": item.get("id", ""),
            "requirement_id": item.get("requirement_id", ""),
            "category": item.get("category", ""),
            "severity": item.get("severity", ""),
            "status_from": status_from, "status_to": status_to,
            "by": str(by or ""), "note": str(note or ""),
            "evidence": str(evidence or ""),
            "knowledge_id": item.get("knowledge_id", ""),
        }
        try:
            self.audit_path.parent.mkdir(parents=True, exist_ok=True)
            with self.audit_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError as exc:
            observe_swallowed("clarification_loop.audit", exc)
        return record

    def audit_entries(self) -> list[dict[str, Any]]:
        if not self.audit_path.is_file():
            return []
        entries: list[dict[str, Any]] = []
        for line in self.audit_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                data = json.loads(line)
            except ValueError as exc:
                observe_swallowed("clarification_loop.audit_read", exc)
                continue
            if isinstance(data, dict):
                entries.append(data)
        return entries

    # ── 生成疑问 ───────────────────────────────────────────────────────
    def add_questions(self, source: Any, *, module: str = "",
                      ts: str | None = None) -> list[dict[str, Any]]:
        """从规则库检测结果新增疑问(按 requirement_id+category+text 去重)。"""
        seen = {_dedupe_key(q) for q in self.items}
        added: list[dict[str, Any]] = []
        next_index = len(self.items) + 1
        for question in detect_ambiguities(source, module=module):
            key = _dedupe_key(question)
            if key in seen:
                continue
            seen.add(key)
            item = _make_question(
                f"CLR-{next_index:03d}",
                requirement_id=question["requirement_id"],
                category=question["category"],
                text=question["text"],
                source_quote=question["source_quote"],
                source_line=question["source_line"],
                module=question["module"], origin="rule",
                confidence=question["confidence"], ts=ts)
            added.append(item)
            next_index += 1
        if added:
            self.items.extend(added)
            self.save()
        return added

    def add_llm_questions(self, candidates: list[Any], source_text: Any, *,
                          module: str = "", ts: str | None = None) -> dict[str, Any]:
        result = ingest_llm_candidates(candidates, source_text, module=module,
                                       existing=self.items,
                                       start_index=len(self.items) + 1, ts=ts)
        if result["accepted"]:
            self.items.extend(result["accepted"])
            self.save()
        return result

    def detect_with_llm(self, source_text: Any, *, llm: Any = None, config: Any = None,
                        env: dict | None = None, module: str = "",
                        audit_path: str | Path | None = None,
                        cache_dir: str | Path | None = None,
                        now: str | None = None) -> dict[str, Any]:
        """受限 LLM 候选入口:开关/预算/缓存/重试/审计沿用 llm_requirement 护栏。"""
        cfg = lr.resolve_config(config, env)
        source = str(source_text or "")
        audit_target = Path(audit_path) if audit_path else Path(cfg["audit"]["path"])
        cache_target = Path(cache_dir) if cache_dir else Path(cfg["cache_dir"])
        base: dict[str, Any] = {
            "enabled": False, "reason": "", "accepted": [], "rejected": [],
            "cache_hit": False, "attempts": 0, "model": cfg["model"],
            "audit_path": str(audit_target),
            "tokens": {"prompt": 0, "response": 0, "total": 0},
        }
        if not cfg["enabled"]:
            return {**base, "reason": "llm.enabled is false"}
        if not lr.feature_enabled(cfg, "clarification"):
            return {**base, "reason": "feature clarification disabled"}
        if llm is None and not cfg["configured"]:
            return {**base, "reason": "llm not configured(需要 base_url 与 model)"}
        messages = build_clarification_prompt(source, module=module)
        call = lr.guarded_call(messages, cfg=cfg, llm=llm, env=env,
                               cache_dir=cache_target, purpose="clarification")
        input_hash = _sha256(source)
        ts = now or _now()
        if not call["ok"]:
            record = {
                "ts": ts, "purpose": "clarification", "feature": "clarification",
                "schema_version": SCHEMA_VERSION, "input_hash": input_hash,
                "prompt_hash": call["prompt_hash"], "output_hash": "", "response_hash": "",
                "model": cfg["model"] if cfg["audit"].get("store_model_name", True) else "",
                "version": PROMPT_VERSION, "temperature": cfg["temperature"],
                "cache_hit": False, "attempts": call["attempts"], "accepted": 0,
                "rejected": 0, "rejected_codes": [], "accepted_ids": [], "reviewer": None,
                "error": call["reason"], "tokens": call["tokens"],
            }
            lr.append_audit(audit_target, record)
            return {**base, "enabled": True, "reason": call["reason"],
                    "attempts": call["attempts"], "tokens": call["tokens"],
                    "audit_record": record}
        response_text = call["response"]
        candidates = lr.parse_candidates(response_text)
        result = self.add_llm_questions(candidates, source, module=module, ts=ts)
        record = {
            "ts": ts, "purpose": "clarification", "feature": "clarification",
            "schema_version": SCHEMA_VERSION, "input_hash": input_hash,
            "prompt_hash": call["prompt_hash"], "output_hash": _sha256(response_text),
            "response_hash": _sha256(response_text),
            "model": cfg["model"] if cfg["audit"].get("store_model_name", True) else "",
            "version": PROMPT_VERSION, "temperature": cfg["temperature"],
            "cache_hit": call["cache_hit"], "attempts": call["attempts"],
            "accepted": len(result["accepted"]), "rejected": len(result["rejected"]),
            "rejected_codes": [entry["code"] for entry in result["rejected"]],
            "accepted_ids": [q["id"] for q in result["accepted"]],
            "reviewer": None, "tokens": call["tokens"],
        }
        lr.append_audit(audit_target, record)
        return {**base, "enabled": True, "reason": "",
                "accepted": result["accepted"], "rejected": result["rejected"],
                "cache_hit": call["cache_hit"], "attempts": call["attempts"],
                "tokens": call["tokens"], "audit_record": record}

    # ── 状态机 ─────────────────────────────────────────────────────────
    def answer(self, item_id: str, answer: str, *, answered_by: str,
               evidence: str = "", now: str | None = None) -> dict[str, Any]:
        """open → answered:记录回答人/时间/证据引用,并沉淀为待审知识。"""
        item = self._require(item_id)
        if item.get("status") != "open":
            raise ValueError(f"仅 open 状态可回答,当前状态: {item.get('status')!r}")
        text = str(answer or "").strip()
        who = str(answered_by or "").strip()
        if not text:
            raise ValueError("回答内容不能为空")
        if not who:
            raise ValueError("回答人不能为空")
        ts = now or _now()
        kb = KnowledgeBase(self.knowledge_root)
        record = kb.record_answer(
            question=item["text"], answer=text,
            scope={"module": str(item.get("module") or "default")},
            source={"clarification_id": item["id"], "answered_by": who,
                    "evidence": str(evidence or ""),
                    "source_quote": str(item.get("source_quote") or "")})
        item.update({
            "status": "answered", "answer": text, "answered_by": who,
            "answered_at": ts, "evidence": str(evidence or ""),
            "knowledge_id": str(record.get("knowledge_id") or ""),
        })
        item.setdefault("history", []).append(
            {"ts": ts, "action": "answered", "by": who, "note": str(evidence or "")})
        self._audit("answered", item, status_from="open", status_to="answered",
                    by=who, evidence=str(evidence or ""), ts=ts)
        self.save()
        return item

    def accept(self, item_id: str, *, accepted_by: str, note: str = "",
               evidence: str = "", now: str | None = None) -> dict[str, Any]:
        """answered → accepted:人工接受口径,并审批知识记录进入可用状态。"""
        item = self._require(item_id)
        if item.get("status") != "answered":
            raise ValueError(f"仅 answered 状态可接受,当前状态: {item.get('status')!r}")
        who = str(accepted_by or "").strip()
        if not who:
            raise ValueError("接受人不能为空")
        ts = now or _now()
        kb = KnowledgeBase(self.knowledge_root)
        kb.load()
        knowledge_id = str(item.get("knowledge_id") or "")
        if not knowledge_id or kb.get(knowledge_id) is None:
            record = kb.record_answer(
                question=item["text"], answer=str(item.get("answer") or ""),
                scope={"module": str(item.get("module") or "default")},
                source={"clarification_id": item["id"],
                        "answered_by": str(item.get("answered_by") or ""),
                        "evidence": str(item.get("evidence") or ""),
                        "source_quote": str(item.get("source_quote") or "")})
            knowledge_id = str(record.get("knowledge_id") or "")
        if knowledge_id:
            kb.approve(knowledge_id, approver=who)
        item.update({
            "status": "accepted", "accepted_by": who, "accepted_at": ts,
            "note": str(note or ""), "knowledge_id": knowledge_id,
        })
        item.setdefault("history", []).append(
            {"ts": ts, "action": "accepted", "by": who, "note": str(note or "")})
        self._audit("accepted", item, status_from="answered", status_to="accepted",
                    by=who, note=str(note or ""), evidence=str(evidence or ""), ts=ts)
        self.save()
        return item

    def reject(self, item_id: str, *, rejected_by: str, reason: str,
               evidence: str = "", now: str | None = None) -> dict[str, Any]:
        """open/answered → rejected:人工驳回非业务或不再成立的疑问(终态)。

        记录驳回人/时间/理由/证据并写审计;若该疑问已沉淀待审知识则标记 stale,
        不再进入可用知识;accepted 与 rejected 均不可再驳回。
        """
        item = self._require(item_id)
        previous = item.get("status")
        if previous not in ("open", "answered"):
            raise ValueError(f"仅 open/answered 状态可驳回,当前状态: {previous!r}")
        who = str(rejected_by or "").strip()
        why = str(reason or "").strip()
        if not who:
            raise ValueError("驳回人不能为空")
        if not why:
            raise ValueError("驳回理由不能为空")
        ts = now or _now()
        knowledge_id = str(item.get("knowledge_id") or "")
        if knowledge_id:
            kb = KnowledgeBase(self.knowledge_root)
            kb.load()
            if kb.get(knowledge_id) is not None:
                try:
                    kb.mark_stale(knowledge_id, reason=f"clarification rejected: {why}")
                except KeyError as exc:
                    observe_swallowed("clarification_loop.reject_stale", exc)
        item.update({
            "status": "rejected", "rejected_by": who, "rejected_at": ts,
            "rejection_reason": why, "rejection_evidence": str(evidence or ""),
        })
        item.setdefault("history", []).append(
            {"ts": ts, "action": "rejected", "by": who, "note": why})
        self._audit("rejected", item, status_from=str(previous or "open"),
                    status_to="rejected", by=who, note=why, evidence=str(evidence or ""),
                    ts=ts)
        self.save()
        return item

    # ── 门禁与汇总 ─────────────────────────────────────────────────────
    def blocking_open(self) -> list[dict[str, Any]]:
        return [item for item in self.items
                if item.get("severity") == "blocking" and item.get("status") == "open"]

    def blocking_reasons(self) -> list[str]:
        return [f"{item['id']}: {item.get('text', '')}" for item in self.blocking_open()]

    def block_reason(self) -> str:
        blocking = self.blocking_open()
        if not blocking:
            return ""
        return "存在未关闭的阻断性疑问: " + "; ".join(self.blocking_reasons())

    def summary(self) -> dict[str, Any]:
        by_status: dict[str, int] = {}
        by_category: dict[str, int] = {}
        for item in self.items:
            by_status[item.get("status", "open")] = by_status.get(item.get("status", "open"), 0) + 1
            by_category[item.get("category", "")] = by_category.get(item.get("category", ""), 0) + 1
        info = [{"id": item["id"], "requirement_id": item.get("requirement_id", ""),
                 "category": item.get("category", ""), "severity": "info",
                 "text": item.get("text", ""),
                 "source_quote": item.get("source_quote", "")}
                for item in self.items
                if item.get("severity") == "info" and item.get("status") != "rejected"]
        blocking_total = sum(1 for item in self.items if item.get("severity") == "blocking"
                             and item.get("status") != "rejected")
        blocking_open = len(self.blocking_open())
        return {
            "schema_version": SCHEMA_VERSION,
            "total": len(self.items),
            "open": by_status.get("open", 0),
            "answered": by_status.get("answered", 0),
            "accepted": by_status.get("accepted", 0),
            "rejected": by_status.get("rejected", 0),
            "blocking_total": blocking_total,
            "blocking_open": blocking_open,
            "info_total": len(info),
            "by_status": by_status,
            "by_category": by_category,
            "info": info,
            "blocked": blocking_open > 0,
            "block_reason": self.block_reason(),
        }

    def to_clarification_items(self) -> list[dict[str, Any]]:
        """导出为 core.clarification_lists 兼容的 9 字段结构(供门禁/报告复用)。"""
        return [{
            "id": item["id"], "kind": "question", "text": item.get("text", ""),
            "severity": item.get("severity", "info"),
            "source_quote": item.get("source_quote", ""),
            "status": item.get("status", "open"),
            "answer": item.get("answer", ""),
            "answered_by": item.get("answered_by", ""),
            "answered_at": item.get("answered_at", ""),
        } for item in self.items]

    # ── 导出 ───────────────────────────────────────────────────────────
    def export_markdown(self, path: str | Path | None = None) -> str:
        lines = ["# 澄清疑问清单", ""]
        summary = self.summary()
        lines.append(f"- 总数: {summary['total']} | 未关闭阻断: {summary['blocking_open']} "
                     f"| 已答复: {summary['answered']} | 已接受: {summary['accepted']} "
                     f"| 已驳回: {summary['rejected']} | info: {summary['info_total']}")
        lines.append("")
        sections = [
            ("未关闭阻断性疑问", [i for i in self.items
                                if i.get("severity") == "blocking" and i.get("status") == "open"]),
            ("已答复待确认", [i for i in self.items if i.get("status") == "answered"]),
            ("已接受", [i for i in self.items if i.get("status") == "accepted"]),
            ("已驳回(非业务/无效条目)", [i for i in self.items if i.get("status") == "rejected"]),
            ("info 级疑问(不阻断)", [i for i in self.items
                                  if i.get("severity") == "info"
                                  and i.get("status") != "rejected"]),
        ]
        for title, entries in sections:
            lines.append(f"## {title} ({len(entries)})")
            lines.append("")
            for item in entries:
                lines.append(f"### {item['id']} [{item.get('severity')}] "
                             f"{_CATEGORY_LABEL.get(item.get('category', ''), item.get('category', ''))}")
                lines.append(f"- 条目: {item.get('requirement_id', '')}")
                lines.append(f"- 类别: {item.get('category', '')}")
                lines.append(f"- 状态: {item.get('status', '')}")
                lines.append(f"- 疑问: {item.get('text', '')}")
                if item.get("source_quote"):
                    lines.append(f"- 原文: {item['source_quote']}")
                if item.get("answer"):
                    lines.append(f"- 回答: {item['answer']} (回答人: {item.get('answered_by', '')}, "
                                 f"时间: {item.get('answered_at', '')})")
                if item.get("evidence"):
                    lines.append(f"- 证据: {item['evidence']}")
                if item.get("accepted_by"):
                    lines.append(f"- 接受人: {item['accepted_by']} ({item.get('accepted_at', '')})")
                if item.get("rejected_by"):
                    lines.append(f"- 驳回人: {item['rejected_by']} ({item.get('rejected_at', '')})")
                if item.get("rejection_reason"):
                    lines.append(f"- 驳回理由: {item['rejection_reason']}")
                if item.get("rejection_evidence"):
                    lines.append(f"- 驳回证据: {item['rejection_evidence']}")
                lines.append("")
        content = "\n".join(lines).rstrip() + "\n"
        if path:
            target = Path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        return content

    XLSX_COLUMNS = ("id", "requirement_id", "category", "severity", "status", "text",
                    "source_quote", "answer", "answered_by", "answered_at", "evidence",
                    "accepted_by", "accepted_at", "rejected_by", "rejected_at",
                    "rejection_reason", "rejection_evidence", "knowledge_id")

    def export_xlsx(self, path: str | Path) -> Path:
        from openpyxl import Workbook

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "clarifications"
        sheet.append(list(self.XLSX_COLUMNS))
        for item in self.items:
            sheet.append([str(item.get(column, "") or "") for column in self.XLSX_COLUMNS])
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        workbook.save(target)
        return target

    def export_feishu(self, path: str | Path | None = None) -> dict[str, Any]:
        """飞书多维表格可导入的记录载荷(仓库无飞书 SDK,产出 JSON 供导入/机器人投递)。"""
        payload = {
            "platform": "feishu",
            "format": "bitable_records",
            "note": "可导入飞书多维表格或经飞书机器人投递;字段与 clarification 清单一致",
            "schema_version": SCHEMA_VERSION,
            "fields": list(self.XLSX_COLUMNS),
            "records": [{"fields": {column: str(item.get(column, "") or "")
                                    for column in self.XLSX_COLUMNS}}
                        for item in self.items],
        }
        if path:
            target = Path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                              encoding="utf-8")
        return payload
