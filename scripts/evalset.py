"""crosscheck evalset:评测集骨架(方案 v1.6 §2.4 / G6 评测集门禁)的校验/样本抽取/评分。

用法:
  # 校验评测集清单结构(CI 无 workspace 时 workspace 引用缺失只记 warning)
  python scripts/evalset.py validate [--manifest evalset/manifest.yaml] [--workspace workspace]
                                     [--strict] [--require-ready] [--json]
  # 从 workspace 历史运行 summary 确定性抽取 50 条历史失败样本(JSONL)
  python scripts/evalset.py samples  [--workspace workspace]
                                     [--out workspace/evalset/failure_samples.jsonl]
                                     [--limit 50] [--json]
  # 按清单门槛判定观测指标(G6:不达标不允许开启对应 feature 开关)
  python scripts/evalset.py score    --observations obs.json [--manifest evalset/manifest.yaml]
                                     [--out report.json] [--allow-partial] [--json]

退出码:0 通过;2 校验失败 / 门禁未通过 / 输入错误。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import evalset  # noqa: E402

DEFAULT_MANIFEST = "evalset/manifest.yaml"
DEFAULT_WORKSPACE = "workspace"


def _resolve(base: Path, raw: str) -> Path:
    path = Path(raw)
    return path if path.is_absolute() else base / path


def run_validate(manifest_path: str | Path = DEFAULT_MANIFEST, *, workspace: str | Path | None = None,
                 strict: bool = False) -> dict:
    """校验清单结构 + 元素变更定义(仓库内可解析的 element_change 文件)。"""
    manifest_file = Path(manifest_path)
    manifest = evalset.load_manifest(manifest_file)
    root = manifest_file.resolve().parent.parent
    result = evalset.validate_manifest(manifest, root=root, strict=strict)
    problems = list(result["problems"])
    warnings = list(result["warnings"])
    for item in manifest.get("items") or []:
        if not isinstance(item, dict) or item.get("kind") != "element_change" \
                or item.get("status") != "ready":
            continue
        raw = str(item.get("path") or "").strip()
        if not raw or raw.replace("\\", "/").startswith(evalset.WORKSPACE_PREFIX):
            continue
        target = _resolve(root, raw)
        if not target.exists():
            continue
        try:
            changes = evalset.load_element_changes(target)
        except Exception as exc:  # noqa: BLE001
            problems.append(f"元素变更模拟文件无法解析: {raw} ({exc})")
            continue
        for message in evalset.validate_element_changes(changes):
            problems.append(f"{raw}: {message}")
    if workspace is not None:
        result["workspace"] = str(workspace)
    result["problems"] = problems
    result["warnings"] = warnings
    result["ok"] = not problems
    result["complete"] = result["ok"] and not result["pending"]
    return result


def run_samples(workspace: str | Path = DEFAULT_WORKSPACE, *, out: str | Path | None = None,
                limit: int = evalset.MIN_FAILURE_SAMPLES) -> dict:
    """扫描 workspace 历史运行,确定性抽取失败样本写 JSONL + 元信息。"""
    ws = Path(workspace)
    rows = evalset.scan_failure_samples(ws, limit=limit)
    out_path = Path(out) if out else ws / "evalset" / "failure_samples.jsonl"
    evalset.write_failure_samples(rows, out_path)
    verdicts = dict(sorted(Counter(row["verdict"] for row in rows).items()))
    digest = hashlib.sha256(out_path.read_bytes()).hexdigest()
    meta = {"out": str(out_path), "count": len(rows), "limit": int(limit),
            "verdicts": verdicts, "sha256": digest, "workspace": str(ws)}
    meta_path = out_path.with_suffix(".meta.json")
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    meta["meta"] = str(meta_path)
    return meta


def run_score(manifest_path: str | Path = DEFAULT_MANIFEST,
              observations_path: str | Path | None = None, *, out: str | Path | None = None,
              require_all: bool = True) -> dict:
    """按清单门槛判定观测指标;返回逐项 gate 结论。"""
    if not observations_path:
        raise ValueError("score 需要 --observations <obs.json>")
    manifest = evalset.load_manifest(manifest_path)
    obs_path = Path(observations_path)
    if not obs_path.exists():
        raise FileNotFoundError(f"观测指标文件不存在: {obs_path}")
    observations = json.loads(obs_path.read_text(encoding="utf-8"))
    if not isinstance(observations, dict):
        raise ValueError(f"观测指标必须是 JSON 对象: {obs_path}")
    result = evalset.evaluate(manifest, observations, require_all=require_all)
    result["observations"] = str(obs_path)
    if out:
        out_path = Path(out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        result["output"] = str(out_path)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="crosscheck evalset",
                                     description="评测集骨架:清单校验/失败样本抽取/指标门禁")
    parser.add_argument("command", choices=["validate", "samples", "score"])
    parser.add_argument("--manifest", default=DEFAULT_MANIFEST, help="评测集清单 YAML")
    parser.add_argument("--workspace", default=DEFAULT_WORKSPACE, help="workspace 目录")
    parser.add_argument("--out", default=None, help="输出文件(JSONL / JSON)")
    parser.add_argument("--limit", type=int, default=evalset.MIN_FAILURE_SAMPLES,
                        help="失败样本条数上限(默认 50)")
    parser.add_argument("--observations", default=None, help="score 用的观测指标 JSON")
    parser.add_argument("--strict", action="store_true",
                        help="validate 时 workspace 引用缺失也判错(本地严格模式)")
    parser.add_argument("--require-ready", dest="require_ready", action="store_true",
                        help="validate 时要求全部评测项 ready(无 pending)")
    parser.add_argument("--allow-partial", dest="allow_partial", action="store_true",
                        help="score 时缺失指标不阻断门禁")
    parser.add_argument("--json", action="store_true", help="只向 stdout 输出 JSON")
    args = parser.parse_args(argv)

    try:
        if args.command == "validate":
            result = run_validate(args.manifest, workspace=args.workspace, strict=args.strict)
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                print(f"评测集清单 {args.manifest}: version={result['version']} "
                      f"ok={result['ok']} complete={result['complete']} "
                      f"pending={len(result['pending'])} warnings={len(result['warnings'])}")
                for message in result["problems"]:
                    print(f"  [问题] {message}")
                for message in result["warnings"]:
                    print(f"  [提示] {message}")
            if not result["ok"]:
                return 2
            if args.require_ready and not result["complete"]:
                return 2
            return 0
        if args.command == "samples":
            result = run_samples(args.workspace, out=args.out, limit=args.limit)
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                print(f"失败样本: {result['out']}（{result['count']} 条，verdicts={result['verdicts']}）")
            return 0
        result = run_score(args.manifest, args.observations, out=args.out,
                           require_all=not args.allow_partial)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(f"评测集门禁: passed={result['passed']} "
                  f"failed={result['failed']} missing={result['missing']}")
            for name, gate in result["gates"].items():
                print(f"  {name}: {gate['value']} (门槛 {gate['threshold']}, {gate['status']})")
        return 0 if result["passed"] else 2
    except (FileNotFoundError, ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"evalset 失败: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
