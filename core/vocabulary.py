"""页面文案词表:从真实渲染证据学习,自动闭合"存在性列表"里的未登记文案。

背景:用例预期写「页面显示 A、B」,B 没在页模型 ``known_texts`` 登记时,casegen 只能
对 A 做受限断言并把整行挂进 open_questions(RESTRICTED_ORACLE)。逐条往 profile 里
抄业务文案不是能力。本模块提供通用闭环:

  1. 证据:真机 run 落盘的渲染快照(``cases/<case_id>/after.html``)或任意 HTML;
  2. 学习:只认**整段文本节点归一后与 token 严格相等**——不做子串/模糊猜测,
     ``<script>``/``<style>`` 里的字面量不算,未命中的 token 继续 fail-closed;
  3. 落盘:词表写进 profile 显式声明的 ``vocabulary_files``(随 workspace 走),
     PageProfile.known_texts() 合并后,重新生成即把该 token 编成非受限的严格
     visibility 断言,不再有 RESTRICTED_ORACLE / open_questions。

零业务:本模块不内置任何业务文案,词表内容完全来自 profile/证据文件。
"""
from __future__ import annotations

import re
import unicodedata
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable

import yaml

from core.observability import observe_swallowed

_WS = re.compile(r"[\s​‌‍﻿]+")

# 与 core.casegen._compile_oracles 的"无引号存在性列表"同一正则(单一来源)。
# 「页面显示 A、B」→ token 列表。
PRESENCE_LIST = re.compile(
    r"(?:页面|弹框|弹窗|对话框|表头|表格|列表|区域|编辑页|详情页)\s*(?:中|里|页)?\s*"
    r"(?:显示|展示|出现|包含)\s*[:：]?\s*"
    r"([^\s，。；:：「」“”\"'（）()]+(?:\s*[、,，]\s*[^\s，。；:：「」“”\"'（）()]+)+)\s*$")
# 「弹框已打开并显示 X」→ 弹框状态后面挂的展示短语。
DIALOG_SHOW = re.compile(
    r"(?:弹框|弹窗|对话框|弹层)[^，。；]*?(?:显示|展示|出现|可见|包含)\s*[:：]?\s*(.+)$")
_TOKEN_SPLIT = re.compile(r"\s*[、,，/]\s*")

_SKIP_TAGS = {"script", "style", "noscript", "template"}


def normalize(text: Any) -> str:
    """比较用归一:NFKC 折叠全半角,去所有空白/零宽字符(与 ui_exec._norm_text 同口径)。"""
    value = unicodedata.normalize("NFKC", str(text if text is not None else ""))
    return _WS.sub("", value)


