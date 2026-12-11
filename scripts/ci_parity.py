"""本地一条命令复现 CI 检查:python scripts/ci_parity.py

步骤与 CI 对齐:
  1. 收集型单测(pytest)
  2. 脚本式用例(113 个 print+assert 检查,由 run_tests 分流执行)
  3. 技术债预算 / 零业务门禁 / SQL 拼接守卫 / 分层守卫(都在 pytest 里)
  4. 文档守卫(模块地图与源码一致)
  5. 可选覆盖率报告(--coverage)

退出码 0 表示全部通过;任何一步失败都停在该步并打印尾部输出。
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _run(cmd: list[str], env: dict, title: str) -> int:
    print(f"\n== {title} ==\n$ {' '.join(cmd)}")
    proc = subprocess.run(cmd, cwd=str(ROOT), env=env)
    return proc.returncode


def main() -> int:
    parser = argparse.ArgumentParser(description="本地复现 CI 检查")
    parser.add_argument("--coverage", action="store_true", help="统计覆盖率")
    parser.add_argument("-k", dest="keyword", default="", help="pytest 关键字过滤")
    args = parser.parse_args()

    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["VTA_RUN_SCRIPT_GATES"] = "1"
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT), env.get("PYTHONPATH", "")]).rstrip(os.pathsep)

    steps = [([sys.executable, "run_tests.py"] + (["--coverage"] if args.coverage else [])
              + (["-k", args.keyword] if args.keyword else []), "统一自测(pytest + 脚本式)"),
             ([sys.executable, "-m", "pytest", "tests/test_script_gates.py", "-q",
               "-p", "no:cacheprovider", "-k", "script_gate or no_business or split"],
              "脚本门禁在 pytest 下复跑"),
             ([sys.executable, "scripts/gen_module_map.py", "--check"], "模块地图是否最新")]
    if args.coverage:
        steps.append(([sys.executable, "-m", "coverage", "combine", "-q"], "合并覆盖率数据"))
        steps.append(([sys.executable, "-m", "coverage", "report", "--show-missing"],
                      "覆盖率报告(core/adapters/db/scripts/crosscheck_app)"))
        steps.append(([sys.executable, "-m", "coverage", "json", "-o", "coverage.json"],
                      "导出覆盖率 JSON"))
        steps.append(([sys.executable, "scripts/coverage_gate.py", "--json", "coverage.json",
                       "--output", "coverage_gate_report.json"], "按模块覆盖率分线"))

    for cmd, title in steps:
        code = _run(cmd, env, title)
        if code != 0:
            print(f"\n[FAIL] CI 对齐检查失败:{title}(exit {code})")
            return code
    print("\n[OK] CI 对齐检查全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
