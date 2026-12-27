"""Phase 1 一.3 llm_requirement:G1–G9 护栏(schema/quote/draft/缓存/预算/脱敏/审计)。"""
from __future__ import annotations

import hashlib
import json

from core import llm_requirement as lr
from core import requirement_model as rm

SOURCE = """# 订单管理

## 5.2 订单列表
- 角色：销售员，在「订单列表」页面中应展示订单编号
- 角色：销售员，在「订单列表」页面中禁止删除已完成的订单
- 联系管理员 13800138000，password=abc123，邮箱 ops@example.com，机密标记-XYZ
- 订单状态：草稿，审批中，已完成
"""

VALID = {
    "text": "角色：销售员，在「订单列表」页面中应展示订单编号",
    "kind": "rule",
    "source_quote": "角色：销售员，在「订单列表」页面中应展示订单编号",
    "entities": ["订单编号"],
    "rules": ["must_show"],
    "constraints": [],
    "confidence": 0.82,
}


def test_resolve_config_default_off():
    cfg = lr.resolve_config(None, env={})
    assert cfg["enabled"] is False
    assert cfg["feature_enabled"] is False
    assert cfg["provider"] == "anthropic"
    assert cfg["guardrails"]["require_source_quote"] is True
    assert cfg["guardrails"]["output_must_be_draft"] is True
    assert cfg["guardrails"]["schema_validation"] == "strict"
    assert cfg["guardrails"]["max_retries"] == 2
    assert cfg["guardrails"]["budget_tokens_per_run"] == 200000
    assert cfg["audit"]["path"] == ".crosscheck/llm_audit.jsonl"
    assert cfg["audit"]["store_prompt_hash"] is True
    assert cfg["audit"]["store_response_hash"] is True
    assert cfg["audit"]["store_model_name"] is True
    assert cfg["features"]["requirement_extract"] is False
    assert "auth_token" not in json.dumps(cfg["audit"])


def test_resolve_config_from_dict_and_env():
    config = {"llm": {
        "enabled": True, "provider": "anthropic", "model": "claude-test",
        "features": {"requirement_extract": True},
        "guardrails": {"budget_tokens_per_run": 1000, "max_retries": 0},
        "audit": {"path": "tmp/audit.jsonl"},
    }}
    cfg = lr.resolve_config(config, env={})
    assert cfg["enabled"] is True and cfg["feature_enabled"] is True
    assert cfg["model"] == "claude-test"
    assert cfg["guardrails"]["budget_tokens_per_run"] == 1000
    assert cfg["guardrails"]["max_retries"] == 0
    assert cfg["audit"]["path"] == "tmp/audit.jsonl"
    off = lr.resolve_config({"llm": {"enabled": True, "features": {}}}, env={})
    assert off["enabled"] is True and off["feature_enabled"] is False
    via_env = lr.resolve_config(None, env={"VTA_LLM_ENABLED": "1",
                                           "VTA_LLM_FEATURE_REQUIREMENT_EXTRACT": "1",
                                           "VTA_LLM_MODEL": "claude-env"})
    assert via_env["enabled"] is True and via_env["feature_enabled"] is True
    assert via_env["model"] == "claude-env"
    killed = lr.resolve_config({"llm": {"enabled": True, "features": {"requirement_extract": True}}},
                               env={"VTA_LLM_ENABLED": "0"})
    assert killed["enabled"] is False


def test_build_prompt_redacts_secrets_and_truncates():
    messages = lr.build_extraction_prompt(SOURCE, module="order")
    assert [m["role"] for m in messages] == ["system", "user"]
    joined = json.dumps(messages, ensure_ascii=False)
    assert "13800138000" not in joined
    assert "abc123" not in joined
    assert "ops@example.com" not in joined
    assert "***" in joined
    assert "requirement" in messages[0]["content"].lower() or "条目" in messages[0]["content"]
    long_messages = lr.build_extraction_prompt("角色：销售员，在「订单列表」页面中应展示订单编号\n" * 500,
                                               module="order", max_chars=200)
    assert "truncated" in long_messages[1]["content"]
    again = lr.build_extraction_prompt(SOURCE, module="order")
    assert again == messages


