"""统一自测:一条命令跑完 tests/ 下全部离线检查,出汇总 + 退出码。

与旧版的区别(修复"测试可信度"问题):
  旧版把**每个** test_*.py 当脚本子进程跑一遍。pytest 风格的文件被子进程执行时,
  顶层的 ``def test_xxx`` 只是定义、不会执行,于是"全部通过"其实什么都没测。
  新版:
    1) 先用 pytest 跑所有可被收集的用例(有真断言);
    2) 再单独跑"脚本式"用例(没有 def test_/class Test 的文件);
    3) 零业务门禁必须在 pytest 阶段通过。
跑:python run_tests.py [--coverage] [-k EXPR]
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent
PYTEST_DEF = re.compile(r"^\s*def test_\w*\s*\(|^\s*class Test", re.M)


def _subprocess_env() -> dict:
    """子进程环境:把仓库根注入 PYTHONPATH,保证 import core/adapters/db/scripts 可解析。"""
    environment = dict(os.environ)
    environment["PYTHONUTF8"] = "1"
    existing = environment.get("PYTHONPATH")
    environment["PYTHONPATH"] = (
        os.pathsep.join([str(ROOT), existing]) if existing else str(ROOT)
    )
    return environment


def split_tests(tests: list[Path]) -> tuple[list[Path], list[Path]]:
    """test_*.py → (pytest 可收集, 脚本式)。

    判据:文件里出现顶层 ``def test_*`` 或 ``class Test`` 就交给 pytest;
    否则是"自带 print/assert + __main__"的脚本式检查,单独执行。
    """
    pytestable, script = [], []
    for path in tests:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        (pytestable if PYTEST_DEF.search(text) else script).append(path)
    return pytestable, script


def _run(command: list[str], env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(command, cwd=str(ROOT), env=env, capture_output=True,
                          text=True, encoding="utf-8", errors="replace")


def _tail(proc: subprocess.CompletedProcess, n: int = 3) -> list[str]:
    return (proc.stdout + proc.stderr).strip().splitlines()[-n:]


def main() -> int:
    parser = argparse.ArgumentParser(description="运行 tests/ 下全部离线回归")
    parser.add_argument("--coverage", action="store_true", help="统计测试覆盖率(core/adapters/db/scripts/crosscheck_app)")
    parser.add_argument("-k", "--keyword", default="", help="只跑名字匹配的 pytest 用例")
    args = parser.parse_args()

    tests = sorted((ROOT / "tests").glob("test_*.py"))
    pytestable, script = split_tests(tests)
    env = _subprocess_env()
    print(f"统一自测:{len(tests)} 个文件 · pytest {len(pytestable)} · 脚本式 {len(script)}\n")

    t0 = time.time()
    failed: list[str] = []

    pytest_cmd = [sys.executable, "-m", "pytest", *map(str, pytestable), "-q", "-p", "no:cacheprovider"]
    if args.keyword:
        pytest_cmd += ["-k", args.keyword]
    if args.coverage:
        pytest_cmd = [sys.executable, "-m", "coverage", "run", "--parallel-mode",
                      "--source=core,adapters,db,scripts,crosscheck_app", "-m", "pytest",
                      *map(str, pytestable), "-q", "-p", "no:cacheprovider"]
    proc = _run(pytest_cmd, env)
    pytest_ok = proc.returncode == 0
    if not pytest_ok:
        failed.append("pytest")
        print("  ✗ pytest")
        for line in _tail(proc, 5):
            print(f"      {line}")

    for path in script:
        cmd = [sys.executable, str(path)]
        if args.coverage:
            cmd = [sys.executable, "-m", "coverage", "run", "--parallel-mode",
                   "--source=core,adapters,db,scripts,crosscheck_app", str(path)]
        r = _run(cmd, env)
        if r.returncode != 0:
            failed.append(path.name)
            print(f"  ✗ {path.name}")
            for line in _tail(r):
                print(f"      {line}")

    dt = round(time.time() - t0, 1)
    total = len(pytestable) + len(script)
    print(f"\n小结:共 {total} 个文件 · 失败 {len(failed)} · {dt}s")
    if failed:
        print("失败:", failed)
    # 零业务门禁必须以"真 pytest"方式执行并存在
    guard_ok = pytest_ok and (ROOT / "tests" / "test_no_business_in_core.py") in pytestable
    print(f"零业务门禁:{'✓ 通过' if guard_ok else '✗ 未通过/缺失'}")
    return 0 if (not failed and guard_ok) else 1


if __name__ == "__main__":
    raise SystemExit(main())
