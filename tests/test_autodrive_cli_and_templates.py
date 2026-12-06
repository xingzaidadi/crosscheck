"""步骤3 收尾：autodrive CLI 入口 + 自驱插件模板可复现性的契约测试。

补两个「还没做的」缺口：
  A. autodrive 编排器此前只是库函数，没有可运行入口。新增 scripts/autodrive.py：
     给 --url/--instruction 即可离线产「断言缺口 / 候选断言 / 诚实就绪度」JSON，
     --check-only（默认）只规划不跑浏览器；--run 才在 READY 时接 AgentRuntime 执行。
  B. 步骤2 的 5 个 LLM 自驱插件只在 gitignored 的 workspace/ 里，fresh clone 复现不出。
     新增 templates/*.example.py + init_workspace 映射（走「模板+落盘+缺失则 SKIP」三件套）。

跑:python tests/test_autodrive_cli_and_templates.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

_SCRIPT = os.path.join(_ROOT, "scripts", "autodrive.py")


def _run_cli(*args):
    """子进程跑 CLI。Windows 控制台是 GBK，子进程用 utf-8 输出 JSON → 显式设 PYTHONIOENCODING，
    否则 child 的 UTF-8 print 在 GBK stdout 上直接抛 UnicodeEncodeError(与本仓其他脚本同理)。"""
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    return subprocess.run(
        [sys.executable, _SCRIPT, *args],
        capture_output=True, text=True, encoding="utf-8", cwd=_ROOT, env=env,
    )


def test_cli_script_exists():
    assert os.path.isfile(_SCRIPT), "scripts/autodrive.py 必须存在（autodrive 的可运行入口）"


def test_cli_check_only_emits_gap_json():
    """--check-only 控制台产 JSON：含 readiness/gap/candidate_oracles，且不启动浏览器。"""
    proc = _run_cli("--url", "https://example.test/orders",
                    "--instruction", "点一下订单管理", "--check-only")
    assert proc.returncode == 0, f"rc={proc.returncode} stderr={proc.stderr[-400:]}"
    data = json.loads(proc.stdout.strip())
    assert data["readiness"] == "NEEDS_ASSERTION", data
    assert data["gap"], "纯导航应报断言缺口"
    assert "candidate_oracles" in data


def test_cli_ready_json():
    proc = _run_cli("--url", "https://example.test/orders",
                    "--instruction", "打开订单列表，确认页面正常可用", "--check-only")
    assert proc.returncode == 0, proc.stderr[-400:]
    data = json.loads(proc.stdout.strip())
    assert data["readiness"] == "READY", data


def test_cli_invalid_url_blocks_nonzero_or_blocked():
    """非法 url：诚实报 BLOCKED（退出码可 0，但 readiness 必须 BLOCKED，不崩 traceback）。"""
    proc = _run_cli("--url", "", "--instruction", "随便", "--check-only")
    assert "Traceback" not in proc.stderr, f"不应崩：{proc.stderr[-400:]}"
    data = json.loads(proc.stdout.strip())
    assert data["readiness"] == "BLOCKED", data


# ---- B. 模板可复现性 ----

_PLUGINS = ["ui_planner", "ui_react_planner", "oracle_extractor", "spec_reviewer", "xlayer_reviewer"]


def test_each_selfdrive_plugin_has_template():
    for name in _PLUGINS:
        path = os.path.join(_ROOT, "templates", f"{name}.example.py")
        assert os.path.isfile(path), f"缺模板 templates/{name}.example.py（fresh clone 复现不出自驱插件）"


def test_init_workspace_lands_selfdrive_plugins():
    """init_workspace 把 5 个自驱插件落盘到 workspace/plugins/。"""
    from scripts.init_workspace import init_workspace
    from pathlib import Path
    with tempfile.TemporaryDirectory() as d:
        init_workspace(Path(d))
        for name in _PLUGINS:
            landed = os.path.join(d, "plugins", f"{name}.py")
            assert os.path.isfile(landed), f"init_workspace 未落盘 plugins/{name}.py"
            # 落盘内容应与模板一致（可复现）
            tpl = os.path.join(_ROOT, "templates", f"{name}.example.py")
            assert open(landed, encoding="utf-8").read() == open(tpl, encoding="utf-8").read()


def main():
    test_cli_script_exists()
    test_cli_check_only_emits_gap_json()
    test_cli_ready_json()
    test_cli_invalid_url_blocks_nonzero_or_blocked()
    test_each_selfdrive_plugin_has_template()
    test_init_workspace_lands_selfdrive_plugins()
    print("test_autodrive_cli_and_templates: ALL PASS")


if __name__ == "__main__":
    main()
