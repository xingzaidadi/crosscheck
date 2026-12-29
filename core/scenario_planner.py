"""Phase 2 一.4 scenario_planner:场景描述 → step 序列确定性编译 + 自动拆分。

* ``parse_steps(text)`` / ``classify_step(text)``:把编号步骤文本解析成
  ``{"index","text","action","target","value"?}``;
* ``compile_scenario(text, profile=None)``:场景描述 → ``steps``(每步默认挂
  ``step_checkpoint``:page_health/url/dialog)+ ``oracles`` 草稿 + 与 PageProfile 的绑定报告;
* ``plan_scenarios(text, module=..., scenario_id=..., profile=...)``:按业务对象/写操作/
  角色切换把一段场景自动拆成 N 条 case_v2 草稿 + 1 个 suite_sequence 草稿
  (含变量推导 ``${seq.<step_id>.<output>}``、fail_policy 与 cleanup 建议)。

本模块只提供机制:动作词是通用 UI 动词,页面事实全部来自传入的 profile。
"""
from __future__ import annotations

import json
import re
from typing import Any

from core import scenario_taxonomy as _taxonomy
from core.page_state_model import route_of as _route_of
from core.step_checkpoint import DEFAULT_CHECKS

SCHEMA_VERSION = 1

ACTIONS = ("page", "click", "fill", "select", "commit", "verify", "role",
           "capture", "heading", "other")

_DEFAULT_CHECKPOINT = {"checks": list(DEFAULT_CHECKS)}

_HEADING_RE = re.compile(r"^(?:场景|用例|Scenario|Case)\s*[0-9A-Za-z]*\s*[:：]\s*(.+)$", re.I)
_NUMBER_PREFIX_RE = re.compile(r"^\s*(?:\(?\d+\s*[\.、\)）：:]|[-*•])\s*")
_ROLE_RE = re.compile(r"^(?:切换|更换)(?:角色|账号|用户)|^退出登录|^重新登录|^以.+?(?:角色|账号|身份)")
_COMMIT_START_RE = re.compile(
    r"^(?:提交|保存|删除|废弃|撤回|驳回|审核通过|审批通过|确认提交|确认保存|确定提交|submit|save|delete)",
    re.I)
_PAGE_RE = re.compile(r"^(?:打开|访问|进入|跳转到?|导航到?)")
_FILL_RE = re.compile(r"^(?:填写|输入|填入|录入)")
_SELECT_RE = re.compile(r"^(?:选择|勾选|选定|下拉选择)")
_CLICK_RE = re.compile(r"^(?:点击|点选|按下|点开)")
_VERIFY_RE = re.compile(r"^(?:校验|检查|断言|验证|确认|观察|查看|等待|核对)")
_CAPTURE_RE = re.compile(r"^(?:记录|获取|读取|截取)")
_WRITE_RE = re.compile(r"提交|保存|删除|废弃|撤回|驳回|审核通过|审批通过")
_PLACEHOLDER_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")

_VERB_PREFIXES = (
    "跳转到", "导航到", "切换角色为", "切换角色", "切换账号为", "切换账号",
    "更换角色", "更换账号", "退出登录", "重新登录",
    "打开", "访问", "进入", "跳转", "导航",
    "点击", "点选", "按下", "点开",
    "填写", "输入", "填入", "录入",
    "选择", "勾选", "选定", "下拉选择",
    "校验", "检查", "断言", "验证", "确认", "观察", "查看", "等待", "核对",
    "记录", "获取", "读取", "截取",
    "审核通过", "审批通过", "提交", "保存", "删除", "废弃", "撤回", "驳回",
)

_UI_ACTIONS = ("page", "click", "fill", "select", "commit")
_SPLIT_SEPARATORS = ("：", ":", "=", " 为 ", "为")


def classify_step(text: Any) -> str:
    """把一行步骤文本归类为动作类型(纯确定性词表)。"""
    value = str(text or "").strip()
    if not value:
        return "other"
    if _HEADING_RE.match(value):
        return "heading"
    if _ROLE_RE.search(value):
        return "role"
    if _COMMIT_START_RE.match(value):
        return "commit"
    if _PAGE_RE.match(value):
        return "page"
    if _FILL_RE.match(value):
        return "fill"
    if _SELECT_RE.match(value):
        return "select"
    if _CLICK_RE.match(value):
        return "click"
    if _VERIFY_RE.match(value):
        return "verify"
    if _CAPTURE_RE.match(value):
        return "capture"
    return "other"


