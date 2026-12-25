"""R8 契约测试:弱 oracle 严格化(validation_message / url_contains)+ 未知文案自动闭合(词表学习)。

锁定的框架契约:
1. casegen / oracle_kinds 产出的 ``validation_message`` 与 ``url_contains`` 算子必须是
   ``equals``(严格算子):用例进入 executable、不再报 NO_JUDGEABLE_ORACLE、台账 status=strict、
   plan oracle 的 gating=True、运行时 verifier 不再按 kind 降级成弱断言。
2. 两个 kind 的评估语义同步严格化(不假通过):
   - ``validation_message``:只认"整段文本节点/消息容器归一文本 == 期望文案",子串不再通过;
     空期望 → INCONCLUSIVE(None)。
   - ``url_contains``:路径按段边界严格比较(可带后续段),查询参数 key 必须存在、非空值必须相等;
     仅子串出现(路径前缀/无关查询串里)不算命中;空期望 → None。
3. ``页面显示 A、B`` 存在性列表里的未登记 token:没有证据时仍 fail-closed
   (restricted 断言 + RESTRICTED_ORACLE + open_questions);有真实渲染证据(整段文本节点
   归一后与 token 严格相等)时,词表学习登记 token → 重新生成后变成非受限严格 visibility,
   RESTRICTED_ORACLE / open_questions / PARTIAL_LINE_COVERAGE 全部闭合。
4. 词表来源只认显式证据:profile 的 ``known_texts`` / 内联 ``vocabulary`` /
   ``vocabulary_files`` 词表文件;学习只做整节点严格相等,不做子串猜测;
   ``scripts/learn_vocabulary.py`` 可离线从历史 run 的 after.html 学习;
   ``scripts/generate_and_run.py`` 执行后自动用本次 run 的证据学习并写入 profile 声明的词表文件。
"""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import vocabulary  # noqa: E402
from core.case_execution import oracles_to_plan_oracles  # noqa: E402
from core.case_source import RawCase  # noqa: E402
from core.case_v2 import STRICT_OPERATORS  # noqa: E402
from core.casegen import PageProfile, generate_case  # noqa: E402
from core.expectation_ledger import build_expectation_ledger  # noqa: E402
from core.ui_agent.verifier import WEAK_UI_KINDS, mark_gating  # noqa: E402
from core.ui_exec import evaluate_oracle, url_matches  # noqa: E402

PROFILE_DATA = {
    "site": "unit-r8",
    "base_url": "https://x.test",
    "path_aliases": {"/cost/baseline": "/purchase/cost/baseline"},
    "routes": [{"module_regex": "列表页", "page": "list",
                "url": "/purchase/cost/baseline?tab=waiting"}],
    "tabs": ["待测算", "已完成", "手工测算", "全部"],
    "columns": ["成本测算编号", "状态", "报价模版", "操作"],
    "known_texts": ["申请信息", "采购品类", "保存", "提交", "查询", "重置", "确定", "取消"],
    "row_actions": ["查看", "编辑", "转办", "删除", "复制", "无需测算"],
    "controls": {
        "common": ["确定", "取消", "返回", "查询", "重置"],
        "list": ["新建", "复制", "查看", "编辑", "转办", "删除", "无需测算", "搜索", "下一页"],
    },
    "fixtures": {},
}


def _write_profile(tmp_path: Path, extra: dict | None = None) -> Path:
    data = dict(PROFILE_DATA)
    data.update(extra or {})
    path = tmp_path / "page.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return path


def _profile(tmp_path: Path, extra: dict | None = None) -> PageProfile:
    return PageProfile.load(_write_profile(tmp_path, extra))


def _gen(profile: PageProfile, expected: str, *, name: str = "TC-R8"):
    return generate_case(RawCase(name=name, module="列表页", steps_text="1. 打开列表页",
                                 expected_text=expected), profile)


def _oracles(gen, kind: str) -> list[dict]:
    return [o for o in gen.case["oracles"] if o.get("kind") == kind]


