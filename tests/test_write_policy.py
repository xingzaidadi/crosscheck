from core.write_policy import parse_write_scope, validate_write_policy


def test_write_policy_requires_bounded_non_production_contract():
    assert validate_write_policy("")
    assert validate_write_policy("environment=production; marker=AUTO; actions=create; cleanup=delete")
    assert validate_write_policy("environment=test; marker=AUTO_2026; actions=create,submit; cleanup=delete") == []
    policy = parse_write_scope("environment=test; marker=AUTO_2026; actions=create,submit; cleanup=delete")
    assert policy.allowed_actions == ("create", "submit")



from core.write_policy import validate_write_cli  # noqa: E402


def test_allow_write_without_authorized_policy_names_the_gap():
    message = validate_write_cli("read_only", True, "environment=test")
    assert "authorized_write" in message and "--allow-write" in message


def test_allow_write_without_scope_names_the_gap():
    message = validate_write_cli("authorized_write", True, "")
    assert "--write-scope" in message


def test_valid_write_cli_passes_and_noop_when_allow_write_absent():
    assert validate_write_cli("authorized_write", True, "environment=test; marker=AUTO") == ""
    assert validate_write_cli("read_only", False, "") == ""


def test_case_run_cli_rejects_allow_write_without_policy(monkeypatch, capsys):
    """单给 --allow-write 不再静默:CLI 直接以退出码 2 说明还缺什么。"""
    import sys
    import pytest
    from scripts import case_run

    monkeypatch.setattr(sys, "argv",
                        ["case_run.py", "--cases", "no-such-file.xlsx", "--allow-write"])
    with pytest.raises(SystemExit) as exc:
        case_run.main()
    assert exc.value.code == 2
    assert "authorized_write" in capsys.readouterr().err


def test_negated_production_wording_is_accepted():
    """「非生产测试环境」是安全声明,不能因为含「生产」两字被判生产环境。"""
    assert validate_write_policy(
        "environment=非生产测试环境; marker=AUTO_2026; actions=保存; cleanup=人工删除") == []
    assert validate_write_policy(
        "environment=非线上测试; marker=AUTO_2026; actions=保存; cleanup=人工删除") == []
    assert validate_write_policy(
        "environment=production; marker=AUTO_2026; actions=保存; cleanup=人工删除")
