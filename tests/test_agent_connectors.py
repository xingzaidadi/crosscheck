from core.ui_agent.connectors import cross_layer_plan, db_scalar_check, event_readiness, reconcile_ui_api


def test_cross_layer_plan_marks_optional_connectors_explicitly(tmp_path):
    result = cross_layer_plan(tmp_path, ["ui", "api", "db", "event"])
    assert result["ui"]["status"] == "AVAILABLE"
    assert result["api"]["status"] == "AVAILABLE"
    assert result["db"]["status"] == "NEEDS_CONFIG"
    assert result["event"]["status"] == "NEEDS_CONFIG"


def test_cross_layer_plan_detects_workspace_connector(tmp_path):
    config = tmp_path / "config"
    config.mkdir()
    (config / "db.yaml").write_text("readonly:\n  dsn: sqlite:///test.db\n", encoding="utf-8")
    result = cross_layer_plan(tmp_path, ["db"])
    assert result["db"]["status"] == "READY"


def test_reconcile_ui_api_is_conservative():
    assert reconcile_ui_api("订单1001 状态 待处理", {"code": "1001", "status": "待处理"})["status"] == "PASSED"
    assert reconcile_ui_api("空页面", {"code": "1001"})["status"] == "INCONCLUSIVE"


def test_db_scalar_check_reports_missing_connector(tmp_path):
    result = db_scalar_check(tmp_path, table="orders", column="status", expected="DONE")
    assert result["status"] == "NEEDS_CONFIG"


def test_event_readiness_reports_missing_connector(tmp_path):
    assert event_readiness(tmp_path, event_name="order.created")["status"] == "NEEDS_CONFIG"


def _fake_db_config(monkeypatch, *, databases, default_readonly=""):
    import core.config as config

    def fake_load(name):
        if name == "db.yaml":
            return {"databases": databases, "default_readonly": default_readonly}
        return {}

    monkeypatch.setattr(config, "_load", fake_load)


def test_db_connector_resolves_default_readonly_database(monkeypatch, tmp_path):
    """db.yaml 的 default_readonly 必须生效:hook 之前只认 databases.readonly,真实配置永远连不上。"""
    from core.ui_agent import connectors
    from db.client import DbClient

    seen = {}

    class FakeClient:
        def __init__(self, **kwargs):
            seen.update(kwargs)

        def close(self):
            pass

    monkeypatch.setattr("core.config._load", lambda name: {
        "databases": {"ebuy_demand": {"host": "h", "port": 3306,
                                      "database": "d", "user": "u", "password": "p"}},
        "default_readonly": "ebuy_demand",
    } if name == "db.yaml" else {})
    monkeypatch.setattr("db.client.DbClient", FakeClient)

    client = connectors.db_connector(tmp_path)

    assert client is not None
    assert seen["readonly_params"]["database"] == "d"
    assert seen["dsn_readonly"] is None


def test_db_connector_explicit_name_beats_default(monkeypatch, tmp_path):
    from core.ui_agent import connectors

    seen = {}

    class FakeClient:
        def __init__(self, **kwargs):
            seen.update(kwargs)

        def close(self):
            pass

    monkeypatch.setattr("core.config._load", lambda name: {
        "databases": {
            "a": {"host": "h", "port": 1, "database": "a_db", "user": "u", "password": "p"},
            "b": {"host": "h", "port": 2, "database": "b_db", "user": "u", "password": "p"},
        },
        "default_readonly": "a",
    } if name == "db.yaml" else {})
    monkeypatch.setattr("db.client.DbClient", FakeClient)

    connectors.db_connector(tmp_path, db_name="b")

    assert seen["readonly_params"]["database"] == "b_db"


def test_db_connector_returns_none_without_usable_config(monkeypatch, tmp_path):
    from core.ui_agent import connectors

    monkeypatch.setattr("core.config._load", lambda name: {})

    assert connectors.db_connector(tmp_path) is None
    assert connectors.db_connector(tmp_path, db_name="missing") is None