def _codes(gen) -> set[str]:
    return {issue.code for issue in gen.issues}


@contextlib.contextmanager
def _page(html: str):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.set_content(
                f"<!doctype html><html><head><meta charset=utf-8></head><body>{html}</body></html>")
            yield page
        finally:
            browser.close()


def _passes(page, oracle: dict):
    return evaluate_oracle(page, oracle)["passed"]


# ── 1. 编译层:两个 kind 都是严格算子 ─────────────────────────────────


def test_validation_message_compiles_to_strict_equals(tmp_path):
    gen = _gen(_profile(tmp_path), "页面提示「请先选择数据」")
    messages = _oracles(gen, "validation_message")
    assert len(messages) == 1
    assert messages[0]["operator"] == "equals"
    assert messages[0]["operator"] in STRICT_OPERATORS
    assert messages[0]["exec"]["value"] == "请先选择数据"
    assert gen.status == "executable", [issue.code for issue in gen.issues]
    assert "NO_JUDGEABLE_ORACLE" not in _codes(gen)
    assert gen.case["open_questions"] == []


def test_url_contains_compiles_to_strict_equals_with_path_alias(tmp_path):
    gen = _gen(_profile(tmp_path), "地址包含 /cost/baseline/create?code=")
    urls = _oracles(gen, "url_contains")
    assert len(urls) == 1
    assert urls[0]["exec"]["value"] == "/purchase/cost/baseline/create?code="
    assert urls[0]["operator"] == "equals"
    assert urls[0]["operator"] in STRICT_OPERATORS
    assert gen.status == "executable", [issue.code for issue in gen.issues]
    assert "NO_JUDGEABLE_ORACLE" not in _codes(gen)
    assert gen.case["open_questions"] == []


def test_url_redirect_line_also_compiles_strict(tmp_path):
    gen = _gen(_profile(tmp_path), "提交后跳转到 /cost/baseline/detail")
    urls = _oracles(gen, "url_contains")
    assert len(urls) == 1
    assert urls[0]["operator"] == "equals"
    assert urls[0]["exec"]["value"] == "/purchase/cost/baseline/detail"


def test_strict_oracles_are_gating_and_ledger_strict(tmp_path):
    expected = "1. 页面提示「请先选择数据」\n2. 地址包含 /cost/baseline/create?code="
    gen = _gen(_profile(tmp_path), expected)
    assert gen.status == "executable", [issue.code for issue in gen.issues]

    ledger = build_expectation_ledger(gen.case)
    rows = {row["line"]: row for row in ledger["rows"]}
    assert rows["页面提示「请先选择数据」"]["status"] == "strict"
    assert rows["地址包含 /cost/baseline/create?code="]["status"] == "strict"
    assert ledger["strict_covered"] == 2 and ledger["judgeable"] == 2
    assert ledger["capability_demand"] == []

    plan_rows = oracles_to_plan_oracles(gen.case["oracles"])
    assert plan_rows and all(row["gating"] is True for row in plan_rows)
    # verifier 不能再按 kind 把严格断言降级成非门禁;没有显式 gating 的旧行也一样。
    assert "validation_message" not in WEAK_UI_KINDS
    assert "url_contains" not in WEAK_UI_KINDS
    legacy = mark_gating([{"kind": "validation_message", "passed": True},
                          {"kind": "url_contains", "passed": True}])
    assert all(row["gating"] is True for row in legacy)


# ── 2. 评估层:严格语义,不假通过 ───────────────────────────────────


