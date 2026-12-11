"""脚本式用例纳入 pytest(可选):默认 pytest 快速跑,门禁模式全跑。

背景:113 个 test_*.py 是"打印 + assert + __main__"的脚本式检查,pytest 收集不到。
以前 run_tests.py 把它们当子进程跑,但 pytest 风格的文件也被当脚本跑——顶层
``def test_`` 不会执行,于是假绿。现在由 run_tests.py 分流;这里提供一道
"在 pytest 里也能跑脚本式用例"的门禁,CI 用 VTA_RUN_SCRIPT_GATES=1 打开。
"""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from run_tests import split_tests  # noqa: E402

PYTEST_DEF = re.compile(r"^\s*def test_\w*\s*\(|^\s*class Test", re.M)


def _script_tests():
    tests = sorted((ROOT / "tests").glob("test_*.py"))
    _pytestable, script = split_tests(tests)
    return [p for p in script if p.name != Path(__file__).name]


SCRIPT_TESTS = _script_tests()


def test_no_business_gate_is_pytest_collectable():
    """零业务门禁必须是 pytest 用例,不能被当成"脚本"空跑通过。"""
    gate = ROOT / "tests" / "test_no_business_in_core.py"
    assert PYTEST_DEF.search(gate.read_text(encoding="utf-8-sig")), \
        "零业务门禁里没有 def test_,run_tests 会只跑顶层、什么都不断言"


def test_script_split_is_complete():
    """每个 test_*.py 必须落在 pytest 或脚本式之一;检查不要出现空文件。"""
    tests = sorted((ROOT / "tests").glob("test_*.py"))
    pytestable, script = split_tests(tests)
    assert len(pytestable) + len(script) == len(tests)
    assert all(p.stat().st_size > 0 for p in tests)


@pytest.mark.skipif(not os.environ.get("VTA_RUN_SCRIPT_GATES"),
                    reason="脚本式门禁默认关闭;CI 设 VTA_RUN_SCRIPT_GATES=1 全跑")
@pytest.mark.parametrize("path", SCRIPT_TESTS, ids=[p.name for p in SCRIPT_TESTS])
def test_script_gate_passes(path):
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT), env.get("PYTHONPATH", "")]).rstrip(os.pathsep)
    proc = subprocess.run([sys.executable, str(path)], cwd=str(ROOT), env=env,
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    tail = (proc.stdout + proc.stderr).strip().splitlines()[-5:]
    assert proc.returncode == 0, f"{path.name} 失败:\n" + "\n".join(tail)
