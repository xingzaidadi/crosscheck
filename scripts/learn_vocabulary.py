"""从真实渲染证据离线学习页面词表(零业务、零网络、不改用例)。

  python scripts/learn_vocabulary.py --cases 用例.xlsx --profile x.page.yaml \\
      --run-dir workspace/reports/case-runs/<run-id> [--write]

做什么:
  1. 读用例预期里的"存在性列表"候选 token(「页面显示 A、B」「弹框已打开并显示 X」);
  2. 只保留尚未登记到 profile(known_texts / vocabulary / vocabulary_files)的 token;
  3. 在 ``<run-dir>/cases/<case_id>/*.html`` 的可见文本节点里找**整节点归一后严格相等**
     的命中——不做子串猜测,script/style 不算;没命中的 token 继续 fail-closed;
  4. ``--write`` 时把学到的 token(带 case/file 证据出处)幂等合并进 profile 声明的
     第一个 ``vocabulary_files`` 文件;重新生成时该 token 自动变成非受限严格断言。

stdout 输出 JSON:learned / added / vocabulary_file / total / evidence。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import vocabulary  # noqa: E402
from core.case_source import read_cases  # noqa: E402
from core.casegen import PageProfile, _lines  # noqa: E402


def run_case_lines(cases_file: str | Path) -> dict[str, list[str]]:
    """case_id → 预期行列表(与 casegen 同一套行切分)。"""
    return {raw.case_id: _lines(raw.expected_text or "") for raw in read_cases(cases_file)}


def run(cases_file: Path, profile_path: Path, run_dir: Path, *, write: bool = False) -> dict:
    profile = PageProfile.load(profile_path)
    lines_by_case = run_case_lines(cases_file)
    learned = vocabulary.learn_from_run(lines_by_case, profile.known_texts(), run_dir)
    files = profile.vocabulary_files()
    payload: dict = {
        "cases": len(lines_by_case),
        "run_dir": str(run_dir),
        "learned": sorted(learned),
        "added": [],
        "vocabulary_file": str(files[0]) if files else None,
        "total": len(set(profile.known_texts()) | set(learned)),
        "evidence": {token: entries for token, entries in sorted(learned.items())},
    }
    if write:
        if not files:
            raise ValueError(
                "profile 未声明 vocabulary_files,无法写入词表(请先在 page yaml 加 vocabulary_files)")
        info = vocabulary.update_vocabulary_file(files[0], learned)
        payload.update({"added": sorted(info["added"]), "vocabulary_file": info["file"],
                        "total": info["total"]})
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="从 run 渲染证据离线学习页面词表")
    parser.add_argument("--cases", required=True, help="散文用例 xlsx/csv/json")
    parser.add_argument("--profile", required=True, help="page profile YAML")
    parser.add_argument("--run-dir", required=True, help="历史 run 目录(含 cases/<id>/*.html)")
    parser.add_argument("--write", action="store_true", help="把学到的 token 写进词表文件")
    args = parser.parse_args(argv)
    try:
        payload = run(Path(args.cases), Path(args.profile), Path(args.run_dir), write=args.write)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