def test_validation_message_requires_exact_text_not_substring():
    with _page("<div class='hi-v5-message'>请先选择数据</div>") as page:
        assert _passes(page, {"kind": "validation_message", "value": "请先选择数据"}) is True
    with _page("<p>请先选择数据</p>") as page:
        assert _passes(page, {"kind": "validation_message", "value": "请先选择数据"}) is True
    # 空白/全半角归一仍放宽(与 visibility 同一套 _norm_text)。
    with _page("<p>请 先选择数据</p>") as page:
        assert _passes(page, {"kind": "validation_message", "value": "请先选择数据"}) is True
    # 子串不再算命中:文案本身不同就不是"提示了这句话"。
    with _page("<p>请先选择数据后再操作</p>") as page:
        assert _passes(page, {"kind": "validation_message", "value": "请先选择数据"}) is False
    with _page("<div class='hi-v5-message'>请先选择数据，请重试</div>") as page:
        assert _passes(page, {"kind": "validation_message", "value": "请先选择数据"}) is False
    with _page("<p>其他内容</p>") as page:
        assert _passes(page, {"kind": "validation_message", "value": "请先选择数据"}) is False
    # 不可见文本不算。
    with _page("<p style='display:none'>请先选择数据</p>") as page:
        assert _passes(page, {"kind": "validation_message", "value": "请先选择数据"}) is False
    # 没有期望文案就没有可判定对象。
    with _page("<p>x</p>") as page:
        assert _passes(page, {"kind": "validation_message", "value": ""}) is None


@pytest.mark.parametrize("actual,expected,ok", [
    # 真机 UI-09 形态:路径 alias 归一后带空值 query key,实际带值 → 通过。
    ("https://migou.test.mioffice.cn/purchase/cost/baseline/create?code=CREQ2026122500010",
     "/purchase/cost/baseline/create?code=", True),
    ("https://migou.test.mioffice.cn/purchase/cost/baseline/create?code=",
     "/purchase/cost/baseline/create?code=", True),
    # query key 缺失 → 不通过。
    ("https://migou.test.mioffice.cn/purchase/cost/baseline/create",
     "/purchase/cost/baseline/create?code=", False),
    # 非空期望值必须严格相等(多一个字符/值不同都不通过)。
    ("https://migou.test.mioffice.cn/purchase/cost/baseline/create?code=CREQ1&tab=x",
     "/purchase/cost/baseline/create?code=CREQ1", True),
    ("https://migou.test.mioffice.cn/purchase/cost/baseline/create?code=CREQ2",
     "/purchase/cost/baseline/create?code=CREQ1", False),
    ("https://migou.test.mioffice.cn/purchase/cost/baseline/create?code=CREQ10",
     "/purchase/cost/baseline/create?code=CREQ1", False),
    # 路径只允许"段边界"后续段(/handling/detail/123 命中 /handling/detail)。
    ("https://migou.test.mioffice.cn/handling/detail/123", "/handling/detail", True),
    ("https://migou.test.mioffice.cn/handling/detail", "/handling/detail", True),
    ("https://migou.test.mioffice.cn/handling/detail/", "/handling/detail", True),
    ("https://migou.test.mioffice.cn/handling/details", "/handling/detail", False),
    ("https://migou.test.mioffice.cn/x/handling/detail", "/handling/detail", False),
    # 路径前缀子串不通过(旧 contains 会误判通过)。
    ("https://migou.test.mioffice.cn/x/purchase/cost/baseline/create?code=",
     "/purchase/cost/baseline/create?code=", False),
    ("https://migou.test.mioffice.cn/purchase/cost/baseline/create2?code=",
     "/purchase/cost/baseline/create?code=", False),
    # 无关查询串里"包含"路径也不算命中。
    ("https://migou.test.mioffice.cn/login?next=/orders", "/orders", False),
    ("https://migou.test.mioffice.cn/orders?page=2", "/orders", True),
    # 绝对 URL 期望:scheme/host 必须一致。
    ("https://x.test/orders", "https://x.test/orders", True),
    ("https://y.test/orders", "https://x.test/orders", False),
    ("http://x.test/orders", "https://x.test/orders", False),
    # 特殊 scheme 前缀(旧 test_url_contains 的 about:)按 scheme 前缀比较。
    ("about:blank", "about:", True),
    ("https://x.test/orders", "about:", False),
])
def test_url_matches_is_strict(actual, expected, ok):
    assert url_matches(actual, expected) is ok


