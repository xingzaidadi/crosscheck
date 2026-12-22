"""P2:六类高风险场景的 v2 用例模板必须零弱断言、可校验、可编译。

模板的用途是给用例生成/人工编写一个"不会写出弱断言"的起点:边界、计算、
状态流转、权限、导出、幂等各一条,算子全部取严格集合。
"""
from __future__ import annotations

from pathlib import Path

import yaml

from core.case_execution import load_compiled_cases
from core.case_v2 import STRICT_OPERATORS, validate_v2

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "crosscheck_templates" / "cases"
EXPECTED = {"boundary", "calculation", "state_flow", "permission", "export", "idempotency"}


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_six_templates_exist():
    names = {path.stem for path in TEMPLATES.glob("*.yaml")}
    assert names == EXPECTED, f"缺少/多余模板: {EXPECTED ^ names}"


def test_every_template_validates_and_uses_only_strict_operators():
    for path in sorted(TEMPLATES.glob("*.yaml")):
        case = _load(path)
        assert validate_v2(case) == [], f"{path.name}: {validate_v2(case)}"
        assert case["oracles"], path.name
        for oracle in case["oracles"]:
            assert oracle["operator"] in STRICT_OPERATORS, (path.name, oracle["id"])
            assert str(oracle.get("strength") or "strict") != "weak", (path.name, oracle["id"])
        # 模板要能追溯需求/规则,否则只是孤立的操作脚本。
        traceability = case["traceability"]
        assert traceability.get("requirements") or traceability.get("rules"), path.name


def test_templates_compile_together():
    cases = load_compiled_cases(TEMPLATES)
    assert len(cases) == 6
    assert {str(case["case_id"]) for case in cases} >= {
        str(_load(path)["case_id"]) for path in TEMPLATES.glob("*.yaml")}
