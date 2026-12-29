"""Phase 2 二.3 B4 page_state_model:页面状态机(零业务、确定性、纯逻辑)。

state    = url + route + dom 指纹(``observe_state`` / ``dom_fingerprint``);
transition = action + guard + expected effect;类型 ``dialog / async / route / loading / normal``。

* ``build_state_model(profile, actionmap=None, envmap=None)``:从 PageProfile(route/tabs/
  api_calls/dialogs) + 可选 actionmap / envmap 自动生成 states + transitions + 覆盖度;
* ``transition_allowed`` / ``apply_transition`` / ``check_order`` / ``check_action``:
  act 前校验 guard、act 后校验 transition;错序判 ``BLOCKED``,绝不盲点;
  每步带 ``expected_state`` / ``forbidden_state``。

本模块只提供机制:不认识任何具体业务词;页面事实全部来自 profile。
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import Any

SCHEMA_VERSION = 1
STATE_KINDS = ("normal", "dialog", "async", "route", "loading")
TRANSITION_TYPES = ("dialog", "async", "route", "loading", "normal")

ALLOWED = "ALLOWED"
BLOCKED = "BLOCKED"
UNMATCHED = "UNMATCHED"

_ASYNC_API_RE = re.compile(r"selectpage|/page\b|/list\b|/query\b|/search\b|/select\b", re.I)
_NON_WORD = re.compile(r"[^A-Za-z0-9]+")


def route_of(url: Any) -> str:
    """从 URL 取路由路径(去 scheme/host/query/fragment)。"""
    text = str(url or "").strip()
    text = re.sub(r"^[A-Za-z][A-Za-z0-9+.-]*://[^/]+", "", text)
    text = text.split("#", 1)[0].split("?", 1)[0].strip()
    if not text:
        return "/"
    if not text.startswith("/"):
        text = "/" + text
    return text


def route_key(route: Any) -> str:
    """路由的稳定 ASCII 键:取 url 路径并规整为 ``orders_list`` 这类标识。"""
    if isinstance(route, dict):
        raw = route.get("url") or route.get("page") or ""
    else:
        raw = route
    path = route_of(raw)
    key = _NON_WORD.sub("_", path).strip("_").lower()
    return key or "root"


def dom_fingerprint(text: Any) -> str:
    """DOM 文本指纹:NFKC + 空白归一后取 sha256 前 16 位;空文本返回空串。"""
    if not text:
        return ""
    normalized = unicodedata.normalize("NFKC", str(text))
    normalized = re.sub(r"\s+", " ", normalized).strip()
    if not normalized:
        return ""
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def observe_state(url: Any, dom_text: Any = "", *, route: str = "") -> dict[str, Any]:
    """把一次页面观察压成状态签名:url + route + dom 指纹。"""
    path = route or route_of(url)
    fingerprint = dom_fingerprint(dom_text)
    return {
        "url": str(url or ""),
        "route": path,
        "dom_fingerprint": fingerprint,
        "state_id": f"{path}#{fingerprint}",
    }


def _profile_dict(profile: Any) -> dict[str, Any]:
    if profile is None:
        return {}
    if isinstance(profile, dict):
        return profile
    for attr in ("data", "raw"):
        raw = getattr(profile, attr, None)
        if isinstance(raw, dict) and raw:
            return raw
    return {
        "site": getattr(profile, "site", ""),
        "base_url": getattr(profile, "base_url", ""),
    }


def _routes(data: dict[str, Any]) -> list[dict[str, str]]:
    routes: list[dict[str, str]] = []
    for item in data.get("routes") or []:
        if isinstance(item, dict):
            url = str(item.get("url") or "").strip()
            if not url:
                continue
            routes.append({"url": url, "page": str(item.get("page") or "")})
        elif isinstance(item, str) and item.strip():
            routes.append({"url": item.strip(), "page": ""})
    return routes


def _tabs(data: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for item in data.get("tabs") or []:
        if isinstance(item, str) and item.strip():
            out.append(item.strip())
        elif isinstance(item, dict) and str(item.get("name") or item.get("label") or "").strip():
            out.append(str(item.get("name") or item.get("label")).strip())
    return out


def _unique_routes(routes: list[dict[str, str]]) -> list[dict[str, str]]:
    """同 route_key 的多条 route(如不同 query 的同一路径)只保留第一条,避免重复状态/迁移。"""
    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for route in routes:
        key = route_key(route)
        if key in seen:
            continue
        seen.add(key)
        out.append(route)
    return out


def _unique_dialogs(dialogs: list[dict[str, str]]) -> list[dict[str, str]]:
    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for dialog in dialogs:
        if dialog["name"] in seen:
            continue
        seen.add(dialog["name"])
        out.append(dialog)
    return out


def _async_paths(data: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for call in data.get("api_calls") or []:
        if not isinstance(call, dict):
            continue
        path = str(call.get("path") or "").strip()
        if path and _ASYNC_API_RE.search(path) and path not in out:
            out.append(path)
    return out


def _dialogs(data: dict[str, Any]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for item in data.get("dialogs") or data.get("modals") or []:
        if isinstance(item, str) and item.strip():
            out.append({"name": item.strip(), "trigger": ""})
        elif isinstance(item, dict):
            name = str(item.get("name") or item.get("id") or "").strip()
            if not name:
                continue
            trigger = str(item.get("trigger") or item.get("control") or "").strip()
            out.append({"name": name, "trigger": trigger})
    return out


def _actionmap_stubs(actionmap: Any) -> list[dict[str, Any]]:
    if isinstance(actionmap, dict):
        raw = actionmap.get("stubs") if "stubs" in actionmap else actionmap.get("actions")
    else:
        raw = actionmap
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict)]


def _envmap_paths(envmap: Any) -> list[Any]:
    if isinstance(envmap, dict):
        raw = envmap.get("paths")
    else:
        raw = envmap
    if not isinstance(raw, list):
        return []
    return raw


def build_state_model(profile: Any, *, actionmap: Any = None,
                      envmap: Any = None) -> dict[str, Any]:
    """从 PageProfile(+ actionmap / envmap)自动生成页面状态机。"""
    data = _profile_dict(profile)
    routes = _unique_routes(_routes(data))
    tabs = list(dict.fromkeys(_tabs(data)))
    async_paths = _async_paths(data)
    dialogs = _unique_dialogs(_dialogs(data))

    states: list[dict[str, Any]] = []
    transitions: list[dict[str, Any]] = []
    normal_ids: list[str] = []
    loading_ids: list[str] = []
    async_ids: list[str] = []

    for route in routes:
        url = route["url"]
        key = route_key(route)
        normal_id = f"normal:{key}"
        loading_id = f"loading:{key}"
        normal_ids.append(normal_id)
        loading_ids.append(loading_id)
        states.append({"state_id": normal_id, "kind": "normal", "url": url,
                       "route": key, "dom_fingerprint": ""})
        states.append({"state_id": loading_id, "kind": "loading", "url": url,
                       "route": key, "dom_fingerprint": ""})
        transitions.append({
            "transition_id": f"open:{key}", "kind": "route",
            "action": {"action": "page", "target": url},
            "guard": {"states": ["*"]},
            "effect": {"navigate": url},
            "expected_state": loading_id, "forbidden_state": [],
        })
        transitions.append({
            "transition_id": f"ready:{key}", "kind": "loading",
            "action": {"action": "wait", "target": "network_idle"},
            "guard": {"states": [loading_id]},
            "effect": {"loaded": True},
            "expected_state": normal_id, "forbidden_state": [],
        })
        for tab in tabs:
            transitions.append({
                "transition_id": f"tab:{key}:{tab}", "kind": "normal",
                "action": {"action": "click", "target": tab},
                "guard": {"states": [normal_id]},
                "effect": {"tab_selected": tab},
                "expected_state": normal_id,
                "forbidden_state": [loading_id, *async_ids],
            })
        if async_paths:
            async_id = f"async:{key}"
            async_ids.append(async_id)
            states.append({"state_id": async_id, "kind": "async", "url": url,
                           "route": key, "dom_fingerprint": ""})
            for path in async_paths:
                transitions.append({
                    "transition_id": f"async:{key}:{path}", "kind": "async",
                    "action": {"action": "wait", "target": path},
                    "guard": {"states": [normal_id]},
                    "effect": {"api": path},
                    "expected_state": async_id, "forbidden_state": [loading_id],
                })
            transitions.append({
                "transition_id": f"async_done:{key}", "kind": "async",
                "action": {"action": "wait", "target": "response_observed"},
                "guard": {"states": [async_id]},
                "effect": {"api_settled": True},
                "expected_state": normal_id, "forbidden_state": [],
            })

    initial_state = normal_ids[0] if normal_ids else None
    dialog_ids: list[str] = []
    for dialog in dialogs:
        name = dialog["name"]
        dialog_id = f"dialog:{name}"
        dialog_ids.append(dialog_id)
        trigger = dialog["trigger"] or name
        states.append({"state_id": dialog_id, "kind": "dialog", "url": "",
                       "route": "", "dom_fingerprint": ""})
        transitions.append({
            "transition_id": f"dialog_open:{name}", "kind": "dialog",
            "action": {"action": "click", "target": trigger},
            "guard": {"states": list(normal_ids) or ["*"]},
            "effect": {"dialog_open": name},
            "expected_state": dialog_id,
            "forbidden_state": [*loading_ids, *async_ids],
        })
        transitions.append({
            "transition_id": f"dialog_close:{name}", "kind": "dialog",
            "action": {"action": "press", "value": "Escape"},
            "guard": {"states": [dialog_id]},
            "effect": {"dialog_closed": name},
            "expected_state": initial_state or dialog_id, "forbidden_state": [],
        })

    stubs = _actionmap_stubs(actionmap)
    fallback_state = (f"async:{route_key(routes[0])}" if routes and async_paths
                      else initial_state)
    for index, stub in enumerate(stubs):
        endpoint = stub.get("endpoint") if isinstance(stub.get("endpoint"), dict) else {}
        method = str(endpoint.get("method") or stub.get("method") or "POST").upper()
        url = str(endpoint.get("url") or stub.get("url") or stub.get("path") or "")
        body = stub.get("template_body") if isinstance(stub.get("template_body"), dict) else {}
        transitions.append({
            "transition_id": f"stub:{index}:{method}:{url}", "kind": "async",
            "action": {"action": "api", "method": method, "target": url},
            "guard": {"states": list(normal_ids) or ["*"]},
            "effect": {"stub": True, "template_keys": sorted(str(k) for k in body)},
            "expected_state": fallback_state, "forbidden_state": [],
        })

    paths = _envmap_paths(envmap)
    for index, path in enumerate(paths):
        transitions.append({
            "transition_id": f"env:{index}", "kind": "normal",
            "action": {"action": "choose", "value": path},
            "guard": {"states": [initial_state] if initial_state else ["*"]},
            "effect": {"choice": path},
            "expected_state": initial_state, "forbidden_state": [],
        })

    state_ids = {s["state_id"] for s in states}
    reachable = {initial_state} if initial_state else set()
    for transition in transitions:
        expected = transition.get("expected_state")
        if expected in state_ids:
            reachable.add(expected)
    total = len(state_ids)
    ratio = round(len(reachable & state_ids) / total, 4) if total else 0.0
    return {
        "schema_version": SCHEMA_VERSION,
        "site": str(data.get("site") or ""),
        "base_url": str(data.get("base_url") or ""),
        "initial_state": initial_state,
        "states": states,
        "transitions": transitions,
        "coverage": {
            "total": total,
            "reachable": len(reachable & state_ids),
            "ratio": ratio,
            "unreachable": sorted(state_ids - reachable),
        },
        "sources": {"actionmap": len(stubs), "envmap": len(paths)},
        "dialog_ids": dialog_ids,
    }


def find_transition(model: dict[str, Any], transition_id: str) -> dict[str, Any] | None:
    for transition in model.get("transitions") or []:
        if transition.get("transition_id") == transition_id:
            return transition
    return None


def _blocked(transition_id: str, current_state: Any, reason: str, *,
             expected_state: Any = None, forbidden_state: Any = None) -> dict[str, Any]:
    return {
        "allowed": False, "verdict": BLOCKED, "transition_id": transition_id,
        "state": current_state, "expected_state": expected_state,
        "forbidden_state": list(forbidden_state or []), "reason": reason,
    }


def transition_allowed(model: dict[str, Any], transition_id: str,
                       current_state: Any) -> dict[str, Any]:
    """act 前校验 guard:当前状态是否允许走这条迁移。"""
    transition = find_transition(model, transition_id)
    if transition is None:
        return _blocked(transition_id, current_state, "unknown transition")
    expected = transition.get("expected_state")
    forbidden = list(transition.get("forbidden_state") or [])
    if current_state in forbidden:
        return _blocked(transition_id, current_state,
                        f"guard blocked: forbidden state {current_state!r}",
                        expected_state=expected, forbidden_state=forbidden)
    guard_states = list((transition.get("guard") or {}).get("states") or [])
    if "*" not in guard_states and current_state not in guard_states:
        return _blocked(
            transition_id, current_state,
            f"guard not satisfied: state {current_state!r} not in {guard_states}",
            expected_state=expected, forbidden_state=forbidden)
    return {
        "allowed": True, "verdict": ALLOWED, "transition_id": transition_id,
        "state": current_state, "expected_state": expected,
        "forbidden_state": forbidden, "reason": "",
    }


def apply_transition(model: dict[str, Any], transition_id: str,
                     current_state: Any) -> dict[str, Any]:
    """act 后校验 transition:允许则推进到 expected_state,否则保持原状态并 BLOCKED。"""
    result = transition_allowed(model, transition_id, current_state)
    if not result["allowed"]:
        return {"verdict": BLOCKED, "transition_id": transition_id,
                "previous_state": current_state, "state": current_state,
                "expected_state": result["expected_state"], "reason": result["reason"]}
    next_state = result["expected_state"] if result["expected_state"] is not None else current_state
    return {"verdict": ALLOWED, "transition_id": transition_id,
            "previous_state": current_state, "state": next_state,
            "expected_state": result["expected_state"], "reason": ""}


def check_order(model: dict[str, Any], transition_ids: list[str], *,
                initial_state: Any = None) -> dict[str, Any]:
    """按序校验一串迁移;第一处 guard 不满足即 BLOCKED(错序检测)。"""
    state = initial_state if initial_state is not None else model.get("initial_state")
    visited: list[Any] = []
    for index, transition_id in enumerate(transition_ids or []):
        transition = find_transition(model, transition_id)
        if transition is None:
            return {"verdict": BLOCKED, "blocked_at": index, "transition_id": transition_id,
                    "state": state, "expected_state": None, "forbidden_state": [],
                    "reason": "unknown transition", "states": visited}
        checked = transition_allowed(model, transition_id, state)
        if not checked["allowed"]:
            return {"verdict": BLOCKED, "blocked_at": index, "transition_id": transition_id,
                    "state": state, "expected_state": checked["expected_state"],
                    "forbidden_state": checked["forbidden_state"],
                    "reason": checked["reason"], "states": visited}
        state = checked["expected_state"] if checked["expected_state"] is not None else state
        visited.append(state)
    return {"verdict": "OK", "blocked_at": None, "final_state": state, "states": visited}


_KIND_ALIASES = {"goto": "page", "navigate": "page"}
_TARGET_KEYS = ("target", "text", "label", "value", "key", "name", "url")


def _kind_of(action: dict[str, Any]) -> str:
    kind = str(action.get("action") or "").strip().lower()
    return _KIND_ALIASES.get(kind, kind)


def _action_target(action: dict[str, Any]) -> str:
    """动作的文本/目标:迁移里写 target,运行时动作可能是 text/label/key/url 等。"""
    for key in _TARGET_KEYS:
        value = action.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    for key in _TARGET_KEYS:
        value = action.get(key)
        if value is not None and not isinstance(value, str) and str(value).strip():
            return str(value).strip()
    return ""


def _action_matches(transition_action: dict[str, Any], action: dict[str, Any]) -> bool:
    if not isinstance(transition_action, dict) or not isinstance(action, dict):
        return False
    kind = _kind_of(action)
    if kind != _kind_of(transition_action):
        return False
    want = _action_target(transition_action)
    if not want:
        return True
    have = _action_target(action)
    if not have:
        # 迁移限定了目标而运行时动作没有任何可读文本(如只有 selector)→ 不归类
        return False
    if kind == "page":
        return route_of(have) == route_of(want)
    return have == want


def check_action(model: dict[str, Any], action: dict[str, Any],
                 current_state: Any) -> dict[str, Any]:
    """把一步 action 对应到状态机迁移并校验 guard;无匹配迁移返回 ``UNMATCHED``。"""
    matched = [t for t in model.get("transitions") or [] if _action_matches(t.get("action"), action)]
    if not matched:
        return {"allowed": False, "verdict": UNMATCHED, "transition_id": None,
                "state": current_state, "expected_state": None, "forbidden_state": [],
                "reason": "no transition matches action"}
    first_blocked: dict[str, Any] | None = None
    for transition in matched:
        result = transition_allowed(model, str(transition["transition_id"]), current_state)
        if result["allowed"]:
            return result
        if first_blocked is None:
            first_blocked = result
    return first_blocked or {"allowed": False, "verdict": BLOCKED, "transition_id": None,
                             "state": current_state, "expected_state": None,
                             "forbidden_state": [], "reason": "blocked"}


def initial_state_for(model: dict[str, Any], url: Any = "") -> Any:
    """按当前 url 找对应的 normal 状态(运行起点);找不到回退 model['initial_state']。"""
    route = route_of(url) if str(url or "").strip() else ""
    if route and route != "/":
        wanted = route_key(route)
        for state in model.get("states") or []:
            if state.get("kind") == "normal" and (
                    state.get("route") == wanted
                    or route_of(state.get("url")) == route):
                return state.get("state_id")
    return model.get("initial_state")


def advance_settled(model: dict[str, Any], current_state: Any) -> Any:
    """settle 之后把 loading 状态沿落定迁移(ready:*)推进到稳定状态;其它状态原样返回。"""
    states = {s.get("state_id"): s for s in model.get("states") or []}
    state = current_state
    seen = {state}
    while True:
        if (states.get(state) or {}).get("kind") != "loading":
            return state
        progressed = False
        for transition in model.get("transitions") or []:
            tid = str(transition.get("transition_id") or "")
            checked = transition_allowed(model, tid, state)
            if not checked["allowed"]:
                continue
            nxt = checked.get("expected_state")
            if nxt is None or nxt == state or nxt in seen:
                continue
            if (states.get(nxt) or {}).get("kind") == "loading":
                continue
            state = nxt
            seen.add(state)
            progressed = True
            break
        if not progressed:
            return state
