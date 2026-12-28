"""风险 / 假设 / 疑问三清单结构化(clarifications)。

增量 C 的核心数据层：
- 每条记录固定 9 个字段，kind ∈ {risk, assumption, question}，
  severity ∈ {blocking, info}，status ∈ {open, answered, accepted}；
- 生成规则把模糊词、缺角色、缺数据前提、缺前后状态、写操作无清理契约等
  落成显式条目，每条都带 source_quote；工具替用户做的默认决策落成显式
  assumption；无法从材料得到的事实落成 question + NEEDS_INPUT；
- ClarificationStore 按 case_id 以 YAML 落盘，按 id 合并、跨运行持久；
- blocking open question 是审批与执行的硬门禁(不可 accept / 不可编译 /
  套件规划不可执行)。
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Iterable

import yaml

KINDS = ("risk", "assumption", "question")
SEVERITIES = ("blocking", "info")
STATUSES = ("open", "answered", "accepted", "rejected")
FIELDS = ("id", "kind", "text", "severity", "source_quote", "status",
          "answer", "answered_by", "answered_at")

AMBIGUOUS_TERMS = ("正常显示", "成功", "正常", "正确", "尽快", "适当", "合理", "相关", "及时")

_WRITE_HINT = re.compile(r"新增|创建|提交|保存|修改|删除|审批|转办|退回|关闭|撤回|下单|发起|支付|退款")
_STATE_HINT = re.compile(r"状态|流转")
_STATE_DETAIL = re.compile(
    r"前置状态|初始状态|原状态|前状态|状态从|状态为|变为|后状态|成功后|操作后|后为|操作前")
_WAIT_HINT = re.compile(r"等待|轮询|超时")
_WAIT_TIME = re.compile(r"\d+\s*(?:ms|毫秒|s\b|秒|分钟|min)", re.I)
_TENANT_HINT = re.compile(r"租户|tenant", re.I)

_SCHEMA_VERSION = 1
_UNSAFE_FILENAME = re.compile(r"[^\w.\-一-鿿]+")


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def make_item(item_id: str, kind: str, text: str, *, severity: str = "info",
              source_quote: str = "", status: str = "open", answer: str = "",
              answered_by: str = "", answered_at: str = "") -> dict[str, Any]:
    """构造一条澄清清单记录并校验枚举值与必填文本。"""
    if kind not in KINDS:
        raise ValueError(f"非法 kind: {kind!r}，允许值: {KINDS}")
    if severity not in SEVERITIES:
        raise ValueError(f"非法 severity: {severity!r}，允许值: {SEVERITIES}")
    if status not in STATUSES:
        raise ValueError(f"非法 status: {status!r}，允许值: {STATUSES}")
    if not str(item_id or "").strip():
        raise ValueError("澄清项 id 不能为空")
    if not str(text or "").strip():
        raise ValueError("澄清项 text 不能为空")
    return {
        "id": str(item_id).strip(),
        "kind": kind,
        "text": str(text).strip(),
        "severity": severity,
        "source_quote": str(source_quote or "").strip(),
        "status": status,
        "answer": str(answer or ""),
        "answered_by": str(answered_by or ""),
        "answered_at": str(answered_at or ""),
    }


def normalize_item(raw: Any) -> dict[str, Any]:
    """把任意来源的条目收敛到固定 9 字段，非法枚举值直接报错。"""
    if not isinstance(raw, dict):
        raise ValueError("澄清项必须是对象")
    return make_item(
        raw.get("id", ""), raw.get("kind", ""), raw.get("text", ""),
        severity=raw.get("severity", "info") or "info",
        source_quote=raw.get("source_quote", ""),
        status=raw.get("status", "open") or "open",
        answer=raw.get("answer", ""),
        answered_by=raw.get("answered_by", ""),
        answered_at=raw.get("answered_at", ""),
    )


def extract_items(source: Any) -> list[dict[str, Any]]:
    """从用例 / 计划 / 列表中提取结构化清单，跳过没有 kind 的 legacy 澄清项。"""
    if source is None:
        return []
    if isinstance(source, (list, tuple)):
        candidates: list[Any] = list(source)
    elif isinstance(source, dict):
        candidates = []
        for key in ("clarification_list", "clarifications"):
            value = source.get(key)
            if isinstance(value, list):
                candidates.extend(value)
    else:
        candidates = list(getattr(source, "clarification_list", None) or [])
        extra = getattr(source, "clarifications", None)
        if isinstance(extra, list):
            candidates.extend(extra)
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in candidates:
        if not isinstance(raw, dict):
            continue
        if "kind" not in raw or raw.get("kind") not in KINDS:
            # legacy clarifications 只有 {id, question, examples}，不进入新清单
            continue
        item = normalize_item(raw)
        if item["id"] in seen:
            continue
        seen.add(item["id"])
        items.append(item)
    return items


def _merge_detail(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    merged = dict(old)
    for key in ("kind", "text", "severity", "source_quote"):
        if str(new.get(key) or "").strip():
            merged[key] = new[key]
    for key in ("status", "answer", "answered_by", "answered_at"):
        incoming = str(new.get(key) or "")
        if incoming and (incoming != "open" or old.get(key, "open") == "open"):
            merged[key] = new[key]
    return normalize_item(merged)


def merge_items(existing: Iterable[dict[str, Any]],
                incoming: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """按 id 合并清单：已有条目保留已 answered/accepted 的进度，新条目追加。"""
    merged: list[dict[str, Any]] = []
    index: dict[str, int] = {}
    for raw in existing or []:
        item = normalize_item(raw)
        if item["id"] in index:
            merged[index[item["id"]]] = _merge_detail(merged[index[item["id"]]], item)
        else:
            index[item["id"]] = len(merged)
            merged.append(item)
    for raw in incoming or []:
        item = normalize_item(raw)
        if item["id"] in index:
            pos = index[item["id"]]
            merged[pos] = _merge_detail(merged[pos], item)
        else:
            index[item["id"]] = len(merged)
            merged.append(item)
    return merged


def overlay_items(items: Iterable[dict[str, Any]],
                  stored: Iterable[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """把落盘的持久状态(回答/接受)叠加到用例内嵌清单上用于展示与门禁。"""
    return merge_items(stored or [], items or [])


def blocking_open_questions(items: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """未关闭且 severity=blocking 的 question 才会阻断；risk/assumption 不阻断。"""
    blocked = []
    for raw in items or []:
        if not isinstance(raw, dict):
            continue
        if "kind" not in raw or raw.get("kind") not in KINDS:
            continue
        item = normalize_item(raw)
        if item["kind"] == "question" and item["severity"] == "blocking" \
                and item["status"] == "open":
            blocked.append(item)
    return blocked


def assumptions_from_items(items: Iterable[dict[str, Any]]) -> list[str]:
    """plan / 报告展示用的假设列表：显式 assumption + 已答复/已接受的问题。"""
    out: list[str] = []
    for raw in items or []:
        if not isinstance(raw, dict):
            continue
        if "kind" not in raw or raw.get("kind") not in KINDS:
            continue
        item = normalize_item(raw)
        if item["kind"] == "assumption":
            out.append(item["text"])
        elif item["kind"] == "question" and item["status"] == "answered":
            suffix = " → 已答复"
            if item["answer"]:
                suffix += f": {item['answer']}"
            out.append(item["text"] + suffix)
        elif item["kind"] == "question" and item["status"] == "accepted":
            signer = item["answered_by"] or "未署名"
            suffix = f" → 已接受风险(署名: {signer})"
            if item["answer"]:
                suffix += f": {item['answer']}"
            out.append(item["text"] + suffix)
    return out


def executable_block_reason(items: Iterable[dict[str, Any]]) -> str:
    """存在 blocking open question 时返回明确的阻断原因，否则返回空串。"""
    blocking = blocking_open_questions(items)
    if not blocking:
        return ""
    detail = "；".join(f"{item['id']}: {item['text']}" for item in blocking)
    return (f"存在未回答的阻断性疑问(blocking open question): {detail}。"
            "请先用 --answer 回答，或 --accept-clarification 接受风险并留署名。")


# ── 生成规则 ────────────────────────────────────────────────────────────


def _raw_field(source: Any, *names: str) -> Any:
    if isinstance(source, dict):
        for name in names:
            if name in source and source[name] is not None:
                return source[name]
        return None
    for name in names:
        value = getattr(source, name, None)
        if value is not None:
            return value
    return None


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        parts = []
        for item in value:
            if isinstance(item, dict):
                parts.append(" ".join(str(v) for v in item.values() if v is not None))
            else:
                parts.append(str(item))
        return "\n".join(parts)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _has_value(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, dict):
        return any(_has_value(v) for v in value.values())
    if isinstance(value, (list, tuple, set)):
        return any(_has_value(v) for v in value)
    return True


def _line_with(sources: list[str], pattern: re.Pattern[str] | str) -> str:
    for source in sources:
        for line in str(source or "").splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            if isinstance(pattern, str):
                if pattern in stripped:
                    return stripped
            elif pattern.search(stripped):
                return stripped
    return ""


def generate_clarifications(case: Any = None, *, title: str | None = None,
                            steps_text: str | None = None,
                            expected_text: str | None = None,
                            role: str | None = None,
                            actors: Any = None,
                            preconditions: Any = None,
                            write_risk: bool | None = None,
                            cleanup: Any = None,
                            defaults: dict[str, Any] | None = None,
                            required_facts: Iterable[str] | None = None,
                            facts: dict[str, Any] | None = None,
                            open_questions: Iterable[str] | None = None,
                            case_id: str | None = None) -> list[dict[str, Any]]:
    """按 C2 规则生成三清单，顺序确定、每条都带非空 source_quote。"""
    source = case if case is not None else {}
    title_text = _as_text(title if title is not None else _raw_field(source, "title", "name"))
    steps_raw = steps_text if steps_text is not None else _raw_field(
        source, "steps_text", "steps")
    steps_value = _as_text(steps_raw)
    expected_raw = expected_text if expected_text is not None else _raw_field(
        source, "expected_text", "expected")
    expected_value = _as_text(expected_raw)
    role_value = role if role is not None else _raw_field(source, "role")
    role_text = str(role_value or "").strip()
    actors_value = actors if actors is not None else _raw_field(source, "actors", "actor")
    precondition_value = preconditions if preconditions is not None else _raw_field(
        source, "preconditions", "precondition")
    precondition_text = _as_text(precondition_value)
    cleanup_value = cleanup if cleanup is not None else _raw_field(source, "cleanup")
    open_question_values = open_questions if open_questions is not None else _raw_field(
        source, "open_questions")
    if write_risk is None:
        write_risk = _raw_field(source, "write_risk")
    if write_risk is None:
        risk_value = str(_raw_field(source, "risk") or "").lower()
        write_risk = risk_value in {"write", "write_risk"}
        if not write_risk:
            write_risk = bool(_WRITE_HINT.search(title_text) or _WRITE_HINT.search(steps_value))

    sources = [title_text, steps_value, expected_value, precondition_text]
    items: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(item: dict[str, Any]) -> None:
        if item["id"] in seen:
            return
        seen.add(item["id"])
        items.append(item)

    # 1) 模糊词 → risk(info) + question(blocking)，source_quote 取原句
    all_text = "\n".join(sources)
    matched_terms: list[str] = []
    for term in AMBIGUOUS_TERMS:
        if term in all_text and not any(term in existing for existing in matched_terms):
            matched_terms.append(term)
    for term in matched_terms:
        quote = _line_with(sources, term) or term
        add(make_item(f"r:ambiguous:{term}", "risk",
                      f"表述「{term}」缺少可观测标准，需补充明确判定口径",
                      severity="info", source_quote=quote))
        add(make_item(f"q:ambiguous:{term}", "question",
                      f"请明确「{term}」的可观测判定标准(界面文案/数据/接口返回值)",
                      severity="blocking", source_quote=quote))

    # 2) 缺角色 → risk(blocking) + assumption(info: 默认角色)
    has_role = bool(role_text) and role_text.lower() not in {"default", "默认"}
    has_actors = _has_value(actors_value)
    if not has_actors and not has_role:
        quote = _line_with([title_text, steps_value], "角色") or "<未声明角色(actors/actor/role)>"
        if role_text.lower() in {"default", "默认"} or not role_text:
            add(make_item("r:missing_role", "risk", "未声明执行角色/账号，权限边界无法确认",
                          severity="blocking", source_quote=quote))
            add(make_item("a:default_role", "assumption",
                          "工具默认以 default 角色执行该用例",
                          severity="info", source_quote="默认决策: role=default"))
    elif not has_actors and role_text.lower() in {"default", "默认"}:
        # 仅显式 default 角色：保留默认假设但不做缺失风险
        add(make_item("a:default_role", "assumption",
                      "工具默认以 default 角色执行该用例",
                      severity="info", source_quote="默认决策: role=default"))

    # 3) 缺数据前提 → risk
    data_hint = re.search(r"测试数据|前置数据|已存在|初始化|预置|造数", precondition_text + steps_value)
    if not _has_value(precondition_value) and not data_hint:
        quote = _line_with([title_text, steps_value], "数据") or "<未声明前置条件/测试数据>"
        add(make_item("r:missing_data_precondition", "risk",
                      "未声明前置数据/环境前提，执行时可能因缺数据失败",
                      severity="info", source_quote=quote))

    # 4) 状态流转但缺前后状态 → risk
    if _STATE_HINT.search(all_text) and not _STATE_DETAIL.search(all_text):
        quote = _line_with([title_text, steps_value, expected_value], _STATE_HINT) \
            or "<未声明前后状态>"
        add(make_item("r:missing_state_transition", "risk",
                      "描述涉及状态流转，但未声明操作前/后状态",
                      severity="info", source_quote=quote))

    # 5) 写操作无清理契约 → risk(blocking)
    if write_risk and not _has_value(cleanup_value):
        quote = _line_with([title_text, steps_value], _WRITE_HINT) \
            or "<未声明 cleanup 清理契约>"
        add(make_item("r:write_without_cleanup", "risk",
                      "写操作未声明清理契约(cleanup)，执行后可能残留脏数据",
                      severity="blocking", source_quote=quote))

    # 6) 工具默认决策 → 显式 assumption
    for key, value in (defaults or {}).items():
        key_text = str(key).strip()
        if not key_text:
            continue
        add(make_item(f"a:default:{key_text}", "assumption",
                      f"工具默认决策 {key_text}={value}",
                      severity="info", source_quote=f"默认决策: {key_text}={value}"))
    default_keys_text = " ".join(str(key) for key in (defaults or {}))
    if _WAIT_HINT.search(all_text) and not _WAIT_TIME.search(all_text) \
            and not re.search(r"等待|超时|轮询", default_keys_text):
        quote = _line_with(sources, _WAIT_HINT) or "<未声明等待时长>"
        add(make_item("a:default_wait", "assumption",
                      "工具默认按 10s 超时/等待步进处理(未显式指定等待时长)",
                      severity="info", source_quote=quote))
    if _TENANT_HINT.search(all_text) and not re.search(r"租户|tenant", default_keys_text, re.I):
        quote = _line_with(sources, _TENANT_HINT) or "<未声明租户>"
        add(make_item("a:default_tenant", "assumption",
                      "工具默认使用当前租户上下文(未显式指定租户)",
                      severity="info", source_quote=quote))

    # 7) 无法从材料得到的事实 → question(blocking, NEEDS_INPUT)
    fact_map = dict(facts or {})
    for name in required_facts or []:
        fact_name = str(name).strip()
        if not fact_name:
            continue
        if _has_value(fact_map.get(fact_name)):
            continue
        add(make_item(f"q:fact:{fact_name}", "question",
                      f"缺少必需事实「{fact_name}」，需人工提供(NEEDS_INPUT)",
                      severity="blocking", source_quote=f"<未提供事实: {fact_name}>"))

    # 8) 用例自带 open_questions → question(blocking)
    if isinstance(open_question_values, str):
        open_question_list = [open_question_values]
    else:
        open_question_list = list(open_question_values or [])
    for index, question in enumerate(open_question_list, start=1):
        question_text = _as_text(question).strip()
        if not question_text:
            continue
        add(make_item(f"q:open_question:{index}", "question", question_text,
                      severity="blocking", source_quote=question_text))

    # 9) 未声明预期结果 → question(blocking)
    oracles_raw = _raw_field(source, "oracles")
    if not expected_value.strip() and not _has_value(oracles_raw):
        add(make_item("q:expected_result", "question",
                      "未声明预期结果/可观察成功标准(NEEDS_INPUT)",
                      severity="blocking", source_quote="<未声明预期结果>"))

    return items


# ── 跨运行持久化 ────────────────────────────────────────────────────────


class ClarificationStore:
    """按 case_id 落盘到 <root>/<case_id>.yaml，按 id 合并、跨运行持久。"""

    def __init__(self, root: str | Path):
        self.root = Path(root)

    def case_path(self, case_id: str) -> Path:
        raw_id = str(case_id or "").strip() or "unknown"
        safe = _UNSAFE_FILENAME.sub("_", raw_id).strip("._") or "unknown"
        return self.root / f"{safe}.yaml"

    def load(self, case_id: str) -> list[dict[str, Any]]:
        path = self.case_path(case_id)
        if not path.is_file():
            return []
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        raw_items = data.get("items") if isinstance(data, dict) else data
        if not isinstance(raw_items, list):
            return []
        items: list[dict[str, Any]] = []
        for raw in raw_items:
            if isinstance(raw, dict) and "kind" in raw:
                items.append(normalize_item(raw))
        return items

    def save(self, case_id: str, items: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
        normalized = merge_items([], items)
        path = self.case_path(case_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"schema_version": _SCHEMA_VERSION, "case_id": str(case_id),
                   "items": normalized}
        path.write_text(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
                        encoding="utf-8")
        return normalized

    def merge(self, case_id: str, items: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
        merged = merge_items(self.load(case_id), extract_items(list(items or [])))
        return self.save(case_id, merged)

    def _find(self, case_id: str, item_id: str) -> tuple[list[dict[str, Any]], int]:
        items = self.load(case_id)
        for pos, item in enumerate(items):
            if item["id"] == item_id:
                return items, pos
        raise KeyError(f"未找到澄清项: {item_id}")

    def answer(self, case_id: str, item_id: str, answer: str, *,
               answered_by: str = "") -> dict[str, Any]:
        answer_text = str(answer or "").strip()
        if not answer_text:
            raise ValueError("answer 不能为空")
        items, pos = self._find(case_id, str(item_id).strip())
        updated = dict(items[pos])
        updated.update({"status": "answered", "answer": answer_text,
                        "answered_by": str(answered_by or ""), "answered_at": _now()})
        items[pos] = normalize_item(updated)
        self.save(case_id, items)
        return items[pos]

    def accept(self, case_id: str, item_id: str, *, answered_by: str = "",
               note: str = "") -> dict[str, Any]:
        signer = str(answered_by or "").strip()
        if not signer:
            raise ValueError("accept 需要署名(answered_by)")
        items, pos = self._find(case_id, str(item_id).strip())
        updated = dict(items[pos])
        updated.update({"status": "accepted", "answered_by": signer,
                        "answered_at": _now()})
        if str(note or "").strip():
            updated["answer"] = str(note).strip()
        items[pos] = normalize_item(updated)
        self.save(case_id, items)
        return items[pos]

    def blocking(self, case_id: str) -> list[dict[str, Any]]:
        return blocking_open_questions(self.load(case_id))

    def overlay(self, case_id: str, items: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
        return overlay_items(items, self.load(case_id))
