"""ui_kit 探测：用已登录会话读页面 DOM class 前缀 → 推断 UI 组件库（纯函数 + CLI）。"""
from __future__ import annotations

import json

from scripts import ui_kit_probe as cli


def test_probe_ui_kit_returns_detector_result_from_collected_classes():
    classes = ["el-button", "el-input", "el-table", "el-button--primary", "flex", "text-sm"]
    result = cli.probe_ui_kit(
        "https://x.test/page",
        collect_fn=lambda url, session_file=None: ("https://x.test/final", classes))
    assert result["url"] == "https://x.test/page"
    assert result["final_url"] == "https://x.test/final"
    assert result["ui_kit"]["kit"] == "el"
    assert result["ui_kit"]["confidence"] > 0
    assert result["ui_kit"]["top"][0][0] == "el"


def test_probe_ui_kit_passes_session_file_to_collector():
    seen = {}

    def fake_collect(url, session_file=None):
        seen["url"] = url
        seen["session_file"] = session_file
        return url, ["ant-btn", "ant-table"]

    result = cli.probe_ui_kit("https://x.test/page", session_file="C:/auth/x.json",
                              collect_fn=fake_collect)
    assert seen == {"url": "https://x.test/page", "session_file": "C:/auth/x.json"}
    assert result["ui_kit"]["kit"] == "ant"


def test_probe_ui_kit_generic_when_no_component_classes():
    result = cli.probe_ui_kit(
        "https://x.test/",
        collect_fn=lambda url, session_file=None: (url, ["a", "flex", "grid"]))
    assert result["ui_kit"]["kit"] == "generic"
    assert result["ui_kit"]["confidence"] == 0.0


def test_cli_prints_json_and_returns_0(capsys, monkeypatch):
    monkeypatch.setattr(cli, "probe_ui_kit", lambda url, session_file=None: {
        "url": url, "final_url": url,
        "ui_kit": {"kit": "arco", "confidence": 0.9, "top": [["arco", 9]]}})
    code = cli.main(["--url", "https://x.test/page"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ui_kit"]["kit"] == "arco"


def test_cli_returns_2_on_error(capsys, monkeypatch):
    def boom(url, session_file=None):
        raise RuntimeError("页面打不开")

    monkeypatch.setattr(cli, "probe_ui_kit", boom)
    code = cli.main(["--url", "https://x.test/page"])
    assert code == 2
    err = capsys.readouterr().err
    assert "ERROR" in err and "页面打不开" in err
