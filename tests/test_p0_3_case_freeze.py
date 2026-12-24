"""P0-3: 三系统 × 20 用例冻结清单 schema / 模板 / 校验脚本单测。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import yaml

from scripts.validate_case_freeze import assess_freeze, summarize_freeze, validate_freeze

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_FILE = ROOT / "docs" / "three-system-case-list.schema.json"
TEMPLATE_FILE = ROOT / "docs" / "three-system-case-list.template.yaml"
SCRIPT_FILE = ROOT / "scripts" / "validate_case_freeze.py"

_LAYER_PATTERN = (["ui", "api", "db"], ["ui", "api"], ["api", "db"], ["ui", "db"])
_PRIORITY_PATTERN = ("P0", "P1", "P2", "P3")


def _cases(prefix: str, count: int = 20) -> list[dict]:
    """构造 count 条用例；layers 轮换保证并集覆盖 ui/api/db。"""
    return [
        {
            "case_id": f"{prefix}-{index:03d}",
            "title": f"用例 {prefix}-{index:03d}",
            "priority": _PRIORITY_PATTERN[(index - 1) % len(_PRIORITY_PATTERN)],
            "layers": list(_LAYER_PATTERN[(index - 1) % len(_LAYER_PATTERN)]),
            "source": "planned",
        }
        for index in range(1, count + 1)
    ]


def _compliant_data() -> dict:
    return {
        "freeze_id": "freeze-20260101-01",
        "frozen_at": "2026-01-01T00:00:00Z",
        "signed_off": [
            {"role": "test_architecture_owner", "name": "架构负责人A",
             "signed_at": "2026-01-01T00:00:00Z"},
            {"role": "release_manager", "name": "发布经理B",
             "signed_at": "2026-01-01T00:00:00Z"},
        ],
        "systems": [
            {"system_id": "sys-a", "business_domain": "domain-a",
             "auth_mode": "credential", "ui_kit": "kit-a", "cases": _cases("A")},
            {"system_id": "sys-b", "business_domain": "domain-b",
             "auth_mode": "sso", "ui_kit": "kit-b", "cases": _cases("B")},
            {"system_id": "sys-c", "business_domain": "domain-c",
             "auth_mode": "manual", "ui_kit": "kit-b", "cases": _cases("C")},
        ],
    }


# --------------------------------------------------------------------------- #
# validate_freeze / assess_freeze
# --------------------------------------------------------------------------- #
def test_compliant_data_passes():
    data = _compliant_data()
    assert validate_freeze(data) == []
    result = assess_freeze(data)
    assert result["ok"] is True
    assert result["errors"] == []
    assert result["stats"]["systems"] == 3
    assert result["stats"]["cases_total"] == 60
    assert result["stats"] == summarize_freeze(data)
    assert result["stats"]["business_domains"] == 3
    assert result["stats"]["ui_kits"] == 2
    assert result["stats"]["auth_modes"] == 3


def test_too_few_systems_reports_count():
    data = _compliant_data()
    data["systems"] = data["systems"][:2]
    errors = validate_freeze(data)
    assert errors
    joined = " ".join(errors)
    assert "系统" in joined
    assert "3" in joined and "2" in joined


def test_system_with_19_cases_fails():
    data = _compliant_data()
    data["systems"][1]["cases"] = data["systems"][1]["cases"][:19]
    errors = validate_freeze(data)
    assert any("用例数量不足" in error and "19" in error for error in errors), errors
    assert assess_freeze(data)["ok"] is False


def test_distinct_business_domains_below_three_fails():
    data = _compliant_data()
    data["systems"][2]["business_domain"] = "domain-a"
    errors = validate_freeze(data)
    assert any("业务域" in error for error in errors), errors


def test_ui_kits_below_two_fails():
    data = _compliant_data()
    for system in data["systems"]:
        system["ui_kit"] = "kit-a"
    errors = validate_freeze(data)
    assert any("ui_kit" in error for error in errors), errors


def test_missing_db_layer_fails():
    data = _compliant_data()
    for case in data["systems"][0]["cases"]:
        case["layers"] = ["ui", "api"]
    errors = validate_freeze(data)
    assert any("db" in error and "sys-a" in error for error in errors), errors


def test_auth_modes_need_credential_and_secondary():
    data = _compliant_data()
    for system in data["systems"]:
        system["auth_mode"] = "sso"
    errors = validate_freeze(data)
    assert any("credential" in error for error in errors), errors

    data = _compliant_data()
    for system in data["systems"]:
        system["auth_mode"] = "credential"
    errors = validate_freeze(data)
    assert any("sso/mfa/manual" in error for error in errors), errors

    data = _compliant_data()
    data["systems"][0]["auth_mode"] = "passkey"
    errors = validate_freeze(data)
    assert any("auth_mode 非法" in error for error in errors), errors


def test_signed_off_requires_both_roles_name_and_signed_at():
    data = _compliant_data()
    data["signed_off"] = data["signed_off"][:1]
    errors = validate_freeze(data)
    joined = " ".join(errors)
    assert "release_manager" in joined
    assert any("双签" in error or "不足" in error for error in errors), errors

    data = _compliant_data()
    data["signed_off"][1]["name"] = ""
    errors = validate_freeze(data)
    assert any("release_manager" in error and "name" in error for error in errors), errors

    data = _compliant_data()
    data["signed_off"][0]["signed_at"] = ""
    errors = validate_freeze(data)
    assert any("test_architecture_owner" in error and "signed_at" in error for error in errors), errors


def test_duplicate_case_id_invalid_priority_and_layer_fail():
    data = _compliant_data()
    data["systems"][1]["cases"][0]["case_id"] = data["systems"][0]["cases"][0]["case_id"]
    errors = validate_freeze(data)
    assert any("case_id 重复" in error for error in errors), errors

    data = _compliant_data()
    data["systems"][0]["cases"][0]["priority"] = "P9"
    errors = validate_freeze(data)
    assert any("priority 非法" in error for error in errors), errors

    data = _compliant_data()
    data["systems"][0]["cases"][0]["layers"] = ["ui", "http"]
    errors = validate_freeze(data)
    assert any("layers" in error and "http" in error for error in errors), errors

    data = _compliant_data()
    data["systems"][0]["cases"][0]["layers"] = []
    errors = validate_freeze(data)
    assert any("layers 必须是非空列表" in error for error in errors), errors


def test_duplicate_system_id_fails():
    data = _compliant_data()
    data["systems"][1]["system_id"] = data["systems"][0]["system_id"]
    errors = validate_freeze(data)
    assert any("system_id 重复" in error for error in errors), errors


def test_validate_freeze_rejects_non_mapping():
    assert validate_freeze(None)  # type: ignore[arg-type]
    assert validate_freeze("not-a-mapping")  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# schema / 模板
# --------------------------------------------------------------------------- #
def test_schema_json_is_loadable_and_has_key_constraints():
    schema = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert set(schema["required"]) >= {"freeze_id", "frozen_at", "signed_off", "systems"}
    props = schema["properties"]

    signed = props["signed_off"]
    assert signed["minItems"] == 2
    assert signed["items"]["required"] == ["role", "name", "signed_at"]
    assert signed["items"]["properties"]["role"]["enum"] == [
        "test_architecture_owner", "release_manager",
    ]
    # 用 allOf/contains 表达两个 role 都必须出现
    contains_consts = []
    for clause in signed["allOf"]:
        contains_consts.append(clause["contains"]["properties"]["role"]["const"])
    assert contains_consts == ["test_architecture_owner", "release_manager"]

    systems = props["systems"]
    assert systems["minItems"] == 3
    system_props = systems["items"]["properties"]
    assert set(systems["items"]["required"]) >= {
        "system_id", "business_domain", "auth_mode", "ui_kit", "cases",
    }
    assert system_props["auth_mode"]["enum"] == ["credential", "sso", "mfa", "manual"]

    cases = system_props["cases"]
    assert cases["minItems"] == 20
    case_props = cases["items"]["properties"]
    assert set(cases["items"]["required"]) >= {
        "case_id", "title", "priority", "layers", "source",
    }
    assert case_props["priority"]["enum"] == ["P0", "P1", "P2", "P3"]
    assert case_props["layers"]["minItems"] == 1
    assert case_props["layers"]["items"]["enum"] == ["ui", "api", "db"]
    # 唯一性无法在纯 schema 表达，必须写在 description 里
    assert "唯一" in systems["description"]


def test_template_yaml_is_loadable_with_three_systems_times_twenty_cases():
    template = yaml.safe_load(TEMPLATE_FILE.read_text(encoding="utf-8"))
    assert isinstance(template, dict)
    assert sorted(template) == ["freeze_id", "frozen_at", "signed_off", "systems"]
    assert len(template["signed_off"]) == 2
    assert {entry["role"] for entry in template["signed_off"]} == {
        "test_architecture_owner", "release_manager",
    }
    assert len(template["systems"]) == 3
    for system in template["systems"]:
        assert len(system["cases"]) == 20
        assert system["business_domain"] and system["ui_kit"] and system["auth_mode"]
    # 模板占位签名未填时，校验应失败（提示待填）
    errors = validate_freeze(template)
    assert all("name" in error or "signed_at" in error for error in errors), errors


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _run_cli(args: list[str]) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, str(SCRIPT_FILE), *args],
        capture_output=True, text=True, encoding="utf-8", env=env, cwd=str(ROOT),
    )


def test_cli_exit_zero_for_compliant_yaml(tmp_path: Path):
    input_file = tmp_path / "freeze.yaml"
    input_file.write_text(
        yaml.safe_dump(_compliant_data(), allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    proc = _run_cli(["--input", str(input_file)])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert payload["errors"] == []
    assert payload["stats"]["systems"] == 3
    assert payload["stats"]["cases_total"] == 60


def test_cli_exit_one_for_invalid_yaml_and_output_file(tmp_path: Path):
    data = _compliant_data()
    data["systems"] = data["systems"][:2]
    input_file = tmp_path / "freeze-bad.yaml"
    input_file.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    output_file = tmp_path / "out" / "result.json"
    proc = _run_cli(["--input", str(input_file), "--output", str(output_file)])
    assert proc.returncode == 1
    payload = json.loads(output_file.read_text(encoding="utf-8"))
    assert payload["ok"] is False
    assert payload["errors"]
    assert payload["stats"]["systems"] == 2


def test_cli_missing_input_returns_one(tmp_path: Path):
    proc = _run_cli(["--input", str(tmp_path / "does-not-exist.yaml")])
    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert any("不存在" in error for error in payload["errors"])