def _strip_verb(text: str) -> str:
    value = str(text or "").strip()
    for prefix in _VERB_PREFIXES:
        if value.startswith(prefix):
            return value[len(prefix):].strip(" ：:，,。；;")
    return value.strip(" ：:，,。；;")


def _split_kv(text: str) -> tuple[str, str]:
    for separator in _SPLIT_SEPARATORS:
        if separator in text:
            target, value = text.split(separator, 1)
            return target.strip(" ：:，,。；;"), value.strip(" ：:，,。；;")
    return text.strip(" ：:，,。；;"), ""


def parse_steps(text: Any) -> list[dict[str, Any]]:
    """把场景描述切成步骤条目;heading 不计入步骤序号(index=0)。"""
    items: list[dict[str, Any]] = []
    number = 0
    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        heading = _HEADING_RE.match(line)
        if heading:
            items.append({"index": 0, "text": heading.group(1).strip(),
                          "action": "heading", "target": heading.group(1).strip()})
            continue
        line = _NUMBER_PREFIX_RE.sub("", line).strip()
        if not line:
            continue
        action = classify_step(line)
        rest = _strip_verb(line)
        item: dict[str, Any] = {"index": 0, "text": line, "action": action}
        if action in ("fill", "select"):
            target, value = _split_kv(rest)
            item["target"] = target
            item["value"] = value
        else:
            item["target"] = rest
        number += 1
        item["index"] = number
        items.append(item)
    return items


def _compile_items(items: list[dict[str, Any]], *, default_checkpoints: bool) -> dict[str, Any]:
    steps: list[dict[str, Any]] = []
    oracles: list[dict[str, Any]] = []
    notes: list[dict[str, Any]] = []
    write = False
    for item in items:
        action = item["action"]
        text = item["text"]
        target = item.get("target") or ""
        if action == "page":
            steps.append({"action": "page", "target": target})
        elif action == "click":
            steps.append({"action": "click", "target": target or text})
            if _WRITE_RE.search(text):
                write = True
        elif action == "fill":
            steps.append({"action": "fill", "target": target, "value": item.get("value", "")})
        elif action == "select":
            steps.append({"action": "select", "target": target, "value": item.get("value", "")})
        elif action == "commit":
            steps.append({"action": "click", "target": target or text})
            write = True
        elif action == "verify":
            subject = target or text
            oracles.append({
                "id": f"O-{len(oracles) + 1:03d}",
                "subject": subject,
                "operator": "contains",
                "expected": subject,
                "proof": "ui",
                "strength": "L1",
                "kind": "visible_text",
                "source": text,
            })
        elif action == "role":
            notes.append({"kind": "role", "value": target or text})
        elif action == "capture":
            notes.append({"kind": "capture", "text": text, "target": target})
        else:
            notes.append({"kind": "unparsed", "text": text})
    if default_checkpoints:
        for step in steps:
            step.setdefault("checkpoint", {"checks": list(_DEFAULT_CHECKPOINT["checks"])})
    return {"steps": steps, "oracles": oracles, "notes": notes, "write": write}


def _profile_dict(profile: Any) -> dict[str, Any]:
    if profile is None:
        return {}
    if isinstance(profile, dict):
        return profile
    for attr in ("data", "raw"):
        raw = getattr(profile, attr, None)
        if isinstance(raw, dict) and raw:
            return raw
    return {}


def _profile_tokens(profile: Any) -> tuple[set[str], set[str]]:
    data = _profile_dict(profile)
    tokens: set[str] = set()
    urls: set[str] = set()
    for route in data.get("routes") or []:
        if isinstance(route, dict) and route.get("url"):
            urls.add(_route_of(str(route["url"])))
        elif isinstance(route, str) and route.strip():
            urls.add(_route_of(route.strip()))
    for key in ("tabs", "columns", "known_texts", "row_actions"):
        for value in data.get(key) or []:
            if isinstance(value, str) and value.strip():
                tokens.add(value.strip())
            elif isinstance(value, dict):
                for field in ("name", "label", "text", "action"):
                    candidate = str(value.get(field) or "").strip()
                    if candidate:
                        tokens.add(candidate)
    controls = data.get("controls") or {}
    if isinstance(controls, dict):
        for value in controls.values():
            for item in (value if isinstance(value, list) else [value]):
                if isinstance(item, str) and item.strip():
                    tokens.add(item.strip())
    for dialog in data.get("dialogs") or data.get("modals") or []:
        if isinstance(dialog, str) and dialog.strip():
            tokens.add(dialog.strip())
        elif isinstance(dialog, dict):
            for field in ("name", "trigger"):
                candidate = str(dialog.get(field) or "").strip()
                if candidate:
                    tokens.add(candidate)
    return tokens, urls