def test_redact_text_direct():
    redacted = lr.redact_text("手机 13912345678 token=xyz 密码:secret")
    assert "13912345678" not in redacted and "xyz" not in redacted and "secret" not in redacted
    assert lr.redact_text("普通文本保持不变") == "普通文本保持不变"


def test_parse_candidates_tolerant():
    assert lr.parse_candidates("说明文字\n```json\n[" + json.dumps(VALID, ensure_ascii=False) + "]\n```") == [VALID]
    assert lr.parse_candidates(json.dumps({"items": [VALID]}, ensure_ascii=False)) == [VALID]
    assert lr.parse_candidates("not json at all") == []
    assert lr.parse_candidates("") == []
    assert lr.parse_candidates("[1, \"x\"]") == []


def test_validate_candidate_strict_schema():
    assert lr.validate_candidate(VALID) == []
    missing = {k: v for k, v in VALID.items() if k != "source_quote"}
    errors = lr.validate_candidate(missing)
    assert any("missing" in e and "source_quote" in e for e in errors)
    extra = dict(VALID, invented="x")
    errors = lr.validate_candidate(extra)
    assert any("unexpected" in e and "invented" in e for e in errors)
    assert any("kind" in e for e in lr.validate_candidate(dict(VALID, kind="bogus")))
    assert any("confidence" in e for e in lr.validate_candidate(dict(VALID, confidence=5)))
    assert any("text" in e for e in lr.validate_candidate(dict(VALID, text="")))
    assert lr.validate_candidate("not a dict")


def test_ingest_candidates_draft_and_quote_checks():
    candidates = [
        VALID,
        dict(VALID, source_quote="角色：销售员，在「订单列表」页面中应展示订单编号"),
        {"text": "编造条目", "kind": "rule", "source_quote": "原文里根本没有这句话", "confidence": 0.9},
        {"text": "缺引用", "kind": "rule"},
    ]
    result = lr.ingest_candidates(candidates, SOURCE, module="order", model="claude-test")
    assert len(result["accepted"]) == 1
    item = result["accepted"][0]
    assert item["status"] == "draft"  # G3:输出一律 draft
    assert item["kind"] == "rule"
    assert item["module"] == "order"
    assert item["id"] == "REQ-001"
    assert rm.validate_item(item) == []
    assert rm.verify_item_quote(item, SOURCE) is True
    assert item["provenance"]["generated_by"] == "ai"
    assert item["provenance"]["model"] == "claude-test"
    codes = [r["code"] for r in result["rejected"]]
    assert codes.count("QUOTE_NOT_FOUND") == 1
    assert codes.count("SCHEMA_INVALID") == 1
    assert any("SCHEMA_INVALID" in q["text"] or "missing" in q["text"] for q in result["open_questions"])
    assert any("QUOTE_NOT_FOUND" in q["text"] or "定位" in q["text"] for q in result["open_questions"])
    assert all(q["severity"] in ("blocking", "info") for q in result["open_questions"])
    # 去重:相同 (kind,text) 只收一条
    again = lr.ingest_candidates([VALID], SOURCE, existing=result["accepted"])
    assert again["accepted"] == []
    assert again["rejected"][0]["code"] == "DUPLICATE"


def test_extract_with_llm_disabled_never_calls_llm(tmp_path):
    calls = []

    def fake(messages):
        calls.append(messages)
        raise AssertionError("disabled 时不应调用 LLM")

    audit = {"path": str(tmp_path / "llm_audit.jsonl")}
    result = lr.extract_with_llm(SOURCE, llm=fake,
                                 config={"llm": {"enabled": False, "audit": audit}}, env={})
    assert result["enabled"] is False
    assert result["accepted"] == [] and result["rejected"] == []
    assert result["cache_hit"] is False
    assert calls == []
    feature_off = lr.extract_with_llm(
        SOURCE, llm=fake,
        config={"llm": {"enabled": True, "features": {}, "audit": audit}}, env={})
    assert feature_off["enabled"] is False
    assert "feature" in feature_off["reason"]


