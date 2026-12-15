"""xlsx/csv 用例 + 抓包/DOM → draft oracle(阶段 D)。

目标:新建用例时大部分预期行能从草稿起步,而不是从空白开始。草稿永远不是判定依据:

  * 产物 `verify_status` 固定 `draft`,列出 `_needs_review` 供人审;
  * 只读输入(xlsx 行、抓包 JSON、DOM 文本),不联网、不写 canonical 用例;
  * 每条 oracle 带 `traceability`(用例/原文行/证据),人审后逐条搬进正式用例。

抽取顺序(先确定、后推断):
  1. 原文已能落到 typed oracle(HTTP/接口/数据库/清单/表内展示)→ 直接复用编译器口径;
  2. 原文提到抓包响应里的字段/值 → api_field 草稿(字段存在或等值);
  3. 原文短语在 DOM 文本里出现 → ui text_contains 草稿;
  4. 都落不下 → 记 NEEDS_REVIEW,不编造断言。
"""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any, Iterable

DRAFT_SUFFIX = ".draft.yaml"

_SENSITIVE = ("password", "passwd", "secret", "token", "authorization", "cookie",
              "credential", "private")
_QUOTED = re.compile(r"[“'\"]([^”'\"]{2,40})[”'\"]")
_ASCII_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_]{2,}")
_CAMEL = re.compile(r"(?<=[a-z0-9])([A-Z])")
_PHRASE_SPLIT = re.compile(r"[，。；：、/()（）\s]+")


def snake(name: str) -> str:
    return _CAMEL.sub(r"_\1", str(name)).lower()


def _sensitive(key: str) -> bool:
    low = str(key).lower()
    return any(token in low for token in _SENSITIVE)


def _lines(text: str) -> list[str]:
    return [line.strip() for line in str(text or "").splitlines() if line.strip()]


def flatten_scalars(payload: Any, prefix: str = "", depth: int = 0) -> list[tuple[str, Any]]:
    """响应 JSON → [(JSON 路径, 标量)];数组只取首个元素,深度受限。"""
    rows: list[tuple[str, Any]] = []
    if depth > 4:
        return rows
    if isinstance(payload, dict):
        for key, value in payload.items():
            if _sensitive(key):
                continue
            path = f"{prefix}.{key}" if prefix else str(key)
            rows.extend(flatten_scalars(value, path, depth + 1))
    elif isinstance(payload, list):
        if payload:
            rows.extend(flatten_scalars(payload[0], f"{prefix}[0]", depth + 1))
    elif isinstance(payload, (str, int, float, bool)) and payload not in ("", None):
        rows.append((prefix, payload))
    return rows


def _path_tail(path: str) -> str:
    tail = re.split(r"[.\[]", str(path or ""))[-1].rstrip("]")
    return tail


def _line_words(line: str) -> set[str]:
    """原文里的 ASCII 词(小写)与下划线化形式,用于对字段路径。"""
    words: set[str] = set()
    for match in _ASCII_WORD.finditer(line):
        token = match.group(0).lower()
        words.add(token)
        words.add(snake(match.group(0)))
    return words


def _quoted_values(line: str) -> list[str]:
    return [match.group(1).strip() for match in _QUOTED.finditer(line) if match.group(1).strip()]


def _iter_events(capture: Any) -> list[dict]:
    if isinstance(capture, dict):
        items = capture.get("captures") or capture.get("events") or []
    else:
        items = capture or []
    return [item for item in items if isinstance(item, dict)]


def _event_body(event: dict) -> Any:
    body = event.get("body")
    if body is None:
        body = (event.get("response") or {}).get("body") if isinstance(
            event.get("response"), dict) else event.get("response")
    return body


def _match_event_fields(line: str, event: dict) -> list[tuple[str, Any]]:
    """该行提到的字段 → 捕获响应里对应的 (路径, 观测值)。"""
    words = _line_words(line)
    quoted = {value.lower() for value in _quoted_values(line)}
    rows: list[tuple[str, Any]] = []
    for path, value in flatten_scalars(_event_body(event)):
        tail = snake(_path_tail(path)).lower()
        tail_camel = _path_tail(path).lower()
        if tail in words or tail_camel in words:
            rows.append((path, value))
        elif str(value).lower() in quoted:
            rows.append((path, value))
    return rows


def _capture_oracles(line: str, events: list[dict], *, case_id: str,
                     evidence: str) -> list[dict]:
    """抓包 → api_field 草稿;命中引号里的具体值用等值,否则只断言字段存在。"""
    oracles: list[dict] = []
    quoted = {value.lower() for value in _quoted_values(line)}
    for event in events:
        method = str(event.get("method") or "").upper()
        path = str(event.get("path") or event.get("url_path") or "")
        for field_path, value in _match_event_fields(line, event):
            equals = str(value).lower() in quoted
            shape = {"kind": "api_field", "field_path": field_path,
                     "present_only": not equals}
            if equals:
                shape["value"] = value
            if method:
                shape["method"] = method
            if path:
                shape["path"] = path
            oracles.append({
                "id": f"D-API-{len(oracles) + 1:03d}",
                "subject": f"{method or '*'} {path or '*'} #{field_path}",
                "operator": "equals" if equals else "exists",
                "expected": value if equals else "*",
                "proof": "api",
                "strength": "L2",
                "source": line,
                "exec": shape,
                "traceability": {"case_id": case_id, "expected_line": line,
                                 "evidence": evidence},
            })
    return oracles