def _token_match(target: str, tokens: set[str]) -> bool:
    if not target:
        return False
    for token in tokens:
        if target == token:
            return True
        if len(token) >= 2 and len(target) >= 2 and (token in target or target in token):
            return True
    return False


def binding_report(steps: list[dict[str, Any]], profile: Any) -> dict[str, Any]:
    """steps 与 PageProfile 的绑定报告:每个步骤 target 能否在 profile 里找到落点。"""
    tokens, urls = _profile_tokens(profile)
    total = len(steps or [])
    if not total:
        return {"total": 0, "bound": 0, "ratio": 0.0, "unbound": []}
    bound = 0
    unbound: list[str] = []
    for step in steps:
        action = str(step.get("action") or "")
        target = str(step.get("target") or "")
        if action == "page":
            ok = bool(target) and _route_of(target) in urls
        else:
            ok = _token_match(target, tokens)
        if ok:
            bound += 1
        else:
            unbound.append(target)
    return {"total": total, "bound": bound,
            "ratio": round(bound / total, 4) if total else 0.0, "unbound": unbound}


def compile_scenario(text: Any, profile: Any = None, *,
                     default_checkpoints: bool = True) -> dict[str, Any]:
    """场景描述 → 可执行 step 序列 + oracle 草稿 + 绑定报告(确定性编译)。"""
    items = [item for item in parse_steps(text) if item["action"] != "heading"]
    compiled = _compile_items(items, default_checkpoints=default_checkpoints)
    return {
        "steps": compiled["steps"],
        "oracles": compiled["oracles"],
        "notes": compiled["notes"],
        "write": compiled["write"],
        "binding": binding_report(compiled["steps"], profile),
    }


def _has_ui(group: dict[str, Any] | None) -> bool:
    if not group:
        return False
    return any(item["action"] in _UI_ACTIONS for item in group["items"])


