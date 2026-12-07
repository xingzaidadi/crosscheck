# -*- coding: utf-8 -*-
"""casebook → 可执行 v2 YAML 转换器（第 4 步）。

输入：检查后的 casebook.xlsx（状态=可执行、人工确认=是）+ 页面采集 page_model.json；
输出：执行器可直接加载的 v2 YAML（含 teardown）+ export_report.json。

约束（方案 §7/§8.4）：
- 只转换「可执行」且「人工确认=是」的行；--allow-unconfirmed 只放宽空值，不放宽「否」；
- 转不了的行整行报错，不生成假动作、不丢预期（原文保留在 source）；
- 写操作必须有恢复动作；删除默认拦截，仅「一次性数据=是」放行；
- 只输出 *.test.mioffice.cn 的 URL；不读取、不落盘任何凭据；
- 多「打开」按页面拆分，多提示按提交检查点拆分，瞬态弹框文案在关闭前检查。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote, unquote, urlsplit

import yaml

from crosscheck_app.casebook import (
    ACTION_VERBS,
    Casebook,
    PageInfo,
    PageResolver,
    _base_page,
    _case_base,
    _page_key,
    _params,
    _s,
    _split_items,
    _split_lines,
    parse_expect,
    parse_step,
)

RULES_VERSION = "casebook-export/v1"
RULES_NOTES = [
    "选择口径：状态=可执行 且 人工确认=是；--allow-unconfirmed 只放宽空值，不把「否」当默认。",
    "多「打开」按页面拆成独立用例；操作词预期按页面采集证据绑定，无证据的动作转 open_questions，不生成假动作。",
    "同一行多个「提示」预期按提交/保存检查点拆成子用例；弹框瞬态文案在关闭弹框前单独检查。",
    "写操作必须能从「恢复动作」生成 teardown；删除类动作默认拦截，仅前置数据「一次性数据=是」放行。",
    "只接受 *.test.mioffice.cn 且无账号口令的 URL；输出不含凭据，也不读取环境变量中的凭据。",
]

SUPPORTED_STEPS = {"open", "switch_tabs", "click_dialog", "row_menu", "click_row",
                   "check_row", "fill", "select", "click", "reload", "back"}
COMMIT_TARGETS = {"提交", "保存", "确定", "确认", "确认提交", "完成", "确认修改"}
# 真正落库的确认动作；「确定」也可能只是关闭提示弹框，按行声明的写级别判断。
PERSIST_TARGETS = {"保存", "提交", "确认提交", "完成", "确认修改"}
CLOSE_TARGETS = {"确定", "取消", "关闭", "确认"}
DESTRUCTIVE_TERMS = ("删除", "作废")
# 展示类预期里的操作词：除通用动作词外，补业务侧确认过的操作名。
OPERATION_WORDS = set(ACTION_VERBS) | {"无需测算"}
YES = {"是", "y", "yes", "true", "1"}
EXECUTABLE = "可执行"


class ExportError(RuntimeError):
    """无法安全转换（例如非测试域 URL）。"""


class _ConvertError(RuntimeError):
    """单行转换失败：整行报错，不生成 YAML。"""


# ---------------------------------------------------------------- 选项与结果

@dataclass
class ExportOptions:
    base_url: str = "https://migou.test.mioffice.cn"
    allow_unconfirmed: bool = False
    force: bool = False
    only: Optional[List[str]] = None

    def __post_init__(self):
        self.base_url = _s(self.base_url).rstrip("/")
        if self.only is not None:
            self.only = [x for x in (_s(v) for v in self.only) if x]


@dataclass
class ExportCase:
    source_id: str
    title: str
    status: str = ""
    confirmed: str = ""
    write_risk: str = "read"
    page_url: str = ""
    cases: List[dict] = field(default_factory=list)
    teardowns: List[dict] = field(default_factory=list)
    manual_teardown: Optional[dict] = None
    open_questions: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    source: Dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "source_id": self.source_id,
            "title": self.title,
            "status": self.status,
            "confirmed": self.confirmed,
            "write_risk": self.write_risk,
            "page_url": self.page_url,
            "case_ids": [c["case_id"] for c in self.cases],
            "teardown_ids": [c["case_id"] for c in self.teardowns],
            "manual_teardown": self.manual_teardown,
            "open_questions": list(self.open_questions),
            "errors": list(self.errors),
            "notes": list(self.notes),
            "source": dict(self.source),
        }


@dataclass
class ExportResult:
    casebook: str
    options: ExportOptions
    selection: List[Dict[str, Any]]
    items: List[ExportCase]
    files: List[str] = field(default_factory=list)

    # ---- 汇总
    def summary(self) -> Dict[str, Any]:
        selected = [r for r in self.selection if r["selected"]]
        error_rows = sum(1 for item in self.items if item.errors)
        exported = sum(len(item.cases) for item in self.items if not item.errors)
        teardowns = sum(len(item.teardowns) for item in self.items if not item.errors)
        open_by_case = {item.source_id: list(item.open_questions)
                        for item in self.items if item.open_questions}
        errors_by_case = {item.source_id: list(item.errors)
                          for item in self.items if item.errors}
        return {
            "rules_version": RULES_VERSION,
            "casebook": self.casebook,
            "base_url": self.options.base_url,
            "selection": self.selection,
            "totals": {
                "rows": len(self.selection),
                "selected_rows": len(selected),
                "skipped_rows": len(self.selection) - len(selected),
                "exported_cases": exported,
                "teardown_cases": teardowns,
                "error_rows": error_rows,
                "open_questions": sum(len(v) for v in open_by_case.values()),
            },
            "gate": {"pass": error_rows == 0, "error_rows": error_rows},
            "open_questions_by_case": open_by_case,
            "errors_by_case": errors_by_case,
            "items": [item.as_dict() for item in self.items],
            "files": list(self.files),
            "notes": list(RULES_NOTES),
        }

    # ---- 落盘
    def write(self, out_dir) -> Dict[str, Any]:
        target = Path(out_dir)
        target.mkdir(parents=True, exist_ok=True)
        files: List[str] = []
        for item in self.items:
            if item.errors:
                continue
            for case in item.cases:
                path = target / f"{case['case_id']}.yaml"
                _dump_yaml(case, path)
                files.append(path.relative_to(target).as_posix())
            for case in item.teardowns:
                td_dir = target / "teardown"
                td_dir.mkdir(parents=True, exist_ok=True)
                path = td_dir / f"{case['case_id']}.yaml"
                _dump_yaml(case, path)
                files.append(path.relative_to(target).as_posix())
        self.files = files
        report = self.summary()
        (target / "export_report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return report


def _dump_yaml(case: dict, path: Path) -> None:
    text = yaml.safe_dump(case, allow_unicode=True, sort_keys=False,
                          default_flow_style=False, width=10000)
    path.write_text(text, encoding="utf-8")


# ---------------------------------------------------------------- 入口

def export_casebook(cb: Casebook, page_model: Optional[Dict[str, Any]] = None,
                    options: Optional[ExportOptions] = None) -> ExportResult:
    options = options or ExportOptions()
    _validate_base_url(options.base_url)
    resolver = PageResolver(cb.pages, page_model)

    selection: List[Dict[str, Any]] = []
    items: List[ExportCase] = []
    for row in cb.rows:
        cid = _s(row.get("用例编号"))
        if not cid:
            continue
        status = _s(row.get("状态"))
        confirmed = _s(row.get("人工确认"))
        selected, reason, forced = _select(cid, status, confirmed, options)
        selection.append({"case_id": cid, "status": status, "confirmed": confirmed,
                          "selected": selected, "forced": forced, "reason": reason})
        if not selected:
            continue
        items.append(_convert_row(cb, resolver, row, options))
    return ExportResult(casebook=str(cb.path), options=options,
                        selection=selection, items=items)


def _select(cid: str, status: str, confirmed: str,
            options: ExportOptions) -> Tuple[bool, str, bool]:
    if options.only and cid not in options.only:
        return False, "未在 --only 范围内", False
    if confirmed and confirmed not in YES:
        return False, "人工确认=否", False
    if not confirmed and not options.allow_unconfirmed:
        return False, "人工确认未填写（需 --allow-unconfirmed）", False
    if status != EXECUTABLE:
        if not options.force:
            return False, f"状态为「{status or '空'}」，非可执行", False
        return True, f"状态为「{status or '空'}」，--force 强制转换", True
    return True, "", False


def _is_test_host(host: str) -> bool:
    host = (host or "").lower()
    return host == "test.mioffice.cn" or host.endswith(".test.mioffice.cn")


def _validate_base_url(url: str) -> None:
    parts = urlsplit(_s(url))
    if parts.scheme != "https" or parts.username or parts.password:
        raise ExportError(f"拒绝 base URL（必须是 https 且不含账号口令）：{url}")
    if not _is_test_host(parts.hostname or ""):
        raise ExportError(f"拒绝 base URL（必须 *.test.mioffice.cn）：{url}")


# ---------------------------------------------------------------- 单行转换

def _convert_row(cb: Casebook, resolver: PageResolver, row: Dict[str, Any],
                 options: ExportOptions) -> ExportCase:
    cid = _s(row.get("用例编号"))
    item = ExportCase(
        source_id=cid,
        title=_s(row.get("标题")) or cid,
        status=_s(row.get("状态")),
        confirmed=_s(row.get("人工确认")),
        source={"步骤": _s(row.get("步骤")), "预期": _s(row.get("预期")),
                "恢复动作": _s(row.get("恢复动作"))},
    )
    try:
        _convert_into(item, cb, resolver, row, options)
    except _ConvertError as exc:
        item.cases = []
        item.teardowns = []
        item.manual_teardown = None
        item.errors.append(str(exc))
    return item


def _convert_into(item: ExportCase, cb: Casebook, resolver: PageResolver,
                  row: Dict[str, Any], options: ExportOptions) -> None:
    cid = item.source_id
    step_texts = _split_lines(row.get("步骤"))
    expect_texts = _split_lines(row.get("预期"))
    if not step_texts:
        raise _ConvertError("步骤为空，无法转换")
    if not expect_texts:
        raise _ConvertError("预期为空，无法转换")

    steps: List[Tuple[str, dict]] = []
    expects: List[Tuple[str, dict]] = []
    unsupported: List[str] = []
    for text in step_texts:
        parsed = parse_step(text)
        if parsed is None or parsed["kind"] not in SUPPORTED_STEPS:
            note = parsed["note"] if parsed else "未识别句式"
            unsupported.append(f"步骤不支持：{note}（{text}）")
            continue
        steps.append((text, parsed))
    for text in expect_texts:
        parsed = parse_expect(text)
        if parsed is None:
            unsupported.append(f"预期不支持：未识别句式（{text}）")
            continue
        if parsed["kind"] not in _ORACLE_BUILDERS:
            unsupported.append(f"预期不支持：{parsed['note']}（{text}）")
            continue
        expects.append((text, parsed))
    if unsupported:
        raise _ConvertError("；".join(unsupported))

    # 删除类动作：默认拦截；仅当所有前置数据都标记「一次性数据=是」时放行。
    destructive = _destructive_targets(steps)
    if destructive:
        data_ids = _split_items(row.get("前置数据"))
        ones = [d for d in data_ids
                if _s((cb.datas.get(d) or {}).get("一次性数据")) in YES]
        if not data_ids or len(ones) != len(data_ids):
            raise _ConvertError(
                "删除类操作默认拦截：前置数据未全部标记「一次性数据=是」"
                f"（动作：{'、'.join(destructive)}）")

    segments = _split_segments(steps)
    if not segments:
        raise _ConvertError("缺少「打开」步骤，无法确定执行页面")
    for seg in segments:
        seg["page"] = resolver.resolve(seg["page_id"])

    item.page_url = _scene_url(cb, resolver, segments[0]["page_id"], options)
    item.write_risk = _write_risk(row, steps)

    data_ids = _split_items(row.get("前置数据"))
    preconditions = []
    for did in data_ids:
        record = cb.datas.get(did) or {}
        label = _s(record.get("单号 / ID"))
        state = _s(record.get("业务状态"))
        preconditions.append(f"{did}: {label}" + (f"（{state}）" if state and state != "—" else ""))

    # URL 一律校验，避免任何行把执行器带到非测试域。
    scene_urls = {}
    for seg in segments:
        url = _scene_url(cb, resolver, seg["page_id"], options)
        scene_urls[id(seg)] = url

    # 预期分配：单页面全收；多页面时操作词按页面证据绑定，其余归最后一个页面。
    assignments = _assign_expects(segments, expects, item)
    planned: List[Tuple[Dict[str, Any], List[Tuple[str, List[Tuple[str, dict]],
                                                     List[Tuple[str, dict]]]]]] = []
    for seg, seg_expects in zip(segments, assignments):
        groups = _make_groups(seg["actions"], seg_expects)
        if groups:
            planned.append((seg, groups))
    groups_total = sum(len(groups) for _, groups in planned)
    sequence = 0
    for seg, groups in planned:
        label = _scene_label(seg["page_id"], resolver.resolve(seg["page_id"]))
        for suffix, actions, group_expects in groups:
            sequence += 1
            title_suffix = "·".join(x for x in (label if len(segments) > 1 else "", suffix) if x)
            title = f"{item.title}（{title_suffix}）" if title_suffix else item.title
            case_id = f"V2-{cid}" + (f"-{sequence}" if groups_total > 1 else "")
            try:
                v2 = _build_case(case_id=case_id, title=title, row=row,
                                 url=scene_urls[id(seg)], actions=actions,
                                 expects=group_expects, preconditions=preconditions)
            except _ConvertError as exc:
                raise _ConvertError(f"{case_id}: {exc}")
            v2["x_notes"] = _notes_for(seg, suffix, len(segments), len(groups))
            item.cases.append(v2)

    # 写操作恢复：生成 teardown，或登记人工恢复。
    _plan_recovery(item, cb, row, segments, scene_urls, preconditions)


def _destructive_targets(steps: Sequence[Tuple[str, dict]]) -> List[str]:
    hits = []
    for _, parsed in steps:
        if parsed["kind"] in {"click", "click_dialog", "click_row", "row_menu"}:
            target = _s(parsed["args"].get("target"))
            if any(term in target for term in DESTRUCTIVE_TERMS):
                hits.append(target)
    return hits


def _write_risk(row: Dict[str, Any], steps: Sequence[Tuple[str, dict]]) -> str:
    level = _s(row.get("写操作级别"))
    if level == "删除":
        return "delete"
    if level == "写":
        return "write"
    if _destructive_targets(steps):
        return "delete"
    if any(_is_commit(parsed) for _, parsed in steps):
        return "write"
    return "read"


def _is_commit(parsed: dict) -> bool:
    return (parsed["kind"] in {"click", "click_dialog", "click_row"}
            and _s(parsed["args"].get("target")) in PERSIST_TARGETS)


def _split_segments(steps: Sequence[Tuple[str, dict]]) -> List[Dict[str, Any]]:
    segments: List[Dict[str, Any]] = []
    for text, parsed in steps:
        if parsed["kind"] == "open":
            page_id = _s(parsed["args"].get("page"))
            if not page_id:
                raise _ConvertError(f"打开步骤缺少页面编号：{text}")
            segments.append({"page_id": page_id, "actions": []})
            continue
        if not segments:
            raise _ConvertError(f"首次动作前没有「打开」页面：{text}")
        segments[-1]["actions"].append((text, parsed))
    return segments


def _assign_expects(segments: List[Dict[str, Any]], expects: Sequence[Tuple[str, dict]],
                    item: ExportCase) -> List[List[Tuple[str, dict]]]:
    assignments: List[List[Tuple[str, dict]]] = [[] for _ in segments]
    if len(segments) == 1:
        assignments[0].extend(expects)
        return assignments
    for text, parsed in expects:
        if parsed["kind"] == "visibility_true":
            word = _s(parsed["args"].get("a"))
            if word in OPERATION_WORDS:
                matched = [i for i, seg in enumerate(segments)
                           if _page_has_action(seg.get("page"), word)]
                if matched:
                    for i in matched:
                        assignments[i].append((text, parsed))
                    continue
                item.open_questions.append(
                    f"显示「{word}」：页面采集未提供该操作按钮证据，未生成断言（{text}）")
                continue
        assignments[-1].append((text, parsed))
    return assignments


def _make_groups(actions: List[Tuple[str, dict]],
                 expects: List[Tuple[str, dict]]
                 ) -> List[Tuple[str, List[Tuple[str, dict]], List[Tuple[str, dict]]]]:
    """把一页的动作/预期拆成若干可独立执行的子用例。"""
    if not expects:
        return []

    # 1) 瞬态弹框文案：在第一次关闭弹框的点击之前检查。
    transient = [(t, p) for t, p in expects
                 if p["kind"] == "visibility_true"
                 and _s(p["args"].get("a")).endswith(("？", "?"))]
    transient_set = {t for t, _ in transient}
    groups: List[Tuple[str, List[Tuple[str, dict]], List[Tuple[str, dict]]]] = []
    if transient:
        close_at = _first_close_index(actions)
        if close_at is not None:
            groups.append(("确认弹框", actions[:close_at], list(transient)))
        else:
            # 没有关闭弹框的动作：问句只是普通可见文案，按常规断言处理。
            transient = []
            transient_set = set()

    remaining = [(t, p) for t, p in expects if t not in transient_set]

    # 2) 多个「提示」预期：逐个提交/保存检查点拆分子用例。
    prompts = [(t, p) for t, p in remaining if p["kind"] == "validation_message"]
    commits = [i for i, (_, p) in enumerate(actions)
               if p["kind"] in {"click", "click_dialog", "click_row"}
               and _s(p["args"].get("target")) in COMMIT_TARGETS]
    if len(prompts) > 1 and len(commits) == len(prompts):
        prompt_ids = {t for t, _ in prompts}
        extra = [(t, p) for t, p in remaining if t not in prompt_ids]
        for k, (text, parsed) in enumerate(prompts):
            if k == len(prompts) - 1:
                groups.append((f"检查点{k + 1}", list(actions),
                               [(text, parsed)] + extra))
            else:
                groups.append((f"检查点{k + 1}", actions[:commits[k] + 1], [(text, parsed)]))
        return groups

    # 3) 其余预期：在完整动作序列上执行。
    if remaining:
        groups.append(("", list(actions), list(remaining)))
    return groups


def _first_close_index(actions: List[Tuple[str, dict]]) -> Optional[int]:
    """返回第一次关闭弹框的点击下标；其之前的状态用于检查瞬态文案。"""
    for i, (_, parsed) in enumerate(actions):
        if parsed["kind"] in {"click", "click_dialog", "click_row"} \
                and _s(parsed["args"].get("target")) in CLOSE_TARGETS:
            return i
    return None


def _page_has_action(page: Optional[PageInfo], word: str) -> bool:
    if page is None:
        return False
    return word in page.buttons or word in page.row_actions


def _scene_label(page_id: str, page: Optional[PageInfo]) -> str:
    tab = _params(page_id).get("tab")
    if tab:
        return tab
    return (page.name if page and page.name else _base_page(page_id))


def _notes_for(seg: Dict[str, Any], suffix: str, segment_count: int,
               group_count: int) -> str:
    notes = []
    if segment_count > 1:
        notes.append("同一行按多个「打开」拆分为独立执行用例")
    if suffix == "确认弹框":
        notes.append("弹框文案为瞬态，在关闭弹框前检查")
    if suffix.startswith("检查点"):
        notes.append("同一行多个提示预期按提交检查点拆分")
    return "；".join(notes)


# ---------------------------------------------------------------- URL

def _scene_url(cb: Casebook, resolver: PageResolver, page_id: str,
               options: ExportOptions) -> str:
    page = resolver.resolve(page_id)
    path = ""
    if page is not None:
        path = _s(page.url)
    if not path:
        row = next((p for p in cb.pages.values()
                    if _page_key(p.page_id) == _page_key(page_id)), None)
        path = _s(row.url) if row else ""
    if not path:
        raise _ConvertError(f"页面「{page_id}」缺少 URL，无法生成执行地址")

    if path.startswith(("http://", "https://")):
        parts = urlsplit(path)
        rel_path = parts.path
        query: Dict[str, str] = {}
        if parts.query:
            query = _params("?" + parts.query)
    else:
        rel_path, _, raw_query = path.partition("?")
        query = _params("?" + raw_query) if raw_query else {}
    if not rel_path.startswith("/"):
        rel_path = "/" + rel_path

    params = dict(query)
    # 页面快照可能带有采集时的记录 id/code；一律不继承，记录参数只由用例页面编号
    # 和「数据表」的 单号 / ID 决定，避免 TC05A/B/C 之类的非法 id 场景被快照污染。
    params.pop("id", None)
    params.pop("code", None)
    params.update(_params(page_id))
    if "id" in params and _is_record_path(rel_path):
        code = _code_for_id(cb, params["id"])
        if code:
            params["code"] = code

    ordered: List[Tuple[str, str]] = []
    for key in ("id", "code", "tab"):
        if key in params:
            ordered.append((key, params[key]))
    for key in sorted(k for k in params if k not in {"id", "code", "tab"}):
        ordered.append((key, params[key]))
    query_text = "&".join(f"{k}={quote(unquote(v), safe='')}" for k, v in ordered)
    url = options.base_url + rel_path + (f"?{query_text}" if query_text else "")
    parts = urlsplit(url)
    if parts.username or parts.password or parts.scheme != "https" \
            or not _is_test_host(parts.hostname or ""):
        raise _ConvertError(f"生成的动作 URL 未通过测试域校验：{url}")
    return url


def _is_record_path(path: str) -> bool:
    return bool(re.search(r"/(edit|detail)$", path.rstrip("/")))


def _code_for_id(cb: Casebook, record_id: str) -> str:
    for record in cb.datas.values():
        raw = _s(record.get("单号 / ID"))
        if "/" not in raw:
            continue
        code, _, rid = raw.partition("/")
        if rid.strip() == record_id.strip():
            return code.strip()
    return ""


# ---------------------------------------------------------------- 用例构造

def _build_case(*, case_id: str, title: str, row: Dict[str, Any], url: str,
                actions: List[Tuple[str, dict]], expects: List[Tuple[str, dict]],
                preconditions: List[str]) -> dict:
    v2_steps = [{"action": "page", "target": url}]
    v2_steps.extend(_actions_to_steps(actions))
    oracles = []
    for index, (text, parsed) in enumerate(expects, start=1):
        oracle = _oracle_from_expect(parsed, v2_steps, index)
        oracles.append(oracle)
    if not oracles:
        raise _ConvertError("该子用例没有可执行预期，未生成 YAML")

    source_id = _s(row.get("用例编号"))
    case = {
        "schema_version": 2,
        "case_id": case_id,
        "title": title,
        "traceability": {
            "requirements": [r for r in [_s(row.get("需求编号"))] if r],
            "rules": [],
            "risks": [],
        },
        "intent": {"under_test": title},
        "preconditions": list(preconditions),
        "action": {"capability": f"ui.{_capability_tag(actions, url)}"},
        "write_risk": _write_risk(row, actions),
        "steps": v2_steps,
        "oracles": oracles,
        "wait": {},
        "open_questions": [],
        "x_source_case": source_id,
        "x_notes": "",
    }
    return case


def _capability_tag(actions: List[Tuple[str, dict]], url: str) -> str:
    kinds = [p["kind"] for _, p in actions]
    if "row_menu" in kinds or "check_row" in kinds:
        return "list.row_actions"
    if "fill" in kinds or "select" in kinds:
        return "manual.edit"
    if "switch_tabs" in kinds:
        return "list.tabs"
    leaf = [part for part in urlsplit(url).path.split("/") if part]
    return leaf[-1].lower() if leaf else "page"


def _actions_to_steps(actions: List[Tuple[str, dict]]) -> List[dict]:
    out: List[dict] = []
    tabs: List[str] = []

    def flush():
        if tabs:
            out.append({"action": "switch_tabs", "targets": list(tabs)})
            tabs.clear()

    for text, parsed in actions:
        kind = parsed["kind"]
        if kind == "switch_tabs":
            tab = _s(parsed["args"].get("tab"))
            if tab:
                tabs.append(tab)
            continue
        flush()
        args = parsed["args"]
        if kind in {"click", "click_dialog", "click_row"}:
            out.append({"action": "click", "target": _s(args.get("target"))})
        elif kind == "row_menu":
            out.append({"action": "row_menu", "row": int(args.get("row") or 0) - 1,
                        "target": _s(args.get("target"))})
        elif kind == "check_row":
            out.append({"action": "check_row", "row": int(args.get("row") or 0) - 1})
        elif kind == "fill":
            out.append({"action": "fill", "target": _s(args.get("field")),
                        "value": _s(args.get("value"))})
        elif kind == "select":
            out.append({"action": "select", "target": _s(args.get("field")),
                        "value": _s(args.get("value"))})
        elif kind == "reload":
            out.append({"action": "reload"})
        elif kind == "back":
            out.append({"action": "click", "target": "返回"})
        else:  # pragma: no cover - 上游已过滤
            raise _ConvertError(f"步骤不支持：{parsed.get('note')}（{text}）")
    flush()
    return out


# ---------------------------------------------------------------- 预期映射

def _exec_validation(a: str, _steps: List[dict]) -> Tuple[dict, Any, str]:
    return {"kind": "validation_message", "value": a}, a, "提示"


def _exec_visibility_true(a: str, _steps: List[dict]) -> Tuple[dict, Any, str]:
    return {"kind": "visibility", "value": a, "expected": True}, True, a


def _exec_visibility_false(a: str, _steps: List[dict]) -> Tuple[dict, Any, str]:
    return {"kind": "visibility", "value": a, "expected": False}, False, a


def _exec_visible_fields(a: str, _steps: List[dict]) -> Tuple[dict, Any, str]:
    fields = _split_items(a)
    return {"kind": "visible_fields", "fields": fields}, True, "列表列"


def _exec_field_value(f: str, v: str, _steps: List[dict]) -> Tuple[dict, Any, str]:
    return {"kind": "field_value_equals", "value": f, "expected": v}, v, f"字段：{f}"


def _exec_field_empty(f: str, _steps: List[dict]) -> Tuple[dict, Any, str]:
    return {"kind": "field_value_equals", "value": f, "expected": ""}, "", f"字段：{f}"


def _exec_field_length(f: str, n: str, steps: List[dict]) -> Tuple[dict, Any, str]:
    value = _last_fill_value(steps, f)
    if value is None:
        raise _ConvertError(f"字段「{f}」长度断言找不到对应的输入值")
    expected = value[: int(n)]
    return ({"kind": "field_value_equals", "value": f, "expected": expected},
            expected, f"字段：{f}")


def _exec_page_readonly(_a: str, _steps: List[dict]) -> Tuple[dict, Any, str]:
    return {"kind": "readonly", "expected": True}, True, "页面只读"


def _exec_enabled_false(b: str, _steps: List[dict]) -> Tuple[dict, Any, str]:
    return {"kind": "enabled", "value": b, "expected": False}, False, f"按钮：{b}"


def _exec_url_contains(a: str, _steps: List[dict]) -> Tuple[dict, Any, str]:
    return {"kind": "url_contains", "value": a}, a, "URL"


def _exec_count_text(n: str, _steps: List[dict]) -> Tuple[dict, Any, str]:
    text = f"共 {n} 条"
    return {"kind": "visibility", "value": text, "expected": True}, True, text


def _exec_row_count(a: str, n: str, _steps: List[dict]) -> Tuple[dict, Any, str]:
    selector = f"table tbody tr:has-text('{a}')"
    return {"kind": "count", "selector": selector, "value": int(n)}, int(n), f"行数：{a}"


def _exec_page_size(n: str, _steps: List[dict]) -> Tuple[dict, Any, str]:
    return {"kind": "page_size", "value": str(n)}, str(n), "每页条数"


_ORACLE_BUILDERS = {
    "validation_message": lambda args, steps: _exec_validation(args["a"], steps),
    "visibility_true": lambda args, steps: _exec_visibility_true(args["a"], steps),
    "visibility_false": lambda args, steps: _exec_visibility_false(args["a"], steps),
    "visible_fields": lambda args, steps: _exec_visible_fields(args["a"], steps),
    "field_value": lambda args, steps: _exec_field_value(args["f"], args["v"], steps),
    "field_empty": lambda args, steps: _exec_field_empty(args["f"], steps),
    "field_length": lambda args, steps: _exec_field_length(args["f"], args["n"], steps),
    "page_readonly": lambda args, steps: _exec_page_readonly("", steps),
    "enabled_false": lambda args, steps: _exec_enabled_false(args["b"], steps),
    "url_contains": lambda args, steps: _exec_url_contains(args["a"], steps),
    "count_text": lambda args, steps: _exec_count_text(args["n"], steps),
    "row_count": lambda args, steps: _exec_row_count(args["a"], args["n"], steps),
    "page_size": lambda args, steps: _exec_page_size(args["n"], steps),
}


def _oracle_from_expect(parsed: dict, steps: List[dict], index: int) -> dict:
    builder = _ORACLE_BUILDERS.get(parsed["kind"])
    if builder is None:
        raise _ConvertError(f"预期不支持：{parsed.get('note')}（{parsed.get('raw')}）")
    exec_shape, expected, subject = builder(parsed["args"], steps)
    return {
        "id": f"O{index}",
        "subject": subject or parsed.get("note") or "预期",
        "operator": "equals",
        "expected": expected,
        "proof": "ui",
        "exec": exec_shape,
    }


def _last_fill_value(steps: List[dict], field: str) -> Optional[str]:
    value = None
    for step in steps:
        if step.get("action") == "fill" and _s(step.get("target")) == field:
            value = _s(step.get("value"))
    return value


# ---------------------------------------------------------------- 恢复动作

_RECOVERY_RE = re.compile(r"^(?P<field>[^「」]+?)\s*改回「(?P<value>[^」]*)」$")


def _plan_recovery(item: ExportCase, cb: Casebook, row: Dict[str, Any],
                   segments: List[Dict[str, Any]], scene_urls: Dict[int, str],
                   preconditions: List[str]) -> None:
    if item.write_risk not in {"write", "delete"}:
        return
    recovery = _s(row.get("恢复动作"))
    if not recovery or recovery in {"—", "-", "无"}:
        raise _ConvertError("写操作缺少恢复动作，未生成 YAML")
    field = ""
    if "删除" in recovery:
        item.manual_teardown = {
            "kind": "manual",
            "reason": f"恢复方式涉及删除，执行器不自动删除：{recovery}",
            "suggested_steps": ["在执行环境人工删除本次新建/复制生成的数据"],
        }
        item.notes.append("该写操作会在测试环境新增数据，恢复需人工执行")
        return
    match = _RECOVERY_RE.match(recovery)
    if not match:
        item.manual_teardown = {
            "kind": "manual",
            "reason": f"恢复动作无法自动转换：{recovery}",
        }
        item.open_questions.append(f"恢复动作需人工确认：{recovery}")
        return
    field = match.group("field").strip()
    value = match.group("value")
    url = scene_urls[id(segments[0])]
    steps = [{"action": "page", "target": url},
             {"action": "fill", "target": field, "value": value},
             {"action": "click", "target": "保存"}]
    case = {
        "schema_version": 2,
        "case_id": f"TD-{item.source_id}",
        "title": f"{item.title}（数据恢复）",
        "traceability": {
            "requirements": [r for r in [_s(row.get("需求编号"))] if r],
            "rules": [],
            "risks": [],
        },
        "intent": {"under_test": f"{item.title} 恢复"},
        "preconditions": list(preconditions),
        "action": {"capability": f"teardown.{item.source_id.lower()}"},
        "write_risk": "write",
        "steps": steps,
        "oracles": [{
            "id": "O1",
            "subject": "保存成功",
            "operator": "equals",
            "expected": "保存成功",
            "proof": "ui",
            "exec": {"kind": "validation_message", "value": "保存成功"},
        }],
        "wait": {},
        "open_questions": [],
        "x_source_case": item.source_id,
        "x_notes": f"恢复动作：{recovery}",
    }
    item.teardowns.append(case)