def _phrases(line: str) -> list[str]:
    """原文里的可观察短语:引号值优先,其次按标点切开的片段(≥2 字)。"""
    phrases = _quoted_values(line)
    for part in _PHRASE_SPLIT.split(line):
        part = part.strip("：:。.,;")
        if len(part) >= 2 and part not in phrases:
            phrases.append(part)
    return phrases


def _dom_oracles(line: str, dom_text: str, *, case_id: str, evidence: str) -> list[dict]:
    """DOM 文本里能找到的短语 → 页面文字包含草稿(长短语优先,只取一个)。"""
    if not dom_text:
        return []
    hits = [phrase for phrase in _phrases(line) if phrase in dom_text]
    if not hits:
        return []
    phrase = max(hits, key=len)
    return [{
        "id": "D-UI-001",
        "subject": phrase,
        "operator": "contains",
        "expected": True,
        "proof": "ui",
        "strength": "L1",
        "kind": "text_contains",
        "source": line,
        "exec": {"kind": "text_contains", "value": phrase, "expected": True,
                 "source": line, "fields": []},
        "traceability": {"case_id": case_id, "expected_line": line,
                         "evidence": evidence},
    }]


def _compile_oracles(line: str) -> list[dict]:
    """复用编译器的确定性路由;返回空列表表示这行原文落不成 typed oracle。"""
    from core.case_compile import (API_HINT, DB_HINT, HTTP, LIST_HINT, MANUAL_HINT,
                                   _api_oracles_for_line, _db_oracles_for_line,
                                   _display_oracle_for_line)
    import re as _re

    http_match = HTTP.search(line)
    if http_match:
        return _api_oracles_for_line(line, http_match)
    if DB_HINT.search(line):
        return _db_oracles_for_line(line)
    if API_HINT.search(line):
        return _api_oracles_for_line(line, None)
    if MANUAL_HINT.search(line):
        return [{"subject": line, "operator": "exists", "expected": True,
                 "proof": "manual", "strength": "L1", "source": line}]
    list_match = LIST_HINT.match(line)
    if list_match and ("/" in list_match.group(2) or "、" in list_match.group(2)):
        parts = [part.strip() for part in _re.split(r"[/、]", list_match.group(2)) if part.strip()]
        if parts:
            return [{"subject": part, "operator": "contains", "expected": True,
                     "proof": "ui", "strength": "L1", "kind": "text_contains",
                     "exec": {"kind": "text_contains", "value": part, "expected": True,
                              "source": line, "fields": []},
                     "source": line} for part in parts]
    display = _display_oracle_for_line(line)
    return display or []


def draft_case_oracles(case_id: str, expected_text: str, *, capture: Any = None,
                       dom_text: str = "", evidence: str = "") -> dict:
    """单条用例预期文本 → 草稿 oracle 集合(带 traceability 与待审清单)。"""
    events = _iter_events(capture)
    oracles: list[dict] = []
    review: list[str] = []
    for line in _lines(expected_text):
        typed = _compile_oracles(line)
        if typed:
            for item in typed:
                item.setdefault("traceability", {
                    "case_id": case_id, "expected_line": line,
                    "evidence": evidence or "compiled"})
            oracles.extend(typed)
            continue
        captured = _capture_oracles(line, events, case_id=case_id,
                                    evidence=evidence or "capture")
        if captured:
            oracles.extend(captured)
            continue
        dom = _dom_oracles(line, dom_text, case_id=case_id,
                           evidence=evidence or "dom")
        if dom:
            oracles.extend(dom)
            continue
        review.append(f"NEEDS_REVIEW: {line}")
    for index, oracle in enumerate(oracles, 1):
        oracle["id"] = f"D-{index:03d}"
    if any(str(item.get("strength") or "") in {"L1", "L3"} for item in oracles):
        review.append("strength:L1/L3 草稿只作起点,判定需人工升级为 L2")
    return {
        "case_id": case_id,
        "verify_status": "draft",
        "oracles": oracles,
        "expectation_lines": len(_lines(expected_text)),
        "covered_lines": len(_lines(expected_text)) - len(
            [item for item in review if item.startswith("NEEDS_REVIEW")]),
        "_needs_review": review,
        "_generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


def draft_cases(cases: Iterable[Any], *, capture: Any = None,
                dom_texts: dict[str, str] | None = None) -> list[dict]:
    """多条 RawCase → 草稿列表(capture 事件按 case_id 归属)。"""
    events = _iter_events(capture)
    dom_texts = dom_texts or {}
    drafts: list[dict] = []
    for case in cases:
        case_id = str(getattr(case, "case_id", "") or getattr(case, "name", ""))
        own = [event for event in events
               if str(event.get("case_id") or "") in {"", case_id}]
        draft = draft_case_oracles(
            case_id, getattr(case, "expected_text", ""), capture=own,
            dom_text=dom_texts.get(case_id, ""),
            evidence=str(getattr(case, "name", "") or ""))
        draft["title"] = str(getattr(case, "name", "") or "")
        draft["source"] = {"row": int(getattr(case, "row", 0) or 0),
                           "module": str(getattr(case, "module", "") or "")}
        drafts.append(draft)
    return drafts


def draft_path(outdir: Path, case_id: str) -> Path:
    safe = re.sub(r"[^0-9A-Za-z_.\-一-鿿]+", "_", case_id).strip("_")
    return Path(outdir) / f"{safe or 'case'}{DRAFT_SUFFIX}"
