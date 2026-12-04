"""造数配方起草(通用、零业务):从已录制的接口流量(每次调用的请求 + 响应)归纳
"造出某状态要调哪些接口",产出 state_recipes 同格式的步骤草稿。

归纳规则(纯结构,不认业务):
  - 产出状态:成功写调用的响应 data 里,键名以 status/state 结尾、值为大写标识符的字段值;
  - 引用字段:目标调用请求体里取值是变量占位({{x}})、或是在别的调用响应里出现过的长字符串标识
    的键(如单号/版本号);普通字面量(版本号 1、空串)不算引用;
  - 创建调用:请求体里这些字段不是引用、而响应 data 顶层给出它们的成功写调用。
目标调用需要引用字段时,草稿 = [创建调用(capture 引用字段), 目标调用(引用字段改成 {{变量}})];
两步之间是否还需中间状态,流量里看不出,如实标 unknown_intermediate=true 交人审。

状态识别:成功写响应 data 里的状态字段(含嵌套 dict,键名以 status/state 结尾);列表行里的状态
只算"见过"(observed_states),不能当这次调用造出的状态。前置条件点名、但只在查询里见过、没有
对应写调用的状态,草稿标 requires_trigger=true、steps 为空,交人补造数或安排触发,不瞎编步骤。

产物只是候选,永远不闭合缺口:写进 gap_resolutions 模板的 value.drafted_candidates,status 仍为 pending。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

_STATE_VALUE = re.compile(r'^[A-Z][A-Z0-9_]{2,}$')
_IDENT = re.compile(r'[A-Z][A-Z0-9_]{2,}')
_SENSITIVE = ("password", "passwd", "secret", "token", "authorization", "cookie")
_WRITE = {"POST", "PUT", "PATCH", "DELETE"}


def _json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def load_observations(runs_dir) -> list[dict]:
    """runs/**/api_request.json + 同目录 api_response.json -> [{method,path,body,response,source}],按路径排序。"""
    out: list[dict] = []
    root = Path(runs_dir) if runs_dir else None
    if not root or not root.is_dir():
        return out
    for req_file in sorted(root.rglob("api_request.json")):
        req, resp = _json(req_file), _json(req_file.with_name("api_response.json"))
        if not isinstance(req, dict) or not req.get("url"):
            continue
        out.append({"method": str(req.get("method") or "GET").upper(),
                    "path": urlparse(str(req["url"])).path or str(req["url"]),
                    "body": req.get("body"), "response": resp,
                    "source": req_file.relative_to(root).parent.as_posix()})
    return out


def _data(resp: Any) -> dict:
    if not isinstance(resp, dict) or resp.get("success") is False:
        return {}
    data = resp.get("data")
    return data if isinstance(data, dict) else {}


def _iter_status_values(obj: Any, lists: bool):
    """收集 dict 里键名以 status/state 结尾、值为大写标识符的字段值。
    lists=False 时不进列表:列表元素是查询返回的行/明细,只能算"见过",不能当这次调用造出的状态。"""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, str):
                if k.lower().endswith(("status", "state")) and _STATE_VALUE.match(v):
                    yield v
            else:
                yield from _iter_status_values(v, lists)
    elif lists and isinstance(obj, list):
        for v in obj:
            if not isinstance(v, str):
                yield from _iter_status_values(v, lists)


def produced_states(resp: Any) -> list[str]:
    """成功写响应 data(含嵌套 dict)里的状态字段值;列表行里的状态不算本调用产出。"""
    return sorted(set(_iter_status_values(_data(resp), False)))


def observed_states(observations: list[dict]) -> dict[str, list[str]]:
    """任一响应(含查询/列表)里出现过的状态值 -> 录制来源。只说明"看见过",不代表能造出来。"""
    out: dict[str, set[str]] = {}
    for o in observations:
        for state in _iter_status_values(_data(o.get("response")), True):
            out.setdefault(state, set()).add(o["source"])
    return {state: sorted(sources) for state, sources in sorted(out.items())}


def _redact(body: Any) -> Any:
    if isinstance(body, dict):
        return {k: ("[redacted]" if any(s in k.lower() for s in _SENSITIVE) else _redact(v)) for k, v in body.items()}
    if isinstance(body, list):
        return [_redact(v) for v in body]
    return body


_PLACEHOLDER = re.compile(r'\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}')


def _is_ref(key: str, value: Any, seen: dict[str, set]) -> bool:
    if not isinstance(value, str):
        return False
    return bool(_PLACEHOLDER.search(value)) or (len(value) >= 6 and value in seen.get(key, ()))


def _unbound(steps: list[dict]) -> list[str]:
    """草稿步骤里引用了、但前序步骤没 capture 的变量(marker 由执行器提供)。"""
    bound, out = {"marker"}, set()
    for step in steps:
        out |= set(_PLACEHOLDER.findall(json.dumps(step.get("body"), ensure_ascii=False))) - bound
        bound |= set(step.get("capture") or {})
    return sorted(out)


def _step(obs: dict, body: Any = None, capture: dict | None = None) -> dict:
    step = {"method": obs["method"], "url": obs["path"]}
    body = _redact(obs["body"] if body is None else body)
    if isinstance(body, dict):
        body = {k: ("{{marker}}" if "idempot" in k.lower() else v) for k, v in body.items()}
    if body is not None:
        step["body"] = body
    if capture:
        step["capture"] = capture
    return step


def draft_state_recipes(observations: list[dict]) -> dict[str, dict]:
    """录制流量 -> {状态: {steps, observed_from, unknown_intermediate}}。确定性:同输入同输出。"""
    writes = [o for o in observations if o["method"] in _WRITE and _data(o["response"])]
    count: dict[tuple, int] = {}
    for o in writes:
        count[(o["method"], o["path"])] = count.get((o["method"], o["path"]), 0) + 1

    def rank(o: dict) -> tuple:  # 高频接口优先,同接口取最新一次录制
        return (-count[(o["method"], o["path"])], o["path"], o["method"], [-ord(c) for c in o["source"]])

    seen: dict[str, set] = {}
    for o in writes:
        for k, v in _data(o["response"]).items():
            if isinstance(v, str):
                seen.setdefault(k, set()).add(v)
    out: dict[str, dict] = {}
    for state in sorted({s for o in writes for s in produced_states(o["response"])}):
        candidates = []
        for target in sorted((o for o in writes if state in produced_states(o["response"])), key=rank):
            body = target["body"] if isinstance(target["body"], dict) else {}
            refs = sorted(k for k, v in body.items() if _is_ref(k, v, seen))
            if not refs:
                steps = [_step(target)]
                candidates.append((0, {"steps": steps, "observed_from": [target["source"]],
                                       "unknown_intermediate": False, "unbound_vars": _unbound(steps)}))
                continue
            creators = [o for o in sorted(writes, key=rank) if o is not target
                        and all(k in _data(o["response"]) and not _is_ref(k, (o["body"] or {}).get(k), seen)
                                for k in refs) and isinstance(o["body"], (dict, type(None)))]
            if not creators:
                continue
            creator = creators[0]
            linked = {k: (f"{{{{ref_{k}}}}}" if k in refs else v) for k, v in body.items()}
            steps = [_step(creator, capture={f"ref_{k}": f"data.{k}" for k in refs}), _step(target, linked)]
            candidates.append((1, {"steps": steps, "observed_from": [creator["source"], target["source"]],
                                   "unknown_intermediate": True, "unbound_vars": _unbound(steps)}))
        if candidates:
            out[state] = min(candidates, key=lambda c: c[0])[1]
    return out


def condition_state_names(condition: str) -> list[str]:
    """前置条件散文里点名的状态标识符(不要求已有配方)。"""
    return sorted(set(_IDENT.findall(condition or "")))


def condition_states(condition: str, drafted: dict[str, dict]) -> list[str]:
    """前置条件散文点名的、且有草稿的状态名。"""
    return [t for t in condition_state_names(condition) if t in drafted]


def observed_only_candidate(state: str, sources: list[str]) -> dict:
    """只在查询/详情响应里见过、录制流量里没有对应写调用的状态:诚实标"待触发",不给编造的步骤。"""
    return {"key": f"state_observed_draft:{state}", "state": state, "strategy": "state_transition",
            "requires_trigger": True, "observed_from": sorted(sources), "steps": [],
            "unknown_intermediate": True, "unbound_vars": []}


def _path_segments(path: str) -> list[str]:
    return [s for s in str(path).split("/") if s]


def _shared_prefix(path_a: str, path_b: str) -> int:
    n = 0
    for a, b in zip(_path_segments(path_a), _path_segments(path_b)):
        if a != b:
            break
        n += 1
    return n


def state_trigger_evidence(state: str, source_key: str, recipes: dict, observed: dict,
                           calls: dict[str, dict]) -> dict:
    """前置状态的可复核证据分级:有配方 / 仅观测 / 录制里从未出现。
    附上观测到它的调用、该用例录制里的写调用,以及全站点录制里路径前缀相近的写调用
    (纯结构匹配,只是候选触发面,不保证能造出该状态)。"""
    sources = sorted(observed.get(state) or [])
    observed_at = [{"source": s, **calls[s]} for s in sources if s in calls]
    marker = f"/cases/{source_key}/"
    case_writes = [{"source": s, **calls[s]} for s in sorted(calls)
                   if marker in f"/{s}/" and calls[s]["method"] in _WRITE]
    observed_paths = [item["path"] for item in observed_at]
    shared: dict[tuple[str, str], int] = {}
    for source in sorted(calls):
        call = calls[source]
        if call["method"] not in _WRITE:
            continue
        hit = max((_shared_prefix(call["path"], p) for p in observed_paths), default=0)
        if hit >= 3:
            shared[(call["method"], call["path"])] = hit
    triggers = [{"method": method, "path": path, "shared_segments": hit}
                for (method, path), hit in sorted(shared.items(), key=lambda kv: (-kv[1], kv[0][1], kv[0][0]))][:5]
    needs = []
    if not recipes.get(state) and not sources:
        needs.append("录制里从未出现该状态,需要补录制或人工造数")
    elif sources and not recipes.get(state):
        needs.append("只在查询里见过,缺对应写调用;候选触发接口需人工确认")
    return {"recipe": state in recipes, "observed": bool(sources), "observed_at": observed_at,
            "case_writes": case_writes, "candidate_triggers": triggers, "needs_review": needs}