def test_url_contains_evaluator_strict_on_about_blank():
    with _page("<p>x</p>") as page:
        assert _passes(page, {"kind": "url_contains", "value": "about:"}) is True
        assert _passes(page, {"kind": "url_contains", "value": "/orders"}) is False
        assert _passes(page, {"kind": "url_contains", "value": ""}) is None


# ── 3. 未知文案:无证据 fail-closed ──────────────────────────────────


def test_presence_unknown_token_fails_closed_without_evidence(tmp_path):
    profile = _profile(tmp_path)
    gen = _gen(profile, "页面显示 申请信息、成本测算信息")
    vis = _oracles(gen, "visibility")
    assert [(o["exec"]["value"], o["operator"]) for o in vis] == [("申请信息", "equals")]
    assert all(o.get("restricted") for o in vis)
    assert "RESTRICTED_ORACLE" in _codes(gen)
    assert "页面显示 申请信息、成本测算信息" in gen.case["open_questions"]
    assert vocabulary.pending_tokens(["页面显示 申请信息、成本测算信息"],
                                     profile.known_texts()) == ["成本测算信息"]


def test_vocabulary_learning_only_accepts_exact_text_node(tmp_path):
    html = ("<div>请选择报价模板名称</div>"
            "<script>const x = '成本测算信息';</script>"
            "<style>.成本测算信息 { color: red; }</style>")
    evidence = tmp_path / "after.html"
    evidence.write_text(html, encoding="utf-8")
    assert "报价模板名称" not in vocabulary.text_nodes_from_html(html)
    learned = vocabulary.learn_from_evidence(["报价模板名称", "成本测算信息"], [evidence])
    assert learned == {}, "只作为更长文本/脚本/样式的一部分出现 → 不学习,继续 fail-closed"


def test_vocabulary_learning_accepts_exact_text_node(tmp_path):
    evidence = tmp_path / "cases" / "UI-10" / "after.html"
    evidence.parent.mkdir(parents=True)
    evidence.write_text(
        "<html><body><div class='hi-v5-card__title' fmp-c='3'>成本测算信息</div>"
        "<div class='mb-1 text-sm text-gray-600'>报价模板名称</div></body></html>",
        encoding="utf-8")
    learned = vocabulary.learn_from_evidence(
        ["报价模板名称", "成本测算信息", "不存在的文案", "采购品类"], [evidence])
    assert set(learned) == {"报价模板名称", "成本测算信息"}
    assert learned["成本测算信息"][0]["case"] == "UI-10"
    assert learned["成本测算信息"][0]["file"].endswith("after.html")

    vocab_file = tmp_path / "page.vocab.yaml"
    info = vocabulary.update_vocabulary_file(vocab_file, learned)
    assert set(info["added"]) == {"报价模板名称", "成本测算信息"}
    assert info["total"] == 2
    # 幂等:重复学习不重复登记。
    again = vocabulary.update_vocabulary_file(vocab_file, learned)
    assert again["added"] == [] and again["total"] == 2
    stored = yaml.safe_load(vocab_file.read_text(encoding="utf-8"))
    assert set(stored["tokens"]) == {"报价模板名称", "成本测算信息"}
    assert stored["tokens"]["成本测算信息"]["evidence"][0]["case"] == "UI-10"


# ── 4. 已学词表 → 存在性列表自动闭合为严格 visibility ────────────────


