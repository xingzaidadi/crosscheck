"""onboard 的两类可插拔能力(零业务),收口到 registry:

  evidence_reader  证据读取器:fn(ctx) -> {证据键: 值}。onboard 依次(按 key 排序)调用,结果并进 evidence,
                   交给 plan_onboarding 闭合缺口。内置证据键有
                   (reachable / contract_endpoints / spec_endpoints / spec_oracles / spec_ui_entries /
                   spec_fixtures / recipe_states / schema_tables / page_models / recorded_calls /
                   recorded_requests);同键多来源:列表取并集,映射先到先得。新证据类型要配一条 gap_rule(core/gap_rules)说明凭它怎么闭合缺口,
                   两者放同一个插件文件即可,不改 framework。
  gap_drafter      草稿生成器:GapDrafter(draft=fn, inputs=fn)。
                   inputs(ctx) -> 素材(可选;非空时并入输入指纹,素材变则 onboarding 目录变);
                   draft(ctx, inputs, gaps, cases) -> {"drafts": {gap_id: [候选]}, ...附加产物字段}。
                   候选只进 gap_resolutions 模板的 drafted_candidates,status 恒为 pending,永不闭合缺口;
                   附加字段与 drafts 一起写到 <key>_drafts.json。

内置实现在本模块登记;workspace/plugins/*.py 用 registry.register 追加,不改 run_onboard.py。
ctx = {"workspace": Path, "contracts": 路径|None, "spec_dirs": [Path]}。
单个插件出错不拖垮 onboard:记进报告(onboard_plugins.json),其余照常。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from core import registry


@dataclass(frozen=True)
class GapDrafter:
    draft: Callable[..., dict]
    inputs: Callable[[dict], Any] | None = None


def _merge(evidence: dict, contributed: dict) -> None:
    for key, value in contributed.items():
        old = evidence.get(key)
        if isinstance(old, list) and isinstance(value, list):
            evidence[key] = sorted(set(map(str, old)) | set(map(str, value)))
        elif isinstance(old, dict) and isinstance(value, dict):
            evidence[key] = {**value, **old}
        elif key not in evidence:
            evidence[key] = value


def read_evidence(ctx: dict, base: dict | None = None) -> tuple[dict | None, list[dict]]:
    """跑全部 evidence_reader,返回 (合并后的证据|None, 报告行)。"""
    evidence = dict(base) if base else None
    report = []
    for key in registry.keys("evidence_reader"):
        try:
            contributed = registry.resolve("evidence_reader", key)(ctx) or {}
        except Exception as exc:  # noqa: BLE001
            report.append({"key": key, "error": f"{type(exc).__name__}: {exc}"})
            continue
        if contributed:
            evidence = evidence if evidence is not None else {}
            _merge(evidence, contributed)
        report.append({"key": key, "contributed": sorted(contributed)})
    return evidence, report


def drafter_inputs(ctx: dict) -> tuple[dict, list[dict]]:
    """跑全部 gap_drafter 的 inputs,返回 ({key: 素材}, 出错报告)。"""
    out, errors = {}, []
    for key in registry.keys("gap_drafter"):
        drafter = registry.resolve("gap_drafter", key)
        try:
            out[key] = drafter.inputs(ctx) if drafter.inputs else None
        except Exception as exc:  # noqa: BLE001
            out[key] = None
            errors.append({"key": key, "error": f"{type(exc).__name__}: {exc}"})
    return out, errors


def draft_gaps(ctx: dict, inputs: dict, gaps: list[dict], cases: list) -> tuple[dict, dict, list[dict]]:
    """跑全部 gap_drafter,返回 (合并后的 {gap_id: [候选]}, {key: 产物}, 报告行)。
    只认真实存在的 gap_id、只收 dict 候选;同一缺口多个起草器的候选按 key 顺序拼接。"""
    known = {g["gap_id"] for g in gaps}
    merged: dict[str, list] = {}
    artifacts: dict[str, dict] = {}
    report = []
    for key in registry.keys("gap_drafter"):
        try:
            result = registry.resolve("gap_drafter", key).draft(ctx, inputs.get(key), gaps, cases) or {}
        except Exception as exc:  # noqa: BLE001
            report.append({"key": key, "error": f"{type(exc).__name__}: {exc}"})
            continue
        drafts = {gid: [c for c in items if isinstance(c, dict)]
                  for gid, items in (result.get("drafts") or {}).items() if gid in known and items}
        drafts = {gid: items for gid, items in drafts.items() if items}
        for gid, items in drafts.items():
            merged.setdefault(gid, []).extend(items)
        artifacts[key] = {"schema_version": 1, "status": "DRAFT_REQUIRES_REVIEW", "gaps": len(drafts),
                          "drafts": drafts, **{k: v for k, v in result.items() if k != "drafts"}}
        report.append({"key": key, "gaps": len(drafts)})
    return merged, artifacts, report


# ---- 内置证据读取器 ----

def _kb(ctx: dict) -> Path:
    return Path(ctx["workspace"]) / "knowledge_base"


@registry.register("evidence_reader", "recipe_states")
def _recipe_states(ctx: dict) -> dict:
    from core.readiness import recipe_states
    states = sorted(recipe_states(_kb(ctx) / "state_recipes"))
    return {"recipe_states": states} if states else {}


@registry.register("evidence_reader", "schema_tables")
def _schema_tables(ctx: dict) -> dict:
    from core.readiness import schema_tables
    tables = schema_tables(_kb(ctx) / "schema_map")
    return {"schema_tables": tables} if tables else {}


@registry.register("evidence_reader", "page_models")
def _page_models(ctx: dict) -> dict:
    from core.readiness import sitemap_page_models
    models = sitemap_page_models(_kb(ctx) / "sitemap")
    return {"page_models": models} if models else {}


@registry.register("evidence_reader", "contracts")
def _contracts(ctx: dict) -> dict:
    if not ctx.get("contracts"):
        return {}
    from core.framework import load_document
    from core.readiness import contract_endpoints
    return {"contract_endpoints": sorted(contract_endpoints(load_document(ctx["contracts"])))}


@registry.register("evidence_reader", "specs")
def _specs(ctx: dict) -> dict:
    spec_dirs = ctx.get("spec_dirs") or []
    if not spec_dirs:
        return {}
    from core.readiness import spec_endpoints, spec_fixture_cases, spec_oracle_layers, spec_ui_entries
    return {"spec_endpoints": {cid: sorted(eps) for cid, eps in spec_endpoints(spec_dirs).items()},
            "spec_oracles": spec_oracle_layers(spec_dirs),
            "spec_ui_entries": spec_ui_entries(spec_dirs),
            "spec_fixtures": spec_fixture_cases(spec_dirs, _kb(ctx) / "state_recipes")}


@registry.register("evidence_reader", "recorded_calls")
def _recorded_calls(ctx: dict) -> dict:
    from core.recorded_calls import load_recorded_calls
    calls = load_recorded_calls(Path(ctx["workspace"]) / "runs")
    if not calls:
        return {}
    return {"recorded_calls": {key: sorted({c["path"] for c in items}) for key, items in calls.items()},
            "recorded_requests": {key: [{"method": c["method"], "path": c["path"]} for c in items]
                                  for key, items in calls.items()}}


# ---- 内置草稿生成器 ----

def _ui_oracle_draft(ctx, _inputs, gaps, cases) -> dict:
    from core.ui_oracle_draft import draft_ui_oracles
    expected = {case.case_id: case.expected for case in cases}
    return {"drafts": {g["gap_id"]: drafted for g in gaps
                       if g["type"] == "ORACLE_REVIEW_REQUIRED" and g["layer"] == "ui"
                       for drafted in [draft_ui_oracles(expected.get(g["case_id"], ""))] if drafted}}


def _fixture_recipe_inputs(ctx: dict) -> dict:
    from core.fixture_draft import draft_state_recipes, load_observations, observed_states
    observations = load_observations(Path(ctx["workspace"]) / "runs")
    recipes, observed = draft_state_recipes(observations), observed_states(observations)
    calls = {o["source"]: {"method": o["method"], "path": o["path"]} for o in observations}
    return {"recipes": recipes, "observed": observed, "calls": calls} if recipes or observed else {}


def _fixture_recipe_draft(ctx, material, gaps, cases) -> dict:
    from core.fixture_draft import (condition_state_names, observed_only_candidate,
                                    state_trigger_evidence)
    material = material or {}
    recipes = material.get("recipes") or {}
    observed = material.get("observed") or {}
    calls = material.get("calls") or {}
    condition = {case.case_id: case.preconditions for case in cases}
    source_key = {case.case_id: case.source_key for case in cases}
    drafts, evidence = {}, {}
    for g in gaps:
        if g["type"] != "FIXTURE_MISSING":
            continue
        names = condition_state_names(condition.get(g["case_id"], ""))
        items = [{"key": f"state_recipe_draft:{s}", "state": s, **recipes[s]} for s in names if s in recipes]
        items += [observed_only_candidate(s, observed[s]) for s in names if s not in recipes and s in observed]
        if items:
            drafts[g["gap_id"]] = items
        states = {s: state_trigger_evidence(s, source_key.get(g["case_id"], ""), recipes, observed, calls)
                  for s in names}
        if states:
            evidence[g["gap_id"]] = states
    result = {"drafts": drafts, "recipes": recipes,
              "states": {gid: [d["state"] for d in items] for gid, items in drafts.items()}}
    if observed:
        result["observed_states"] = sorted(observed)
    if evidence:
        result["state_evidence"] = evidence
    return result


def _db_oracle_inputs(ctx: dict) -> dict:
    from core.db_oracle_draft import build_inputs
    return build_inputs(ctx["workspace"])


def _db_oracle_draft(ctx, material, gaps, cases) -> dict:
    from core.db_oracle_draft import draft_db_oracles
    drafts = draft_db_oracles(gaps, cases, material)
    return {"drafts": drafts, "gap_count": len(drafts)}


registry.register("gap_drafter", "ui_oracle", GapDrafter(draft=_ui_oracle_draft))
registry.register("gap_drafter", "fixture_recipe", GapDrafter(draft=_fixture_recipe_draft, inputs=_fixture_recipe_inputs))
registry.register("gap_drafter", "db_oracle", GapDrafter(draft=_db_oracle_draft, inputs=_db_oracle_inputs))
