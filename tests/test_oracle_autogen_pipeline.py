"""scripts/oracle_autogen.py 端到端:确定性抽取 → 候选报告 → 人审晋级写回。

离线零业务:构造一个 mini 套件(含 code=200/version=1/requestStatus=DRAFT 的散文预期),
验证 ①确定性抽出 api 候选 ②--promote 把候选写回用例 assertions(draft 态,不动 source_text)
③抽不出的散文用例保持空(宁缺毋滥,不塞模糊语义)④档位B 无插件时降级 A 不崩。
"""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import yaml  # noqa: E402

from scripts.oracle_autogen import run  # noqa: E402


def _mk_suite(d: Path) -> Path:
    suite = d / "mini"
    (suite / "cases").mkdir(parents=True)
    (suite / "suite.yaml").write_text(
        yaml.safe_dump({"schema_version": 1, "suite_id": "mini", "title": "mini"},
                       allow_unicode=True), encoding="utf-8")
    # 可抽:含 code=200 / version=1 / requestStatus=DRAFT
    (suite / "cases" / "TC01.yaml").write_text(yaml.safe_dump({
        "schema_version": 1, "case_id": "mini/TC01", "suite_id": "mini",
        "source": {"case_key": "TC01"},
        "assertions": {"source_text": "返回 code=200，requestStatus=DRAFT，version=1",
                       "ui": [], "api": [], "db": []},
        "evidence": {"required": ["api_response"]},
    }, allow_unicode=True, sort_keys=False), encoding="utf-8")
    # 抽不出:纯中文叙述(字段联动带出…),确定性无 键=值
    (suite / "cases" / "TC02.yaml").write_text(yaml.safe_dump({
        "schema_version": 1, "case_id": "mini/TC02", "suite_id": "mini",
        "source": {"case_key": "TC02"},
        "assertions": {"source_text": "选择实际需求人后，自动带出需求部门与提单人", "api": []},
    }, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return suite


def _mk_workspace(root: Path) -> Path:
    """自包含 workspace:oracle_patterns 是业务侧规则(不入库),这里给最小确定性
    规则(code/version/requestStatus 键=值),让管线测试不依赖本机 workspace/config。"""
    ws = root / "ws"
    (ws / "config").mkdir(parents=True)
    (ws / "config" / "oracle_patterns.yaml").write_text(yaml.safe_dump({"patterns": [
        {"match": r"code=(\d+)", "layer": "api", "operator": "equals",
         "subject_hint": "code,data.code", "expected_from": "group1"},
        {"match": r"version=(\d+)", "layer": "api", "operator": "equals",
         "subject_hint": "version,data.version", "expected_from": "group1"},
        {"match": r"requestStatus=([A-Za-z_]+)", "layer": "api", "operator": "equals",
         "subject_hint": "requestStatus,data.requestStatus", "expected_from": "group1"},
    ]}, allow_unicode=True), encoding="utf-8")
    return ws


def test_deterministic_extract_and_promote():
    with tempfile.TemporaryDirectory() as tmp:
        suite = _mk_suite(Path(tmp))
        # 用最小确定性规则(code/version/requestStatus)跑抽取与晋级
        rep = run(str(suite), workspace=str(_mk_workspace(Path(tmp))),
                  use_llm=False, promote=["TC01"])

        # ① 确定性只抽中 TC01(宁缺毋滥:TC02 纯散文抽不出)
        assert rep["det_hit"] == 1, rep["det_hit"]
        assert rep["candidates_total"] >= 3, rep  # code/version/requestStatus 至少 3

        # ② 晋级把候选写回 TC01.assertions.api(draft 态),TC02 不动
        tc01 = yaml.safe_load((suite / "cases" / "TC01.yaml").read_text(encoding="utf-8"))
        api = tc01["assertions"]["api"]
        assert api, "TC01 应被写回结构化 api 断言"
        subjects = {a["subject"] for a in api}
        assert {"code", "version", "requestStatus"} <= subjects, subjects
        assert all(a["status"] == "candidate" for a in api)   # 绝不自动过闸
        assert tc01["approval"]["status"] == "draft"
        assert tc01["assertions"]["source_text"], "source_text 原文保留不动"

        tc02 = yaml.safe_load((suite / "cases" / "TC02.yaml").read_text(encoding="utf-8"))
        assert not (tc02["assertions"].get("api") or []), "抽不出的用例不塞候选"
    print("  ✓ 确定性抽 code/version/requestStatus → 候选 → --promote 写回 draft 态")


def test_ladder_b_degrades_without_plugin():
    # 档位B 开但无 oracle_extractor 插件 → 自动降级档位A,不崩、不编数
    with tempfile.TemporaryDirectory() as tmp:
        suite = _mk_suite(Path(tmp))
        rep = run(str(suite), workspace=str(_mk_workspace(Path(tmp))),
                  use_llm=True, promote=[])
        assert rep["llm_hit"] == 0, "无插件时档位B 不产出"
        assert rep["det_hit"] == 1, "降级档位A 仍确定性抽中 TC01"
    print("  ✓ 档位B 无插件自动降级档位A(默认关、不阻塞、不编数)")


def test_snapshot_promote_is_reproducible():
    # 档位B 抽取不可复现 → 冻结成快照 → 从快照晋级必须逐位可复现、不重调模型
    with tempfile.TemporaryDirectory() as tmp:
        suite = _mk_suite(Path(tmp))
        # 构造一份含"LLM 来源"候选的快照(ui+api 层,确定性抽不出的 ui 层也在内)
        snapshot = {
            "suite": str(suite), "cases_total": 2, "mode": "snapshot",
            "cases": [
                {"case_id": "mini/TC02", "case_key": "TC02", "candidates": 2,
                 "high": 0, "source": "llm", "case_candidates": [
                     {"id": "llm-ui-1", "layer": "ui", "subject": "需求部门",
                      "operator": "exists", "expected": None, "confidence": 0.5,
                      "source": "llm:mini/TC02", "status": "candidate"},
                     {"id": "llm-api-1", "layer": "api", "subject": "data.dept",
                      "operator": "exists", "expected": None, "confidence": 0.5,
                      "source": "llm:mini/TC02", "status": "candidate"},
                 ]},
            ],
        }
        # 从快照晋级 TC02(确定性抽不出的用例,靠快照写回)
        ws = _mk_workspace(Path(tmp))
        rep = run(str(suite), workspace=str(ws), use_llm=False,
                  promote=["TC02"], snapshot=snapshot)
        assert rep["mode"] == "snapshot", rep["mode"]
        assert "mini/TC02" in rep["promoted"], rep["promoted"]

        tc02 = yaml.safe_load((suite / "cases" / "TC02.yaml").read_text(encoding="utf-8"))
        ui = tc02["assertions"].get("ui") or []
        api = tc02["assertions"].get("api") or []
        assert {a["subject"] for a in ui} == {"需求部门"}, ui
        assert {a["subject"] for a in api} == {"data.dept"}, api
        assert all(a["status"] == "candidate" for a in ui + api)  # 绝不自动过闸
        assert tc02["approval"]["status"] == "draft"

        # 幂等:再从同一快照晋级一次,结果逐位一致(可复现铁律)
        rep2 = run(str(suite), workspace=str(ws), use_llm=False,
                   promote=["TC02"], snapshot=snapshot)
        tc02b = yaml.safe_load((suite / "cases" / "TC02.yaml").read_text(encoding="utf-8"))
        assert tc02b["assertions"]["ui"] == ui, "同一快照重跑结果必须逐位一致"
        assert tc02b["assertions"]["api"] == api
    print("  ✓ 档位B 候选冻结快照 → 从快照确定性晋级,幂等可复现(不重调模型)")


def main():
    test_deterministic_extract_and_promote()
    test_ladder_b_degrades_without_plugin()
    test_snapshot_promote_is_reproducible()
    print("\n全部通过 ✅  —— oracle 确定性抽取管线接线(候选→人审晋级),档位B 可开关 + 快照可复现")


if __name__ == "__main__":
    main()