def test_vocabulary_file_closes_unknown_presence_tokens(tmp_path):
    vocab_file = tmp_path / "page.vocab.yaml"
    vocabulary.update_vocabulary_file(vocab_file, {
        "报价模板名称": [{"case": "UI-07", "file": "after.html"}],
        "成本测算信息": [{"case": "UI-10", "file": "after.html"}],
    })
    profile = _profile(tmp_path, {"vocabulary_files": ["page.vocab.yaml"]})

    first = _gen(profile, "页面显示 采购品类、报价模板名称")
    vis = _oracles(first, "visibility")
    assert [(o["exec"]["value"], o["operator"]) for o in vis] == [
        ("采购品类", "equals"), ("报价模板名称", "equals")]
    assert all(not o.get("restricted") for o in vis)
    assert "RESTRICTED_ORACLE" not in _codes(first)
    assert first.case["open_questions"] == []
    assert first.status == "executable", [issue.code for issue in first.issues]

    second = _gen(profile, "页面显示 申请信息、成本测算信息\n表格至少 1 行")
    vis = _oracles(second, "visibility")
    assert [(o["exec"]["value"], o["operator"]) for o in vis] == [
        ("申请信息", "equals"), ("成本测算信息", "equals")]
    assert all(not o.get("restricted") for o in vis)
    assert "RESTRICTED_ORACLE" not in _codes(second)
    assert second.case["open_questions"] == []
    assert second.status == "executable", [issue.code for issue in second.issues]
    assert len(_oracles(second, "grid_row_count")) == 1


def test_inline_vocabulary_also_closes_tokens(tmp_path):
    profile = _profile(tmp_path, {"vocabulary": ["成本测算信息"]})
    gen = _gen(profile, "页面显示 申请信息、成本测算信息")
    vis = _oracles(gen, "visibility")
    assert [o["exec"]["value"] for o in vis] == ["申请信息", "成本测算信息"]
    assert all(o["operator"] == "equals" and not o.get("restricted") for o in vis)
    assert "RESTRICTED_ORACLE" not in _codes(gen) and gen.case["open_questions"] == []


def test_missing_or_broken_vocabulary_file_stays_fail_closed(tmp_path):
    (tmp_path / "broken.vocab.yaml").write_text("tokens: [this is: not yaml", encoding="utf-8")
    profile = _profile(tmp_path, {"vocabulary_files": ["missing.vocab.yaml",
                                                        "broken.vocab.yaml"]})
    gen = _gen(profile, "页面显示 申请信息、成本测算信息")
    assert "RESTRICTED_ORACLE" in _codes(gen)
    assert [o["exec"]["value"] for o in _oracles(gen, "visibility")] == ["申请信息"]


def test_dialog_show_clause_closes_when_token_is_known(tmp_path):
    profile = _profile(tmp_path, {"vocabulary": ["选择数据"]})
    gen = _gen(profile, "弹框已打开并显示 选择数据")
    assert len(_oracles(gen, "dialog_open")) == 1
    vis = _oracles(gen, "visibility")
    assert [(o["exec"]["value"], o["operator"]) for o in vis] == [("选择数据", "equals")]
    assert "PARTIAL_LINE_COVERAGE" not in _codes(gen)
    assert gen.case["open_questions"] == []
    assert gen.status == "executable", [issue.code for issue in gen.issues]
    # 未登记时仍保持部分覆盖(fail-closed)。
    plain = _gen(_profile(tmp_path), "弹框已打开并显示 选择数据")
    assert "PARTIAL_LINE_COVERAGE" in _codes(plain)


# ── 5. run 证据 → 学习 → 重新生成:全离线闭环 ─────────────────────────


def _write_evidence(run_dir: Path, case_id: str, body: str) -> Path:
    path = run_dir / "cases" / case_id / "after.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"<!doctype html><html><body>{body}</body></html>", encoding="utf-8")
    return path


