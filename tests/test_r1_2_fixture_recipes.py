"""R1.2: 15 个 present=false fixture 的数据准备 recipe + fixture ledger。

覆盖:
1. recipe 配置校验(blocked 必填原因 / db_probe 只读 SQL / http_probe / local_file);
2. db_probe 只读探测: 有行→available(refs/value), 空行/不足 min_rows/异常→blocked 带原因;
3. http_probe: 无 fetcher 明确 blocked, 有 fetcher 按 records_path/ref_field 提取;
4. local_file: 复用 ui_fixture_lifecycle 产文件并写入 fixture_ledger, 可清理;
5. resolve_recipes / write_ledger / load_ledger 摘要与往返;
6. PageProfile 按 fixture_ledger 引用合并: available→present+refs/value(占位符可解析),
   blocked→保留 missing 并把原因带进 DATA_MISSING;present=true 的既有夹具不被覆盖;
7. workspace 集成: recipes 覆盖全部 present=false fixture, ledger 生效后
   blocked_by_data / DATA_MISSING 下降且 strict_ratio 不回退, 业务词不进 core。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest
import yaml

from core import golden_regression
from core.case_source import RawCase
from core.casegen import PageProfile, generate_case
from core.fixture_registry import (
    ledger_summary,
    load_ledger,
    load_recipes,
    merge_fixture,
    recipe_errors,
    resolve_recipe,
    resolve_recipes,
    write_ledger,
)
from core.ui_fixture_lifecycle import cleanup_fixtures

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 22, 12, 0, 0)


# ── helpers ─────────────────────────────────────────────────────────


def _fake_db(rows, seen: list[str] | None = None):
    class Client:
        def query(self, sql, params=None):
            if seen is not None:
                seen.append(sql)
            return list(rows)

        def close(self):
            pass

    return lambda workspace, db_name="": Client()


def _unit_profile(tmp_path: Path, *, ledger_ref: str | None = "../reports/ledger.json",
                  ledger: dict | None = None) -> PageProfile:
    (tmp_path / "profiles").mkdir(parents=True, exist_ok=True)
    (tmp_path / "reports").mkdir(parents=True, exist_ok=True)
    data = {
        "site": "unit-r1-2",
        "base_url": "https://x.test",
        "routes": [
            {"module_regex": "列表页", "page": "list", "url": "/detail?id={demand_id}"},
            {"module_regex": "编辑页", "page": "edit", "url": "/edit?id={demand_id}"},
        ],
        "known_texts": ["名称"],
        "columns": ["名称"],
        "controls": {"common": ["确定"], "list": ["查询"], "edit": ["保存"]},
        "data_keywords": [
            {"pattern": "DEMAND", "fixture": "demand_record", "description": "可编辑需求记录"},
        ],
        "fixtures": {
            "demand_record": {"present": False, "description": "可编辑需求记录"},
            "blocked_record": {"present": False, "description": "被阻断记录"},
            "already_present": {"present": True, "description": "既有夹具", "refs": ["KEEP"]},
        },
    }
    if ledger_ref is not None:
        data["fixture_ledger"] = ledger_ref
    if ledger is None:
        ledger = {"schema_version": 1, "fixtures": {
            "demand_record": {"status": "available", "refs": ["C1", "C2"],
                              "source": {"type": "db_probe"}},
            "demand_id": {"status": "available", "refs": ["C1"], "value": "99",
                          "source": {"type": "db_probe"}},
            "blocked_record": {"status": "blocked", "reason": "db_probe 无匹配行"},
            "already_present": {"status": "blocked", "reason": "不应覆盖既有 present=true"},
        }}
    (tmp_path / "reports" / "ledger.json").write_text(
        json.dumps(ledger, ensure_ascii=False), encoding="utf-8")
    path = tmp_path / "profiles" / "page.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return PageProfile.load(path)


# ── recipe 配置校验 ─────────────────────────────────────────────────


def test_load_recipes_missing_returns_empty_and_invalid_raises(tmp_path):
    assert load_recipes(tmp_path / "none.yaml") == {"version": 1, "recipes": {}}
    bad = tmp_path / "bad.yaml"
    bad.write_text("- not-a-mapping\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_recipes(bad)


def test_recipe_errors_validates_kind_sql_and_specs():
    ok = {"version": 1, "recipes": {
        "a": {"kind": "blocked", "reason": "无持久状态"},
        "b": {"kind": "db_probe", "db": "p2p", "ref_column": "cost_code",
              "sql": "SELECT cost_code, updated_time, created_time FROM t WHERE delete_flag = 0;"},
        "c": {"kind": "http_probe", "method": "POST", "url": "https://x.test/api/list"},
        "d": {"kind": "local_file",
              "spec": {"kind": "txt", "marker": "FIXTURE-1", "content": "{}"}},
    }}
    assert recipe_errors(ok) == []

    bad_kind = {"version": 1, "recipes": {"a": {"kind": "shell"}}}
    assert recipe_errors(bad_kind)

    no_reason = {"version": 1, "recipes": {"a": {"kind": "blocked"}}}
    assert recipe_errors(no_reason)

    write_sql = {"version": 1, "recipes": {"a": {
        "kind": "db_probe", "db": "p2p", "sql": "UPDATE t SET a = 1"}}}
    assert recipe_errors(write_sql)

    multi_sql = {"version": 1, "recipes": {"a": {
        "kind": "db_probe", "db": "p2p", "sql": "SELECT 1; DROP TABLE t"}}}
    assert recipe_errors(multi_sql)

    missing_db = {"version": 1, "recipes": {"a": {"kind": "db_probe", "sql": "SELECT 1"}}}
    assert recipe_errors(missing_db)

    bad_http = {"version": 1, "recipes": {"a": {
        "kind": "http_probe", "method": "PUT", "url": "ftp://x.test"}}}
    assert recipe_errors(bad_http)

    bad_file = {"version": 1, "recipes": {"a": {
        "kind": "local_file", "spec": {"kind": "exe", "marker": "FIXTURE-1"}}}}
    assert recipe_errors(bad_file)

    short_marker = {"version": 1, "recipes": {"a": {
        "kind": "local_file", "spec": {"kind": "txt", "marker": "ab"}}}}
    assert recipe_errors(short_marker)


def test_resolve_recipes_rejects_invalid_config():
    with pytest.raises(ValueError):
        resolve_recipes({"version": 1, "recipes": {"a": {"kind": "nope"}}})


# ── 各 recipe 类型执行 ───────────────────────────────────────────────


def test_blocked_recipe_stays_blocked_with_reason():
    entry = resolve_recipe("x", {"kind": "blocked", "reason": "无持久状态"},
                           workspace=Path("."), now=NOW)
    assert entry["status"] == "blocked"
    assert entry["reason"] == "无持久状态"
    assert entry["refs"] == []
    assert entry["checked_at"] == "2026-12-22T12:00:00"


def test_db_probe_available_extracts_refs_and_value(tmp_path):
    seen: list[str] = []
    recipe = {
        "kind": "db_probe", "db": "p2p",
        "sql": "SELECT cost_code, id FROM t WHERE cost_status = 1 LIMIT 2",
        "ref_column": "cost_code", "value_column": "id", "max_refs": 1,
    }
    entry = resolve_recipe("k", recipe, workspace=tmp_path,
                           db_factory=_fake_db(
                               [{"cost_code": "C1", "id": 11}, {"cost_code": "C2", "id": 12}],
                               seen), now=NOW)
    assert entry["status"] == "available"
    assert entry["refs"] == ["C1"]
    assert entry["value"] == "11"
    assert entry["source"]["type"] == "db_probe"
    assert entry["source"]["db"] == "p2p"
    assert entry["source"]["sql_sha256"]
    # 只存 SQL 指纹,不把原始 SQL 复制进 ledger
    assert "SELECT cost_code" not in json.dumps(entry, ensure_ascii=False)
    assert len(seen) == 1


def test_db_probe_empty_and_insufficient_rows_are_blocked(tmp_path):
    recipe = {"kind": "db_probe", "db": "p2p", "sql": "SELECT cost_code FROM t LIMIT 5",
              "ref_column": "cost_code", "empty_reason": "库内无匹配记录"}
    empty = resolve_recipe("k", recipe, workspace=tmp_path,
                           db_factory=_fake_db([]), now=NOW)
    assert empty["status"] == "blocked"
    assert empty["reason"] == "库内无匹配记录"

    few = dict(recipe, min_rows=3, empty_reason="匹配记录不足 3 条")
    short = resolve_recipe("k", few, workspace=tmp_path,
                           db_factory=_fake_db([{"cost_code": "C1"}, {"cost_code": "C2"}]),
                           now=NOW)
    assert short["status"] == "blocked"
    assert short["reason"] == "匹配记录不足 3 条"

    enough = resolve_recipe("k", few, workspace=tmp_path,
                            db_factory=_fake_db([{"cost_code": f"C{i}"} for i in range(3)]),
                            now=NOW)
    assert enough["status"] == "available"
    assert enough["refs"] == ["C0", "C1", "C2"]


def test_db_probe_exception_is_blocked_not_raised(tmp_path):
    def broken(workspace, db_name=""):
        raise RuntimeError("connection refused")

    entry = resolve_recipe("k", {"kind": "db_probe", "db": "p2p", "sql": "SELECT cost_code FROM t",
                                 "ref_column": "cost_code"},
                           workspace=tmp_path, db_factory=broken, now=NOW)
    assert entry["status"] == "blocked"
    assert entry["reason"].startswith("probe_error")
    assert "connection refused" in entry["reason"]


def test_http_probe_requires_fetcher_and_extracts_records(tmp_path):
    recipe = {"kind": "http_probe", "method": "POST", "url": "https://x.test/api/list",
              "records_path": "data.records", "ref_field": "id", "max_refs": 2,
              "empty_reason": "接口无匹配记录"}
    no_fetcher = resolve_recipe("k", recipe, workspace=tmp_path, now=NOW)
    assert no_fetcher["status"] == "blocked"
    assert "fetcher" in no_fetcher["reason"]

    def fetcher(rec):
        assert rec["url"] == "https://x.test/api/list"
        return {"status": 200, "json": {"data": {"records": [{"id": 101}, {"id": 102}, {"id": 103}]}}}

    ok = resolve_recipe("k", recipe, workspace=tmp_path, fetcher=fetcher, now=NOW)
    assert ok["status"] == "available"
    assert ok["refs"] == ["101", "102"]
    assert ok["source"]["type"] == "http_probe"

    bad_status = resolve_recipe("k", recipe, workspace=tmp_path,
                                fetcher=lambda rec: {"status": 500, "json": {}}, now=NOW)
    assert bad_status["status"] == "blocked"
    assert "500" in bad_status["reason"]

    empty = resolve_recipe("k", recipe, workspace=tmp_path,
                           fetcher=lambda rec: {"status": 200, "json": {"data": {"records": []}}},
                           now=NOW)
    assert empty["status"] == "blocked"
    assert empty["reason"] == "接口无匹配记录"


def test_local_file_recipe_provisions_artifact_and_cleans_up(tmp_path):
    recipe = {"kind": "local_file", "spec": {
        "kind": "txt", "name": "legacy_draft.json", "marker": "FIXTURE-LEGACY-DRAFT",
        "content": '{"[tpl,1]": {"rows": []}}',
    }}
    entry = resolve_recipe("legacy_draft", recipe, run_dir=tmp_path, now=NOW)
    assert entry["status"] == "available"
    path = Path(entry["refs"][0])
    assert path.is_file()
    assert path.read_text(encoding="utf-8") == '{"[tpl,1]": {"rows": []}}'
    assert entry["source"]["type"] == "local_file"
    assert entry["source"]["marker"] == "FIXTURE-LEGACY-DRAFT"
    rows = json.loads((tmp_path / "fixture_ledger.json").read_text(encoding="utf-8"))
    assert rows[0]["marker"] == "FIXTURE-LEGACY-DRAFT"
    assert rows[0]["cleanup"] == "delete_file"
    assert cleanup_fixtures(tmp_path)["residue"] is False
    assert not path.exists()

    no_run_dir = resolve_recipe("legacy_draft", recipe, now=NOW)
    assert no_run_dir["status"] == "blocked"
    assert "run_dir" in no_run_dir["reason"]


def test_resolve_recipes_summary_and_ledger_roundtrip(tmp_path):
    recipes = {"version": 1, "recipes": {
        "a": {"kind": "blocked", "reason": "原因A"},
        "b": {"kind": "db_probe", "db": "p2p", "sql": "SELECT cost_code FROM t LIMIT 1",
              "ref_column": "cost_code"},
    }}
    ledger = resolve_recipes(recipes, workspace=tmp_path,
                             db_factory=_fake_db([{"cost_code": "C9"}]), now=NOW)
    assert ledger["summary"]["total"] == 2
    assert ledger["summary"]["available"] == 1
    assert ledger["summary"]["blocked"] == 1
    assert ledger["summary"]["available_keys"] == ["b"]
    assert ledger["summary"]["blocked_keys"] == ["a"]
    assert ledger["fixtures"]["b"]["refs"] == ["C9"]
    assert ledger["generated_at"] == "2026-12-22T12:00:00"

    target = tmp_path / "out" / "ledger.json"
    write_ledger(ledger, target)
    loaded = load_ledger(target)
    assert loaded == ledger
    assert ledger_summary(loaded) == ledger["summary"]
    assert load_ledger(tmp_path / "missing.json") == {}
    assert ledger_summary({}) == {"total": 0, "available": 0, "blocked": 0,
                                  "available_keys": [], "blocked_keys": []}


# ── merge_fixture / PageProfile 消费 ledger ──────────────────────────


def test_merge_fixture_available_and_blocked():
    base = {"present": False, "description": "描述"}
    available = merge_fixture(base, {"status": "available", "refs": ["C1"],
                                     "value": "7", "source": {"type": "db_probe"}})
    assert available["present"] is True
    assert available["refs"] == ["C1"]
    assert available["value"] == "7"
    assert available["recipe_status"] == "available"
    assert available["ledger_source"] == {"type": "db_probe"}

    blocked = merge_fixture(base, {"status": "blocked", "reason": "无数据"})
    assert blocked.get("present") is not True
    assert blocked["recipe_status"] == "blocked"
    assert blocked["blocked_reason"] == "无数据"
    assert blocked["description"] == "描述"


def test_profile_ledger_marks_fixture_available_and_resolves_placeholder(tmp_path):
    profile = _unit_profile(tmp_path)
    assert profile.fixture("demand_record")["present"] is True
    assert profile.fixture("demand_record")["refs"] == ["C1", "C2"]
    assert profile.fixture("demand_id")["value"] == "99"
    # present=true 的既有夹具不被 ledger 覆盖
    kept = profile.fixture("already_present")
    assert kept["present"] is True and kept["refs"] == ["KEEP"]
    assert "blocked_reason" not in kept

    raw = RawCase(name="TC-A", module="列表页", preconditions="DEMAND 可编辑",
                  steps_text="查看详情", expected_text="展示「名称」")
    gen = generate_case(raw, profile)
    req = {item.key: item for item in gen.data}
    assert req["demand_record"].status == "available"
    assert req["demand_record"].refs == ["C1", "C2"]
    assert gen.case["action"]["inputs"]["url"].endswith("/detail?id=99")
    assert "DATA_MISSING" not in {issue.code for issue in gen.issues}
    assert gen.status != "blocked_by_data"


def test_profile_ledger_blocked_keeps_missing_and_carries_reason(tmp_path):
    profile = _unit_profile(tmp_path)
    raw = RawCase(name="TC-B", module="编辑页", steps_text="进入 BLOCKED 记录",
                  expected_text="展示「名称」")
    gen = generate_case(raw, profile)
    req = {item.key: item for item in gen.data}
    assert req["blocked_record"].status == "missing"
    assert req["blocked_record"].reason == "db_probe 无匹配行"
    issues = [i for i in gen.issues if i.code == "DATA_MISSING"]
    assert issues and any("原因:db_probe 无匹配行" in i.message for i in issues)
    assert gen.status == "blocked_by_data"
    assert gen.case["data_requirements"]
    blocked_row = next(r for r in gen.case["data_requirements"] if r["key"] == "blocked_record")
    assert blocked_row["reason"] == "db_probe 无匹配行"


def test_profile_without_ledger_ref_ignores_ledger_file(tmp_path):
    profile = _unit_profile(tmp_path, ledger_ref=None)
    assert profile.fixture("demand_record").get("present") is not True
    raw = RawCase(name="TC-C", module="列表页", preconditions="DEMAND 可编辑",
                  steps_text="查看详情", expected_text="展示「名称」")
    gen = generate_case(raw, profile)
    req = {item.key: item for item in gen.data}
    assert req["demand_record"].status == "missing"
    assert gen.status == "blocked_by_data"


# ── workspace 集成 ──────────────────────────────────────────────────


def test_workspace_fixture_recipes_cover_all_present_false_fixtures():
    recipes_path = ROOT / "workspace" / "config" / "fixture_recipes.yaml"
    profile_path = ROOT / "workspace" / "profiles" / "migou-cost-baseline.page.yaml"
    if not (recipes_path.is_file() and profile_path.is_file()):
        pytest.skip("本机 workspace 缺少 fixture_recipes 或成本测算 profile")
    recipes = load_recipes(recipes_path)
    assert recipe_errors(recipes) == []
    profile_data = yaml.safe_load(profile_path.read_text(encoding="utf-8")) or {}
    present_false = {key for key, item in (profile_data.get("fixtures") or {}).items()
                     if isinstance(item, dict) and not item.get("present")}
    assert len(present_false) >= 15
    assert present_false <= set(recipes["recipes"])
    # 每个 blocked recipe 必须写明原因
    for key, recipe in recipes["recipes"].items():
        if recipe.get("kind") == "blocked":
            assert str(recipe.get("reason") or "").strip(), key
    # 业务词/真实表名只在 workspace 配置,不进 core
    core_text = "\n".join((ROOT / "core" / name).read_text(encoding="utf-8")
                          for name in ("casegen.py", "fixture_registry.py"))
    for word in ("跨境汽运", "报价模板", "测算单", "PENDING_APPROVAL", "招采",
                 "transportation_demand_cost_predict", "project_test"):
        assert word not in core_text, f"core 仍含业务词/表名:{word}"


def test_workspace_ledger_reduces_blocked_by_data(tmp_path):
    ledger_path = ROOT / "workspace" / "reports" / "fixture_ledger.json"
    profile_path = ROOT / "workspace" / "profiles" / "migou-cost-baseline.page.yaml"
    if not (ledger_path.is_file() and profile_path.is_file()):
        pytest.skip("本机 workspace 缺少 fixture_ledger 或成本测算 profile")
    ledger = load_ledger(ledger_path)
    summary = ledger_summary(ledger)
    assert summary["total"] >= 15
    assert summary["available"] >= 5
    assert summary["blocked"] >= 1
    for key in summary["blocked_keys"]:
        assert str(ledger["fixtures"][key].get("reason") or "").strip(), key

    profile = PageProfile.load(profile_path)
    for key in ("demand_editable", "no_template_record", "non_estimation_record",
                "paginated_manual_filter", "legacy_draft"):
        assert profile.fixture(key).get("present") is True, key
        assert profile.fixture(key).get("refs"), key
    for key in ("cross_border_truck", "locked_subtable", "pending_approval_record",
                "rejected_record", "revoked_record", "deprecated_record",
                "sourcing_gated", "external_stub"):
        assert profile.fixture(key).get("present") is not True, key
        assert profile.fixture(key).get("blocked_reason"), key

    specs = {spec["id"]: spec for spec in golden_regression.load_specs(ROOT / "workspace", root=ROOT)}
    cost = golden_regression.evaluate_set(specs["cost-baseline"], root=ROOT,
                                          out_dir=tmp_path / "golden-out")
    gen = cost["casegen"]
    assert gen["by_status"].get("blocked_by_data", 0) < 19

    from core.casegen import generate_all, report as casegen_report
    from core.case_source import read_cases
    cases_path = ROOT / str(specs["cost-baseline"]["cases"])
    results = generate_all(read_cases(cases_path), profile)
    rep = casegen_report(results)
    assert rep["by_status"].get("blocked_by_data", 0) < 19
    blocked_keys = set(rep["data_blocked"])
    assert not {"demand_editable", "no_template_record", "non_estimation_record",
                "paginated_manual_filter", "legacy_draft"} & blocked_keys
    assert {"cross_border_truck", "pending_approval_record", "external_stub"} <= blocked_keys
    messages = [issue.message for item in results for issue in item.issues
                if issue.code == "DATA_MISSING"]
    assert messages and all("原因:" in message for message in messages)
    assert gen["by_issue"].get("CONTRACT_INVALID", 0) == 0
    assert gen["strict_ratio"] >= 0.5915
    assert gen["by_status"].get("executable", 0) >= 10
