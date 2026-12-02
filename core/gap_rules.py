"""缺口判定规则(零业务),收口到 registry 的 "gap_rule" kind:证据类型 → 判定规则。

plan_onboarding 只管流程(逐用例逐层出绑定/判定、按前置条件分组出造数),"凭哪种证据算闭合"全由规则决定。
一条规则 = GapRule(stage, layer, priority, prepare, match, status, confidence):
  prepare(evidence) -> 预处理后的证据;假值 = 本次没有这种证据,规则不参与;
  stage="binding"  match(case, prepared) -> [目标] 或 [];命中即该层绑定闭合,状态 status、置信度 confidence;
  stage="oracle"   match(case, prepared, layer) -> bool;命中即该层判定闭合,状态 status;
  stage="fixture"  match(condition, consumers, prepared) -> (整组造数来源|None, {已自带造数的 case_id});
                   整组来源命中则该前置条件闭合;否则自带造数的用例不出缺口。
同 stage/layer 下按 (priority, key) 依次尝试,先命中者生效;已导入的人工核验资产恒优先于规则。
规则出错当作未命中,不拖垮 onboard;每条规则的 active / hits / errors 写进 onboard_plugins.json 的 gap_rule 段。

新证据类型 = 一个 evidence_reader(证据从哪来)+ 一条 gap_rule(凭什么算闭合),整体放进
workspace/plugins/*.py 即生效,不改 framework / run_onboard。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from core import registry


@dataclass(frozen=True)
class GapRule:
    stage: str                     # binding / oracle / fixture
    layer: str                     # binding: api/ui/db/...;oracle: 层名或 "*";fixture: "fixture"
    priority: int
    prepare: Callable[[dict], Any]
    match: Callable[..., Any]
    status: str = ""
    confidence: float = 0.7


class RuleBook:
    """一次 plan 用到的全部规则:prepare/match 出错都隔离(当作未命中)并记账,命中次数可查。
    report() 写进 onboard_plugins.json,用来排查哪条规则没生效、哪条报错。"""

    _MAX_ERRORS = 5

    def __init__(self, evidence: dict | None):
        self._stats: dict[str, dict] = {}
        self._active: dict[str, list[tuple[str, GapRule, Any]]] = {}
        for key in registry.keys("gap_rule"):
            rule = registry.resolve("gap_rule", key)
            if not isinstance(rule, GapRule):
                self._stats[key] = {"key": key, "active": False, "hits": 0,
                                    "errors": [f"not a GapRule: {type(rule).__name__}"]}
                continue
            stat = self._stats[key] = {"key": key, "stage": rule.stage, "layer": rule.layer,
                                       "priority": rule.priority, "status": rule.status,
                                       "active": False, "hits": 0, "errors": []}
            try:
                prepared = rule.prepare(evidence or {})
            except Exception as exc:  # noqa: BLE001
                self._error(key, "prepare", exc)
                continue
            if prepared:
                stat["active"] = True
                self._active.setdefault(rule.stage, []).append((key, rule, prepared))
        for rules in self._active.values():
            rules.sort(key=lambda item: (item[1].priority, item[0]))

    def _error(self, key: str, phase: str, exc: Exception) -> None:
        errors = self._stats[key]["errors"]
        message = f"{phase}: {type(exc).__name__}: {exc}"
        if message not in errors and len(errors) < self._MAX_ERRORS:
            errors.append(message)

    def rules(self, stage: str) -> list[tuple[str, GapRule, Any]]:
        """某 stage 的可用规则 [(key, rule, prepared)],按 (priority, key) 排好。"""
        return self._active.get(stage, [])

    def match(self, key: str, rule: GapRule, *args, miss: Any = None) -> Any:
        """调 rule.match(*args)(参数按 stage 约定,含 prepared);出错返回 miss 并记账,命中计数。"""
        try:
            result = rule.match(*args)
        except Exception as exc:  # noqa: BLE001
            self._error(key, "match", exc)
            return miss
        if (result[0] if rule.stage == "fixture" and isinstance(result, tuple) else result):
            self._stats[key]["hits"] += 1
        return result

    def report(self) -> list[dict]:
        return [self._stats[key] for key in sorted(self._stats)]


def active_rules(stage: str, evidence: dict | None) -> list[tuple[GapRule, Any]]:
    """本次证据下可用的规则(已 prepare),按 (priority, key) 排好。prepare 出错的规则当作不可用。"""
    return [(rule, prepared) for _key, rule, prepared in RuleBook(evidence).rules(stage)]


def _by_case(mapping: dict, case) -> Any:
    return mapping.get(case.case_id) or mapping.get(case.source_key)


def _prose(case) -> str:
    return " ".join([case.title, case.preconditions, case.steps, case.expected])


# ---- 内置:api 绑定(探测可达 > 已核验规格 > 源码契约) ----

def _api_sets(evidence: dict) -> dict | None:
    from core.readiness import norm_endpoint
    reach = {norm_endpoint(str(e)) for e in (evidence.get("reachable") or [])} - {""}
    contract = {norm_endpoint(str(e)) for e in (evidence.get("contract_endpoints") or [])} - {""}
    spec = {str(cid): {norm_endpoint(str(e)) for e in (eps or [])} - {""}
            for cid, eps in (evidence.get("spec_endpoints") or {}).items()}
    return {"reach": reach, "contract": contract, "spec": spec}


def _case_endpoints(case, sets: dict) -> set[str]:
    from core.readiness import _endpoints_from_text
    return _endpoints_from_text(_prose(case)) | (_by_case(sets["spec"], case) or set())


def _covered_by(pool_key: str):
    def match(case, sets):
        from core.readiness import _endpoint_covered
        pool = sets[pool_key]
        return sorted(e for e in _case_endpoints(case, sets) if _endpoint_covered(e, pool))
    return match


registry.register("gap_rule", "api.probed", GapRule(
    "binding", "api", 10, lambda ev: (s := _api_sets(ev))["reach"] and s, _covered_by("reach"), "PROBED", 0.9))
registry.register("gap_rule", "api.spec", GapRule(
    "binding", "api", 20, lambda ev: (s := _api_sets(ev))["spec"] and s,
    lambda case, sets: sorted(_by_case(sets["spec"], case) or ()), "SPEC", 0.8))
registry.register("gap_rule", "api.contract", GapRule(
    "binding", "api", 30, lambda ev: (s := _api_sets(ev))["contract"] and s, _covered_by("contract"), "CONTRACT", 0.7))


def _recorded_prepare(evidence: dict) -> dict | None:
    """录制证据:{用例键: [{method, path}]}。优先带方法的 recorded_requests,兼容只有 path 的 recorded_calls。"""
    out: dict[str, dict[tuple[str, str], dict]] = {}

    def add(key: str, method: str, path: str) -> None:
        method, path = str(method or "").upper(), str(path or "")
        if path:
            out.setdefault(str(key), {})[(method, path)] = {"method": method, "path": path}

    requests = evidence.get("recorded_requests")
    if isinstance(requests, dict):
        for key, items in requests.items():
            for item in items or ():
                if isinstance(item, dict):
                    add(key, item.get("method") or "", item.get("path") or "")
                elif isinstance(item, str):
                    add(key, "", item)
    for key, paths in (evidence.get("recorded_calls") or {}).items():
        for path in paths or ():
            out.setdefault(str(key), {}).setdefault(("", str(path)), {"method": "", "path": str(path)})
    return {key: [items[k] for k in sorted(items)] for key, items in sorted(out.items()) if items} or None


_WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _recorded_match(case, recorded) -> list[str]:
    """该用例录制到的接口,首位即主接口:正文点名的 > 写方法(POST/PUT/PATCH/DELETE)> 读,再按路径排序。
    返回全部录制接口,便于审核人复核为什么选了这个。"""
    from core.readiness import _endpoint_covered, _endpoints_from_text, norm_endpoint
    items = _by_case(recorded, case) or []
    paths = {norm_endpoint(item["path"]) for item in items} - {""}
    if not paths:
        return []
    named = _endpoints_from_text(_prose(case))
    writes = {norm_endpoint(item["path"]) for item in items if item["method"] in _WRITE_METHODS}

    def rank(path: str) -> tuple:
        named_hit = any(_endpoint_covered(n, {path}) or _endpoint_covered(path, {n}) for n in named)
        return (0 if named_hit else 1, 0 if path in writes else 1, path)

    return sorted(paths, key=rank)


# 该用例自己跑过、录制下来的调用:实测发出的请求比文字推断更可靠,排在探测之后、规格之前
registry.register("gap_rule", "api.recorded", GapRule(
    "binding", "api", 15, _recorded_prepare, _recorded_match, "RECORDED", 0.85))


# ---- 内置:ui 绑定(已核验规格 > 页面结构) ----

registry.register("gap_rule", "ui.spec", GapRule(
    "binding", "ui", 10,
    lambda ev: {str(cid): str(e) for cid, e in (ev.get("spec_ui_entries") or {}).items() if e},
    lambda case, entries: [e] if (e := _by_case(entries, case)) else [], "SPEC", 0.8))


def _page_model_match(case, models) -> list[str]:
    from core.readiness import prose_page
    entry, _terms = prose_page(_prose(case), models)
    return [entry] if entry else []


registry.register("gap_rule", "ui.page_model", GapRule(
    "binding", "ui", 20,
    lambda ev: {str(e): [str(t) for t in (ts or [])] for e, ts in (ev.get("page_models") or {}).items()},
    _page_model_match, "PAGE_MODEL", 0.7))


# ---- 内置:db 绑定(库表结构) ----

def _schema_match(case, schema) -> list[str]:
    from core.readiness import prose_tables
    return prose_tables(_prose(case), schema)


registry.register("gap_rule", "db.schema", GapRule(
    "binding", "db", 10,
    lambda ev: {str(t): [str(c) for c in (cols or [])] for t, cols in (ev.get("schema_tables") or {}).items()},
    _schema_match, "SCHEMA", 0.7))


# ---- 内置:判定(已核验规格里该层有断言) ----

registry.register("gap_rule", "oracle.spec", GapRule(
    "oracle", "*", 10,
    lambda ev: {str(cid): set(layers or []) for cid, layers in (ev.get("spec_oracles") or {}).items()},
    lambda case, layers_by_case, layer: layer in (_by_case(layers_by_case, case) or ()), "SPEC"))


# ---- 内置:造数(已核验规格自带造数 > 状态配方) ----

def _spec_fixture_match(_condition, consumers, spec):
    covered = {c.case_id for c in consumers if _by_case(spec, c)}
    preps = sorted({_by_case(spec, c) or "" for c in consumers})
    return (f"spec:{preps[0]}" if preps and "" not in preps else None), covered


def _recipe_fixture_match(condition, _consumers, states):
    from core.readiness import condition_recipe_states
    hit = condition_recipe_states(condition, states)
    return ("state_recipe:" + ",".join(hit) if hit else None), set()


registry.register("gap_rule", "fixture.spec", GapRule(
    "fixture", "fixture", 10,
    lambda ev: {str(cid): str(src) for cid, src in (ev.get("spec_fixtures") or {}).items() if src},
    _spec_fixture_match))
registry.register("gap_rule", "fixture.state_recipe", GapRule(
    "fixture", "fixture", 20,
    lambda ev: {str(s).lower() for s in (ev.get("recipe_states") or [])},
    _recipe_fixture_match))
