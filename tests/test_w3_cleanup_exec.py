"""W3: 写用例清理执行器(API 清理优先 / DB 直删契约可选)+ UI 写用例 marker 注入与还原。

覆盖:
1. execute_cleanup 闸门:未授权写(read_only / allow_write=False / 空 scope)拒绝执行;
   没有 cleanup 契约 / marker → NEEDS_CONFIG;契约没声明 cleanup.api 或 db_delete → NEEDS_CONFIG;
2. API 清理:按 marker 只读查(查询响应按 items_path/id_field 取 id)→ 逐条 DELETE →
   check_residue 只读复核;0 条时不发 DELETE;超过 max_rows 拒绝批量删除且一条都不删;
   查询/删除失败如实 FAILED;响应形状不对/缺 id → NEEDS_CONFIG;
3. DB 清理(契约显式 db_delete 才启用):仅 allowed_tables 内 targets、参数化 DELETE、
   超过 max_rows 拒绝、写连接缺失拒绝;单事务批量写,超预算整批回滚(execute_write_batch);
4. 清理结论落地:apply_cleanup_verdict —— 残留 → FAILED;NEEDS_CONFIG 且用例原 PASSED →
   INCONCLUSIVE;只读用例不受影响;
5. UI 写用例:substitute_marker_in_actions 只替换 ${marker}(不动 ${last_download});
   edited_labels 忽略 purpose=query 的筛选输入;snapshot_guard 复用 assess_reversible_edit;
   restore_actions 回填原值 + 复用最后一次保存/提交点击;
   run_with_snapshot_restore:守卫不过不执行写、还原失败判 FAILED;
6. scripts.case_run 编译路径端到端:写用例 cleanup PASSED 才 PASS;NEEDS_CONFIG →
   INCONCLUSIVE;残留 → FAILED;cleanup.json / cleanup_registry.json 落盘。
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
import yaml

from core.write_cleanup import (
    apply_cleanup_verdict,
    cleanup_contract_errors,
    edited_labels,
    execute_cleanup,
    restore_actions,
    run_with_snapshot_restore,
    snapshot_guard,
    substitute_marker_in_actions,
)

MARKER_TEMPLATE = "AUTOTEST_${run}_${case_id}"
WRITE_SCOPE = "environment=test; marker=AUTOTEST; actions=create,delete; cleanup=按标记清理"


def _case(cleanup: dict | None, *, case_id: str = "TC-W3") -> dict:
    case: dict = {"case_id": case_id, "risk": "write", "write_risk": True}
    if cleanup is not None:
        case["cleanup"] = cleanup
    return case


def _cleanup(**overrides) -> dict:
    cleanup = {
        "allowed_tables": ["items"],
        "targets": [{"table": "items", "column": "name"}],
        "marker": MARKER_TEMPLATE,
        "marker_field": "name",
        "db": "test",
    }
    cleanup.update(overrides)
    return cleanup


def _api_cleanup(**overrides) -> dict:
    api = {
        "query": {"method": "POST", "path": "/api/items/page",
                  "body": {"name": "${marker}"},
                  "items_path": "data.records", "id_field": "id"},
        "delete": {"method": "DELETE", "path": "/api/items/{id}"},
        "max_rows": 5,
    }
    api_overrides = {key: value for key, value in overrides.items() if key in api}
    cleanup_overrides = {key: value for key, value in overrides.items() if key not in api}
    api.update(api_overrides)
    return _cleanup(api=api, **cleanup_overrides)


class _FakeDb:
    """按 marker 反查内存 store 的只读连接(替代真实 DB)。"""

    def __init__(self, store: list[dict]):
        self.store = store
        self.closed = False

    def query(self, sql, params=None):
        marker = str((params or {}).get("marker") or "").strip("%")
        # 还原 like_value 的 LIKE 转义(!_ -> _, !% -> %, !! -> !),模拟真实 LIKE 匹配
        marker = marker.replace("!_", "_").replace("!%", "%").replace("!!", "!")
        return [{"value": sum(1 for row in self.store if marker in str(row.get("name", "")))}]

    def close(self):
        self.closed = True


def _api_store_transport(store: list[dict], *, query_status: int = 200,
                         delete_status: int = 200, query_payload=None):
    seen: list[dict] = []

    def transport(method, url, *, json_body=None, headers=None, timeout=None):
        seen.append({"method": method, "url": url, "json_body": json_body})
        path = urlsplit(url).path
        if path == "/api/items/page":
            records = [{"id": row["id"]} for row in store
                       if str((json_body or {}).get("name") or "") in str(row.get("name", ""))]
            payload = query_payload if query_payload is not None else {"data": {"records": records}}
            return {"status": query_status, "headers": {"Content-Type": "application/json"},
                    "text": json.dumps(payload), "url": url}
        if method == "DELETE" and path.startswith("/api/items/"):
            item_id = path.rsplit("/", 1)[-1]
            store[:] = [row for row in store if str(row["id"]) != item_id]
            return {"status": delete_status, "headers": {"Content-Type": "application/json"},
                    "text": json.dumps({"success": 200 <= delete_status < 300}), "url": url}
        return {"status": 404, "headers": {}, "text": "{}", "url": url}

    return seen, transport


def _authorized(**overrides):
    values = {"policy": "authorized_write", "allow_write": True, "write_scope": WRITE_SCOPE}
    values.update(overrides)
    return values


# ── 1. 闸门 ──────────────────────────────────────────────────────────


def test_execute_cleanup_requires_write_authorization(tmp_path):
    seen, transport = _api_store_transport([{"id": 1, "name": "AUTOTEST_run1_TC-W3"}])
    case = _case(_api_cleanup())
    for kwargs in ({}, {"policy": "read_only", "allow_write": True, "write_scope": WRITE_SCOPE},
                   {"policy": "authorized_write", "allow_write": False, "write_scope": WRITE_SCOPE},
                   {"policy": "authorized_write", "allow_write": True, "write_scope": "  "}):
        result = execute_cleanup(tmp_path, case, "run1", base_url="https://x.test",
                                 transport=transport, **kwargs)
        assert result["status"] == "NEEDS_CONFIG"
        assert "写授权" in result["message"]
    assert seen == []


def test_execute_cleanup_without_cleanup_or_marker_is_needs_config(tmp_path):
    seen, transport = _api_store_transport([])
    result = execute_cleanup(tmp_path, _case(None), "run1", base_url="https://x.test",
                             transport=transport, **_authorized())
    assert result["status"] == "NEEDS_CONFIG"
    assert seen == []
    # 契约缺 marker → 也是 NEEDS_CONFIG
    result = execute_cleanup(tmp_path, _case({"allowed_tables": ["items"], "targets": []}),
                             "run1", base_url="https://x.test", transport=transport,
                             **_authorized())
    assert result["status"] == "NEEDS_CONFIG"


def test_execute_cleanup_without_declared_method_is_needs_config(tmp_path, monkeypatch):
    monkeypatch.setattr("core.ui_agent.connectors.db_connector", lambda workspace, db_name="": None)
    seen, transport = _api_store_transport([])
    result = execute_cleanup(tmp_path, _case(_cleanup()), "run1", base_url="https://x.test",
                             transport=transport, **_authorized())
    assert result["status"] == "NEEDS_CONFIG"
    assert "清理方式" in result["message"]
    assert seen == []


# ── 2. API 清理 ──────────────────────────────────────────────────────


def test_api_cleanup_queries_by_marker_deletes_ids_and_verifies_residue(tmp_path, monkeypatch):
    store = [{"id": 11, "name": "AUTOTEST_run1_TC-W3"},
             {"id": 12, "name": "prefix-AUTOTEST_run1_TC-W3"},
             {"id": 13, "name": "正常数据"}]
    seen, transport = _api_store_transport(store)
    monkeypatch.setattr("core.ui_agent.connectors.db_connector",
                        lambda workspace, db_name="": _FakeDb(store))
    result = execute_cleanup(tmp_path, _case(_api_cleanup()), "run1",
                             base_url="https://x.test", transport=transport, **_authorized())
    assert result["status"] == "PASSED", result
    assert result["method"] == "api"
    assert result["deleted"] == 2
    assert result["residue"] == 0
    assert result["marker"] == "AUTOTEST_run1_TC-W3"
    assert result["api_verify"]["status"] == "PASSED"
    assert result["api_verify"]["count"] == 0
    # 第一条是按 marker 查询,随后逐条 DELETE;正常数据不动
    assert seen[0]["method"] == "POST" and seen[0]["url"].endswith("/api/items/page")
    assert seen[0]["json_body"] == {"name": "AUTOTEST_run1_TC-W3"}
    assert [item["method"] for item in seen[1:3]] == ["DELETE", "DELETE"]
    assert {item["url"] for item in seen[1:3]} == {
        "https://x.test/api/items/11", "https://x.test/api/items/12"}
    # 删完按同一 query 只读复核残留 → 0 条
    assert len(seen) == 4
    assert seen[3]["method"] == "POST" and seen[3]["url"].endswith("/api/items/page")
    assert store == [{"id": 13, "name": "正常数据"}]


def test_api_cleanup_zero_rows_passes_after_residue_check(tmp_path, monkeypatch):
    store: list[dict] = []
    seen, transport = _api_store_transport(store)
    monkeypatch.setattr("core.ui_agent.connectors.db_connector",
                        lambda workspace, db_name="": _FakeDb(store))
    result = execute_cleanup(tmp_path, _case(_api_cleanup()), "run1",
                             base_url="https://x.test", transport=transport, **_authorized())
    assert result["status"] == "PASSED"
    assert result["deleted"] == 0
    assert result["api_verify"]["count"] == 0
    # 查询 → 清理(0 条)→ 残留复核各一次
    assert [item["method"] for item in seen] == ["POST", "POST"]


def test_api_cleanup_refuses_when_rows_exceed_max_rows(tmp_path, monkeypatch):
    store = [{"id": index, "name": "AUTOTEST_run1_TC-W3"} for index in (1, 2, 3)]
    seen, transport = _api_store_transport(store)
    monkeypatch.setattr("core.ui_agent.connectors.db_connector",
                        lambda workspace, db_name="": _FakeDb(store))
    result = execute_cleanup(tmp_path, _case(_api_cleanup(max_rows=2)), "run1",
                             base_url="https://x.test", transport=transport, **_authorized())
    assert result["status"] == "NEEDS_CONFIG"
    assert "上限" in result["message"]
    assert [item["method"] for item in seen] == ["POST"]   # 一条都没删
    assert len(store) == 3


def test_api_cleanup_query_http_error_is_failed(tmp_path, monkeypatch):
    store = [{"id": 1, "name": "AUTOTEST_run1_TC-W3"}]
    seen, transport = _api_store_transport(store, query_status=500)
    monkeypatch.setattr("core.ui_agent.connectors.db_connector",
                        lambda workspace, db_name="": _FakeDb(store))
    result = execute_cleanup(tmp_path, _case(_api_cleanup()), "run1",
                             base_url="https://x.test", transport=transport, **_authorized())
    assert result["status"] == "FAILED"
    assert "500" in result["message"]
    assert [item["method"] for item in seen] == ["POST"]


def test_api_cleanup_delete_failure_reports_failed(tmp_path, monkeypatch):
    store = [{"id": 1, "name": "AUTOTEST_run1_TC-W3"}]
    seen, transport = _api_store_transport(store, delete_status=500)
    monkeypatch.setattr("core.ui_agent.connectors.db_connector",
                        lambda workspace, db_name="": _FakeDb(store))
    result = execute_cleanup(tmp_path, _case(_api_cleanup()), "run1",
                             base_url="https://x.test", transport=transport, **_authorized())
    assert result["status"] == "FAILED"
    assert "500" in result["message"]
    assert result["deleted"] == 0


def test_api_cleanup_bad_response_shape_is_needs_config(tmp_path, monkeypatch):
    store = [{"id": 1, "name": "AUTOTEST_run1_TC-W3"}]
    seen, transport = _api_store_transport(store, query_payload={"data": {}})
    monkeypatch.setattr("core.ui_agent.connectors.db_connector",
                        lambda workspace, db_name="": _FakeDb(store))
    result = execute_cleanup(tmp_path, _case(_api_cleanup()), "run1",
                             base_url="https://x.test", transport=transport, **_authorized())
    assert result["status"] == "NEEDS_CONFIG"
    assert [item["method"] for item in seen] == ["POST"]


def test_api_cleanup_missing_id_field_is_needs_config(tmp_path, monkeypatch):
    store = [{"id": 1, "name": "AUTOTEST_run1_TC-W3"}]
    seen, transport = _api_store_transport(
        store, query_payload={"data": {"records": [{"name": "AUTOTEST_run1_TC-W3"}]}})
    monkeypatch.setattr("core.ui_agent.connectors.db_connector",
                        lambda workspace, db_name="": _FakeDb(store))
    result = execute_cleanup(tmp_path, _case(_api_cleanup()), "run1",
                             base_url="https://x.test", transport=transport, **_authorized())
    assert result["status"] == "NEEDS_CONFIG"
    assert "id" in result["message"]
    assert [item["method"] for item in seen] == ["POST"]


def test_api_cleanup_residue_after_delete_is_failed(tmp_path, monkeypatch):
    """删完接口说成功,但只读复核仍有残留 → FAILED(不信接口自报,信残留复核)。"""
    store = [{"id": 1, "name": "AUTOTEST_run1_TC-W3"}]

    def transport(method, url, *, json_body=None, headers=None, timeout=None):
        if urlsplit(url).path == "/api/items/page":
            return {"status": 200, "headers": {}, "url": url,
                    "text": json.dumps({"data": {"records": [{"id": 1}]}})}
        return {"status": 200, "headers": {}, "url": url, "text": json.dumps({"success": True})}

    monkeypatch.setattr("core.ui_agent.connectors.db_connector",
                        lambda workspace, db_name="": _FakeDb(store))  # store 未真的删掉
    result = execute_cleanup(tmp_path, _case(_api_cleanup()), "run1",
                             base_url="https://x.test", transport=transport, **_authorized())
    assert result["status"] == "FAILED"
    assert result["residue"] == 1
    assert "残留" in result["message"]


def test_cleanup_contract_validates_residue_via():
    assert cleanup_contract_errors(_case(_api_cleanup(residue_via="api"))) == []
    assert cleanup_contract_errors(_case(_api_cleanup(residue_via="db"))) == []
    bad = cleanup_contract_errors(_case(_api_cleanup(residue_via="screenshot")))
    assert any("residue_via" in item for item in bad), bad
    # residue_via=api 但契约没声明 api.query → 残留无法按 API 复核
    no_query = {**_cleanup(residue_via="api"),
                "api": {"delete": {"method": "DELETE", "path": "/api/items/{id}"}}}
    missing = cleanup_contract_errors(_case(no_query))
    assert any("residue_via" in item for item in missing), missing


def test_api_residue_verify_is_authoritative_when_residue_via_api(tmp_path, monkeypatch):
    """residue_via=api:清理后用同一只读 query 复核;DB 不可用也不影响 API 权威结论。"""
    store = [{"id": 21, "name": "AUTOTEST_run1_TC-W3"}]
    seen, transport = _api_store_transport(store)
    monkeypatch.setattr("core.ui_agent.connectors.db_connector",
                        lambda workspace, db_name="": None)
    result = execute_cleanup(tmp_path, _case(_api_cleanup(residue_via="api")), "run1",
                             base_url="https://x.test", transport=transport, **_authorized())
    assert result["status"] == "PASSED", result
    assert result["deleted"] == 1
    assert result["residue_via"] == "api"
    assert result["api_verify"]["status"] == "PASSED"
    assert result["api_verify"]["count"] == 0
    assert result["residue"] == 0
    assert result["targets"][0]["count"] == 0
    assert [item["method"] for item in seen] == ["POST", "DELETE", "POST"]
    assert result["verify"]["status"] == "NEEDS_CONFIG"   # DB 旁证不可用,不影响裁决
    assert store == []


def test_api_residue_visible_fails_even_when_db_reports_zero(tmp_path, monkeypatch):
    """删完接口说成功、DB 旁证 0 行,但 API 复核仍能查到 → FAILED(db 与 api 模式都如此)。"""
    store = [{"id": 31, "name": "AUTOTEST_run1_TC-W3"}]

    def transport(method, url, *, json_body=None, headers=None, timeout=None):
        if urlsplit(url).path == "/api/items/page":
            return {"status": 200, "headers": {}, "url": url,
                    "text": json.dumps({"data": {"records": [{"id": 31}]}})}
        return {"status": 200, "headers": {}, "url": url, "text": json.dumps({"success": True})}

    class ZeroDb(_FakeDb):
        def query(self, sql, params=None):
            return [{"value": 0}]

    monkeypatch.setattr("core.ui_agent.connectors.db_connector",
                        lambda workspace, db_name="": ZeroDb(store))
    # 默认 residue_via=db:DB 旁证 0 行,但 API 复核仍看到 1 条 → 以 API 为准判 FAILED
    db_result = execute_cleanup(tmp_path, _case(_api_cleanup()), "run1",
                                base_url="https://x.test", transport=transport, **_authorized())
    assert db_result["status"] == "FAILED", db_result
    assert db_result["residue"] == 0
    assert db_result["api_verify"]["status"] == "FAILED"
    assert db_result["api_verify"]["count"] == 1
    assert "残留" in db_result["message"]
    # residue_via=api:API 复核为权威,residue 直接反映 API 计数
    api_result = execute_cleanup(tmp_path, _case(_api_cleanup(residue_via="api")), "run1",
                                 base_url="https://x.test", transport=transport, **_authorized())
    assert api_result["status"] == "FAILED", api_result
    assert api_result["residue"] == 1
    assert api_result["targets"][0]["count"] == 1
    assert "残留" in api_result["message"]


def test_api_residue_verify_http_error_is_needs_config_when_residue_via_api(tmp_path, monkeypatch):
    calls: list[str] = []

    def transport(method, url, *, json_body=None, headers=None, timeout=None):
        calls.append(method)
        if method == "DELETE":
            return {"status": 200, "headers": {}, "url": url, "text": "{}"}
        if len(calls) == 1:
            return {"status": 200, "headers": {}, "url": url,
                    "text": json.dumps({"data": {"records": [{"id": 5}]}})}
        return {"status": 503, "headers": {}, "url": url, "text": "{}"}

    monkeypatch.setattr("core.ui_agent.connectors.db_connector",
                        lambda workspace, db_name="": None)
    result = execute_cleanup(tmp_path, _case(_api_cleanup(residue_via="api")), "run1",
                             base_url="https://x.test", transport=transport, **_authorized())
    assert result["status"] == "NEEDS_CONFIG", result
    assert result["api_verify"]["status"] == "NEEDS_CONFIG"
    assert "503" in result["api_verify"]["message"]
    assert "无法核实" in result["message"]
    assert calls == ["POST", "DELETE", "POST"]


def test_api_residue_verify_bad_shape_is_needs_config_when_residue_via_api(tmp_path, monkeypatch):
    calls: list[str] = []

    def transport(method, url, *, json_body=None, headers=None, timeout=None):
        calls.append(method)
        if method == "DELETE":
            return {"status": 200, "headers": {}, "url": url, "text": "{}"}
        payload = ({"data": {"records": [{"id": 5}]}} if len(calls) == 1 else {"data": {}})
        return {"status": 200, "headers": {}, "url": url, "text": json.dumps(payload)}

    monkeypatch.setattr("core.ui_agent.connectors.db_connector",
                        lambda workspace, db_name="": None)
    result = execute_cleanup(tmp_path, _case(_api_cleanup(residue_via="api")), "run1",
                             base_url="https://x.test", transport=transport, **_authorized())
    assert result["status"] == "NEEDS_CONFIG", result
    assert result["api_verify"]["status"] == "NEEDS_CONFIG"
    assert "列表" in result["api_verify"]["message"]
    assert result["residue"] is None


def test_require_marker_hit_downgrades_zero_deleted_to_needs_config(tmp_path, monkeypatch):
    """require_marker_hit:一条都没按 marker 清到 → 无法证明写发生过,不给 PASSED。"""
    store: list[dict] = []
    seen, transport = _api_store_transport(store)
    monkeypatch.setattr("core.ui_agent.connectors.db_connector",
                        lambda workspace, db_name="": _FakeDb(store))
    result = execute_cleanup(tmp_path, _case(_api_cleanup(require_marker_hit=True)), "run1",
                             base_url="https://x.test", transport=transport, **_authorized())
    assert result["status"] == "NEEDS_CONFIG", result
    assert result["deleted"] == 0
    assert "未命中" in result["message"]


def test_require_marker_hit_passes_when_marker_matched(tmp_path, monkeypatch):
    store = [{"id": 7, "name": "AUTOTEST_run1_TC-W3"}]
    seen, transport = _api_store_transport(store)
    monkeypatch.setattr("core.ui_agent.connectors.db_connector",
                        lambda workspace, db_name="": _FakeDb(store))
    result = execute_cleanup(tmp_path, _case(_api_cleanup(require_marker_hit=True)), "run1",
                             base_url="https://x.test", transport=transport, **_authorized())
    assert result["status"] == "PASSED", result
    assert result["deleted"] == 1
    assert store == []


# ── 3. DB 清理(契约显式 db_delete) ───────────────────────────────────


def _sqlite_workspace(tmp_path: Path, rows: list[str], *, with_write: bool = True) -> Path:
    from sqlalchemy import create_engine, text

    workspace = tmp_path / "workspace"
    (workspace / "config").mkdir(parents=True)
    db_path = (tmp_path / "app.db").as_posix()
    engine = create_engine(f"sqlite:///{db_path}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE items (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT)"))
        for name in rows:
            conn.execute(text("INSERT INTO items (name) VALUES (:name)"), {"name": name})
    engine.dispose()
    cfg: dict = {"readonly": {"dsn": f"sqlite:///{db_path}"}}
    if with_write:
        cfg["write"] = {"dsn": f"sqlite:///{db_path}"}
        cfg["default_write"] = "test"
    (workspace / "config" / "db.yaml").write_text(
        yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    return workspace


def _names(workspace: Path) -> list[str]:
    from sqlalchemy import create_engine, text

    engine = create_engine(f"sqlite:///{(workspace.parent / 'app.db').as_posix()}")
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT name FROM items ORDER BY id")).fetchall()
    engine.dispose()
    return [row[0] for row in rows]


def _db_cleanup_case(**overrides) -> dict:
    return _case(_cleanup(db_delete=True, **overrides))


def test_db_cleanup_deletes_only_marker_rows_and_verifies_residue(tmp_path):
    from core.workspace import set_workspace, workspace_root

    workspace = _sqlite_workspace(
        tmp_path, ["AUTOTEST_run1_TC-W3", "AUTOTEST_run1_TC-W3-2", "正常数据"])
    previous = workspace_root()
    set_workspace(workspace)
    try:
        result = execute_cleanup(workspace, _db_cleanup_case(), "run1", **_authorized())
    finally:
        set_workspace(previous)
    assert result["status"] == "PASSED", result
    assert result["method"] == "db"
    assert result["deleted"] == 2
    assert result["residue"] == 0
    assert _names(workspace) == ["正常数据"]


def test_db_cleanup_refuses_without_write_connection(tmp_path):
    from core.workspace import set_workspace, workspace_root

    workspace = _sqlite_workspace(tmp_path, ["AUTOTEST_run1_TC-W3"], with_write=False)
    previous = workspace_root()
    set_workspace(workspace)
    try:
        result = execute_cleanup(workspace, _db_cleanup_case(), "run1", **_authorized())
    finally:
        set_workspace(previous)
    assert result["status"] == "NEEDS_CONFIG"
    assert "写" in result["message"]
    assert _names(workspace) == ["AUTOTEST_run1_TC-W3"]


def test_db_cleanup_refuses_when_rows_exceed_max_rows(tmp_path):
    from core.workspace import set_workspace, workspace_root

    workspace = _sqlite_workspace(tmp_path, ["AUTOTEST_run1_TC-W3"] * 3)
    previous = workspace_root()
    set_workspace(workspace)
    try:
        result = execute_cleanup(workspace, _db_cleanup_case(max_rows=2), "run1",
                                 **_authorized())
    finally:
        set_workspace(previous)
    assert result["status"] == "NEEDS_CONFIG"
    assert "上限" in result["message"]
    assert len(_names(workspace)) == 3


def test_db_cleanup_requires_explicit_db_delete_flag(tmp_path):
    from core.workspace import set_workspace, workspace_root

    workspace = _sqlite_workspace(tmp_path, ["AUTOTEST_run1_TC-W3"])
    previous = workspace_root()
    set_workspace(workspace)
    try:
        result = execute_cleanup(workspace, _case(_cleanup()), "run1", **_authorized())
    finally:
        set_workspace(previous)
    assert result["status"] == "NEEDS_CONFIG"
    assert _names(workspace) == ["AUTOTEST_run1_TC-W3"]


def test_db_cleanup_rejects_target_outside_allowed_tables(tmp_path):
    from core.workspace import set_workspace, workspace_root

    workspace = _sqlite_workspace(tmp_path, ["AUTOTEST_run1_TC-W3"])
    previous = workspace_root()
    set_workspace(workspace)
    try:
        case = _case(_cleanup(db_delete=True, allowed_tables=["items"],
                              targets=[{"table": "other", "column": "name"}]))
        result = execute_cleanup(workspace, case, "run1", **_authorized())
    finally:
        set_workspace(previous)
    assert result["status"] == "NEEDS_CONFIG"
    assert _names(workspace) == ["AUTOTEST_run1_TC-W3"]


def test_execute_write_batch_rolls_back_when_row_budget_exceeded(tmp_path):
    from sqlalchemy import create_engine, text

    from db.client import DbClient, WriteBudgetExceeded

    db_path = (tmp_path / "budget.db").as_posix()
    engine = create_engine(f"sqlite:///{db_path}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE a (name TEXT)"))
        conn.execute(text("CREATE TABLE b (name TEXT)"))
        conn.execute(text("INSERT INTO a (name) VALUES ('m1'),('m2')"))
        conn.execute(text("INSERT INTO b (name) VALUES ('m3'),('m4')"))
    engine.dispose()
    client = DbClient(dsn_readonly=f"sqlite:///{db_path}", dsn_write=f"sqlite:///{db_path}")
    try:
        with pytest.raises(WriteBudgetExceeded):
            client.execute_write_batch(
                [("DELETE FROM a WHERE name LIKE :m", {"m": "%m%"}),
                 ("DELETE FROM b WHERE name LIKE :m", {"m": "%m%"})],
                max_total_rows=2)
        assert client.query("SELECT COUNT(*) AS c FROM a")[0]["c"] == 2
        assert client.query("SELECT COUNT(*) AS c FROM b")[0]["c"] == 2
        counts = client.execute_write_batch(
            [("DELETE FROM a WHERE name LIKE :m", {"m": "%m%"})], max_total_rows=2)
        assert counts == [2]
    finally:
        client.close()


# ── 4. 清理结论落地 ──────────────────────────────────────────────────


def test_apply_cleanup_verdict_downgrades_only_passed_results():
    passed = {"status": "PASSED", "error": ""}
    apply_cleanup_verdict(passed, {"status": "PASSED", "message": "残留 0 行"})
    assert passed["status"] == "PASSED" and passed["error"] == ""

    blocked = {"status": "PASSED", "error": ""}
    apply_cleanup_verdict(blocked, {"status": "NEEDS_CONFIG", "message": "只读连接不可用"})
    assert blocked["status"] == "INCONCLUSIVE"
    assert "清理" in blocked["error"] and "只读连接不可用" in blocked["error"]

    dirty = {"status": "PASSED", "error": ""}
    apply_cleanup_verdict(dirty, {"status": "FAILED", "message": "清理后仍有 2 行残留"})
    assert dirty["status"] == "FAILED" and "残留" in dirty["error"]

    failed = {"status": "FAILED", "error": "原失败"}
    apply_cleanup_verdict(failed, {"status": "NEEDS_CONFIG", "message": "x"})
    assert failed["status"] == "FAILED" and failed["error"] == "原失败"

    blocked_run = {"status": "BLOCKED", "error": "写被拦截"}
    apply_cleanup_verdict(blocked_run, {"status": "NEEDS_CONFIG", "message": "x"})
    assert blocked_run["status"] == "BLOCKED"


# ── 5. UI 写用例:marker 替换 + 原值快照→执行→还原 ───────────────────


def test_substitute_marker_in_actions_replaces_only_marker_placeholder():
    actions = [
        {"action": "text", "label": "名称", "value": "AUTOTEST-${marker}"},
        {"action": "upload", "label": "附件", "path": "${last_download}"},
        {"action": "click", "text": "保存"},
    ]
    replaced = substitute_marker_in_actions(actions, "AUTOTEST-run1-TC1")
    assert replaced[0]["value"] == "AUTOTEST-AUTOTEST-run1-TC1"
    assert replaced[1]["path"] == "${last_download}"
    assert actions[0]["value"] == "AUTOTEST-${marker}"   # 不改调用方传入的 list
    assert substitute_marker_in_actions(actions, "")[0]["value"] == "AUTOTEST-${marker}"


def test_edited_labels_ignores_query_filters_and_clicks():
    actions = [
        {"action": "text", "label": "搜索", "value": "AUTOTEST-${marker}", "purpose": "query"},
        {"action": "text", "label": "名称", "value": "AUTOTEST-${marker}"},
        {"action": "select", "label": "状态", "value": "启用"},
        {"action": "select", "label": "筛选状态", "value": "全部", "purpose": "query"},
        {"action": "click", "text": "保存"},
        {"action": "text", "label": "空值", "value": ""},
    ]
    assert edited_labels(actions) == ["名称", "状态"]


def test_snapshot_guard_uses_reversible_edit():
    ok = snapshot_guard({"名称": "旧名称"})
    assert ok["reversible"] is True and ok["reason"] == ""
    blocked = snapshot_guard({"名称": "旧名称", "备注": "  "})
    assert blocked["reversible"] is False
    assert "备注" in blocked["reason"]
    assert snapshot_guard({"备注": ""}, required=False)["reversible"] is True


def test_restore_actions_fill_back_original_and_commit():
    actions = [
        {"action": "text", "label": "名称", "value": "AUTOTEST-run1-TC1"},
        {"action": "click", "text": "查询"},
        {"action": "click", "text": "保存"},
    ]
    restored = restore_actions(actions, {"名称": "旧名称"})
    assert restored["ok"] is True
    assert restored["actions"] == [
        {"action": "text", "label": "名称", "value": "旧名称"},
        {"action": "click", "text": "保存"},
    ]
    missing_commit = restore_actions([{"action": "text", "label": "名称", "value": "x"}],
                                     {"名称": "旧名称"})
    assert missing_commit["ok"] is False and "保存" in missing_commit["reason"]
    no_value = restore_actions(actions, {"名称": None})
    assert no_value["ok"] is False and "原值" in no_value["reason"]


def test_run_with_snapshot_restore_snapshots_executes_and_restores():
    actions = [{"action": "text", "label": "名称", "value": "AUTOTEST-run1-TC1"},
               {"action": "click", "text": "保存"}]
    cleanup = {"restore": {"strategy": "snapshot"}}
    calls: list = []

    def fake_run():
        calls.append("run")
        return {"status": "PASSED", "actions": [], "assertions": []}

    def fake_restore(restore_actions_list):
        calls.append(("restore", restore_actions_list))
        return [{"action": "text", "ok": True}, {"action": "click", "ok": True}]

    execution = run_with_snapshot_restore(
        actions, cleanup, run=fake_run,
        read_field=lambda label: "旧名称", apply_restore=fake_restore)
    assert execution["status"] == "PASSED"
    assert execution["restore"]["status"] == "PASSED"
    assert execution["restore"]["snapshot"] == {"名称": "旧名称"}
    assert calls == ["run", ("restore", [
        {"action": "text", "label": "名称", "value": "旧名称"},
        {"action": "click", "text": "保存"}])]


def test_run_with_snapshot_restore_blocks_when_guard_rejects():
    actions = [{"action": "text", "label": "名称", "value": "AUTOTEST-run1-TC1"},
               {"action": "click", "text": "保存"}]
    ran: list = []
    execution = run_with_snapshot_restore(
        actions, {"restore": {"strategy": "snapshot"}}, run=lambda: ran.append(1) or {},
        read_field=lambda label: "", apply_restore=lambda items: [])
    assert execution["status"] == "BLOCKED"
    assert "可逆写守卫" in execution["error"]
    assert ran == []


def test_run_with_snapshot_restore_marks_failed_when_restore_fails():
    actions = [{"action": "text", "label": "名称", "value": "AUTOTEST-run1-TC1"},
               {"action": "click", "text": "保存"}]
    execution = run_with_snapshot_restore(
        actions, {"restore": {"strategy": "snapshot"}},
        run=lambda: {"status": "PASSED", "actions": [], "assertions": []},
        read_field=lambda label: "旧名称",
        apply_restore=lambda items: [{"action": "text", "ok": False, "error": "找不到输入框"}])
    assert execution["status"] == "FAILED"
    assert execution["restore"]["status"] == "FAILED"
    assert "还原" in execution["error"]


def test_run_without_restore_spec_only_runs():
    calls: list = []
    execution = run_with_snapshot_restore(
        [{"action": "click", "text": "保存"}], {}, run=lambda: calls.append("run") or {"status": "PASSED"},
        read_field=lambda label: "x", apply_restore=lambda items: [])
    assert execution["status"] == "PASSED"
    assert calls == ["run"]


def test_ui_plan_substitutes_marker_and_restores_snapshot(tmp_path, monkeypatch):
    from scripts.agent_test import _run_ui_plan

    plan = SimpleNamespace(
        case_id="TC1",
        cleanup={"marker": "AUTOTEST_${run}_${case_id}", "restore": {"strategy": "snapshot"}},
        actions=[{"action": "text", "label": "名称", "value": "AUTOTEST-${marker}"},
                 {"action": "click", "text": "保存"}],
        oracles=[])

    class FakeRuntime:
        def __init__(self):
            self.seen: list = []

        def run(self, page, run_plan, evidence_dir):
            self.seen = list(run_plan.actions)
            return SimpleNamespace(to_dict=lambda: {
                "status": "PASSED", "actions": [], "assertions": [], "evidence": []})

    replayed: list = []

    def fake_replay(page, actions):
        replayed.append(list(actions))
        return [{"action": item["action"], "ok": True} for item in actions]

    monkeypatch.setattr("core.ui_exec.read_field_text", lambda page, label: "旧名称")
    monkeypatch.setattr("core.ui_actions.replay", fake_replay)
    runtime = FakeRuntime()
    execution = _run_ui_plan(page=object(), plan=plan, runtime=runtime,
                             run_dir=tmp_path, run_id="r1")
    assert runtime.seen[0]["value"] == "AUTOTEST-AUTOTEST_r1_TC1"
    assert execution["status"] == "PASSED"
    assert execution["restore"]["status"] == "PASSED"
    assert replayed == [[{"action": "text", "label": "名称", "value": "旧名称"},
                         {"action": "click", "text": "保存"}]]


def test_ui_plan_without_restore_spec_still_substitutes_marker(tmp_path, monkeypatch):
    from scripts.agent_test import _run_ui_plan

    plan = SimpleNamespace(
        case_id="TC2", cleanup={"marker": "AUTOTEST_${run}"},
        actions=[{"action": "text", "label": "名称", "value": "AUTOTEST-${marker}"}],
        oracles=[])

    class FakeRuntime:
        def __init__(self):
            self.seen: list = []

        def run(self, page, run_plan, evidence_dir):
            self.seen = list(run_plan.actions)
            return SimpleNamespace(to_dict=lambda: {"status": "PASSED", "actions": [],
                                                    "assertions": [], "evidence": []})

    replayed: list = []
    monkeypatch.setattr("core.ui_actions.replay",
                        lambda page, actions: replayed.append(actions) or [])
    runtime = FakeRuntime()
    execution = _run_ui_plan(page=object(), plan=plan, runtime=runtime,
                             run_dir=tmp_path, run_id="r9")
    assert runtime.seen[0]["value"] == "AUTOTEST-AUTOTEST_r9"
    assert "restore" not in execution
    assert replayed == []


def test_ui_plan_substitutes_marker_in_oracles_too(tmp_path, monkeypatch):
    """写用例 oracle 里引用 ${marker} 也要替换成最终 marker,否则断言必然对不上。"""
    from scripts.agent_test import _run_ui_plan

    plan = SimpleNamespace(
        case_id="TC3", cleanup={"marker": "AUTOTEST_${run}"},
        actions=[{"action": "text", "label": "名称", "value": "${marker}"}],
        oracles=[{"kind": "field_value_equals", "value": "名称", "expected": "${marker}",
                  "exec": {"kind": "field_value_equals", "value": "名称",
                           "expected": "${marker}", "fields": ["${marker}"]}}])

    class FakeRuntime:
        def __init__(self):
            self.seen = None

        def run(self, page, run_plan, evidence_dir):
            self.seen = list(run_plan.oracles)
            return SimpleNamespace(to_dict=lambda: {"status": "PASSED", "actions": [],
                                                    "assertions": [], "evidence": []})

    monkeypatch.setattr("core.ui_actions.replay", lambda page, actions: [])
    runtime = FakeRuntime()
    _run_ui_plan(page=object(), plan=plan, runtime=runtime, run_dir=tmp_path, run_id="r5")
    oracle = runtime.seen[0]
    assert oracle["expected"] == "AUTOTEST_r5"
    assert oracle["exec"]["expected"] == "AUTOTEST_r5"
    assert oracle["exec"]["fields"] == ["AUTOTEST_r5"]


# ── 6. scripts.case_run 编译路径端到端:cleanup 非 PASSED 不给 PASS ──


def _compiled_write_case() -> dict:
    return {
        "schema_version": 2, "case_id": "TCW3", "title": "写用例-创建",
        "risk": "write", "write_risk": True,
        "steps": [{"action": "page", "target": "https://x.test/list"}],
        "api_calls": [{"method": "POST", "path": "/api/items/create",
                       "params": {}, "body": {"kind": "MANUAL"}}],
        "cleanup": _api_cleanup(),
        "oracles": [{"id": "A-001", "subject": "创建接口返回", "operator": "equals",
                     "expected": True, "proof": "api", "strength": "L1",
                     "kind": "api_value",
                     "exec": {"kind": "api_value", "method": "POST",
                              "path_template": "/api/items/create", "value": True,
                              "expected": True, "source": "成功返回 true", "fields": []}}],
    }


def _run_case_run(tmp_path: Path, monkeypatch, *, residue_rows: int | None):
    from scripts import case_run

    cases_file = tmp_path / "compiled.yaml"
    cases_file.write_text(yaml.safe_dump([_compiled_write_case()], allow_unicode=True),
                          encoding="utf-8")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    report_dir = workspace / "reports" / "r-w3"

    # marker = AUTOTEST_${run}_${case_id},run_id = "<report>-001-TCW3"
    store = [{"id": 1, "name": "AUTOTEST_r-w3-001-TCW3_TCW3"}]
    seen, transport = _api_store_transport(store)
    monkeypatch.setattr("core.api_execution._default_transport", transport)
    if residue_rows is None:
        monkeypatch.setattr("core.ui_agent.connectors.db_connector",
                            lambda workspace, db_name="": None)
    else:
        class StuckDb(_FakeDb):
            def query(self, sql, params=None):
                return [{"value": residue_rows}]

        monkeypatch.setattr("core.ui_agent.connectors.db_connector",
                            lambda workspace, db_name="": StuckDb(store))

    def fake_run(request):
        return {"status": "PASSED", "execution": {"status": "PASSED", "assertions": [],
                                                  "actions": [], "duration_s": 0.01}}

    monkeypatch.setattr(case_run, "run_agent_test", fake_run)
    args = SimpleNamespace(
        cases=str(cases_file), url="https://x.test", workspace=str(workspace),
        compiled=True, only=None, source=None, role="default", session="",
        risk_policy="authorized_write", allow_write=True, write_scope=WRITE_SCOPE,
        allow_destructive=False, run_id="r-w3", workers=1, max_steps=30, headed=False,
        no_persist=True, no_session_refresh=True, interactive_login=False, plan_only=False,
        allow_unresolved=False, confirmations=None)
    summary = case_run.execute(args, report_dir=report_dir)
    saved = json.loads((report_dir / "summary.json").read_text(encoding="utf-8"))
    return saved, report_dir, seen, store


def test_case_run_cleanup_passed_allows_pass(tmp_path, monkeypatch):
    saved, report_dir, seen, store = _run_case_run(tmp_path, monkeypatch, residue_rows=0)
    assert saved["results"][0]["status"] == "PASSED"
    assert saved["results"][0]["cleanup"]["status"] == "PASSED"
    assert saved["results"][0]["cleanup"]["deleted"] == 1
    assert saved["results"][0]["cleanup"]["api_verify"]["count"] == 0
    assert [item["method"] for item in seen] == ["POST", "DELETE", "POST"]
    assert store == []
    cleanup_path = report_dir / "cases" / "TCW3" / "cleanup.json"
    assert cleanup_path.is_file()
    assert json.loads(cleanup_path.read_text(encoding="utf-8"))["status"] == "PASSED"
    registry = json.loads((report_dir / "cleanup_registry.json").read_text(encoding="utf-8"))
    assert registry and registry[-1]["status"] == "PASSED"


def test_case_run_cleanup_needs_config_downgrades_pass_to_inconclusive(tmp_path, monkeypatch):
    saved, _, _, _ = _run_case_run(tmp_path, monkeypatch, residue_rows=None)
    result = saved["results"][0]
    assert result["status"] == "INCONCLUSIVE"
    assert result["cleanup"]["status"] == "NEEDS_CONFIG"
    assert "清理" in result["error"]
    assert saved["status"] != "PASSED"


def test_case_run_cleanup_residue_fails_the_case(tmp_path, monkeypatch):
    saved, _, _, _ = _run_case_run(tmp_path, monkeypatch, residue_rows=2)
    result = saved["results"][0]
    assert result["status"] == "FAILED"
    assert result["cleanup"]["status"] == "FAILED"
    assert "残留" in result["error"]
    assert saved["status"] == "FAILED"
