"""可解释风险评分(risk_score):按规则把用例分成 P0–P3,人工 level 永远优先。

规则版公式(每个因子都会在 ``reasons`` 里留下一条可读理由):

    score = 基础分
            × 模块关键度(配置表,默认中)
            × 状态/权限/数据复杂度(write / permission / 状态流转)
            × 场景类型权重(happy / negative / boundary / permission / idempotency)
            × 历史缺陷密度(可选输入文件,缺省 1.0)
            × 跨层加权(required_layers 中非 ui 层数量)

风险分只给建议 ``risk_priority``;用例自带的人工 ``level`` 永远优先,不会被改写。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


PRIORITIES = ("P0", "P1", "P2", "P3")
_RANK = {name: index for index, name in enumerate(PRIORITIES)}
_BASE_SCORE = 50.0

_CRITICALITY = {"low": 0.8, "medium": 1.0, "high": 1.3, "critical": 1.6}
_CRITICALITY_ALIASES = {
    "low": "low", "低": "low",
    "medium": "medium", "mid": "medium", "中": "medium",
    "high": "high", "高": "high",
    "critical": "critical", "关键": "critical",
}

_SCENARIO_WEIGHTS = {
    "happy": 1.0,
    "boundary": 1.3,
    "idempotency": 1.35,
    "negative": 1.4,
    "permission": 1.5,
    # Phase 1 二.2 scenario_taxonomy 扩展的 3 类(旧名 happy/idempotency 继续兼容)。
    "eventual": 1.35,
    "recovery": 1.4,
    "concurrency": 1.45,
}
_SCENARIO_ALIASES = {
    "happy": "happy", "正常": "happy", "正向": "happy", "正例": "happy",
    "positive": "happy", "正向场景": "happy",
    "boundary": "boundary", "边界": "boundary", "临界": "boundary",
    "idempotency": "idempotency", "幂等": "idempotency",
    "idempotent": "idempotency", "幂等性": "idempotency",
    "negative": "negative", "负向": "negative", "反例": "negative", "异常": "negative",
    "permission": "permission", "权限": "permission",
    "concurrency": "concurrency", "并发": "concurrency",
    "recovery": "recovery", "恢复": "recovery", "故障恢复": "recovery", "回滚": "recovery",
    "eventual": "eventual", "最终一致": "eventual", "最终一致性": "eventual", "异步": "eventual",
}

# 复杂度:在 1.0 基础上按写操作 / 权限 / 状态流转叠加。
_COMPLEXITY_WEIGHTS = {"write": 0.30, "permission": 0.20, "workflow": 0.25}
_CROSS_LAYER_STEP = 0.15
_CROSS_LAYER_CAP = 3
_DEFECT_HISTORY_STEP = 0.10
_DEFECT_HISTORY_CAP = 0.50

_DEFAULT_THRESHOLDS = {"P0": 100.0, "P1": 75.0, "P2": 55.0}
_BOUNDARY_HINT = re.compile(r"边界|临界|上限|下限|最大值|最小值|空值|空串|超长|boundary", re.I)


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple, set)):
        return ",".join(str(item) for item in value)
    return str(value)


def _field(case: Any, *names: str, default: Any = "") -> Any:
    for name in names:
        if isinstance(case, dict):
            if name in case and case[name] not in (None, ""):
                return case[name]
        else:
            value = getattr(case, name, None)
            if value not in (None, ""):
                return value
    return default


def _case_id(case: Any) -> str:
    return _text(_field(case, "case_id", "id")).strip()


def _module(case: Any) -> str:
    return _text(_field(case, "category", "module")).strip()


def _tags(case: Any) -> str:
    return _text(_field(case, "tags"))


def _risk(case: Any) -> str:
    risk = _text(_field(case, "risk")).strip().lower()
    if _field(case, "write_risk", default=False) is True:
        return "write"
    return risk


def _level(case: Any) -> str:
    if isinstance(case, dict):
        return _text(case.get("level")).strip()
    return _text(getattr(case, "level", "")).strip()


def _case_text(case: Any) -> str:
    """给风险规则看的文本:散文用例取字段,编译用例额外带 steps/oracles。"""
    parts = [_text(_field(case, *names)) for names in (
        ("name", "title"), ("module", "category"), ("tags",), ("preconditions",),
        ("notes",), ("steps_text",), ("expected_text",), ("risk",),
    )]
    if isinstance(case, dict):
        for key in ("steps", "oracles", "api_calls", "cleanup"):
            if case.get(key) not in (None, "", [], {}):
                parts.append(json.dumps(case[key], ensure_ascii=False, default=str))
    return "\n".join(part for part in parts if part)


def _parse_tags(raw: Any) -> list[str]:
    tokens = re.split(r"[,，;；\s]+", _text(raw).strip())
    return [token.strip().lower() for token in tokens if token.strip()]


def _resolve_criticality(module: str, table: dict | None) -> tuple[str, float, str]:
    raw = None
    matched = ""
    if isinstance(table, dict) and table:
        if module and module in table:
            raw, matched = table[module], module
        elif module:
            keys = sorted((str(key) for key in table if str(key)),
                          key=lambda item: (-len(item), item))
            for key in keys:
                if module == key or module.startswith(key + "/"):
                    raw, matched = table.get(key), key
                    break
    if raw is None:
        return "medium", _CRITICALITY["medium"], "默认"
    if isinstance(raw, bool):
        raise ValueError(f"模块关键度配置非法: {raw!r}")
    if isinstance(raw, (int, float)):
        value = float(raw)
        if value <= 0:
            raise ValueError(f"模块关键度配置必须为正数: {raw!r}")
        return f"{value:g}", value, f"配置表:{matched}"
    label = _CRITICALITY_ALIASES.get(str(raw).strip().lower())
    if not label:
        raise ValueError(f"未知模块关键度配置: {raw!r}")
    return label, _CRITICALITY[label], f"配置表:{matched}"


def _lookup_key(table: dict | None, case_id: str, module: str) -> tuple[Any, str]:
    if not isinstance(table, dict) or not table:
        return 0, ""
    if case_id and case_id in table:
        return table[case_id], case_id
    if module:
        keys = sorted((str(key) for key in table if str(key)),
                      key=lambda item: (-len(item), item))
        for key in keys:
            if module == key or module.startswith(key + "/"):
                return table.get(key), key
    return 0, ""


def _defect_count(value: Any) -> float:
    if isinstance(value, bool):
        raise ValueError(f"历史缺陷密度必须是数字: {value!r}")
    try:
        count = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"历史缺陷密度必须是数字: {value!r}") from exc
    if count < 0:
        raise ValueError(f"历史缺陷密度不能为负数: {value!r}")
    return count


def _thresholds(thresholds: dict | None) -> dict[str, float]:
    merged = dict(_DEFAULT_THRESHOLDS)
    if thresholds:
        if not isinstance(thresholds, dict):
            raise ValueError("thresholds 必须是对象")
        for key, value in thresholds.items():
            name = str(key).strip().upper()
            if name not in ("P0", "P1", "P2"):
                raise ValueError(f"未知阈值级别 {key!r},只支持 P0/P1/P2")
            if isinstance(value, bool):
                raise ValueError(f"阈值 {name} 必须是数字")
            try:
                merged[name] = float(value)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"阈值 {name} 必须是数字") from exc
    if not (merged["P0"] >= merged["P1"] >= merged["P2"] > 0):
        raise ValueError("threshold 必须满足 P0 >= P1 >= P2 > 0")
    return merged


def priority_for(score: Any, thresholds: dict | None = None) -> str:
    """分数 → P0–P3;闭区间边界(score >= 阈值即命中该级)。"""
    limits = _thresholds(thresholds)
    if isinstance(score, bool):
        raise ValueError("score 必须是数字")
    try:
        value = float(score)
    except (TypeError, ValueError) as exc:
        raise ValueError("score 必须是数字") from exc
    for name in ("P0", "P1", "P2"):
        if value >= limits[name]:
            return name
    return "P3"


def normalize_priority(value: Any) -> str:
    """规范成 P0–P3;无法识别返回空串(由调用方决定是否报错)。"""
    text = str(value or "").strip().upper()
    return text if text in _RANK else ""


def _explicit_scenario(case: Any) -> str:
    """用例显式声明的场景类型(scenario_type / intent.scenario),归一为内部名。"""
    if not isinstance(case, dict):
        return ""
    raw_values: list[Any] = [case.get("scenario_type")]
    intent = case.get("intent")
    if isinstance(intent, dict):
        raw_values.append(intent.get("scenario"))
    for raw in raw_values:
        token = str(raw or "").strip().lower()
        if token and token in _SCENARIO_ALIASES:
            return _SCENARIO_ALIASES[token]
    return ""


def _scenario_type(tags_raw: Any, intents: list[str], text: str,
                   explicit: str = "") -> str:
    if explicit and explicit in _SCENARIO_WEIGHTS:
        return explicit
    matched = []
    for token in _parse_tags(tags_raw):
        scenario = _SCENARIO_ALIASES.get(token)
        if scenario:
            matched.append(scenario)
    if matched:
        return sorted(matched, key=lambda item: (-_SCENARIO_WEIGHTS[item], item))[0]
    if _BOUNDARY_HINT.search(text or ""):
        return "boundary"
    if "permission" in intents:
        return "permission"
    if "negative" in intents:
        return "negative"
    return "happy"


def score_case(case: Any, *, intents: list[str] | None = None,
               required_layers: list[str] | None = None, text: str | None = None,
               module_criticality: dict | None = None,
               defect_history: dict | None = None,
               thresholds: dict | None = None) -> dict[str, Any]:
    """给一条用例打可解释风险分,返回 {score, priority, reasons[], factors{}}。"""
    case_text = text if text is not None else _case_text(case)
    if intents is None or required_layers is None:
        from core.suite_plan import classify_text
        derived_intents, derived_layers = classify_text(case_text)
        if intents is None:
            intents = derived_intents
        if required_layers is None:
            required_layers = derived_layers
    intents = list(dict.fromkeys(str(item) for item in intents))
    layers = list(dict.fromkeys(str(item) for item in required_layers))

    module = _module(case)
    crit_label, crit_mult, crit_source = _resolve_criticality(module, module_criticality)

    write = "write" in intents or _risk(case) == "write"
    permission = "permission" in intents
    workflow = "workflow" in intents
    complexity = 1.0
    if write:
        complexity += _COMPLEXITY_WEIGHTS["write"]
    if permission:
        complexity += _COMPLEXITY_WEIGHTS["permission"]
    if workflow:
        complexity += _COMPLEXITY_WEIGHTS["workflow"]

    scenario = _scenario_type(_tags(case), intents, case_text,
                              explicit=_explicit_scenario(case))
    scenario_weight = _SCENARIO_WEIGHTS[scenario]

    raw_defects, defect_key = _lookup_key(defect_history, _case_id(case), module)
    if defect_key:
        count = _defect_count(raw_defects)
        history = 1.0 + min(_DEFECT_HISTORY_CAP, _DEFECT_HISTORY_STEP * count)
        defect_source = "input"
    else:
        count = 0
        history = 1.0
        defect_source = "default"

    non_ui = [layer for layer in layers if layer not in {"ui", "manual"}]
    cross_layer = 1.0 + _CROSS_LAYER_STEP * min(_CROSS_LAYER_CAP, len(non_ui))

    score = round(_BASE_SCORE * crit_mult * complexity * scenario_weight * history
                  * cross_layer, 2)
    priority = priority_for(score, thresholds)

    reasons = [
        f"模块关键度: {module or '未指定'} = {crit_label}(×{crit_mult:.2f}, 来源: {crit_source})",
        (f"状态/权限/数据复杂度: 写={'是' if write else '否'}、"
         f"权限={'是' if permission else '否'}、状态流转={'是' if workflow else '否'}"
         f" → ×{complexity:.2f}"),
        f"场景类型: {scenario}(×{scenario_weight:.2f})",
        (f"历史缺陷密度: {count:g} 条(命中 {defect_key}) → ×{history:.2f}"
         if defect_key else "历史缺陷密度: 无输入,默认 ×1.00"),
        f"跨层加权: 需执行层 {','.join(layers) or '未声明'} → ×{cross_layer:.2f}",
    ]
    return {
        "score": score,
        "priority": priority,
        "reasons": reasons,
        "factors": {
            "module_criticality": {
                "module": module, "level": crit_label,
                "multiplier": round(crit_mult, 4), "source": crit_source},
            "complexity": {
                "write": write, "permission": permission, "workflow": workflow,
                "layers": layers, "multiplier": round(complexity, 4)},
            "scenario": {"type": scenario, "multiplier": scenario_weight},
            "defect_density": {
                "count": count, "multiplier": round(history, 4),
                "source": defect_source},
            "cross_layer": {"layers": layers, "multiplier": round(cross_layer, 4)},
        },
    }


def score_v2_case(case: dict, *, module_criticality: dict | None = None,
                  defect_history: dict | None = None,
                  thresholds: dict | None = None) -> dict[str, Any]:
    """给编译后的 v2 用例打分(步骤/断言层信息一并参与复杂度与跨层加权)。"""
    from core.suite_plan import classify_text

    text = _case_text(case)
    intents, layers = classify_text(text)
    explicit = case.get("required_layers") or case.get("requested_layers")
    if isinstance(explicit, (list, tuple)) and explicit:
        layers = [str(item) for item in explicit]
    else:
        layers = list(layers)
    if case.get("write_risk") is True or _risk(case) == "write":
        if "write" not in intents:
            intents.append("write")
        if not layers or layers == ["manual"]:
            layers = ["api", "db"]
    for oracle in case.get("oracles") or []:
        if not isinstance(oracle, dict):
            continue
        proof = str(oracle.get("proof") or "")
        if proof in {"ui", "api", "db", "event"} and proof not in layers:
            layers.append(proof)
    if case.get("api_calls") and "api" not in layers:
        layers.append("api")
    return score_case(case, intents=intents, required_layers=layers, text=text,
                      module_criticality=module_criticality,
                      defect_history=defect_history, thresholds=thresholds)


def load_risk_config(path: str | Path | None = None) -> dict[str, dict]:
    """读取可选风险配置(yaml/json):module_criticality 与 defect_history。"""
    empty = {"module_criticality": {}, "defect_history": {}}
    if not path:
        return empty
    target = Path(path)
    if not target.is_file():
        raise FileNotFoundError(f"风险配置不存在: {path}")
    text = target.read_text(encoding="utf-8")
    if target.suffix.lower() == ".json":
        data: Any = json.loads(text)
    else:
        import yaml
        data = yaml.safe_load(text)
    if data is None:
        return empty
    if not isinstance(data, dict):
        raise ValueError("风险配置顶层必须是对象(含 module_criticality / defect_history)")
    criticality = data.get("module_criticality") or {}
    history = data.get("defect_history") or {}
    if not isinstance(criticality, dict) or not isinstance(history, dict):
        raise ValueError("module_criticality 与 defect_history 必须是对象")
    return {"module_criticality": dict(criticality), "defect_history": dict(history)}


def effective_priority(case: Any, risk: dict | None) -> str:
    """用于过滤的有效优先级:人工 level 永远优先,否则取 risk_score 建议。"""
    manual = normalize_priority(_level(case))
    if manual:
        return manual
    suggestion = normalize_priority((risk or {}).get("priority"))
    return suggestion or "P3"


def _validate_top(top: Any) -> int | None:
    if top is None:
        return None
    if isinstance(top, bool) or not isinstance(top, int) or top < 1:
        raise ValueError("--top 必须为正整数")
    return top


def _validate_min_priority(min_priority: Any) -> str | None:
    if min_priority in (None, ""):
        return None
    value = normalize_priority(min_priority)
    if not value:
        raise ValueError("--min-priority 必须是 P0/P1/P2/P3")
    return value


def select_indices(cases: list[Any], risks: list[dict], *, top: int | None = None,
                   min_priority: str | None = None) -> list[int]:
    """过滤/截断索引:先按有效优先级过滤,再按分数取最高 top 条(保持原顺序)。"""
    if len(cases) != len(risks):
        raise ValueError("cases 与 risks 长度不一致")
    wanted_top = _validate_top(top)
    minimum = _validate_min_priority(min_priority)
    indices = list(range(len(cases)))
    if minimum:
        limit = _RANK[minimum]
        indices = [index for index in indices
                   if _RANK[effective_priority(cases[index], risks[index])] <= limit]
    if wanted_top is not None:
        ranked = sorted(indices,
                        key=lambda index: (-float((risks[index] or {}).get("score") or 0.0),
                                           index))
        indices = sorted(ranked[:wanted_top])
    return indices


def select_cases(cases: list[Any], risks: list[dict], *, top: int | None = None,
                 min_priority: str | None = None) -> list[Any]:
    return [cases[index] for index in select_indices(
        cases, risks, top=top, min_priority=min_priority)]