class _TextNodeParser(HTMLParser):
    """收集可见文本节点:跳过 script/style 等不可见内容。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.nodes: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        if str(tag).lower() in _SKIP_TAGS:
            self._skip += 1

    def handle_endtag(self, tag: str) -> None:
        if str(tag).lower() in _SKIP_TAGS and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        text = str(data or "").strip()
        if text:
            self.nodes.append(text)


def text_nodes_from_html(html: str) -> list[str]:
    """HTML → 可见文本节点列表(去首尾空白,保留原始文案)。"""
    parser = _TextNodeParser()
    try:
        parser.feed(str(html or ""))
        parser.close()
    except Exception as exc:  # noqa: BLE001  残缺 HTML 也保留已解析到的节点
        observe_swallowed("vocabulary.text_nodes_from_html", exc)
    return parser.nodes


def texts_from_evidence(path: str | Path) -> list[str]:
    """读一份证据文件里的候选文本(HTML 取文本节点;JSON 取 body_text 行;TXT 取行)。"""
    target = Path(path)
    if not target.is_file():
        return []
    try:
        raw = target.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return []
    suffix = target.suffix.lower()
    if suffix in {".html", ".htm"}:
        return text_nodes_from_html(raw)
    if suffix == ".json":
        try:
            import json

            data = json.loads(raw)
        except ValueError:
            return []
        body = data.get("body_text") if isinstance(data, dict) else None
        return [line.strip() for line in str(body or "").splitlines() if line.strip()]
    return [line.strip() for line in raw.splitlines() if line.strip()]


def candidate_tokens(line: str) -> list[str]:
    """一行预期里"存在性列表/弹框展示"挂出来的候选文案 token。"""
    text = str(line or "")
    tokens: list[str] = []
    match = PRESENCE_LIST.search(text)
    if match:
        tokens.extend(t.strip() for t in _TOKEN_SPLIT.split(match.group(1)) if t.strip())
    dialog = DIALOG_SHOW.search(text)
    if dialog:
        tokens.extend(t.strip() for t in _TOKEN_SPLIT.split(dialog.group(1)) if t.strip())
    return list(dict.fromkeys(tokens))


def pending_tokens(lines: Iterable[str], known: Iterable[str]) -> list[str]:
    """尚未登记到页模型/词表的候选 token(保持出现顺序、去重)。"""
    known_norm = {normalize(item) for item in known if normalize(item)}
    pending: list[str] = []
    for line in lines or []:
        for token in candidate_tokens(line):
            if normalize(token) in known_norm or token in pending:
                continue
            pending.append(token)
    return pending


def learn_from_evidence(tokens: Iterable[str], evidence_paths: Iterable[str | Path]) -> dict[str, list[dict[str, str]]]:
    """在证据文件里找与 token **整节点严格相等**的文本,返回 token → 证据列表。

    只做归一后等值匹配(空白/全半角),不做子串匹配;找不到的 token 不出现在结果里。
    """
    wanted = {normalize(token): str(token) for token in tokens if normalize(token)}
    if not wanted:
        return {}
    found: dict[str, list[dict[str, str]]] = {}
    for path in evidence_paths or []:
        source = Path(path)
        for node in texts_from_evidence(source):
            token = wanted.get(normalize(node))
            if not token:
                continue
            entry = {"case": source.parent.name, "file": str(source)}
            bucket = found.setdefault(token, [])
            if entry not in bucket:
                bucket.append(entry)
    return found


def learn_from_run(lines_by_case: dict[str, Iterable[str]], known: Iterable[str],
                   run_dir: str | Path) -> dict[str, list[dict[str, str]]]:
    """从一次 run 的落盘证据学习:按 case_id 找 ``cases/<id>/*.html`` 的文本节点。"""
    root = Path(run_dir)
    known_set = {str(item) for item in known or []}
    learned: dict[str, list[dict[str, str]]] = {}
    for case_id in sorted(lines_by_case or {}):
        tokens = pending_tokens(lines_by_case[case_id], known_set)
        if not tokens:
            continue
        case_dir = root / "cases" / str(case_id)
        if not case_dir.is_dir():
            continue
        evidence = sorted([*case_dir.glob("*.html"), *case_dir.glob("*.htm")])
        for token, entries in learn_from_evidence(tokens, evidence).items():
            bucket = learned.setdefault(token, [])
            for entry in entries:
                if entry not in bucket:
                    bucket.append(entry)
    return learned


def load_vocabulary(path: str | Path) -> dict[str, dict[str, Any]]:
    """读词表文件;缺失/坏格式按空词表处理(不猜,继续 fail-closed)。"""
    target = Path(path)
    if not target.is_file():
        return {}
    try:
        loaded = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    tokens = loaded.get("tokens") if isinstance(loaded, dict) else loaded
    result: dict[str, dict[str, Any]] = {}
    if isinstance(tokens, dict):
        for key, value in tokens.items():
            text = str(key or "").strip()
            if not text:
                continue
            evidence = value.get("evidence") if isinstance(value, dict) else value
            result[text] = {"evidence": [dict(item) for item in evidence or []
                                         if isinstance(item, dict)]}
    elif isinstance(tokens, list):
        for item in tokens:
            text = str(item.get("text") if isinstance(item, dict) else item or "").strip()
            if text:
                result[text] = {"evidence": []}
    return result


def update_vocabulary_file(path: str | Path, learned: dict[str, list[dict[str, str]]]) -> dict[str, Any]:
    """把新学到的 token 合并写入词表文件(幂等),返回 added/total/路径。"""
    target = Path(path)
    existing = load_vocabulary(target)
    added: list[str] = []
    for token, entries in (learned or {}).items():
        if not token:
            continue
        if token not in existing:
            added.append(token)
            existing[token] = {"evidence": []}
        bucket = existing[token].setdefault("evidence", [])
        for entry in entries or []:
            if entry not in bucket:
                bucket.append(entry)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": 1,
        "tokens": {token: {"evidence": existing[token].get("evidence") or []}
                   for token in sorted(existing)},
    }
    target.write_text(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
                      encoding="utf-8")
    return {"file": str(target), "added": added, "total": len(existing)}
