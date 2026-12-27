"""Phase 1 一.3 llm_requirement:受护栏约束的 LLM 条目抽取(G1–G9)。

  G1 严格 schema:字段缺失/多余即 rejected(SCHEMA_INVALID);
  G2 source_quote 必须是源文档精确子串(空白归一化),否则 rejected(QUOTE_NOT_FOUND);
  G3 输出一律 draft;
  G4 不编造:不可验证的候选进 rejected + open_questions;
  G5 幂等与缓存:相同输入 hash 复用,记录 prompt/model/version/temperature/token;
  G6 评测集门禁在 evalset 侧执行(本模块只产出可评测的草稿条目);
  G7 开关与预算:llm.enabled + llm.features.requirement_extract + llm.model +
     llm.budget,默认关闭;环境变量 VTA_LLM_ENABLED / VTA_LLM_FEATURE_* 可显式开启;
  G8 数据合规:提示词前脱敏(密码/令牌/手机号/邮箱),不发送凭据,审计只存 hash;
  G9 审计:.crosscheck/llm_audit.jsonl 逐次记录 purpose / input_hash / output_hash /
     accepted / rejected / reviewer 等,不落原文与响应正文。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
from pathlib import Path
from typing import Any, Callable

from core.llm_compile import llm_from_env, resolve_llm_config
from core.observability import observe_swallowed
from core.provenance import build_provenance
from core.requirement_model import (
    ITEM_KINDS,
    _build_item,
    locate_quote,
    normalize_ws,
)

SCHEMA_VERSION = 1
PROMPT_VERSION = "requirement_extract:v1"
DEFAULT_AUDIT_PATH = ".crosscheck/llm_audit.jsonl"
DEFAULT_CACHE_DIR = ".crosscheck/llm_cache"
FEATURES = ("requirement_extract", "intent_plan", "clarification", "oracle_draft",
            "adversarial", "triage_assist")
DEFAULT_GUARDRAILS = {
    "require_source_quote": True,
    "output_must_be_draft": True,
    "schema_validation": "strict",
    "max_retries": 2,
    "budget_tokens_per_run": 200000,
}
DEFAULT_AUDIT = {
    "path": DEFAULT_AUDIT_PATH,
    "store_prompt_hash": True,
    "store_response_hash": True,
    "store_model_name": True,
}
CANDIDATE_FIELDS = ("text", "kind", "source_quote", "entities", "rules", "constraints",
                    "confidence")
CANDIDATE_REQUIRED = ("text", "kind", "source_quote")

SYSTEM_PROMPT = (
    "你是测试条目抽取助手。请从给定材料中抽取结构化条目(规则/实体/动作/状态机/字段约束/权限),"
    "每条必须给出 source_quote:必须是材料中逐字出现的一句原文(不得改写、不得编造)。"
    "kind 只能取 allowed_kinds 之一;不确定就不要输出该条。"
    "只输出 JSON 数组,元素字段固定为 text, kind, source_quote, entities, rules, "
    "constraints, confidence;不要输出解释性文字。"
)

_SECRET_PATTERNS = (
    (re.compile(r"(password|passwd|pwd|token|secret|密码|口令|密钥)\s*([=:：])\s*\S+", re.I),
     r"\1\2***"),
    (re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "1**********"),
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "***@***"),
)


def _sha256(text: Any) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


def _truthy(raw: Any) -> bool:
    return str(raw or "").strip().lower() in ("1", "true", "yes", "on")


def _load_config_file(config: Any) -> dict[str, Any]:
    if config is None:
        return {}
    if isinstance(config, dict):
        return config
    path = Path(str(config))
    if not path.is_file():
        raise FileNotFoundError(f"LLM 配置不存在: {config}")
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        data = json.loads(text)
    else:
        import yaml
        data = yaml.safe_load(text)
    return data if isinstance(data, dict) else {}


def redact_text(text: Any) -> str:
    """G8:发送给模型前脱敏(密码/令牌/手机号/邮箱)。"""
    value = str(text or "")
    for pattern, replacement in _SECRET_PATTERNS:
        value = pattern.sub(replacement, value)
    return value


def resolve_config(config: Any = None, env: dict | None = None) -> dict[str, Any]:
    """合并配置与环境变量;默认关闭(需 llm.enabled + features.requirement_extract)。"""
    loaded = _load_config_file(config)
    section = loaded.get("llm") if isinstance(loaded.get("llm"), dict) else loaded
    source = os.environ if env is None else env

    enabled = bool(section.get("enabled", False))
    if str(source.get("VTA_LLM_ENABLED") or "").strip() != "":
        enabled = _truthy(source.get("VTA_LLM_ENABLED"))
    raw_features = section.get("features") if isinstance(section.get("features"), dict) else {}
    features = {name: bool(raw_features.get(name, False)) for name in FEATURES}
    for name in FEATURES:
        env_value = str(source.get(f"VTA_LLM_FEATURE_{name.upper()}") or "").strip()
        if env_value != "":
            features[name] = _truthy(env_value)
    guardrails = dict(DEFAULT_GUARDRAILS)
    if isinstance(section.get("guardrails"), dict):
        for key in DEFAULT_GUARDRAILS:
            if key in section["guardrails"]:
                guardrails[key] = section["guardrails"][key]
    audit = dict(DEFAULT_AUDIT)
    if isinstance(section.get("audit"), dict):
        for key in DEFAULT_AUDIT:
            if key in section["audit"]:
                audit[key] = section["audit"][key]
    resolved = resolve_llm_config(
        source,
        base_url=str(section.get("base_url") or ""),
        api_key=str(section.get("api_key") or ""),
        auth_token=str(section.get("auth_token") or ""),
        model=str(section.get("model") or ""),
        custom_headers=section.get("custom_headers") if isinstance(section.get("custom_headers"), dict) else None,
    )
    cache_dir = str(section.get("cache_dir") or source.get("VTA_LLM_CACHE_DIR") or DEFAULT_CACHE_DIR)
    return {
        "enabled": enabled,
        "feature_enabled": bool(enabled and features["requirement_extract"]),
        "features": features,
        "provider": str(section.get("provider") or "anthropic"),
        "model": resolved["model"],
        "base_url": resolved["base_url"],
        "auth_token": resolved["auth_token"],
        "api_key": resolved["api_key"],
        "custom_headers": resolved["custom_headers"],
        "configured": resolved["configured"],
        "guardrails": guardrails,
        "audit": audit,
        "cache_dir": cache_dir,
        "temperature": float(section.get("temperature", 0.0) or 0.0),
        "max_tokens": int(section.get("max_tokens", 2048) or 2048),
        "prompt_version": str(section.get("prompt_version") or PROMPT_VERSION),
        "schema_version": SCHEMA_VERSION,
    }


def build_extraction_prompt(source_text: Any, *, module: str = "",
                            max_chars: int = 20000) -> list[dict[str, str]]:
    """构造抽取提示词:先脱敏再截断;同一输入 → 同一提示词(可做 hash 缓存)。"""
    sanitized = redact_text(source_text)
    truncated = False
    if max_chars and len(sanitized) > max_chars:
        sanitized = sanitized[:max_chars] + "\n…(truncated)"
        truncated = True
    payload = {
        "module": module,
        "source_text": sanitized,
        "truncated": truncated,
        "allowed_kinds": list(ITEM_KINDS),
        "required_fields": list(CANDIDATE_REQUIRED),
        "optional_fields": [f for f in CANDIDATE_FIELDS if f not in CANDIDATE_REQUIRED],
    }
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False, sort_keys=True)},
    ]


def parse_candidates(text: Any) -> list[dict[str, Any]]:
    """容错解析模型输出:容忍 ```json 围栏、前后废话、{"items": [...]} 包裹。"""
    body = str(text or "").strip()
    if not body:
        return []
    data: Any = None
    start, end = body.find("["), body.rfind("]")
    if start != -1 and end > start:
        try:
            parsed = json.loads(body[start:end + 1])
            if isinstance(parsed, list):
                data = parsed
        except ValueError:
            data = None
    if data is None:
        start, end = body.find("{"), body.rfind("}")
        if start != -1 and end > start:
            try:
                parsed = json.loads(body[start:end + 1])
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                for key in ("items", "candidates", "entries"):
                    if isinstance(parsed.get(key), list):
                        data = parsed[key]
                        break
    if not isinstance(data, list):
        return []
    return [entry for entry in data if isinstance(entry, dict)]


def validate_candidate(candidate: Any) -> list[str]:
    """G1 严格 schema:字段缺失/多余/类型非法都记错误。"""
    if not isinstance(candidate, dict):
        return ["candidate must be an object"]
    errors: list[str] = []
    for key in CANDIDATE_REQUIRED:
        if key not in candidate:
            errors.append(f"missing field: {key}")
    for key in candidate:
        if key not in CANDIDATE_FIELDS:
            errors.append(f"unexpected field: {key}")
    if "text" in candidate and (not isinstance(candidate["text"], str)
                                or not candidate["text"].strip()):
        errors.append("text must be a non-empty string")
    if "kind" in candidate and candidate["kind"] not in ITEM_KINDS:
        errors.append(f"unsupported kind: {candidate['kind']!r}")
    if "source_quote" in candidate and (not isinstance(candidate["source_quote"], str)
                                        or not candidate["source_quote"].strip()):
        errors.append("source_quote must be a non-empty string")
    if "confidence" in candidate:
        value = candidate["confidence"]
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not 0.0 <= float(value) <= 1.0:
            errors.append("confidence must be a number within [0, 1]")
    for list_key in ("entities", "rules"):
        if list_key in candidate and (
                not isinstance(candidate[list_key], list)
                or any(not isinstance(item, str) for item in candidate[list_key])):
            errors.append(f"{list_key} must be a list of strings")
    if "constraints" in candidate and (
            not isinstance(candidate["constraints"], list)
            or any(not isinstance(item, dict) for item in candidate["constraints"])):
        errors.append("constraints must be a list of objects")
    return errors


def verify_quote(source_text: Any, quote: Any) -> bool:
    """G2:引用必须是源文档精确子串(空白归一化)。"""
    return locate_quote(source_text, quote) is not None


def _max_id_number(items: list[dict[str, Any]]) -> int:
    best = 0
    for item in items or []:
        match = re.match(r"REQ-(\d+)$", str(item.get("id") or ""))
        if match:
            best = max(best, int(match.group(1)))
    return best


def ingest_candidates(candidates: list[Any], source_text: Any, *, module: str = "",
                      model: str = "", existing: list[dict[str, Any]] | None = None,
                      start_index: int = 1) -> dict[str, Any]:
    """G1–G4:逐条校验候选;通过的落为 draft 条目,失败进 rejected + open_questions。"""
    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    open_questions: list[dict[str, Any]] = []
    seen = {(str(item.get("kind") or ""), normalize_ws(item.get("text")))
            for item in (existing or []) if isinstance(item, dict)}
    next_no = max(int(start_index), _max_id_number(existing or []) + 1)
    for candidate in candidates or []:
        errors = validate_candidate(candidate)
        if errors:
            rejected.append({"candidate": candidate, "code": "SCHEMA_INVALID",
                             "errors": errors})
            text = str(candidate.get("text") or "") if isinstance(candidate, dict) else ""
            open_questions.append({
                "kind": "question", "severity": "blocking", "origin": "llm",
                "text": f"LLM 候选条目未通过 schema 校验(SCHEMA_INVALID): {text or '(空)'} — "
                        + "; ".join(errors)})
            continue
        quote = str(candidate["source_quote"]).strip()
        span = locate_quote(source_text, quote)
        if span is None:
            rejected.append({"candidate": candidate, "code": "QUOTE_NOT_FOUND",
                             "errors": ["source_quote not found in source text"]})
            open_questions.append({
                "kind": "question", "severity": "blocking", "origin": "llm",
                "text": f"LLM 候选条目引用无法在原文定位(QUOTE_NOT_FOUND): "
                        f"{candidate['text']}",
                "source_quote": quote})
            continue
        key = (str(candidate["kind"]), normalize_ws(candidate["text"]))
        if key in seen:
            rejected.append({"candidate": candidate, "code": "DUPLICATE",
                             "errors": ["duplicate item"]})
            continue
        seen.add(key)
        confidence = float(candidate.get("confidence", 0.7))
        item = _build_item(
            f"REQ-{next_no:03d}", kind=str(candidate["kind"]),
            text=str(candidate["text"]).strip(), source_quote=quote, span=span,
            confidence=confidence, status="draft",  # G3:输出一律 draft
            module=module, entities=list(candidate.get("entities") or []),
            rules=list(candidate.get("rules") or []),
            constraints=list(candidate.get("constraints") or []),
            source_type="prd",
            provenance=build_provenance("ai", model=model,
                                        source_file="llm:requirement_extract"))
        next_no += 1
        accepted.append(item)
    return {"accepted": accepted, "rejected": rejected, "open_questions": open_questions}


def append_audit(path: str | Path, record: dict[str, Any]) -> Path:
    """G9:追加一条 JSONL 审计记录(只存 hash/计数/模型名,不存原文与响应正文)。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    entry = dict(record)
    entry.setdefault("ts", time.strftime("%Y-%m-%dT%H:%M:%S"))
    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")
    return target


def read_audit(path: str | Path) -> list[dict[str, Any]]:
    target = Path(path)
    if not target.is_file():
        return []
    entries: list[dict[str, Any]] = []
    for line in target.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
        except ValueError as exc:
            observe_swallowed("llm_requirement.read_audit", exc)
            continue
        if isinstance(data, dict):
            entries.append(data)
    return entries


def _read_cache(path: Path) -> str | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError) as exc:
        observe_swallowed("llm_requirement.cache_read", exc)
        return None
    if isinstance(data, dict) and isinstance(data.get("response"), str):
        return data["response"]
    return None


def _write_cache(path: Path, payload: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        observe_swallowed("llm_requirement.cache_write", exc)


def guarded_call(messages: list[dict], *, cfg: dict[str, Any],
                 llm: Callable[[list[dict]], str] | None = None, env: dict | None = None,
                 cache_dir: str | Path | None = None,
                 purpose: str = "requirement_extract") -> dict[str, Any]:
    """G5/G7 护栏调用:缓存命中复用、预算超限拒绝、失败按 max_retries 重试。"""
    prompt_blob = json.dumps(messages, ensure_ascii=False, sort_keys=True)
    prompt_hash = _sha256(prompt_blob)
    cache_target = Path(cache_dir) if cache_dir else Path(cfg["cache_dir"])
    cache_key = _sha256("|".join([purpose, prompt_hash, str(cfg["model"]),
                                  str(cfg["prompt_version"]), str(cfg["temperature"]),
                                  str(SCHEMA_VERSION)]))
    cache_file = cache_target / f"{cache_key}.json"
    prompt_tokens = max(1, math.ceil(len(prompt_blob) / 4))
    result: dict[str, Any] = {
        "ok": False, "response": None, "cache_hit": False, "attempts": 0, "errors": [],
        "reason": "", "prompt_hash": prompt_hash, "prompt_tokens": prompt_tokens,
        "response_tokens": 0,
        "tokens": {"prompt": prompt_tokens, "response": 0, "total": prompt_tokens},
    }
    cached = _read_cache(cache_file)
    if cached is not None:
        response_tokens = max(1, math.ceil(len(cached) / 4))
        result.update({"ok": True, "response": cached, "cache_hit": True,
                       "response_tokens": response_tokens,
                       "tokens": {"prompt": prompt_tokens, "response": response_tokens,
                                  "total": prompt_tokens + response_tokens}})
        return result
    budget = int(cfg["guardrails"]["budget_tokens_per_run"])
    if prompt_tokens > budget:
        result["reason"] = f"budget exceeded: prompt tokens {prompt_tokens} > {budget}"
        return result
    max_attempts = 1 + max(0, int(cfg["guardrails"]["max_retries"]))
    if callable(llm):
        caller = llm
    else:
        def caller(msgs: list[dict]) -> str:
            return llm_from_env(
                msgs, base_url=cfg["base_url"], api_key=cfg["api_key"],
                auth_token=cfg["auth_token"], model=cfg["model"],
                custom_headers=cfg["custom_headers"], max_tokens=cfg["max_tokens"],
                env=env)
    for attempt in range(1, max_attempts + 1):
        result["attempts"] = attempt
        try:
            text = caller(messages)
            if not isinstance(text, str) or not text.strip():
                raise ValueError("empty llm response")
            if not parse_candidates(text) and "[" not in text and "{" not in text:
                raise ValueError("unparseable llm response")
            result["response"] = text
            result["errors"] = []
            break
        except Exception as exc:  # noqa: BLE001 - 记录失败原因并按护栏重试
            result["errors"].append(f"{type(exc).__name__}: {exc}")
            result["response"] = None
    if result["response"] is None:
        result["reason"] = ("llm call failed: "
                            + (result["errors"][-1] if result["errors"] else "unknown"))
        return result
    _write_cache(cache_file, {
        "response": result["response"], "prompt_hash": prompt_hash,
        "model": cfg["model"], "version": cfg["prompt_version"],
        "temperature": cfg["temperature"], "purpose": purpose,
        "schema_version": SCHEMA_VERSION,
    })
    response_tokens = max(1, math.ceil(len(result["response"]) / 4))
    result.update({"ok": True, "response_tokens": response_tokens,
                   "tokens": {"prompt": prompt_tokens, "response": response_tokens,
                              "total": prompt_tokens + response_tokens}})
    return result


def feature_enabled(cfg: dict[str, Any], name: str) -> bool:
    """G7:llm.enabled 且对应 feature 打开。"""
    return bool(cfg.get("enabled")) and bool((cfg.get("features") or {}).get(name, False))


def extract_with_llm(source_text: Any, *, llm: Callable[[list[dict]], str] | None = None,
                     config: Any = None, env: dict | None = None, module: str = "",
                     audit_path: str | Path | None = None,
                     cache_dir: str | Path | None = None,
                     now: str | None = None) -> dict[str, Any]:
    """受护栏约束的 LLM 抽取入口;未启用/未配置/超预算时降级为空结果。"""
    cfg = resolve_config(config, env)
    source = str(source_text or "")
    audit_target = Path(audit_path) if audit_path else Path(cfg["audit"]["path"])
    cache_target = Path(cache_dir) if cache_dir else Path(cfg["cache_dir"])
    input_hash = _sha256(source)
    base: dict[str, Any] = {
        "enabled": False, "reason": "", "accepted": [], "rejected": [],
        "open_questions": [], "cache_hit": False, "attempts": 0,
        "model": cfg["model"], "audit_path": str(audit_target),
        "tokens": {"prompt": 0, "response": 0, "total": 0},
    }
    if not cfg["enabled"]:
        return {**base, "reason": "llm.enabled is false"}
    if not feature_enabled(cfg, "requirement_extract"):
        return {**base, "reason": "feature requirement_extract disabled"}
    if llm is None and not cfg["configured"]:
        return {**base, "reason": "llm not configured(需要 base_url 与 model)"}
    messages = build_extraction_prompt(source, module=module)
    call = guarded_call(messages, cfg=cfg, llm=llm, env=env, cache_dir=cache_target,
                        purpose="requirement_extract")
    if not call["ok"]:
        record = {
            "ts": now or time.strftime("%Y-%m-%dT%H:%M:%S"),
            "purpose": "requirement_extract", "feature": "requirement_extract",
            "schema_version": SCHEMA_VERSION, "input_hash": input_hash,
            "prompt_hash": call["prompt_hash"], "output_hash": "", "response_hash": "",
            "model": cfg["model"] if cfg["audit"].get("store_model_name", True) else "",
            "version": cfg["prompt_version"], "temperature": cfg["temperature"],
            "cache_hit": False, "attempts": call["attempts"], "accepted": 0, "rejected": 0,
            "rejected_codes": [], "accepted_ids": [], "reviewer": None,
            "error": call["reason"], "tokens": call["tokens"],
        }
        append_audit(audit_target, record)
        return {**base, "enabled": True, "reason": call["reason"],
                "attempts": call["attempts"], "errors": call["errors"],
                "tokens": call["tokens"], "audit_record": record}
    response_text = call["response"]
    candidates = parse_candidates(response_text)
    ingest = ingest_candidates(candidates, source, module=module, model=str(cfg["model"]))
    record = {
        "ts": now or time.strftime("%Y-%m-%dT%H:%M:%S"),
        "purpose": "requirement_extract", "feature": "requirement_extract",
        "schema_version": SCHEMA_VERSION, "input_hash": input_hash,
        "prompt_hash": call["prompt_hash"], "output_hash": _sha256(response_text),
        "response_hash": _sha256(response_text),
        "model": cfg["model"] if cfg["audit"].get("store_model_name", True) else "",
        "version": cfg["prompt_version"], "temperature": cfg["temperature"],
        "cache_hit": call["cache_hit"], "attempts": call["attempts"],
        "accepted": len(ingest["accepted"]), "rejected": len(ingest["rejected"]),
        "rejected_codes": [entry["code"] for entry in ingest["rejected"]],
        "accepted_ids": [item["id"] for item in ingest["accepted"]],
        "reviewer": None, "tokens": call["tokens"],
    }
    append_audit(audit_target, record)
    return {**base, "enabled": True, "reason": "", "accepted": ingest["accepted"],
            "rejected": ingest["rejected"], "open_questions": ingest["open_questions"],
            "cache_hit": call["cache_hit"], "attempts": call["attempts"],
            "tokens": call["tokens"], "audit_record": record}
