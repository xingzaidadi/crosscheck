"""Phase 0 评测集骨架(方案 v1.6 §2.4):版本化清单 + 指标/门禁 + 失败样本抽取。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from core import evalset

REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST = REPO_ROOT / "evalset" / "manifest.yaml"
ELEMENT_CHANGES = REPO_ROOT / "evalset" / "element_changes.yaml"


# ── 1. 仓库内清单与元素变更 ───────────────────────────────────────────

def test_repo_manifest_loads_and_validates():
    manifest = evalset.load_manifest(MANIFEST)
    assert manifest["schema_version"] == 1
    assert isinstance(manifest["version"], str) and manifest["version"]
    result = evalset.validate_manifest(manifest, root=REPO_ROOT)
    assert result["ok"] is True, result["problems"]
    assert len(result["hash"]) == 64

    kinds = {item["kind"] for item in manifest["items"]}
    assert kinds == {"prd", "openapi", "db_schema", "failure_samples", "element_change"}
    assert sum(1 for item in manifest["items"] if item["kind"] == "prd") >= 2
    assert sum(1 for item in manifest["items"] if item["kind"] == "openapi") >= 1
    assert sum(1 for item in manifest["items"] if item["kind"] == "db_schema") >= 1
    assert sum(1 for item in manifest["items"] if item["kind"] == "failure_samples") >= 1
    assert sum(1 for item in manifest["items"] if item["kind"] == "element_change") >= 1


def test_repo_manifest_thresholds_match_plan_section_2_4():
    manifest = evalset.load_manifest(MANIFEST)
    assert manifest["thresholds"] == {
        "extraction_recall": 0.90,
        "extraction_precision": 0.90,
        "intent_adoption_rate": 0.70,
        "oracle_compile_rate": 0.80,
        "oracle_adoption_rate": 0.70,
        "oracle_hallucination_rate": 0.0,
        "question_valid_ratio": 0.70,
        "boundary_executable_rate": 0.70,
        "attribution_accuracy": 0.85,
    }


def test_repo_element_changes_has_twenty_generic_entries():
    changes = evalset.load_element_changes(ELEMENT_CHANGES)
    assert len(changes) == 20
    ids = [item["id"] for item in changes]
    assert len(set(ids)) == 20
    for item in changes:
        assert item["id"] and item["name"] and item["description"] and item["expected"]
        assert item["category"] in evalset.ELEMENT_CHANGE_CATEGORIES
    assert evalset.validate_element_changes(changes) == []


def test_validate_element_changes_reports_problems():
    changes = evalset.load_element_changes(ELEMENT_CHANGES)
    too_few = evalset.validate_element_changes(changes[:19])
    assert any("20" in p for p in too_few)
    dup = evalset.validate_element_changes(changes[:19] + [dict(changes[0])])
    assert any("重复" in p for p in dup)
    broken = [dict(changes[0], category="nope", description="")]
    problems = evalset.validate_element_changes(broken)
    assert any("category" in p for p in problems)
    assert any("description" in p for p in problems)


# ── 2. 清单结构校验 ──────────────────────────────────────────────────

def _base_manifest() -> dict:
    return {
        "schema_version": 1,
        "version": "0.1.0",
        "updated": "2026-12-27",
        "items": [
            {"id": "prd-1", "kind": "prd", "status": "ready", "path": "docs/prd-1.txt",
             "min_rules": 20},
            {"id": "prd-2", "kind": "prd", "status": "pending", "min_rules": 20},
            {"id": "openapi-1", "kind": "openapi", "status": "pending"},
            {"id": "db-1", "kind": "db_schema", "status": "ready", "path": "docs/schema.json"},
            {"id": "failures", "kind": "failure_samples", "status": "ready",
             "path": "docs/failures.jsonl", "count": 50},
            {"id": "changes", "kind": "element_change", "status": "ready",
             "path": "docs/changes.yaml", "count": 20},
        ],
        "thresholds": dict(evalset.THRESHOLDS),
    }


def _touch_repo_files(root: Path) -> None:
    (root / "docs").mkdir(parents=True, exist_ok=True)
    for name in ("prd-1.txt", "schema.json", "failures.jsonl"):
        (root / "docs" / name).write_text("x", encoding="utf-8")
    (root / "docs" / "changes.yaml").write_text(ELEMENT_CHANGES.read_text(encoding="utf-8"),
                                                encoding="utf-8")


def test_validate_manifest_accepts_complete_structure(tmp_path):
    _touch_repo_files(tmp_path)
    result = evalset.validate_manifest(_base_manifest(), root=tmp_path)
    assert result["ok"] is True, result["problems"]
    assert result["problems"] == []
    assert result["complete"] is False  # 仍有 pending 项
    assert result["pending"] == ["prd-2", "openapi-1"]


def test_validate_manifest_flags_structure_problems(tmp_path):
    _touch_repo_files(tmp_path)

    bad_version = _base_manifest()
    bad_version["version"] = ""
    assert any("version" in p for p in
               evalset.validate_manifest(bad_version, root=tmp_path)["problems"])

    bad_schema = _base_manifest()
    bad_schema["schema_version"] = 2
    assert any("schema_version" in p for p in
               evalset.validate_manifest(bad_schema, root=tmp_path)["problems"])

    dup = _base_manifest()
    dup["items"].append(dict(dup["items"][0]))
    assert any("重复" in p for p in
               evalset.validate_manifest(dup, root=tmp_path)["problems"])

    unknown_kind = _base_manifest()
    unknown_kind["items"].append({"id": "x", "kind": "video", "status": "pending"})
    assert any("kind" in p for p in
               evalset.validate_manifest(unknown_kind, root=tmp_path)["problems"])

    bad_status = _base_manifest()
    bad_status["items"][0]["status"] = "done"
    assert any("status" in p for p in
               evalset.validate_manifest(bad_status, root=tmp_path)["problems"])

    no_path = _base_manifest()
    no_path["items"][0].pop("path")
    assert any("path" in p for p in
               evalset.validate_manifest(no_path, root=tmp_path)["problems"])

    few_rules = _base_manifest()
    few_rules["items"][0]["min_rules"] = 5
    assert any("min_rules" in p for p in
               evalset.validate_manifest(few_rules, root=tmp_path)["problems"])

    few_samples = _base_manifest()
    few_samples["items"][4]["count"] = 10
    assert any("count" in p for p in
               evalset.validate_manifest(few_samples, root=tmp_path)["problems"])

    bad_threshold = _base_manifest()
    bad_threshold["thresholds"]["extraction_recall"] = 1.5
    assert any("extraction_recall" in p for p in
               evalset.validate_manifest(bad_threshold, root=tmp_path)["problems"])

    missing_threshold = _base_manifest()
    missing_threshold["thresholds"].pop("attribution_accuracy")
    assert any("attribution_accuracy" in p for p in
               evalset.validate_manifest(missing_threshold, root=tmp_path)["problems"])

    unknown_threshold = _base_manifest()
    unknown_threshold["thresholds"]["vibes"] = 0.5
    assert any("vibes" in p for p in
               evalset.validate_manifest(unknown_threshold, root=tmp_path)["problems"])

    missing_kind = _base_manifest()
    missing_kind["items"] = [i for i in missing_kind["items"] if i["kind"] != "openapi"]
    assert any("openapi" in p for p in
               evalset.validate_manifest(missing_kind, root=tmp_path)["problems"])


def test_validate_manifest_missing_files_repo_vs_workspace(tmp_path):
    manifest = _base_manifest()
    manifest["items"][0]["path"] = "docs/missing-prd.txt"  # 仓库内引用
    manifest["items"][3]["path"] = "workspace/knowledge_base/schema.json"  # 业务数据
    result = evalset.validate_manifest(manifest, root=tmp_path)
    assert result["ok"] is False
    assert any("missing-prd.txt" in p for p in result["problems"])
    assert any("schema.json" in w for w in result["warnings"])
    assert not any("schema.json" in p for p in result["problems"])

    strict = evalset.validate_manifest(manifest, root=tmp_path, strict=True)
    assert any("schema.json" in p for p in strict["problems"])


def test_manifest_hash_is_deterministic_and_tracks_content():
    manifest = _base_manifest()
    first = evalset.manifest_hash(manifest)
    assert first == evalset.manifest_hash(json.loads(json.dumps(manifest)))
    manifest["version"] = "0.2.0"
    assert evalset.manifest_hash(manifest) != first


# ── 3. 指标函数 ─────────────────────────────────────────────────────

def test_extraction_metrics():
    out = evalset.extraction_metrics(["R1", "R2", "R3", "R4"], ["R1", "R2", "R5"])
    assert out["recall"] == 0.5
    assert out["precision"] == round(2 / 3, 4)
    assert out["hit"] == 2
    empty_gold = evalset.extraction_metrics([], ["R1"])
    assert empty_gold["recall"] is None
    assert empty_gold["precision"] == 0.0
    no_pred = evalset.extraction_metrics(["R1"], [])
    assert no_pred["recall"] == 0.0
    assert no_pred["precision"] is None


def test_adoption_rate_accepts_bool_and_text():
    out = evalset.adoption_rate([True, False, "adopted", "rejected", "accepted", "采纳"])
    assert out["total"] == 6
    assert out["adopted"] == 4
    assert out["rate"] == round(4 / 6, 4)
    assert evalset.adoption_rate([])["rate"] is None


def test_oracle_candidate_metrics():
    rows = [
        {"compiled": True, "adopted": True, "hallucinated": False},
        {"compiled": True, "adopted": False, "hallucinated": False},
        {"compiled": False, "adopted": False, "hallucinated": True},
        {"compiled": True, "adopted": True, "hallucinated": False},
    ]
    out = evalset.oracle_candidate_metrics(rows)
    assert out["total"] == 4
    assert out["compile_rate"] == 0.75
    assert out["adoption_rate"] == 0.5
    assert out["hallucination_rate"] == 0.25


def test_question_validity_executable_rate_and_attribution_accuracy():
    q = evalset.question_validity([True, True, False, "valid", "有效", "无效"])
    assert q["total"] == 6 and q["valid"] == 4
    assert q["valid_ratio"] == round(4 / 6, 4)

    b = evalset.executable_rate([{"executable": True}, {"executable": False}, {"executable": True}])
    assert b["total"] == 3 and b["executable"] == 2
    assert b["executable_rate"] == round(2 / 3, 4)

    a = evalset.attribution_accuracy([
        {"expected": "product_bug", "predicted": "product_bug"},
        {"expected": "environment", "predicted": "environment"},
        {"expected": "environment", "predicted": "product_bug"},
        {"expected": "locator_or_modeling", "predicted": "locator_or_modeling"},
    ])
    assert a["total"] == 4 and a["correct"] == 3
    assert a["accuracy"] == 0.75


# ── 4. 门禁判定 ─────────────────────────────────────────────────────

def _good_observations() -> dict:
    return {
        "extraction_recall": 0.92,
        "extraction_precision": 0.91,
        "intent_adoption_rate": 0.75,
        "oracle_compile_rate": 0.85,
        "oracle_adoption_rate": 0.72,
        "oracle_hallucination_rate": 0.0,
        "question_valid_ratio": 0.71,
        "boundary_executable_rate": 0.70,
        "attribution_accuracy": 0.86,
    }


def test_evaluate_all_gates_pass():
    manifest = _base_manifest()
    result = evalset.evaluate(manifest, _good_observations())
    assert result["passed"] is True
    assert result["failed"] == []
    assert result["missing"] == []
    assert result["gates"]["boundary_executable_rate"]["passed"] is True  # 恰好等于门槛
    assert len(result["manifest_hash"]) == 64


def test_evaluate_flags_below_threshold_and_hallucination_upper_bound():
    manifest = _base_manifest()
    obs = _good_observations()
    obs["extraction_recall"] = 0.89
    obs["oracle_hallucination_rate"] = 0.01  # 幻觉率必须为 0
    result = evalset.evaluate(manifest, obs)
    assert result["passed"] is False
    assert set(result["failed"]) == {"extraction_recall", "oracle_hallucination_rate"}
    assert result["gates"]["oracle_hallucination_rate"]["passed"] is False


def test_evaluate_missing_metrics():
    manifest = _base_manifest()
    obs = _good_observations()
    obs.pop("attribution_accuracy")
    strict = evalset.evaluate(manifest, obs)
    assert strict["passed"] is False
    assert strict["missing"] == ["attribution_accuracy"]
    assert strict["gates"]["attribution_accuracy"]["status"] == "missing"

    partial = evalset.evaluate(manifest, obs, require_all=False)
    assert partial["passed"] is True
    assert partial["missing"] == ["attribution_accuracy"]


# ── 5. 历史失败样本抽取 ─────────────────────────────────────────────

def _write_summary(path: Path, run_id: str, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"run_id": run_id, "cases": rows}, ensure_ascii=False),
                    encoding="utf-8")


def _fail_row(case_id: str, verdict: str = "FAIL", reason: str = "字段不一致") -> dict:
    return {"case_id": case_id, "title": f"用例 {case_id}", "verdict": verdict,
            "status": verdict, "reason": reason}


def test_scan_failure_samples_is_deterministic_deduped_and_limited(tmp_path):
    ws = tmp_path / "workspace"
    _write_summary(ws / "reports" / "run-a" / "summary.json", "run-a", [
        _fail_row("TC-1"), _fail_row("TC-2", "ENV_ERROR", "连接超时"),
        {"case_id": "TC-PASS", "verdict": "PASS", "reason": ""},
    ])
    _write_summary(ws / "reports" / "run-b" / "summary.json", "run-b", [
        _fail_row("TC-1"),  # 与 run-a 重复(case_id, verdict, reason 相同)
        _fail_row("TC-3", "BLOCKED", "缺前置"),
    ])
    (ws / "reports" / "run-c").mkdir(parents=True)
    (ws / "reports" / "run-c" / "summary.json").write_text("{broken", encoding="utf-8")

    rows = evalset.scan_failure_samples(ws, limit=50)
    assert [(r["run_id"], r["case_id"]) for r in rows] == [
        ("run-a", "TC-1"), ("run-a", "TC-2"), ("run-b", "TC-3")]
    assert all(r["verdict"] != "PASS" for r in rows)
    assert all(r["expected_bucket"] == "" for r in rows)  # 待人工标注
    assert rows == evalset.scan_failure_samples(ws, limit=50)  # 确定性

    limited = evalset.scan_failure_samples(ws, limit=2)
    assert [(r["run_id"], r["case_id"]) for r in limited] == [("run-a", "TC-1"), ("run-a", "TC-2")]


def test_scan_failure_samples_accepts_results_key_and_writes_jsonl(tmp_path):
    ws = tmp_path / "workspace"
    path = ws / "reports" / "r1" / "summary.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"run_id": "r1", "results": [_fail_row("TC-9", "INCONCLUSIVE")]},
                               ensure_ascii=False), encoding="utf-8")
    rows = evalset.scan_failure_samples(ws, limit=50)
    assert len(rows) == 1 and rows[0]["case_id"] == "TC-9"

    out = tmp_path / "samples.jsonl"
    assert evalset.write_failure_samples(rows, out) == out
    lines = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines() if line]
    assert lines == rows


# ── 6. scripts/evalset.py + CLI ──────────────────────────────────────

def test_evalset_script_validate_and_json(tmp_path, capsys):
    from scripts import evalset as evalset_script

    code = evalset_script.main(["validate", "--manifest", str(MANIFEST),
                                "--workspace", str(REPO_ROOT / "workspace"), "--json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["version"]

    assert evalset_script.main(["validate", "--manifest", str(tmp_path / "missing.yaml")]) == 2

    bad = tmp_path / "bad.yaml"
    bad.write_text("schema_version: 9\nversion: ''\nitems: []\n", encoding="utf-8")
    assert evalset_script.main(["validate", "--manifest", str(bad)]) == 2


def test_evalset_script_require_ready(tmp_path):
    from scripts import evalset as evalset_script

    manifest = _base_manifest()
    _touch_repo_files(tmp_path)
    import yaml
    (tmp_path / "evalset").mkdir()
    path = tmp_path / "evalset" / "manifest.yaml"
    path.write_text(yaml.safe_dump(manifest, allow_unicode=True), encoding="utf-8")
    # 有 pending 项:结构合法但不完整
    assert evalset_script.main(["validate", "--manifest", str(path)]) == 0
    assert evalset_script.main(["validate", "--manifest", str(path), "--require-ready"]) == 2


def test_evalset_script_samples(tmp_path, capsys):
    from scripts import evalset as evalset_script

    ws = tmp_path / "workspace"
    _write_summary(ws / "reports" / "r1" / "summary.json", "r1",
                   [_fail_row(f"TC-{i}") for i in range(60)])
    out = tmp_path / "samples.jsonl"
    code = evalset_script.main(["samples", "--workspace", str(ws), "--out", str(out),
                                "--limit", "50", "--json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["count"] == 50
    assert payload["out"] == str(out)
    lines = out.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 50


def test_evalset_script_score(tmp_path, capsys):
    from scripts import evalset as evalset_script

    manifest = _base_manifest()
    _touch_repo_files(tmp_path)
    import yaml
    (tmp_path / "evalset").mkdir()
    path = tmp_path / "evalset" / "manifest.yaml"
    path.write_text(yaml.safe_dump(manifest, allow_unicode=True), encoding="utf-8")
    obs = tmp_path / "obs.json"
    obs.write_text(json.dumps(_good_observations()), encoding="utf-8")

    code = evalset_script.main(["score", "--manifest", str(path), "--observations", str(obs),
                                "--json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["passed"] is True

    bad = _good_observations()
    bad["attribution_accuracy"] = 0.5
    obs.write_text(json.dumps(bad), encoding="utf-8")
    assert evalset_script.main(["score", "--manifest", str(path),
                                "--observations", str(obs)]) == 2
    assert evalset_script.main(["score", "--manifest", str(path),
                                "--observations", str(tmp_path / "nope.json")]) == 2


def test_cli_evalset_forwards_arguments(monkeypatch):
    import crosscheck_app.cli as cli

    parser = cli.build_parser()
    action = next(a for a in parser._actions if a.dest == "command")
    assert "evalset" in action.choices

    captured = {}

    def fake_run(name, arguments):
        captured["script"] = name
        captured["arguments"] = list(arguments)
        return 0

    monkeypatch.setattr(cli, "_run", fake_run)
    assert cli.dispatch(parser.parse_args([
        "evalset", "validate", "--manifest", "evalset/manifest.yaml",
        "--workspace", "workspace", "--require-ready", "--json"])) == 0
    assert captured["script"] == "scripts/evalset.py"
    args = captured["arguments"]
    assert args[0] == "validate"
    assert args[args.index("--manifest") + 1] == "evalset/manifest.yaml"
    assert args[args.index("--workspace") + 1] == "workspace"
    assert "--require-ready" in args and "--json" in args

    captured.clear()
    assert cli.dispatch(parser.parse_args([
        "evalset", "score", "--observations", "obs.json", "--allow-partial"])) == 0
    args = captured["arguments"]
    assert args[0] == "score"
    assert args[args.index("--observations") + 1] == "obs.json"
    assert "--allow-partial" in args