def _split_groups(parsed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按写操作切分、按角色切换分块:写操作后开启新块,role 作为后续用例的前置。"""
    groups: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    pending_split = False

    def flush() -> None:
        nonlocal current
        if current and current["items"]:
            groups.append(current)
        current = None

    for item in parsed:
        action = item["action"]
        if action == "heading":
            flush()
            pending_split = False
            current = {"title": item["text"], "items": [], "role": None}
            continue
        if action == "role":
            if _has_ui(current):
                flush()
            if current is None:
                current = {"title": "", "items": [], "role": None}
            current["role"] = item.get("target") or item["text"]
            continue
        if pending_split and _has_ui(current) and action != "capture":
            flush()
            pending_split = False
        if current is None:
            current = {"title": "", "items": [], "role": None}
        current["items"].append(item)
        if action in ("click", "commit") and _WRITE_RE.search(item["text"]):
            pending_split = True
    flush()
    return groups


def _ascii_token(value: Any) -> str:
    token = re.sub(r"[^A-Za-z0-9_-]+", "-", str(value or "")).strip("-_")
    return token[:60]


def _case_title(first: str, last: str) -> str:
    head = str(first or "").strip()
    tail = str(last or "").strip()
    if not tail or tail == head:
        return head[:60] or "scenario case"
    return f"{head[:30]} → {tail[:30]}"


def _readiness(cases: list[dict[str, Any]], workspace: Any) -> dict[str, Any]:
    """复用 precondition_readiness.assess_preconditions,给出每条草稿用例的前置就绪度。"""
    from core.precondition_readiness import assess_preconditions

    return assess_preconditions(cases, workspace=workspace)


def plan_scenarios(text: Any, *, module: str = "", scenario_id: str = "",
                   profile: Any = None, default_checkpoints: bool = True,
                   cleanup: dict[str, Any] | None = None,
                   workspace: Any = None) -> dict[str, Any]:
    """场景描述 → N 条 case_v2 草稿 + 1 个 sequence 草稿 + 变量/清理建议。

    给出 ``workspace`` 时附 ``precondition_readiness``(复用 precondition_readiness 评估);
    不给出时不输出该键,保持旧版输出形状。
    """
    parsed = parse_steps(text)
    steps_total = sum(1 for item in parsed if item["action"] != "heading")
    prefix = _ascii_token(module) or "SCEN"
    flow_id = _ascii_token(scenario_id) or f"{prefix}-flow"
    if steps_total == 0:
        empty: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION, "scenario_id": flow_id, "module": str(module or ""),
            "steps_total": 0, "cases": [], "sequence": None,
            "binding": {"total": 0, "bound": 0, "ratio": 0.0, "unbound": []},
            "variables": [], "unresolved_variables": [], "cleanup_suggestion": None,
            "fail_policy": None, "notes": [],
        }
        if workspace is not None:
            empty["precondition_readiness"] = _readiness([], workspace)
        return empty

    groups = _split_groups(parsed)
    cases: list[dict[str, Any]] = []
    group_items: list[list[dict[str, Any]]] = []
    all_steps: list[dict[str, Any]] = []
    all_notes: list[dict[str, Any]] = []
    for position, group in enumerate(groups, 1):
        compiled = _compile_items(group["items"], default_checkpoints=default_checkpoints)
        case_id = f"{prefix}-C{position:02d}"
        title = group.get("title") or _case_title(group["items"][0]["text"],
                                                   group["items"][-1]["text"])
        case: dict[str, Any] = {
            "schema_version": 2,
            "case_id": case_id,
            "title": title,
            "traceability": {"requirements": [], "rules": [], "risks": []},
            "intent": {"target_object": str(module or "scenario"),
                       "target_action": "scenario_flow", "scenario": "",
                       "under_test": title},
            "preconditions": [],
            "action": {"capability": "ui_run", "inputs": {}},
            "steps": compiled["steps"],
            "oracles": compiled["oracles"],
            "wait": {},
            "open_questions": [],
            "issues": [],
            "status": "draft",
            "source": {"scenario": flow_id,
                       "steps": "\n".join(item["text"] for item in group["items"]),
                       "expected": "\n".join(o["expected"] for o in compiled["oracles"])},
            "generator": {"name": "scenario_planner", "version": 1},
        }
        if group.get("role"):
            case["role"] = group["role"]
            case["preconditions"] = [f"role:{group['role']}"]
        if compiled["write"]:
            case["cleanup_required"] = True
            if isinstance(cleanup, dict) and cleanup:
                case["risk"] = "write"
                case["cleanup"] = json.loads(json.dumps(cleanup))
        else:
            case["risk"] = "read_only"
        scenario_type = _taxonomy.infer_scenario_type(case)
        case["scenario_type"] = scenario_type
        case["intent"]["scenario"] = scenario_type
        cases.append(case)
        group_items.append(group["items"])
        all_steps.extend(compiled["steps"])
        all_notes.extend(compiled["notes"])

    any_write = any(case.get("cleanup_required") for case in cases)
    sequence_steps = [{"step_id": f"S{position}", "case_key": case["case_id"], "inputs": {}}
                      for position, case in enumerate(cases, 1)]
    producers: dict[str, str] = {}
    variables: list[dict[str, str]] = []
    unresolved: list[str] = []
    for position, items in enumerate(group_items, 1):
        step_id = f"S{position}"
        for item in items:
            if item["action"] == "capture":
                for name in _PLACEHOLDER_RE.findall(item["text"]):
                    producers.setdefault(name, step_id)
        seen_here: list[str] = []
        for item in items:
            for name in _PLACEHOLDER_RE.findall(item["text"]):
                if name not in seen_here:
                    seen_here.append(name)
        for name in seen_here:
            producer = producers.get(name)
            if producer is None:
                if name not in unresolved:
                    unresolved.append(name)
            elif producer == step_id:
                continue
            else:
                placeholder = f"${{seq.{producer}.{name}}}"
                sequence_steps[position - 1]["inputs"][name] = placeholder
                entry = {"name": name, "from_step": producer, "placeholder": placeholder}
                if entry not in variables:
                    variables.append(entry)

    sequence: dict[str, Any] = {
        "sequence_id": f"{prefix}-SEQ-01",
        "goal": f"{module or 'scenario'} flow: {len(cases)} cases from {steps_total} steps",
        "steps": sequence_steps,
        "fail_policy": "stop" if any_write else "continue",
        "cleanup_scope": "sequence" if any_write else "case",
    }
    cleanup_suggestion = None
    if any_write:
        cleanup_suggestion = {
            "scope": "sequence",
            "marker": "AUTOTEST_${run}",
            "required": True,
            "note": "write cases need cleanup contract (allowed_tables/targets/marker) before execution",
        }
    result = {
        "schema_version": SCHEMA_VERSION,
        "scenario_id": flow_id,
        "module": str(module or ""),
        "steps_total": steps_total,
        "cases": cases,
        "sequence": sequence,
        "binding": binding_report(all_steps, profile),
        "variables": variables,
        "unresolved_variables": unresolved,
        "cleanup_suggestion": cleanup_suggestion,
        "fail_policy": sequence["fail_policy"],
        "notes": all_notes,
    }
    if workspace is not None:
        result["precondition_readiness"] = _readiness(cases, workspace)
    return result
