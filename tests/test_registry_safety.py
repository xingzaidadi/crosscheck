"""插件门禁 + 注册表并发安全。"""
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import registry  # noqa: E402
from core import workspace as workspace_mod  # noqa: E402


def _plugin_workspace(tmp_path):
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    (plugins / "hello.py").write_text(
        "from core import registry\n"
        "registry.register('test_kind', 'hello', lambda: 'hi')\n",
        encoding="utf-8",
    )
    return tmp_path


def _reset(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace_mod, "_workspace", tmp_path)
    registry.reset_workspace_plugins_for_tests()
    with registry._LOCK:
        registry._REG.pop("test_kind", None)


def test_workspace_scripts_are_skipped_by_default(tmp_path, monkeypatch):
    _reset(_plugin_workspace(tmp_path), monkeypatch)
    monkeypatch.delenv("VTA_ALLOW_WORKSPACE_SCRIPTS", raising=False)
    try:
        assert registry.get("test_kind", "hello") is None
        files = registry.workspace_plugin_files()
        assert files and files[0]["file"] == "hello.py"
        assert files[0]["skipped"] is True
    finally:
        with registry._LOCK:
            registry._REG.pop("test_kind", None)


def test_workspace_scripts_load_when_explicitly_allowed(tmp_path, monkeypatch):
    _reset(_plugin_workspace(tmp_path), monkeypatch)
    monkeypatch.setenv("VTA_ALLOW_WORKSPACE_SCRIPTS", "1")
    try:
        assert registry.resolve("test_kind", "hello")() == "hi"
        files = registry.workspace_plugin_files()
        assert files and not files[0].get("skipped")
        assert "test_kind:hello" in files[0]["registered"]
    finally:
        with registry._LOCK:
            registry._REG.pop("test_kind", None)


def test_concurrent_register_and_read():
    kind = "race_kind"
    values = [f"v{i}" for i in range(50)]

    def register_one(value):
        registry.register(kind, value, value)

    threads = [threading.Thread(target=register_one, args=(value,)) for value in values]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    try:
        assert registry.keys(kind) == sorted(values)
        assert registry.resolve(kind, "v7") == "v7"
    finally:
        with registry._LOCK:
            registry._REG.pop(kind, None)
