"""A4 跨层收紧:api_params 单请求对齐/scope/event/combine,api_field match/min_count。"""
from __future__ import annotations

import pytest

from core.layer_assertions import evaluate_api_oracle


def event(eid: str, *, url: str = "https://x.test/api/save", method: str = "POST",
          body=None, request_body_json=None, status: int = 200) -> dict:
    return {"id": eid, "method": method, "url": url, "status": status,
            "body": body, "request_body_json": request_body_json}


def params_oracle(**shape) -> dict:
    base = {"kind": "api_params", "method": "POST", "path": "/api/save",
            "expected_params": {"a": "1", "b": "2"}}
    base.update(shape)
    return base


def test_params_must_be_carried_by_one_request_not_stitched():
    split = [event("e1", url="https://x.test/api/save?a=1"),
             event("e2", url="https://x.test/api/save?b=2")]
    row = evaluate_api_oracle(params_oracle(), split)
    assert row["status"] == "FAILED", row
    assert "no single request" in row["message"]

    together = [event("e3", url="https://x.test/api/save?a=1&b=2")]
    assert evaluate_api_oracle(params_oracle(), together)["status"] == "PASSED"


def test_params_combine_all_checks_every_matching_request():
    both_ok = [event("e1", url="https://x.test/api/save?a=1&b=2"),
               event("e2", url="https://x.test/api/save?a=1&b=2")]
    assert evaluate_api_oracle(params_oracle(combine="all"), both_ok)["status"] == "PASSED"

    one_bad = [event("e1", url="https://x.test/api/save?a=1&b=2"),
               event("e2", url="https://x.test/api/save?a=1")]
    row = evaluate_api_oracle(params_oracle(combine="all"), one_bad)
    assert row["status"] == "FAILED", row
    assert "e2" in row["message"]


def test_params_fail_when_scoped_request_never_seen():
    # 旧逻辑会退到全部流量里凑参数;现在指定范围没抓到请求就是 FAILED。
    row = evaluate_api_oracle(params_oracle(),
                              [event("e1", url="https://x.test/other?a=1&b=2")])
    assert row["status"] == "FAILED"
    assert "no POST /api/save" in row["message"]


def test_params_scope_url_and_body_are_separate_sources():
    mixed = [event("e1", url="https://x.test/api/save?a=1", request_body_json={"b": "2"})]
    assert evaluate_api_oracle(params_oracle(scope="any"), mixed)["status"] == "PASSED"
    assert evaluate_api_oracle(params_oracle(scope="url"), mixed)["status"] == "FAILED"
    assert evaluate_api_oracle(params_oracle(scope="body"), mixed)["status"] == "FAILED"

    body_only = [event("e2", url="https://x.test/api/save",
                       request_body_json={"a": "1", "b": "2"})]
    assert evaluate_api_oracle(params_oracle(scope="body"), body_only)["status"] == "PASSED"
    assert evaluate_api_oracle(params_oracle(scope="url"), body_only)["status"] == "FAILED"


def test_params_event_first_last_single():
    events = [event("e1", url="https://x.test/api/save?a=9&b=9"),
              event("e2", url="https://x.test/api/save?a=1&b=2")]
    assert evaluate_api_oracle(params_oracle(event="first"), events)["status"] == "FAILED"
    assert evaluate_api_oracle(params_oracle(event="last"), events)["status"] == "PASSED"
    row = evaluate_api_oracle(params_oracle(event="single"), events)
    assert row["status"] == "INCONCLUSIVE" and "exactly one" in row["message"]


def test_params_invalid_options_need_config():
    events = [event("e1", url="https://x.test/api/save?a=1&b=2")]
    assert evaluate_api_oracle(params_oracle(scope="cookie"), events)["status"] == "NEEDS_CONFIG"
    assert evaluate_api_oracle(params_oracle(combine="union"), events)["status"] == "NEEDS_CONFIG"
    assert evaluate_api_oracle(params_oracle(event="middle"), events)["status"] == "NEEDS_CONFIG"


def field_oracle(**shape) -> dict:
    # api_field 的 path 是 JSON 路径;接口范围用 path_template 声明。
    base = {"kind": "api_field", "method": "GET", "path_template": "/api/detail",
            "field_path": "name", "value": "苹果"}
    base.update(shape)
    return base


def test_field_match_any_vs_all():
    mixed = [event("e1", url="https://x.test/api/detail", method="GET", body={"name": "苹果"}),
             event("e2", url="https://x.test/api/detail", method="GET", body={"name": "梨"})]
    assert evaluate_api_oracle(field_oracle(), mixed)["status"] == "PASSED"

    row = evaluate_api_oracle(field_oracle(match="all"), mixed)
    assert row["status"] == "FAILED", row
    assert "1 of 2" in row["message"]

    same = [event("e1", url="https://x.test/api/detail", method="GET", body={"name": "苹果"}),
            event("e2", url="https://x.test/api/detail", method="GET", body={"name": "苹果"})]
    assert evaluate_api_oracle(field_oracle(match="all"), same)["status"] == "PASSED"


def test_field_min_count():
    single = [event("e1", url="https://x.test/api/detail", method="GET", body={"name": "苹果"})]
    row = evaluate_api_oracle(field_oracle(min_count=2), single)
    assert row["status"] == "FAILED" and "at least 2" in row["message"]
    assert evaluate_api_oracle(field_oracle(min_count=1), single)["status"] == "PASSED"


def test_field_invalid_options_need_config():
    events = [event("e1", url="https://x.test/api/detail", method="GET", body={"name": "苹果"})]
    assert evaluate_api_oracle(field_oracle(match="some"), events)["status"] == "NEEDS_CONFIG"
    assert evaluate_api_oracle(field_oracle(min_count="many"), events)["status"] == "NEEDS_CONFIG"