def test_learn_from_run_then_regenerate_closes_all_unknown_tokens(tmp_path):
    profile_path = _write_profile(tmp_path, {"vocabulary_files": ["page.vocab.yaml"]})
    profile = PageProfile.load(profile_path)
    run_dir = tmp_path / "run"
    _write_evidence(run_dir, "UI-07",
                    "<div class='hi-v5-modal__title'>选择数据</div>"
                    "<div class='mb-1 text-sm text-gray-600'>报价模板名称</div>")
    _write_evidence(run_dir, "UI-10",
                    "<div class='hi-v5-card__title' fmp-c='3'>成本测算信息</div>")

    lines_by_case = {
        "UI-07": ["弹框已打开并显示 选择数据", "页面显示 采购品类、报价模板名称"],
        "UI-10": ["页面显示 申请信息、成本测算信息", "表格至少 1 行"],
    }
    # 学习前:两行存在性列表都带 RESTRICTED_ORACLE。
    before = {cid: _gen(profile, "\n".join(lines)) for cid, lines in lines_by_case.items()}
    for gen in before.values():
        assert "RESTRICTED_ORACLE" in _codes(gen)

    learned = vocabulary.learn_from_run(lines_by_case, profile.known_texts(), run_dir)
    assert set(learned) == {"选择数据", "报价模板名称", "成本测算信息"}
    info = vocabulary.update_vocabulary_file(tmp_path / "page.vocab.yaml", learned)
    assert set(info["added"]) == {"选择数据", "报价模板名称", "成本测算信息"}

    # 重新加载 profile(新实例)→ 重新生成 → 全部闭合,且断言仍严格 equals。
    reloaded = PageProfile.load(profile_path)
    assert {"选择数据", "报价模板名称", "成本测算信息"} <= reloaded.known_texts()
    ui07 = _gen(reloaded, "\n".join(lines_by_case["UI-07"]))
    assert "RESTRICTED_ORACLE" not in _codes(ui07)
    assert "PARTIAL_LINE_COVERAGE" not in _codes(ui07)
    assert ui07.case["open_questions"] == []
    assert ui07.status == "executable", [issue.code for issue in ui07.issues]
    assert [(o["exec"]["value"], o["operator"]) for o in _oracles(ui07, "visibility")] == [
        ("选择数据", "equals"), ("采购品类", "equals"), ("报价模板名称", "equals")]
    assert all(not o.get("restricted") for o in _oracles(ui07, "visibility"))
    assert len(_oracles(ui07, "dialog_open")) == 1

    ui10 = _gen(reloaded, "\n".join(lines_by_case["UI-10"]))
    assert "RESTRICTED_ORACLE" not in _codes(ui10)
    assert ui10.case["open_questions"] == []
    assert ui10.status == "executable", [issue.code for issue in ui10.issues]
    assert [o["exec"]["value"] for o in _oracles(ui10, "visibility")] == ["申请信息", "成本测算信息"]


