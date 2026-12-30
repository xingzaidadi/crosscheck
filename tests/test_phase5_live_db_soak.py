"""Phase 5 真机 DB 层 soak:3 个测试库 × 20 用例 × 5 次(用 sqlite 夹具替身验证编排与残留门禁)。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.live_db_soak import MODE, SOAK_TABLE, run_live_db_soak  # noqa: E402
from db.client import DbClient  # noqa: E402

DEFAULT_SYSTEMS = ("sys_a", "sys_b", "sys_c")
CREATE_SOAK_SQL = (
    "CREATE TABLE autotest_soak_rows (marker VARCHAR(255) NOT NULL, "
    "case_id VARCHAR(128) NOT NULL, round_no INTEGER NOT NULL, case_role VARCHAR(32) NOT NULL)"
)
INSERT_SOAK_SQL = (
    "INSERT INTO autotest_soak_rows (marker, case_id, round_no, case_role) "
    "VALUES ('AUTOTEST_other_run_r1_X-01', 'X-01', 1, 'operator')"
)


def _sqlite_url(tmp_path: Path, name: str) -> str:
    return f"sqlite:///{(tmp_path / f'{name}.sqlite').as_posix()}"


def _clients(tmp_path: Path, systems=DEFAULT_SYSTEMS) -> dict[str, DbClient]:
    return {name: DbClient(dsn_readonly=_sqlite_url(tmp_path, name),
                           dsn_write=_sqlite_url(tmp_path, name))
            for name in systems}


class _NoDeleteClient(DbClient):
    """DELETE 语句被吞掉的故障替身:验证残留门禁能把泄漏行拦下来。"""

    def execute_write_batch(self, statements, *, max_total_rows=None):
        kept = [(sql, params) for sql, params in statements
                if not str(sql).lstrip().upper().startswith("DELETE")]
        if not kept:
            return [0] * len(statements)
        counts = super().execute_write_batch(kept, max_total_rows=max_total_rows)
        return counts + [0] * (len(statements) - len(kept))


def test_live_db_soak_runs_full_matrix_and_leaves_no_residue(tmp_path):
    clients = _clients(tmp_path)
    report = run_live_db_soak("p5-test", clients=clients, cases_per_system=2, rounds=2)
    assert report["passed"] is True
    assert report["mode"] == MODE
    assert report["systems"] == list(DEFAULT_SYSTEMS)
    assert report["soak_runs"] == 2
    assert report["executions"] == 12
    assert report["distinct_markers"] == 12
    assert report["residue_total"] == 0
    assert report["failures"] == []
    assert [rnd["residue_count"] for rnd in report["rounds"]] == [0, 0]
    markers = [case["marker"] for rnd in report["rounds"] for case in rnd["cases"]]
    assert len(markers) == 12 and len(set(markers)) == 12
    assert all(marker.startswith("AUTOTEST_p5-test_r") for marker in markers)
    summary = report["system_summary"]
    assert set(summary) == set(DEFAULT_SYSTEMS)
    for name in DEFAULT_SYSTEMS:
        assert summary[name] == {"executions": 4, "passed": 4,
                                 "distinct_markers": 4, "residue": 0}
        # 本轮新建的专用表 soak 后已 DROP,不留痕迹
        assert SOAK_TABLE not in clients[name].tables()
    assert report["table_cleanup"]["sys_a"] == {
        "existed_before": False, "created": True, "dropped": True}
    # 报告里不得出现任何连接凭据字段
    blob = json.dumps(report, ensure_ascii=False)
    for secret_key in ("password", "host", "user"):
        assert f'"{secret_key}"' not in blob


def test_live_db_soak_fails_and_keeps_table_when_cleanup_leaks(tmp_path):
    clients = _clients(tmp_path)
    leak = _NoDeleteClient(dsn_readonly=_sqlite_url(tmp_path, "sys_b"),
                           dsn_write=_sqlite_url(tmp_path, "sys_b"))
    clients["sys_b"] = leak
    report = run_live_db_soak("p5-leak", clients=clients, cases_per_system=2, rounds=2)
    assert report["passed"] is False
    # 第 1 轮残留 2 行(2 个 marker),第 2 轮再漏 2 行 → 轮末扫描 4 行,累计 6
    assert report["residue_total"] == 6
    assert report["failures"]
    assert all(item["cleanup_error"] for item in report["failures"])
    assert report["system_summary"]["sys_b"]["residue"] == 6
    assert report["table_cleanup"]["sys_b"]["dropped"] is False
    # 有残留时不删表,留下证据;其余系统不受影响
    assert SOAK_TABLE in leak.tables()
    assert SOAK_TABLE not in clients["sys_a"].tables()


def test_live_db_soak_refuses_pre_existing_rows_in_soak_table(tmp_path):
    clients = _clients(tmp_path)
    db = clients["sys_a"]
    db.execute_write(CREATE_SOAK_SQL)
    db.execute_write(INSERT_SOAK_SQL)
    with pytest.raises(ValueError, match="sys_a"):
        run_live_db_soak("p5-busy", clients=clients, cases_per_system=1, rounds=1)
    # 拒绝前不删除既有数据
    rows = db.query("SELECT COUNT(*) AS c FROM autotest_soak_rows")
    assert int(rows[0]["c"]) == 1


def test_live_db_soak_reuses_empty_pre_existing_table_and_keeps_it(tmp_path):
    clients = _clients(tmp_path)
    db = clients["sys_a"]
    db.execute_write(CREATE_SOAK_SQL)
    report = run_live_db_soak("p5-reuse", clients=clients, cases_per_system=1, rounds=1)
    assert report["passed"] is True
    assert report["table_cleanup"]["sys_a"] == {
        "existed_before": True, "created": False, "dropped": False}
    assert SOAK_TABLE in db.tables()
    rows = db.query("SELECT COUNT(*) AS c FROM autotest_soak_rows")
    assert int(rows[0]["c"]) == 0


def test_live_db_soak_requires_exactly_three_systems(tmp_path):
    clients = _clients(tmp_path, systems=("sys_a", "sys_b"))
    with pytest.raises(ValueError):
        run_live_db_soak("p5-bad", clients=clients)


def test_live_db_soak_rejects_missing_client(tmp_path):
    clients = _clients(tmp_path)
    with pytest.raises(ValueError, match="sys_z"):
        run_live_db_soak("p5-missing", clients=clients,
                         systems=["sys_a", "sys_b", "sys_z"])


def test_script_main_roundtrip_with_injected_clients(tmp_path, capsys, monkeypatch):
    sys.path.insert(0, str(ROOT / "scripts"))
    import phase5_live_db_soak as script  # noqa: E402

    clients = _clients(tmp_path)
    monkeypatch.setattr(script, "build_live_clients", lambda systems: clients)
    out = tmp_path / "live-soak.json"
    code = script.main(["--run-id", "p5-cli", "--systems", "sys_a,sys_b,sys_c",
                        "--cases-per-system", "1", "--rounds", "1",
                        "--out", str(out), "--json"])
    assert code == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["passed"] is True
    assert report["executions"] == 3
    assert json.loads(capsys.readouterr().out)["passed"] is True


def test_script_main_rejects_wrong_system_count(tmp_path, capsys):
    sys.path.insert(0, str(ROOT / "scripts"))
    import phase5_live_db_soak as script  # noqa: E402

    out = tmp_path / "never.json"
    code = script.main(["--run-id", "p5-bad", "--systems", "only_one", "--out", str(out)])
    assert code == 2
    assert not out.exists()
    assert "3" in capsys.readouterr().err
