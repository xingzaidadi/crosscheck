"""R1.1: 写用例 cleanup 契约 —— profile 引用 workspace 契约,casegen 生成合法 cleanup 声明。

覆盖:
1. PageProfile 按 base_dir 解析 ``cleanup_contracts`` 引用;文件缺失/无匹配时 fail closed;
2. 命中契约的写用例生成 cleanup(allowed_tables/targets/marker) 并通过 validate_v2,
   不再报 CONTRACT_INVALID;marker 必须含 ${run}/${case_id},可被 marker_for 替换;
3. 契约缺占位符 / target 表不在 allowed_tables 内 → 仍然 CONTRACT_INVALID(不静默放行);
4. 只读用例永远不产出 cleanup;
5. 按动作(steps_regex)匹配更具体的破坏性契约;
6. 写权限默认 authorized_write + AUTOTEST marker,``--read-only`` 可关闭,生产环境被拒绝;
7. workspace 集成:cost-baseline(68 条)与 cost-baseline-ui(10 条)的 CONTRACT_INVALID 归零,
   契约表名只出现在 workspace 配置,不出现在 core/casegen.py。
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from core import golden_regression
from core.case_source import RawCase
from core.case_v2 import validate_v2
from core.casegen import PageProfile, generate_case
from core.write_cleanup import cleanup_contract_errors, marker_for
from core.write_policy import (effective_write_policy, validate_write_policy)

ROOT = Path(__file__).resolve().parent.parent

PROFILE_DATA = {
    "site": "unit-r1-1",
    "base_url": "https://x.test",
    "routes": [{"module_regex": "列表页", "page": "list", "url": "/orders"}],
    "known_texts": ["保存", "提交", "查询", "确定", "取消", "删除"],
    "controls": {
        "common": ["确定", "取消", "查询"],
        "list": ["新建", "保存", "提交", "查询", "删除"],
    },
    "cleanup_contracts": "../config/cleanup_contracts.yaml",
    "fixtures": {},
}

CONTRACT_DATA = {
    "version": 1,
    "contracts": [
        {
            "id": "unit-destructive",
            "module_regex": "列表页",
            "steps_regex": "删除|废弃|作废|无需测算",
            "db": "p2p",
            "allowed_tables": ["shop.orders", "shop.order_lines"],
            "targets": [{"table": "shop.orders", "column": "remark"}],
            "marker": "AUTOTEST_${run}_${case_id}",
        },
        {
            "id": "unit-write",
            "module_regex": "列表页",
            "db": "p2p",
            "allowed_tables": ["shop.orders", "shop.order_lines", "shop.templates"],
            "targets": [
                {"table": "shop.orders", "column": "remark"},
                {"table": "shop.templates", "column": "name"},
            ],
            "marker": "AUTOTEST_${run}_${case_id}",
        },
    ],
}


def _workspace(tmp_path: Path, *, contracts: dict | None = CONTRACT_DATA,
               profile_data: dict | None = None) -> PageProfile:
    (tmp_path / "profiles").mkdir(parents=True, exist_ok=True)
    (tmp_path / "config").mkdir(parents=True, exist_ok=True)
    path = tmp_path / "profiles" / "page.yaml"
    path.write_text(yaml.safe_dump(profile_data or PROFILE_DATA, allow_unicode=True),
                    encoding="utf-8")
    if contracts is not None:
        (tmp_path / "config" / "cleanup_contracts.yaml").write_text(
            yaml.safe_dump(contracts, allow_unicode=True), encoding="utf-8")
    return PageProfile.load(path)


def _gen(profile: PageProfile, *, steps: str, expected: str = "表格至少 1 行",
         name: str = "TC-R11") -> object:
    return generate_case(RawCase(name=name, module="列表页", steps_text=steps,
                                 expected_text=expected), profile)


def _codes(gen) -> set[str]:
    return {issue.code for issue in gen.issues}


# ── profile 契约加载 ────────────────────────────────────────────────


def test_profile_loads_cleanup_contracts_relative_to_profile_dir(tmp_path):
    profile = _workspace(tmp_path)
    contracts = profile.cleanup_contracts()
    assert [item["id"] for item in contracts] == ["unit-destructive", "unit-write"]
    assert contracts[1]["allowed_tables"] == ["shop.orders", "shop.order_lines", "shop.templates"]


def test_profile_missing_contract_file_fails_closed(tmp_path):
    profile = _workspace(tmp_path, contracts=None)
    assert profile.cleanup_contracts() == []


def test_profile_without_contract_ref_returns_empty(tmp_path):
    data = dict(PROFILE_DATA)
    data.pop("cleanup_contracts")
    profile = _workspace(tmp_path, profile_data=data)
    assert profile.cleanup_contracts() == []


# ── 写用例 cleanup 生成 ─────────────────────────────────────────────


def test_write_case_with_matching_contract_gets_valid_cleanup(tmp_path):
    profile = _workspace(tmp_path)
    gen = _gen(profile, steps="1. 点击「新建」\n2. 点击「保存」")
    cleanup = gen.case.get("cleanup")
    assert isinstance(cleanup, dict)
    assert cleanup["allowed_tables"] == ["shop.orders", "shop.order_lines", "shop.templates"]
    assert cleanup["targets"] == [
        {"table": "shop.orders", "column": "remark"},
        {"table": "shop.templates", "column": "name"},
    ]
    assert cleanup["db"] == "p2p"
    assert "${run}" in cleanup["marker"]
    assert cleanup_contract_errors(gen.case) == []
    assert validate_v2(gen.case) == []
    assert "CONTRACT_INVALID" not in _codes(gen)
    assert gen.case["risk"] == "write"
    # marker 可替换成具体 run 的归因串
    assert marker_for(gen.case, "20261222-001") == "AUTOTEST_20261222-001_TC-R11"


def test_destructive_steps_pick_action_specific_contract(tmp_path):
    profile = _workspace(tmp_path)
    gen = _gen(profile, steps="1. 点击「删除」\n2. 点击「确定」")
    cleanup = gen.case.get("cleanup")
    assert cleanup["allowed_tables"] == ["shop.orders", "shop.order_lines"]
    assert cleanup["targets"] == [{"table": "shop.orders", "column": "remark"}]
    assert gen.case.get("destructive_risk") is True
    assert "CONTRACT_INVALID" not in _codes(gen)


def test_write_case_without_matching_contract_stays_contract_invalid(tmp_path):
    contracts = {"version": 1, "contracts": [
        {"id": "other", "module_regex": "不匹配的模块", "db": "p2p",
         "allowed_tables": ["shop.orders"],
         "targets": [{"table": "shop.orders", "column": "remark"}],
         "marker": "AUTOTEST_${run}"},
    ]}
    profile = _workspace(tmp_path, contracts=contracts)
    gen = _gen(profile, steps="1. 点击「新建」\n2. 点击「保存」")
    assert gen.case.get("cleanup") is None
    assert "CONTRACT_INVALID" in _codes(gen)
    assert gen.status == "needs_review"


def test_read_only_case_never_gets_cleanup(tmp_path):
    profile = _workspace(tmp_path)
    gen = _gen(profile, steps="1. 点击「查询」")
    assert gen.case.get("cleanup") is None
    assert gen.case["risk"] == "read_only"
    assert "CONTRACT_INVALID" not in _codes(gen)
    assert validate_v2(gen.case) == []


def test_contract_marker_without_placeholder_is_rejected(tmp_path):
    contracts = {"version": 1, "contracts": [
        {"id": "bad-marker", "module_regex": "列表页", "db": "p2p",
         "allowed_tables": ["shop.orders"],
         "targets": [{"table": "shop.orders", "column": "remark"}],
         "marker": "AUTOTEST_FIXED"},
    ]}
    profile = _workspace(tmp_path, contracts=contracts)
    gen = _gen(profile, steps="1. 点击「新建」")
    assert "CONTRACT_INVALID" in _codes(gen)
    assert any("${run}" in issue.message or "${case_id}" in issue.message
               for issue in gen.issues if issue.code == "CONTRACT_INVALID")


def test_contract_target_table_outside_allowed_tables_is_rejected(tmp_path):
    contracts = {"version": 1, "contracts": [
        {"id": "bad-target", "module_regex": "列表页", "db": "p2p",
         "allowed_tables": ["shop.orders"],
         "targets": [{"table": "shop.other", "column": "remark"}],
         "marker": "AUTOTEST_${run}"},
    ]}
    profile = _workspace(tmp_path, contracts=contracts)
    gen = _gen(profile, steps="1. 点击「新建」")
    assert "CONTRACT_INVALID" in _codes(gen)


# ── API 权威口径:residue_via / require_marker_hit 从契约透传到 cleanup ──


def _api_authoritative_contract(**overrides) -> dict:
    contract = {
        "id": "unit-api-authoritative", "module_regex": "列表页", "db": "p2p",
        "allowed_tables": ["shop.orders"],
        "targets": [{"table": "shop.orders", "column": "remark"}],
        "marker": "AUTOTEST_${run}_${case_id}",
        "db_delete": False,
        "residue_via": "api",
        "require_marker_hit": True,
        "max_rows": 10,
        "api": {
            "query": {"method": "POST", "path": "/api/items/page",
                      "params": {"pageNum": 1, "name": "${marker}"},
                      "items_path": "data.records", "id_field": "id"},
            "delete": {"method": "DELETE", "path": "/api/items/{id}"},
        },
    }
    contract.update(overrides)
    return contract


def test_contract_passes_residue_via_and_require_marker_hit_into_cleanup(tmp_path):
    """API 权威口径契约:casegen 必须把 residue_via / require_marker_hit 透传到 cleanup,
    否则契约里写了"以 API 复核为准"执行期却仍按 DB 计数裁决(或被静默忽略)。"""
    contract = _api_authoritative_contract()
    profile = _workspace(tmp_path, contracts={"version": 1, "contracts": [contract]})
    gen = _gen(profile, steps="1. 点击「新建」\n2. 点击「保存」")
    cleanup = gen.case.get("cleanup")
    assert isinstance(cleanup, dict), gen.issues
    assert cleanup["residue_via"] == "api"
    assert cleanup["require_marker_hit"] is True
    assert cleanup["api"] == contract["api"]
    assert "db_delete" not in cleanup
    # DB targets 仍保留(只读库计数作为旁证),但不由它决定残留结论
    assert cleanup["targets"] == [{"table": "shop.orders", "column": "remark"}]
    assert cleanup_contract_errors(gen.case) == []
    assert validate_v2(gen.case) == []
    assert "CONTRACT_INVALID" not in _codes(gen)


def test_contract_residue_via_without_allowed_value_is_dropped_or_rejected(tmp_path):
    """契约写了不支持的 residue_via 时不能静默当成 db:必须原样透传并被契约校验拦下。"""
    contract = _api_authoritative_contract(residue_via="screenshot")
    profile = _workspace(tmp_path, contracts={"version": 1, "contracts": [contract]})
    gen = _gen(profile, steps="1. 点击「新建」")
    cleanup = gen.case.get("cleanup") or {}
    assert cleanup.get("residue_via") == "screenshot"
    assert "CONTRACT_INVALID" in _codes(gen)
    assert any("residue_via" in issue.message for issue in gen.issues
               if issue.code == "CONTRACT_INVALID")


def test_contract_residue_via_api_without_api_query_is_contract_invalid(tmp_path):
    contract = _api_authoritative_contract()
    contract.pop("api")
    profile = _workspace(tmp_path, contracts={"version": 1, "contracts": [contract]})
    gen = _gen(profile, steps="1. 点击「新建」")
    assert (gen.case.get("cleanup") or {}).get("residue_via") == "api"
    assert "CONTRACT_INVALID" in _codes(gen)
    assert any("api.query.path" in issue.message for issue in gen.issues
               if issue.code == "CONTRACT_INVALID")


def test_contract_without_residue_via_keeps_cleanup_shape_unchanged(tmp_path):
    """未声明 residue_via/require_marker_hit 的既有契约:cleanup 不凭空多出这两个键。"""
    profile = _workspace(tmp_path)
    gen = _gen(profile, steps="1. 点击「新建」\n2. 点击「保存」")
    cleanup = gen.case.get("cleanup") or {}
    assert "residue_via" not in cleanup
    assert "require_marker_hit" not in cleanup
    assert cleanup_contract_errors(gen.case) == []


# ── cleanup 声明 → 执行期残留核对 ────────────────────────────────────


def test_generated_cleanup_flows_into_check_residue(tmp_path, monkeypatch):
    from core import write_cleanup

    profile = _workspace(tmp_path)
    gen = _gen(profile, steps="1. 点击「新建」\n2. 点击「保存」")
    seen: list[tuple[str, dict]] = []
    db_names: list[str] = []

    class FakeClient:
        def query(self, sql, params=None):
            seen.append((sql, dict(params or {})))
            return [{"value": 0}]

        def close(self):
            pass

    def fake_connector(workspace, db_name=""):
        db_names.append(str(db_name))
        return FakeClient()

    monkeypatch.setattr("core.ui_agent.connectors.db_connector", fake_connector)
    verdict = write_cleanup.check_residue(tmp_path, gen.case, "RUN-42")
    assert verdict["status"] == "PASSED"
    assert verdict["marker"] == "AUTOTEST_RUN-42_TC-R11"
    assert db_names == ["p2p"]
    assert any("shop.orders" in sql and "remark" in sql for sql, _ in seen)
    assert any("shop.templates" in sql and "name" in sql for sql, _ in seen)
    # marker 里的 _ 是 LIKE 通配符,必须转义
    assert all(params["marker"] == "%AUTOTEST!_RUN-42!_TC-R11%" for _, params in seen)


def test_residue_on_target_table_marks_failed(tmp_path, monkeypatch):
    from core import write_cleanup

    profile = _workspace(tmp_path)
    gen = _gen(profile, steps="1. 点击「删除」\n2. 点击「确定」")

    class FakeClient:
        def query(self, sql, params=None):
            return [{"value": 2 if "shop.orders" in sql else 0}]

        def close(self):
            pass

    monkeypatch.setattr("core.ui_agent.connectors.db_connector",
                        lambda workspace, db_name="": FakeClient())
    verdict = write_cleanup.check_residue(tmp_path, gen.case, "RUN-43")
    assert verdict["status"] == "FAILED"
    assert verdict["residue"] == 2


# ── 写权限默认值与只读开关 ───────────────────────────────────────────


def test_write_policy_defaults_keep_marker_and_read_only_switch():
    policy, allowed, scope = effective_write_policy()
    assert policy == "authorized_write" and allowed is True
    assert "marker=AUTOTEST" in scope and "environment=test" in scope
    assert validate_write_policy(scope) == []

    policy, allowed, _ = effective_write_policy(risk_policy="read_only")
    assert policy == "read_only" and allowed is False
    assert effective_write_policy(allow_write=False)[1] is False

    errors = validate_write_policy(
        "environment=prod; marker=AUTOTEST; actions=create; cleanup=按标记清理")
    assert errors and any("生产" in item["message"] for item in errors)


# ── workspace 集成:两份金标集的 CONTRACT_INVALID 归零 ─────────────────


def test_workspace_cleanup_contracts_config_shape():
    contracts_path = ROOT / "workspace" / "config" / "cleanup_contracts.yaml"
    profile_path = ROOT / "workspace" / "profiles" / "migou-cost-baseline.page.yaml"
    if not contracts_path.is_file() or not profile_path.is_file():
        pytest.skip("本机 workspace 缺少 cleanup 契约或成本测算 profile")
    data = yaml.safe_load(contracts_path.read_text(encoding="utf-8")) or {}
    contracts = data.get("contracts") or []
    assert contracts, "cleanup_contracts.yaml 至少要有 1 条契约"
    for contract in contracts:
        assert contract.get("allowed_tables"), contract
        assert contract.get("targets"), contract
        assert any(token in str(contract.get("marker") or "")
                   for token in ("${run}", "${case_id}")), contract
        # 真实表名必须是 schema.table 形式(只读探测 project_test.* 后落盘)
        assert all("." in str(table) for table in contract["allowed_tables"]), contract
        # 可选清理方式声明(W3/W4 透传到 cleanup):类型不对会被静默忽略,这里显式锁住
        if "db_delete" in contract:
            assert isinstance(contract["db_delete"], bool), contract
        if "max_rows" in contract:
            assert (isinstance(contract["max_rows"], int)
                    and not isinstance(contract["max_rows"], bool)
                    and contract["max_rows"] > 0), contract

    profile = PageProfile.load(profile_path)
    assert profile.cleanup_contracts(), "profile 必须引用 cleanup 契约"
    # 表名只在 workspace 配置,不进 core
    core_text = (ROOT / "core" / "casegen.py").read_text(encoding="utf-8")
    for contract in contracts:
        for table in contract["allowed_tables"]:
            assert table not in core_text
            assert table.split(".")[-1] not in core_text


def test_workspace_golden_sets_have_zero_contract_invalid(tmp_path):
    xlsx = ROOT / "workspace" / "cases" / "成本测算·基线测算_测试用例.xlsx"
    ui_xlsx = ROOT / "workspace" / "cases" / "成本测算·基线测算_纯UI自动化用例.xlsx"
    contracts_path = ROOT / "workspace" / "config" / "cleanup_contracts.yaml"
    if not (xlsx.is_file() and ui_xlsx.is_file() and contracts_path.is_file()):
        pytest.skip("本机 workspace 缺少金标源文件或 cleanup 契约")
    specs = {spec["id"]: spec for spec in golden_regression.load_specs(ROOT / "workspace", root=ROOT)}
    cost = golden_regression.evaluate_set(specs["cost-baseline"], root=ROOT,
                                          out_dir=tmp_path / "golden-out")
    ui = golden_regression.evaluate_set(specs["cost-baseline-ui"], root=ROOT,
                                        out_dir=tmp_path / "golden-out")
    assert cost["casegen"]["by_issue"].get("CONTRACT_INVALID", 0) == 0
    assert ui["casegen"]["by_issue"].get("CONTRACT_INVALID", 0) == 0
    # 既有验收基线不回退
    assert cost["casegen"]["by_status"].get("executable", 0) >= 6
    assert cost["casegen"]["strict_ratio"] >= 0.5915
    assert ui["casegen"]["by_status"].get("executable", 0) >= 6
    assert ui["casegen"]["strict_ratio"] >= 0.9

    # 每条写用例都带合法 cleanup,且 target 表都在 allowed_tables 内
    from core.case_source import read_cases

    profile = PageProfile.load(ROOT / "workspace" / "profiles" / "migou-cost-baseline.page.yaml")
    for path in (xlsx, ui_xlsx):
        write_total = 0
        for raw in read_cases(path):
            gen = generate_case(raw, profile)
            if gen.case.get("risk") != "write":
                assert gen.case.get("cleanup") is None
                continue
            write_total += 1
            cleanup = gen.case.get("cleanup")
            assert isinstance(cleanup, dict), gen.case["case_id"]
            assert cleanup_contract_errors(gen.case) == [], gen.case["case_id"]
            assert "${run}" in cleanup["marker"] or "${case_id}" in cleanup["marker"]
        assert write_total > 0


def test_workspace_cleanup_contracts_use_api_authoritative_residue_with_db_as_side_evidence():
    """workspace 契约按 API 权威口径:residue_via=api + api.query/delete + require_marker_hit;
    DB 目标(targets/allowed_tables/db)只保留作旁证,不再用 DB 直删做清理。"""
    contracts_path = ROOT / "workspace" / "config" / "cleanup_contracts.yaml"
    if not contracts_path.is_file():
        pytest.skip("本机 workspace 缺少 cleanup 契约")
    data = yaml.safe_load(contracts_path.read_text(encoding="utf-8")) or {}
    contracts = data.get("contracts") or []
    assert contracts
    for contract in contracts:
        cid = contract.get("id")
        assert contract.get("residue_via") == "api", cid
        assert contract.get("require_marker_hit") is True, cid
        assert contract.get("db_delete") is not True, cid
        api = contract.get("api") or {}
        query = api.get("query") or {}
        delete = api.get("delete") or {}
        assert str(query.get("path") or "").startswith("/"), cid
        assert query.get("items_path") and query.get("id_field"), cid
        assert "{id}" in str(delete.get("path") or ""), cid
        # DB 旁证仍在(只读计数),但裁决以 residue_via=api 为准
        assert contract.get("db"), cid
        assert contract.get("targets"), cid

    profile_path = ROOT / "workspace" / "profiles" / "migou-cost-baseline.page.yaml"
    if profile_path.is_file():
        from core.casegen import _cleanup_for

        profile = PageProfile.load(profile_path)
        cleanup = _cleanup_for(profile, "任意模块", "1. 点击「新建」\n2. 点击「保存」")
        assert cleanup is not None
        assert cleanup["residue_via"] == "api"
        assert cleanup["require_marker_hit"] is True
        assert cleanup["api"]["query"]["path"].startswith("/")
        assert cleanup_contract_errors({"risk": "write", "cleanup": cleanup}) == []


# ── marker 命名空间统一:AUTOTEST_ 下划线前缀(DbWriteGuard / fixture db_seed 只认它) ──


def _namespace_contract(marker: str, **overrides) -> dict:
    contract = {
        "id": "unit-namespace", "module_regex": "列表页", "db": "p2p",
        "allowed_tables": ["shop.orders"],
        "targets": [{"table": "shop.orders", "column": "remark"}],
        "marker": marker,
    }
    contract.update(overrides)
    return contract


@pytest.mark.parametrize("marker", [
    "AUTOTEST-${run}-${case_id}",   # 连字符前缀:DbWriteGuard 会拒绝
    "VTA-${run}",                   # 其它前缀
    "autotest_${run}_${case_id}",   # 小写不认
    "AUTOTEST_${run} 中文",          # 模板静态字符超出 guard 正则字符集
])
def test_cleanup_contract_marker_outside_autotest_namespace_is_rejected(tmp_path, marker):
    contracts = {"version": 1, "contracts": [_namespace_contract(marker)]}
    profile = _workspace(tmp_path, contracts=contracts)
    gen = _gen(profile, steps="1. 点击「新建」\n2. 点击「保存」")
    assert "CONTRACT_INVALID" in _codes(gen)
    assert any("AUTOTEST_" in issue.message for issue in gen.issues
               if issue.code == "CONTRACT_INVALID"), [i.message for i in gen.issues]


def test_cleanup_marker_underscore_template_passes_db_write_guard(tmp_path):
    from core.db_guard import is_marker

    profile = _workspace(tmp_path)
    gen = _gen(profile, steps="1. 点击「新建」\n2. 点击「保存」")
    marker = marker_for(gen.case, "20261222-001")
    assert marker == "AUTOTEST_20261222-001_TC-R11"
    assert is_marker(marker)
    assert cleanup_contract_errors(gen.case) == []
    assert "CONTRACT_INVALID" not in _codes(gen)


def test_workspace_cleanup_contract_markers_are_autotest_underscore():
    from core.db_guard import is_marker

    contracts_path = ROOT / "workspace" / "config" / "cleanup_contracts.yaml"
    if not contracts_path.is_file():
        pytest.skip("本机 workspace 缺少 cleanup 契约")
    data = yaml.safe_load(contracts_path.read_text(encoding="utf-8")) or {}
    contracts = data.get("contracts") or []
    assert contracts
    for contract in contracts:
        marker = str(contract.get("marker") or "")
        assert marker.startswith("AUTOTEST_"), (contract.get("id"), marker)
        probe = marker.replace("${run}", "20261229-001").replace("${case_id}", "TC-01")
        assert is_marker(probe), (contract.get("id"), probe)