def _run_script(script: str, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONPATH"] = str(ROOT)
    return subprocess.run([sys.executable, str(ROOT / script), *map(str, args)],
                          cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8")


def test_learn_vocabulary_cli_offline_from_run_dir(tmp_path):
    profile_path = _write_profile(tmp_path, {"vocabulary_files": ["page.vocab.yaml"]})
    cases = tmp_path / "cases.csv"
    cases.write_text(
        "用例名称,所属模块,步骤描述,预期结果\n"
        '"UI-07 弹框","列表页","1. 点击新建","弹框已打开并显示 选择数据\n页面显示 采购品类、报价模板名称"\n'
        '"UI-10 卡片","列表页","1. 打开列表","页面显示 申请信息、成本测算信息"\n',
        encoding="utf-8-sig")
    run_dir = tmp_path / "run"
    _write_evidence(run_dir, "UI-07",
                    "<div class='hi-v5-modal__title'>选择数据</div>"
                    "<div class='mb-1'>报价模板名称</div>")
    _write_evidence(run_dir, "UI-10", "<div class='hi-v5-card__title'>成本测算信息</div>")

    done = _run_script("scripts/learn_vocabulary.py", "--cases", str(cases),
                       "--profile", str(profile_path), "--run-dir", str(run_dir), "--write")
    assert done.returncode == 0, done.stderr
    payload = json.loads(done.stdout)
    assert set(payload["learned"]) == {"选择数据", "报价模板名称", "成本测算信息"}
    assert set(payload["added"]) == {"选择数据", "报价模板名称", "成本测算信息"}
    assert Path(payload["vocabulary_file"]) == tmp_path / "page.vocab.yaml"
    # 写入后重新生成:UI-07 / UI-10 全部闭合。
    profile = PageProfile.load(profile_path)
    ui07 = _gen(profile, "弹框已打开并显示 选择数据\n页面显示 采购品类、报价模板名称")
    assert "RESTRICTED_ORACLE" not in _codes(ui07)
    assert "PARTIAL_LINE_COVERAGE" not in _codes(ui07)
    assert ui07.case["open_questions"] == []


def test_generate_and_run_learns_vocabulary_and_next_run_closes(tmp_path):
    from scripts import generate_and_run

    profile_path = _write_profile(tmp_path, {"vocabulary_files": ["page.vocab.yaml"]})
    cases = tmp_path / "cases.csv"
    cases.write_text(
        "用例名称,所属模块,步骤描述,预期结果\n"
        '"TC-L-01 报价模板","列表页","1. 打开列表","页面显示 采购品类、报价模板名称\n表格至少 1 行"\n',
        encoding="utf-8-sig")
    workspace = tmp_path / "ws"
    out1, out2 = tmp_path / "out1", tmp_path / "out2"

    def fake_runner(ns):
        report_dir = Path(ns.workspace) / "reports" / "case-runs" / ns.run_id
        _write_evidence(report_dir, "TC-L-01",
                        "<div class='mb-1 text-sm text-gray-600'>报价模板名称</div>")
        (report_dir / "summary.json").write_text(json.dumps({
            "run_id": ns.run_id, "status": "PASSED", "total": 1, "pass": 1, "fail": 0,
            "cases": [],
        }, ensure_ascii=False), encoding="utf-8")
        return {"verdict": "PASS", "report_dir": str(report_dir), "execution_status": "PASSED"}

    args = SimpleNamespace(
        url="https://x.test", cases=str(cases), profile=str(profile_path),
        workspace=str(workspace), source=[], out=str(out1), run_id="r8-1", only=None,
        allow_write=False, read_only=True, min_strict_ratio=None, repeat=None, headed=False)
    payload = generate_and_run.run(args, runner=fake_runner)
    # 第一次:生成期仍是 RESTRICTED_ORACLE;执行后从本次 run 的证据学习并写入词表文件。
    assert payload["generation"]["by_issue"].get("RESTRICTED_ORACLE") == 1
    assert payload["vocabulary"]["learned"] == ["报价模板名称"]
    assert payload["vocabulary"]["added"] == ["报价模板名称"]
    assert Path(payload["vocabulary"]["file"]) == tmp_path / "page.vocab.yaml"
    assert Path(payload["vocabulary"]["file"]).is_file()
    first_case = yaml.safe_load((out1 / "cases" / "TC-L-01.yaml").read_text(encoding="utf-8"))
    assert any(issue["code"] == "RESTRICTED_ORACLE" for issue in first_case["issues"])

    # 第二次:同一 profile(词表已更新)→ 重新生成即闭合。
    args2 = SimpleNamespace(**{**vars(args), "out": str(out2), "run_id": "r8-2"})
    payload2 = generate_and_run.run(args2, runner=fake_runner)
    assert payload2["generation"]["by_issue"].get("RESTRICTED_ORACLE") is None
    second_case = yaml.safe_load((out2 / "cases" / "TC-L-01.yaml").read_text(encoding="utf-8"))
    vis = [o for o in second_case["oracles"] if o.get("kind") == "visibility"]
    assert [(o["exec"]["value"], o["operator"]) for o in vis] == [
        ("采购品类", "equals"), ("报价模板名称", "equals")]
    assert all(not o.get("restricted") for o in vis)
    assert second_case["open_questions"] == []
    assert second_case["generator"]["status"] == "executable"
