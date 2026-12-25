"""R1.3: API 层 oracle 编译 + 只读 API 执行。

覆盖:
1. 只读判定/路径清洗(oracle_kinds):GET/HEAD 与 POST page/list/query/... 视为只读;
2. 接口层只读 GET 用例 → executable,生成 api_request + api_field(proof=api)断言,
   路径占位符用 profile 夹具解析,过 validate_v2;
3. POST 查询接口的参数变体/边界值 → 多条 api_calls;被预期显式"拦截"的边界值
   不发请求、不生成断言;
4. 写接口(W2 起):缺清理契约 → needs_review + CONTRACT_INVALID;作用于已有夹具且
   契约未声明 restore → needs_review + WRITE_RESTORE_REQUIRED;都不产出 api_calls;
5. 无 HTTP 端点的接口层用例(含只有写动词无路径)→ needs_api + API_ENDPOINT_UNRESOLVED;
6. 占位符夹具缺失 → blocked_by_data + DATA_MISSING(带原因),不编造 id;
7. build_plan_from_case 透传 api_calls,API-only 用例 requested_layers=["api"]、
   actions=[];evaluate_api_layer 按请求体/状态码/字段判 PASSED/FAILED/INCONCLUSIVE;
8. layer_assertions:request_match 按请求体/query 过滤,match=all 要求全部匹配请求满足;
9. execute_api_calls 对本地真实 HTTP stub 发请求:带 storageState cookie、
   非 2xx 判 FAILED、写方法在未授权下拒绝且不触达服务器、传输异常包成 ApiTransportError;
10. scripts.agent_test.run 的 API-only 端到端(无浏览器):报告 api 层证据真实落盘,
    缺登录态 → 401 → FAILED;
11. workspace 集成:只读接口用例(TC56/57/60)转 executable;写接口用例按 W2 语义
    分流(缺 restore → needs_review、缺请求体夹具 → blocked_by_data、无端点 → needs_api);
    strict 口径包含 api 断言,ui 口径单独保留;core 仍无业务词/表名。
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from core import golden_regression
from core.api_execution import ApiTransportError, execute_api_calls, load_storage_cookies
from core.case_execution import build_plan_from_case
from core.case_source import RawCase, read_cases
from core.case_v2 import validate_v2
from core.casegen import PageProfile, generate_all, generate_case, report as casegen_report
from core.layer_assertions import evaluate_api_layer, evaluate_api_oracle
from core.oracle_kinds import api_path_segment, clean_api_path, is_readonly_api

ROOT = Path(__file__).resolve().parent.parent


# ── helpers ─────────────────────────────────────────────────────────


def _api_profile(tmp_path: Path, *, fixtures: dict | None = None,
                 placeholders: dict | None = None) -> PageProfile:
    data: dict = {
        "site": "unit-r1-3",
        "base_url": "https://x.test",
        "routes": [
            {"module_regex": "接口", "layer": "api", "url": ""},
            {"module_regex": "列表页", "page": "list", "url": "/items"},
        ],
        "known_texts": ["名称"],
        "columns": ["名称"],
        "controls": {"common": ["确定"], "list": ["查询"]},
        "fixtures": fixtures if fixtures is not None else {
            "item_id": {"present": True, "value": "42"},
        },
    }
    if placeholders is not None:
        data["api_placeholders"] = placeholders
    path = tmp_path / "profiles" / "page.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return PageProfile.load(path)


def _api_case(profile: PageProfile, *, steps: str, expected: str,
              preconditions: str = "", name: str = "TC-R13"):
    return generate_case(RawCase(name=name, module="接口", preconditions=preconditions,
                                 steps_text=steps, expected_text=expected), profile)


def _stub_handler(seen: list[dict]):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # 静音测试日志
            return

        def _send(self, status: int, payload: dict):
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _cookie_ok(self) -> bool:
            return "sid=ok" in (self.headers.get("Cookie") or "")

        def do_GET(self):
            seen.append({"method": "GET", "path": self.path})
            if not self._cookie_ok():
                self._send(401, {"error": "unauthorized"})
                return
            if self.path.startswith("/api/items/42"):
                self._send(200, {"id": 42, "name": "widget", "status": "READY"})
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length).decode("utf-8") if length else ""
            seen.append({"method": "POST", "path": self.path, "body": raw})
            if not self._cookie_ok():
                self._send(401, {"error": "unauthorized"})
                return
            try:
                payload = json.loads(raw or "{}")
            except ValueError:
                payload = {}
            self._send(200, {"records": [{"id": 1}], "list": [], "total": 1,
                             "pageNum": payload.get("pageNum", 1),
                             "pageSize": payload.get("pageSize", 20)})

    return Handler


def _serve(handler_cls):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


# ── 1. 只读判定 / 路径清洗 ───────────────────────────────────────────


def test_api_path_helpers_and_readonly_detection():
    assert clean_api_path("/api/items/{id}/submit（无请求体）") == "/api/items/{id}/submit"
    assert clean_api_path("/api/items/page，说明") == "/api/items/page"
    assert clean_api_path("/api/items/page.") == "/api/items/page"
    assert api_path_segment("/api/items/page/") == "page"
    assert api_path_segment("/api/items/page?x=1") == "page"
    assert is_readonly_api("GET", "/api/items/1") is True
    assert is_readonly_api("HEAD", "/api/items/1") is True
    assert is_readonly_api("POST", "/api/items/page") is True
    assert is_readonly_api("POST", "/api/items/list") is True
    assert is_readonly_api("POST", "/api/items/query") is True
    assert is_readonly_api("POST", "/api/items/1/submit") is False
    assert is_readonly_api("POST", "/api/items/create") is False
    assert is_readonly_api("PUT", "/api/items/page") is False
    assert is_readonly_api("DELETE", "/api/items/1") is False
    assert is_readonly_api("PATCH", "/api/items/1") is False


# ── 2. 只读 GET 用例编译 ─────────────────────────────────────────────


def test_readonly_get_case_compiles_to_api_oracles(tmp_path):
    profile = _api_profile(tmp_path, placeholders={"id": "item_id"})
    gen = _api_case(
        profile,
        preconditions="存在有效的记录ID",
        steps="1. 调用 GET /api/items/{id}\n2. 校验返回数据结构",
        expected=("1. 返回 IItemDetail 结构\n2. 必含字段：id/name/status\n"
                  "3. items 为空数组时正常返回\n4. ID<=0 时前端直接拦截"),
    )
    case = gen.case
    assert gen.status == "executable"
    assert case["steps"] == []
    assert case["api_calls"] == [{"method": "GET", "path": "/api/items/42", "params": {},
                                  "source": "调用 GET /api/items/{id}"}]
    assert case["action"]["inputs"]["url"] == "https://x.test"
    assert all(o["proof"] == "api" for o in case["oracles"])
    requests = [o for o in case["oracles"] if o["kind"] == "api_request"]
    fields = [o for o in case["oracles"] if o["kind"] == "api_field"]
    assert len(requests) == 1 and len(fields) == 3
    req = requests[0]
    assert req["operator"] == "equals" and req["expected"] is True
    assert req["exec"]["method"] == "GET"
    assert req["exec"]["path_template"] == "/api/items/42"
    assert req["exec"]["expect_success"] is True
    assert req["exec"]["match"] == "all"
    assert {o["exec"]["field_path"] for o in fields} == {"id", "name", "status"}
    for oracle in fields:
        assert oracle["operator"] == "exists"
        assert oracle["exec"]["present_only"] is True
        assert oracle["exec"]["path_template"] == "/api/items/42"
        assert "path" not in oracle["exec"]
    assert validate_v2(case) == []
    codes = {i.code for i in gen.issues}
    assert "NAVIGATION_UNRESOLVED" not in codes
    assert "CONTRACT_INVALID" not in codes
    assert "INTERFACE_LEVEL" in codes
    assert "PARTIAL_COVERAGE" in codes
    assert case["open_questions"] == ["items 为空数组时正常返回", "ID<=0 时前端直接拦截"]


# ── 3. POST 查询接口:参数变体 + 边界值 ──────────────────────────────


def test_post_page_variants_compile_to_api_calls(tmp_path):
    profile = _api_profile(tmp_path, placeholders={"id": "item_id"})
    gen = _api_case(
        profile,
        preconditions="存在测试数据",
        steps=("1. POST /api/items/page\n"
               "2. 参数: pageNum=1, pageSize=20, status=['OPEN']\n"
               "3. 参数: kind='MANUAL'\n"
               "4. 参数: 空查询条件"),
        expected=("1. 返回 IItemPageResponse 结构\n"
                  "2. records/list 字段一致\n"
                  "3. total/pageNum/pageSize 正确\n"
                  "4. 空查询条件不过滤数据\n"
                  "5. 空字符串和null值被过滤不发送"),
    )
    case = gen.case
    assert gen.status == "executable"
    assert [c["params"] for c in case["api_calls"]] == [
        {"pageNum": 1, "pageSize": 20, "status": ["OPEN"]},
        {"kind": "MANUAL"},
        {},
    ]
    assert all(c["method"] == "POST" and c["path"] == "/api/items/page"
               for c in case["api_calls"])
    kinds = [o["kind"] for o in case["oracles"]]
    assert kinds.count("api_request") == 1 and kinds.count("api_field") == 5
    assert {o["exec"]["field_path"] for o in case["oracles"] if o["kind"] == "api_field"} == {
        "records", "list", "total", "pageNum", "pageSize"}
    assert validate_v2(case) == []
    # "字段一致/正确"只证明了字段存在(部分覆盖),与未映射行一起进 open_questions 待人工补标准。
    assert case["open_questions"] == [
        "records/list 字段一致", "total/pageNum/pageSize 正确",
        "空查询条件不过滤数据", "空字符串和null值被过滤不发送"]


def test_boundary_values_with_blocked_case_compile_to_status_oracles(tmp_path):
    profile = _api_profile(tmp_path)
    gen = _api_case(
        profile,
        steps=("1. POST /api/items/page\n"
               "2. pageSize边界值: 5, 10, 101"),
        expected=("1. pageSize=5 → 正常返回\n"
                  "2. pageSize=10 → 默认值\n"
                  "3. pageSize=101 → 前端拦截「参数无效」"),
    )
    case = gen.case
    assert gen.status == "executable"
    # 101 被预期显式拦截 → 不发请求、不生成断言
    assert [c["params"] for c in case["api_calls"]] == [{"pageSize": 5}, {"pageSize": 10}]
    statuses = [o for o in case["oracles"] if o["kind"] == "api_status"]
    assert len(statuses) == 2
    for oracle in statuses:
        assert oracle["operator"] == "equals" and oracle["expected"] == 200
        assert oracle["exec"]["value"] == 200 and oracle["exec"]["expected"] == 200
        assert oracle["exec"]["path_template"] == "/api/items/page"
        assert oracle["exec"]["match"] == "all"
    assert {tuple(sorted(o["exec"]["request_match"].items())) for o in statuses} == {
        (("pageSize", 5),), (("pageSize", 10),)}
    assert case["open_questions"] == ["pageSize=101 → 前端拦截「参数无效」"]
    assert validate_v2(case) == []


# ── 4. 写接口 / 5. 无端点 / 6. 占位符缺失 ────────────────────────────


def test_write_api_case_without_cleanup_contract_needs_review(tmp_path):
    profile = _api_profile(tmp_path, placeholders={"id": "item_id"})
    gen = _api_case(
        profile,
        preconditions="记录状态为 WAITING",
        steps="1. POST /api/items/{id}/submit（无请求体）\n2. 校验返回结果",
        expected="1. 成功返回 true\n2. 状态更新为 PENDING_APPROVAL",
    )
    assert gen.status == "needs_review"
    assert "api_calls" not in gen.case
    codes = {i.code for i in gen.issues}
    assert "CONTRACT_INVALID" in codes
    assert "API_WRITE_UNSUPPORTED" not in codes
    assert gen.case["risk"] == "write" and gen.case["write_risk"] is True
    # 契约不过 validate_v2 必须报错(缺 cleanup),不会带病执行。
    assert any("cleanup" in error for error in validate_v2(gen.case))


def test_write_api_without_http_path_reports_endpoint_unresolved(tmp_path):
    profile = _api_profile(tmp_path)
    gen = _api_case(
        profile,
        steps="1. PUT transfer → 传入handlerUserIds\n2. DELETE → 无需传参",
        expected="1. 返回 true",
    )
    assert gen.status == "needs_api"
    assert "API_ENDPOINT_UNRESOLVED" in {i.code for i in gen.issues}
    assert "api_calls" not in gen.case


def test_api_case_without_endpoint_stays_needs_api(tmp_path):
    profile = _api_profile(tmp_path)
    gen = _api_case(
        profile,
        steps="1. 同一个eventId重复发送需求触发事件\n2. 查看是否生成重复记录",
        expected="1. 同eventId → 跳过（幂等），不重复建单",
    )
    assert gen.status == "needs_api"
    assert "API_ENDPOINT_UNRESOLVED" in {i.code for i in gen.issues}
    assert "api_calls" not in gen.case


def test_missing_placeholder_fixture_blocks_by_data(tmp_path):
    profile = _api_profile(
        tmp_path,
        fixtures={"missing_id": {"present": False, "description": "可编辑记录",
                                 "blocked_reason": "库内无匹配记录"}},
        placeholders={"id": "missing_id"},
    )
    gen = _api_case(
        profile,
        steps="1. 调用 GET /api/items/{id}",
        expected="1. 返回 IItemDetail 结构",
    )
    assert gen.status == "blocked_by_data"
    assert "api_calls" not in gen.case
    missing = [i for i in gen.issues if i.code == "DATA_MISSING"]
    assert missing and any("原因:库内无匹配记录" in i.message for i in missing)
    req = {item.key: item for item in gen.data}
    assert req["missing_id"].status == "missing"
    assert req["missing_id"].reason == "库内无匹配记录"
    assert validate_v2(gen.case) == []


# ── 7. 执行计划 + api 层判定 ─────────────────────────────────────────


def test_build_plan_from_case_carries_api_calls_and_api_layer_judges(tmp_path):
    profile = _api_profile(tmp_path, placeholders={"id": "item_id"})
    gen = _api_case(
        profile,
        steps="1. 调用 GET /api/items/{id}",
        expected="1. 返回 IItemDetail 结构\n2. 必含字段：id/name/status",
    )
    case = gen.case
    plan = build_plan_from_case(case, url=case["action"]["inputs"]["url"],
                                risk_policy="read_only")
    assert plan.api_calls == case["api_calls"]
    assert plan.requested_layers == ["api"]
    assert plan.actions == []
    assert plan.url == "https://x.test"
    event = {
        "id": "E-001", "step_id": "api-01", "step": {}, "method": "GET",
        "url": "https://x.test/api/items/42", "status": 200, "resource_type": "xhr/fetch",
        "content_type": "application/json", "request_body_text": "",
        "request_body_json": None, "body_text": "{}", "body_error": "",
        "body": {"id": 42, "name": "widget", "status": "READY"},
    }
    layer = evaluate_api_layer(plan.oracles, [event])
    assert layer["status"] == "PASSED"
    assert layer["counts"]["passed"] == 4
    assert layer["counts"]["failed"] == 0
    assert layer["blocks"] is False

    failed = evaluate_api_layer(plan.oracles, [dict(event, status=500)])
    assert failed["status"] == "FAILED"

    empty = evaluate_api_layer(plan.oracles, [])
    assert empty["status"] == "INCONCLUSIVE"

    no_field = evaluate_api_layer(plan.oracles, [dict(event, body={"id": 42})])
    assert no_field["status"] == "INCONCLUSIVE"


# ── 8. request_match + match=all ─────────────────────────────────────


def test_api_status_request_match_filters_and_match_all():
    events = [
        {"id": "E-001", "method": "POST", "url": "https://x.test/api/items/page", "status": 200,
         "request_body_json": {"pageSize": 5}, "body": {}},
        {"id": "E-002", "method": "POST", "url": "https://x.test/api/items/page", "status": 500,
         "request_body_json": {"pageSize": 10}, "body": {}},
    ]
    oracle = {"id": "A-001", "kind": "api_status", "proof": "api", "expected": 200,
              "exec": {"kind": "api_status", "method": "POST", "path_template": "/api/items/page",
                       "value": 200, "request_match": {"pageSize": 5}, "match": "all"}}
    row = evaluate_api_oracle(oracle, events)
    assert row["status"] == "PASSED"
    assert row["evidence"] == ["E-001"]

    both = {"id": "A-002", "kind": "api_status", "proof": "api", "expected": 200,
            "exec": {"kind": "api_status", "method": "POST", "path_template": "/api/items/page",
                     "value": 200, "match": "all"}}
    assert evaluate_api_oracle(both, events)["status"] == "FAILED"

    any_mode = {"id": "A-003", "kind": "api_status", "proof": "api", "expected": 200,
                "exec": {"kind": "api_status", "method": "POST",
                         "path_template": "/api/items/page", "value": 200}}
    assert evaluate_api_oracle(any_mode, events)["status"] == "PASSED"

    no_match = {"id": "A-004", "kind": "api_status", "proof": "api", "expected": 200,
                "exec": {"kind": "api_status", "method": "POST",
                         "path_template": "/api/items/page", "value": 200,
                         "request_match": {"pageSize": 99}, "match": "all"}}
    assert evaluate_api_oracle(no_match, events)["status"] == "FAILED"

    query_event = [{"id": "E-010", "method": "GET", "url": "https://x.test/api/items?pageSize=5",
                    "status": 200, "body": {}}]
    get_oracle = {"id": "A-005", "kind": "api_status", "proof": "api", "expected": 200,
                  "exec": {"kind": "api_status", "method": "GET", "path_template": "/api/items",
                           "value": 200, "request_match": {"pageSize": 5}, "match": "all"}}
    assert evaluate_api_oracle(get_oracle, query_event)["status"] == "PASSED"


def test_api_request_request_match_and_all():
    events = [
        {"id": "E-001", "method": "GET", "url": "https://x.test/api/items/42", "status": 200,
         "body": {}},
        {"id": "E-002", "method": "GET", "url": "https://x.test/api/items/43", "status": 500,
         "body": {}},
    ]
    exact = {"id": "A-001", "kind": "api_request", "proof": "api", "expected": True,
             "exec": {"kind": "api_request", "method": "GET", "path_template": "/api/items/42",
                      "expect_success": True, "match": "all"}}
    assert evaluate_api_oracle(exact, events)["status"] == "PASSED"
    loose = {"id": "A-002", "kind": "api_request", "proof": "api", "expected": True,
             "exec": {"kind": "api_request", "method": "GET", "path_template": "/api/items/{id}",
                      "expect_success": True, "match": "all"}}
    assert evaluate_api_oracle(loose, events)["status"] == "FAILED"
    any_req = {"id": "A-003", "kind": "api_request", "proof": "api", "expected": True,
               "exec": {"kind": "api_request", "method": "GET", "path_template": "/api/items/{id}",
                        "expect_success": True}}
    assert evaluate_api_oracle(any_req, events)["status"] == "PASSED"
    filtered = {"id": "A-004", "kind": "api_request", "proof": "api", "expected": True,
                "exec": {"kind": "api_request", "method": "GET", "path_template": "/api/items/{id}",
                         "expect_success": True, "match": "all",
                         "request_match": {"id": 42}}}
    assert evaluate_api_oracle(filtered, events)["status"] == "PASSED"


# ── 9. execute_api_calls 对本地真实 HTTP stub ────────────────────────


def test_execute_api_calls_hits_local_stub_with_session_cookie(tmp_path):
    seen: list[dict] = []
    server, thread = _serve(_stub_handler(seen))
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        state = tmp_path / "state.json"
        state.write_text(json.dumps({"cookies": [
            {"name": "sid", "value": "ok", "domain": "127.0.0.1", "path": "/"},
            {"name": "other", "value": "x", "domain": ".example.com", "path": "/"},
        ], "origins": []}), encoding="utf-8")
        assert load_storage_cookies(state, base) == {"sid": "ok"}
        assert load_storage_cookies(tmp_path / "missing.json", base) == {}

        calls = [
            {"method": "GET", "path": "/api/items/42", "params": {}},
            {"method": "POST", "path": "/api/items/page", "params": {"pageNum": 2, "pageSize": 5}},
        ]
        outcome = execute_api_calls(calls, base_url=base, session_file=state)
        assert len(outcome["events"]) == 2
        first = outcome["events"][0]
        assert first["method"] == "GET" and first["status"] == 200
        assert first["url"] == base + "/api/items/42"
        assert first["body"] == {"id": 42, "name": "widget", "status": "READY"}
        assert first["resource_type"] == "xhr/fetch"
        assert first["id"] == "E-001" and first["step_id"]
        second = outcome["events"][1]
        assert second["method"] == "POST" and second["status"] == 200
        assert second["request_body_json"] == {"pageNum": 2, "pageSize": 5}
        assert second["body"]["pageNum"] == 2
        assert outcome["calls"][0] == {"method": "GET", "url": base + "/api/items/42",
                                       "status": 200, "ok": True}
        assert outcome["calls"][1]["ok"] is True

        # 无登录态 → 401,api_status 期望 200 判 FAILED
        oracle = {"id": "A-001", "kind": "api_status", "proof": "api", "expected": 200,
                  "exec": {"kind": "api_status", "method": "GET",
                           "path_template": "/api/items/42", "value": 200}}
        no_cookie = execute_api_calls(calls[:1], base_url=base)
        assert no_cookie["events"][0]["status"] == 401
        assert evaluate_api_oracle(oracle, no_cookie["events"])["status"] == "FAILED"
        assert evaluate_api_oracle(oracle, outcome["events"])["status"] == "PASSED"

        # 写方法一律拒绝,且服务器不会收到请求
        before = len(seen)
        with pytest.raises(ValueError):
            execute_api_calls([{"method": "POST", "path": "/api/items/42/submit", "params": {}}],
                              base_url=base, session_file=state)
        with pytest.raises(ValueError):
            execute_api_calls([{"method": "DELETE", "path": "/api/items/42", "params": {}}],
                              base_url=base, session_file=state)
        with pytest.raises(ValueError):
            execute_api_calls([{"method": "GET", "path": "", "params": {}}], base_url=base)
        assert len(seen) == before
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_execute_api_calls_wraps_transport_errors():
    def broken(method, url, **kwargs):
        raise OSError("connection refused")

    with pytest.raises(ApiTransportError):
        execute_api_calls([{"method": "GET", "path": "/api/items/42", "params": {}}],
                          base_url="http://127.0.0.1:1", transport=broken)


# ── 10. scripts.agent_test.run 的 API-only 端到端(无浏览器) ──────────


def test_api_only_plan_runs_end_to_end_without_browser(tmp_path):
    from core.workspace import set_workspace, workspace_root
    from scripts.agent_test import run as run_agent_test

    previous = workspace_root()
    seen: list[dict] = []
    server, thread = _serve(_stub_handler(seen))
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        workspace = tmp_path / "workspace"
        (workspace / "profiles").mkdir(parents=True)
        (workspace / "profiles" / "e2e-api.yaml").write_text(yaml.safe_dump({
            "site": "e2e-api", "base_url": base,
            "routes": [{"module_regex": "接口", "layer": "api", "url": ""}],
            "fixtures": {"item_id": {"present": True, "value": "42"}},
            "api_placeholders": {"id": "item_id"},
        }, allow_unicode=True), encoding="utf-8")
        profile = PageProfile.load(workspace / "profiles" / "e2e-api.yaml")
        case = _api_case(
            profile,
            steps="1. 调用 GET /api/items/{id}",
            expected="1. 返回 IItemDetail 结构\n2. 必含字段：id/name/status",
            name="TC-API-E2E",
        ).case
        assert case["action"]["inputs"]["url"] == base
        plan = build_plan_from_case(case, url=case["action"]["inputs"]["url"],
                                    risk_policy="read_only")
        state = workspace / "state.json"
        state.write_text(json.dumps({"cookies": [
            {"name": "sid", "value": "ok", "domain": "127.0.0.1", "path": "/"}],
            "origins": []}), encoding="utf-8")

        def _args(**overrides):
            values = dict(url=base, instruction=plan.source_instruction, answer=None,
                          workspace=str(workspace), role="default", site="e2e-api",
                          session=str(state), risk_policy="read_only", allow_write=False,
                          write_scope="", allow_destructive=False, run_id="api-e2e-1",
                          max_steps=10, headed=False, no_persist=True,
                          no_session_refresh=True, interactive_login=False,
                          browser="chromium", plan=plan)
            values.update(overrides)
            return SimpleNamespace(**values)

        report = run_agent_test(_args())
        assert report["status"] == "PASSED"
        assert report["layers"]["api"]["status"] == "PASSED"
        assert report["layers"]["api"]["counts"]["passed"] == 4
        assert report["execution"]["status"] == "PASSED"
        assert report["execution"]["api_calls"][0]["status"] == 200
        assert report["provenance"]["session_source"] == "explicit"
        assert report["login_signal"]["level"] == "not_checked"
        assert "ui" not in report["layers"]
        assert report["asset_reused"] is False
        run_dir = Path(report["report_dir"])
        assert (run_dir / "summary.json").is_file()
        events_file = run_dir / "evidence" / "api-events.json"
        assert events_file.is_file()
        payload = json.loads(events_file.read_text(encoding="utf-8"))
        assert payload["count"] == 1

        # 无登录态(空 storageState)→ 401 → 整体 FAILED
        empty_state = workspace / "empty-state.json"
        empty_state.write_text(json.dumps({"cookies": [], "origins": []}), encoding="utf-8")
        failed = run_agent_test(_args(session=str(empty_state), run_id="api-e2e-2"))
        assert failed["status"] == "FAILED"
        assert failed["layers"]["api"]["status"] == "FAILED"
    finally:
        set_workspace(previous)
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


# ── 11. workspace 集成 ───────────────────────────────────────────────


def test_workspace_api_cases_become_executable_and_core_stays_business_free(tmp_path):
    xlsx = ROOT / "workspace" / "cases" / "成本测算·基线测算_测试用例.xlsx"
    profile_path = ROOT / "workspace" / "profiles" / "migou-cost-baseline.page.yaml"
    if not (xlsx.is_file() and profile_path.is_file()):
        pytest.skip("本机 workspace 缺少金标源文件或成本测算 profile")
    profile = PageProfile.load(profile_path)
    results = generate_all(read_cases(xlsx), profile)
    by_id = {item.case["case_id"]: item for item in results}
    for case_id in ("TC56-API", "TC57-API", "TC60-API"):
        item = by_id[case_id]
        assert item.status == "executable", (case_id, item.status, [i.code for i in item.issues])
        assert item.case["oracles"] and all(o["proof"] == "api" for o in item.case["oracles"])
        assert item.case["api_calls"]
    assert len(by_id["TC56-API"].case["oracles"]) == 6
    assert len(by_id["TC57-API"].case["oracles"]) == 6
    assert len(by_id["TC60-API"].case["oracles"]) == 3
    assert [c["path"] for c in by_id["TC56-API"].case["api_calls"]] == [
        "/sourcing/api/cost-estimation/471"]
    assert [c["params"] for c in by_id["TC60-API"].case["api_calls"]] == [
        {"pageSize": 1}, {"pageSize": 20}, {"pageSize": 100}]
    assert {o["exec"]["field_path"] for o in by_id["TC56-API"].case["oracles"]
            if o["kind"] == "api_field"} == {
        "id", "estimationCode", "estimationType", "status", "templates"}
    # W2 写接口语义:TC58 打在已有夹具记录上且契约未声明 restore → needs_review;
    # TC59 请求体占位符缺夹具 → blocked_by_data;TC61-65 无端点 → needs_api。
    assert by_id["TC58-API"].status == "needs_review"
    assert "WRITE_RESTORE_REQUIRED" in {i.code for i in by_id["TC58-API"].issues}
    assert "CONTRACT_INVALID" not in {i.code for i in by_id["TC58-API"].issues}
    assert by_id["TC59-API"].status == "blocked_by_data"
    assert "DATA_MISSING" in {i.code for i in by_id["TC59-API"].issues}
    for case_id in ("TC61-API", "TC62-API-ID", "TC63", "TC64", "TC65"):
        item = by_id[case_id]
        assert item.status == "needs_api", (case_id, item.status)
    for case_id in ("TC58-API", "TC59-API", "TC61-API", "TC62-API-ID",
                    "TC63", "TC64", "TC65"):
        assert "api_calls" not in by_id[case_id].case
    assert by_id["TC58-API"].case["write_risk"] is True
    assert by_id["TC59-API"].case["write_risk"] is True

    rep = casegen_report(results)
    # url_contains / validation_message 严格化后,这 4 个原本只有弱断言的 UI 用例推理成 executable
    assert rep["by_status"].get("executable") == 19
    assert rep["by_status"].get("needs_api") == 9
    assert rep["by_issue"].get("CONTRACT_INVALID", 0) == 0
    assert rep["by_status"].get("blocked_by_data", 0) < 19
    assert rep["oracles_total"] == 86
    assert rep["strict_oracles_total"] == 76
    assert rep["strict_ratio"] == round(76 / 86, 4)
    assert rep["ui_oracles_total"] == 60
    assert rep["ui_strict_oracles_total"] == 60
    assert rep["ui_strict_ratio"] == 1.0

    specs = {spec["id"]: spec for spec in golden_regression.load_specs(ROOT / "workspace", root=ROOT)}
    cost = golden_regression.evaluate_set(specs["cost-baseline"], root=ROOT,
                                          out_dir=tmp_path / "golden-out")
    gen = cost["casegen"]
    assert gen["ui_strict_oracles_total"] == 60
    assert gen["ui_oracles_total"] == 60
    assert gen["ui_strict_ratio"] == 1.0
    assert gen["strict_oracles_total"] == 76

    core_text = "\n".join((ROOT / "core" / name).read_text(encoding="utf-8")
                          for name in ("casegen.py", "oracle_kinds.py", "api_execution.py",
                                       "layer_assertions.py"))
    for word in ("跨境汽运", "报价模板", "测算单", "PENDING_APPROVAL", "招采",
                 "cost-estimation", "transportation_demand_cost_predict", "project_test", "migou"):
        assert word not in core_text, f"core 仍含业务词/表名:{word}"