def test_extract_with_llm_end_to_end_cache_and_audit(tmp_path):
    calls = []

    def fake(messages):
        calls.append(messages)
        payload = [VALID, {"text": "编造", "kind": "rule", "source_quote": "不存在的引用",
                           "confidence": 0.5}]
        return "```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```"

    audit = tmp_path / "llm_audit.jsonl"
    cache = tmp_path / "cache"
    config = {"llm": {"enabled": True, "model": "claude-test",
                      "features": {"requirement_extract": True},
                      "audit": {"path": str(audit)}, "cache_dir": str(cache)}}
    first = lr.extract_with_llm(SOURCE, llm=fake, config=config, env={}, module="order")
    assert first["enabled"] is True
    assert len(first["accepted"]) == 1 and len(first["rejected"]) == 1
    assert first["cache_hit"] is False
    assert first["model"] == "claude-test"
    assert first["audit_path"] == str(audit)
    lines = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines() if line]
    assert len(lines) == 1
    record = lines[0]
    assert record["purpose"] == "requirement_extract"
    assert record["input_hash"] == hashlib.sha256(SOURCE.encode("utf-8")).hexdigest()
    assert record["prompt_hash"] and record["output_hash"] and record["response_hash"]
    assert record["model"] == "claude-test"
    assert record["accepted"] == 1 and record["rejected"] == 1
    assert record["reviewer"] is None
    assert record["cache_hit"] is False
    assert record["tokens"]["total"] > 0
    raw_audit = audit.read_text(encoding="utf-8")
    assert "机密标记-XYZ" not in raw_audit and "13800138000" not in raw_audit
    assert "abc123" not in raw_audit and "密码" not in raw_audit
    # 第二次:相同输入命中缓存,不再调用 LLM
    second = lr.extract_with_llm(SOURCE, llm=fake, config=config, env={}, module="order")
    assert second["cache_hit"] is True
    assert len(second["accepted"]) == 1
    assert len(calls) == 1
    lines = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines() if line]
    assert len(lines) == 2 and lines[1]["cache_hit"] is True
    assert lines[1]["output_hash"] == lines[0]["output_hash"]


def test_extract_with_llm_retries_and_budget(tmp_path):
    state = {"calls": 0}

    def flaky(messages):
        state["calls"] += 1
        if state["calls"] == 1:
            raise RuntimeError("temporary failure")
        return json.dumps([VALID], ensure_ascii=False)

    audit = tmp_path / "audit.jsonl"
    config = {"llm": {"enabled": True, "model": "claude-test",
                      "features": {"requirement_extract": True},
                      "guardrails": {"max_retries": 2},
                      "audit": {"path": str(audit)},
                      "cache_dir": str(tmp_path / "cache")}}
    result = lr.extract_with_llm(SOURCE, llm=flaky, config=config, env={})
    assert result["enabled"] is True and len(result["accepted"]) == 1
    assert state["calls"] == 2
    assert result["attempts"] == 2

    budget_cfg = {"llm": {"enabled": True, "model": "claude-test",
                          "features": {"requirement_extract": True},
                          "guardrails": {"budget_tokens_per_run": 1},
                          "audit": {"path": str(tmp_path / "audit2.jsonl")},
                          "cache_dir": str(tmp_path / "cache2")}}
    skipped = lr.extract_with_llm(SOURCE, llm=flaky, config=budget_cfg, env={})
    assert skipped["enabled"] is True
    assert "budget" in skipped["reason"]
    assert skipped["accepted"] == []
    assert state["calls"] == 2  # 预算超限不再调用


def test_extract_with_llm_not_configured_degrades(tmp_path):
    config = {"llm": {"enabled": True, "features": {"requirement_extract": True},
                      "audit": {"path": str(tmp_path / "a.jsonl")}}}
    result = lr.extract_with_llm(SOURCE, llm=None, config=config, env={})
    assert result["enabled"] is False
    assert "configur" in result["reason"].lower() or "配置" in result["reason"]


def test_append_and_read_audit(tmp_path):
    path = tmp_path / "nested" / "audit.jsonl"
    record = {"purpose": "clarification", "input_hash": "abc", "output_hash": "def",
              "accepted": 1, "rejected": 0, "reviewer": None}
    written = lr.append_audit(path, record)
    assert written == path and path.is_file()
    lr.append_audit(path, dict(record, accepted=2))
    entries = lr.read_audit(path)
    assert [e["accepted"] for e in entries] == [1, 2]
    assert entries[0]["ts"]
    assert lr.read_audit(tmp_path / "missing.jsonl") == []
