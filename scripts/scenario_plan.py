"""crosscheck scenario compile / state-model —— Phase 2 场景编译与页面状态机(方案 v1.6 §3.4 一.4 / §3.7 二.3)。

用法:
  # 场景描述 → N 条 case_v2 草稿 + 1 个 sequence 草稿 + PageProfile 绑定报告(+ 可选前置就绪度)
  python scripts/scenario_plan.py compile --scenario flow.md --profile page.yaml
         [--module m] [--scenario-id id] [--workspace ws] [--no-checkpoints]
         [--out DIR] [--json]
  # PageProfile(+ 可选 actionmap / envmap)→ 页面状态机(states / transitions / 覆盖度)
  python scripts/scenario_plan.py state-model --profile page.yaml
         [--actionmap actionmap.json] [--envmap envmap.json] [--out state_model.json] [--json]

`--scenario -` 从标准输入读场景描述;`--out` 对 compile 是输出目录(写 plan.json /
cases.yaml / sequence.yaml),对 state-model 是状态机 JSON 文件。

退出码:0 成功;2 输入/校验错误。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import page_state_model as psm  # noqa: E402
from core import scenario_planner as sp  # noqa: E402
from core.casegen import PageProfile  # noqa: E402


def _read_scenario(source: str | Path) -> str:
    if str(source) == "-":
        return sys.stdin.read()
    path = Path(source)
    if not path.is_file():
        raise FileNotFoundError(f"场景描述文件不存在: {path}")
    return path.read_text(encoding="utf-8-sig")


def _load_profile(path: str | Path) -> PageProfile:
    target = Path(path)
    if not target.is_file():
        raise FileNotFoundError(f"PageProfile 不存在: {target}")
    return PageProfile.load(target)


def _load_optional_json(path: str | Path | None, label: str):
    if not path:
        return None
    target = Path(path)
    if not target.is_file():
        raise FileNotFoundError(f"{label} 文件不存在: {target}")
    payload = json.loads(target.read_text(encoding="utf-8-sig"))
    if not isinstance(payload, (dict, list)):
        raise ValueError(f"{label} 必须是 JSON 对象或数组")
    return payload


def _write_json(payload, target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                      encoding="utf-8")
    return target


def _write_yaml(payload, target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
                      encoding="utf-8")
    return target


def run_compile(*, scenario: str | Path, profile: str | Path, module: str = "",
                scenario_id: str = "", workspace: str | Path | None = None,
                default_checkpoints: bool = True,
                out: str | Path | None = None) -> dict:
    """compile 子命令:场景描述 → 用例/序列草稿 + 绑定报告(+ 前置就绪度)。"""
    text = _read_scenario(scenario)
    page = _load_profile(profile)
    plan = sp.plan_scenarios(text, module=module, scenario_id=scenario_id, profile=page,
                             default_checkpoints=default_checkpoints, workspace=workspace)
    written: dict[str, str] = {}
    if out:
        out_dir = Path(out)
        written["plan"] = str(_write_json(plan, out_dir / "plan.json"))
        written["cases"] = str(_write_yaml(plan["cases"], out_dir / "cases.yaml"))
        if plan.get("sequence"):
            written["sequence"] = str(
                _write_yaml({"sequences": [plan["sequence"]]}, out_dir / "sequence.yaml"))
    return {"scenario": str(scenario), "profile": str(profile), **plan, "written": written}


def run_state_model(*, profile: str | Path, actionmap: str | Path | None = None,
                    envmap: str | Path | None = None,
                    out: str | Path | None = None) -> dict:
    """state-model 子命令:PageProfile → 页面状态机(states / transitions / coverage)。"""
    page = _load_profile(profile)
    model = psm.build_state_model(
        page,
        actionmap=_load_optional_json(actionmap, "--actionmap"),
        envmap=_load_optional_json(envmap, "--envmap"),
    )
    written = ""
    if out:
        written = str(_write_json(model, Path(out)))
    return {**model, "written": written}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 2 场景编译 / 页面状态机")
    sub = parser.add_subparsers(dest="command", required=True)

    compile_cmd = sub.add_parser("compile", help="场景描述 → case_v2 草稿 + sequence 草稿 + 绑定报告")
    compile_cmd.add_argument("--scenario", required=True, help="场景描述文件;'-' 读标准输入")
    compile_cmd.add_argument("--profile", required=True, help="PageProfile YAML")
    compile_cmd.add_argument("--module", default="")
    compile_cmd.add_argument("--scenario-id", dest="scenario_id", default="")
    compile_cmd.add_argument("--workspace", default=None, help="workspace 目录(附前置就绪度)")
    compile_cmd.add_argument("--no-checkpoints", dest="no_checkpoints", action="store_true",
                             help="不挂默认 step_checkpoint")
    compile_cmd.add_argument("--out", default=None, help="输出目录(plan.json/cases.yaml/sequence.yaml)")
    compile_cmd.add_argument("--json", action="store_true")

    state_cmd = sub.add_parser("state-model", help="PageProfile → 页面状态机(状态/迁移/覆盖度)")
    state_cmd.add_argument("--profile", required=True, help="PageProfile YAML")
    state_cmd.add_argument("--actionmap", default=None, help="actionmap JSON(可选)")
    state_cmd.add_argument("--envmap", default=None, help="envmap JSON(可选)")
    state_cmd.add_argument("--out", default=None, help="输出状态机 JSON 文件")
    state_cmd.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.command == "compile":
            result = run_compile(scenario=args.scenario, profile=args.profile,
                                 module=args.module, scenario_id=args.scenario_id,
                                 workspace=args.workspace,
                                 default_checkpoints=not args.no_checkpoints, out=args.out)
        else:
            result = run_state_model(profile=args.profile, actionmap=args.actionmap,
                                     envmap=args.envmap, out=args.out)
    except (FileNotFoundError, ValueError, KeyError, json.JSONDecodeError,
            yaml.YAMLError) as exc:
        message = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
        print(message, file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.command == "compile":
        binding = result["binding"]
        print(f"场景 {result['steps_total']} 步 → {len(result['cases'])} 条用例草稿；"
              f"PageProfile 绑定 {binding['bound']}/{binding['total']} ({binding['ratio']:.0%})")
        readiness = result.get("precondition_readiness")
        if readiness:
            print(f"前置就绪度: declared {readiness['declared']} / ready {readiness['ready']} / "
                  f"blocked {readiness['blocked']}")
        for case in result["cases"]:
            print(f"  {case['case_id']} | {case.get('scenario_type', '')} | {case.get('title', '')}")
    else:
        coverage = result["coverage"]
        print(f"状态 {len(result['states'])} 个 / 迁移 {len(result['transitions'])} 条；"
              f"可达覆盖 {coverage['reachable']}/{coverage['total']} ({coverage['ratio']:.0%})")
        if coverage["unreachable"]:
            print(f"  不可达: {', '.join(coverage['unreachable'])}")
    written = result.get("written")
    if isinstance(written, dict):
        for key, path in written.items():
            print(f"已写入 {key}: {path}")
    elif written:
        print(f"已写入: {written}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
