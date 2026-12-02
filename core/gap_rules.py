"""缺口判定规则(零业务),收口到 registry 的 "gap_rule" kind:证据类型 → 判定规则。

plan_onboarding 只管流程(逐用例逐层出绑定/判定、按前置条件分组出造数),"凭哪种证据算闭合"全由规则决定。
一条规则 = GapRule(stage, layer, priority, prepare, match, status, confidence):
  prepare(evidence) -> 预处理后的证据;假值 = 本次没有这种证据,规则不参与;
  stage="binding"  match(case, prepared) -> [目标] 或 [];命中即该层绑定闭合,状态 status、置信度 confidence;
  stage="oracle"   match(case, prepared, layer) -> bool;命中即该层判定闭合,状态 status;
  stage="fixture"  match(condition, consumers, prepared) -> (整组造数来源|None, {已自带造数的 case_id});
                   整组来源命中则该前置条件闭合;否则自带造数的用例不出缺口。
同 stage/layer 下按 (priority, key) 依次尝试,先命中者生效;已导入的人工核验资产恒优先于规则。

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


def active_rules(stage: str, evidence: dict | None) -> list[tuple[GapRule, Any]]:
    """本次证据下可用的规则(已 prepare),按 (priority, key) 排好。prepare 出错的规则当作不可用。"""
    out = []
    for key in registry.keys("gap_rule"):
        rule = registry.resolve("gap_rule", key)
        if not isinstance(rule, GapRule) or rule.stage != stage:
            continue
        try:
            prepared = rule.prepare(evidence or {})
        except Exception:  # noqa: BLE001
            continue
        if prepared:
            out.append((rule.priority, key, rule, prepared))
    return [(rule, prepared) for _p, _k, rule, prepared in sorted(out, key=lambda x: (x[0], x[1]))]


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
