import yaml

from core.login_steps import build_login_draft, inventory_from_page, render_profile_login_yaml


ENGLISH_CAS = {
    "inputs": [
        {"type": "text", "placeholder": "Username or Email"},
        {"type": "password", "placeholder": "Password"},
        {"type": "text", "placeholder": "Other's Username or Email to Test with"},
    ],
    "buttons": [
        {"type": "button", "text": "Login"},
        {"type": "button", "text": "Forget password?"},
        {"type": "submit", "text": "1"},
        {"type": "submit", "text": "2"},
    ],
}

CHINESE_LOGIN = {
    "inputs": [
        {"type": "text", "placeholder": "用户名或邮箱账号", "visible": True},
        {"type": "password", "placeholder": "", "visible": True},
        {"type": "text", "placeholder": "要测试的他人用户名或邮箱账号", "visible": True},
    ],
    "buttons": [
        {"type": "button", "text": "登 录"},
        {"type": "button", "text": "忘记密码"},
    ],
}


def test_english_cas_generates_declarative_steps():
    draft = build_login_draft("https://cas.test/login", ENGLISH_CAS)

    assert draft["complete"] is True
    steps = draft["steps"]
    actions = [next(iter(step)) for step in steps]
    assert actions == ["wait_for", "fill", "fill", "fill", "click", "wait_ms"]
    assert steps[1]["fill"]["value_from"] == "username"
    assert steps[1]["fill"]["selector"] == 'input[placeholder="Username or Email"]'
    assert steps[2]["fill"]["value_from"] == "password"
    assert steps[2]["fill"]["selector"] == 'input[type="password"]'
    assert steps[3]["fill"]["value_from"] == "act_as"
    assert steps[3]["fill"]["optional"] is True
    assert steps[4]["click"]["selector"] == 'button:has-text("Login")'
    # 数字键盘也带 type=submit,不能被当成提交按钮
    assert "1" not in steps[4]["click"]["selector"]


def test_chinese_login_detects_same_fields():
    draft = build_login_draft("https://miguo.test/login", CHINESE_LOGIN)
    assert draft["complete"] is True
    by_key = {step.get("fill", {}).get("value_from"): step["fill"]["selector"]
              for step in draft["steps"] if "fill" in step}
    assert by_key["username"] == 'input[placeholder="用户名或邮箱账号"]'
    assert by_key["password"] == 'input[type="password"]'
    assert by_key["act_as"] == 'input[placeholder="要测试的他人用户名或邮箱账号"]'
    assert draft["steps"][-2]["click"]["selector"] == 'button:has-text("登 录")'


def test_invisible_inputs_are_ignored():
    inventory = {
        "inputs": [
            {"type": "text", "placeholder": "用户名", "visible": True},
            {"type": "password", "placeholder": "密码", "visible": True},
            {"type": "password", "placeholder": "确认密码", "visible": True},
            {"type": "text", "placeholder": "用户名", "visible": False},
        ],
        "buttons": [{"type": "button", "text": "登录"}],
    }
    draft = build_login_draft("https://x.test/login", inventory)
    assert 'placeholder="密码"' in draft["fields"]["password"] or \
        draft["fields"]["password"] == 'input[type="password"]'
    assert any("密码" in warning for warning in draft["warnings"])


def test_missing_password_is_incomplete_and_never_invented():
    draft = build_login_draft("https://x.test/login", {
        "inputs": [{"type": "text", "placeholder": "用户名"}],
        "buttons": [{"type": "button", "text": "登录"}],
    })
    assert draft["complete"] is False
    assert draft["fields"]["password"] is None
    assert all(step.get("fill", {}).get("value_from") != "password" for step in draft["steps"])
    assert any("password" in warning for warning in draft["warnings"])


def test_missing_submit_is_incomplete():
    draft = build_login_draft("https://x.test/login", {
        "inputs": [{"type": "text", "placeholder": "用户名"},
                   {"type": "password"}],
        "buttons": [{"type": "button", "text": "忘记密码"}],
    })
    assert draft["complete"] is False
    assert draft["fields"]["submit"] is None


def test_credentials_are_never_emitted():
    draft = build_login_draft("https://x.test/login", CHINESE_LOGIN)
    for step in draft["steps"]:
        fill = step.get("fill")
        if fill:
            assert "value" not in fill
            assert "value_from" in fill
    text = yaml.safe_dump(draft, allow_unicode=True)
    assert '"value"' not in text
    assert "secret" not in text.lower()


def test_yaml_is_usable_as_profile_login_section():
    draft = build_login_draft(
        "https://cas.test/login", ENGLISH_CAS,
        liveness_url="https://app.test/home", site="demo")
    text = render_profile_login_yaml(draft, site="demo")
    data = yaml.safe_load(text)
    login = data["login"]
    assert login["mode"] == "credential"
    assert login["login_url"] == "https://cas.test/login"
    assert login["liveness_url"] == "https://app.test/home"
    assert login["needs_review"] is True
    assert login["steps"] == draft["steps"]


def test_inventory_from_page_shapes_dom_elements():
    class FakeEl:
        def __init__(self, **kw):
            self.kw = kw

        def evaluate(self, script):
            assert "placeholder" in script
            return self.kw

    class FakePage:
        def evaluate(self, script, arg=None):
            return [{"type": "text", "placeholder": "用户名", "visible": True},
                    {"type": "button", "text": "登录", "visible": True}]

    inv = inventory_from_page(FakePage())
    assert inv["inputs"][0]["placeholder"] == "用户名"
    assert inv["buttons"][0]["text"] == "登录"
