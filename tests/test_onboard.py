"""接入编排器 验证(离线、零业务):注入假探测/登录/爬页/契约,验登录方式探测、
扫描装配、缺口对比(空 workspace vs 已配 workspace)、单路挂掉不崩。
跑:python tests/test_onboard.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.workspace import set_workspace  # noqa: E402
from core.onboard import detect_login_method, inspect_workspace, scan_all  # noqa: E402

URL = "https://shop.test.example.cn/home"


def _fakes(**over):
    f = {
        "detect_fn": lambda u: ("https://shop.test.example.cn/login", ["ant-form-item", "ant-btn"]),
        "login_probe_fn": lambda u: {"input_fields": [{"type": "text", "name": "u"},
                                                       {"type": "password", "name": "p"}],
                                     "page_tokens": [], "redirected_offsite": False},
        "sitemap_fn": lambda root, sess: {"pages": [{"title": "t", "url": "u",
                                                     "apis": [{"method": "GET", "path": "/x"}]}]},
        "db_factory": lambda name: None,
        "contracts_fn": lambda path, ctx: [{"http": "POST", "path": "/a/b", "request_dto": "XReq"}],
    }
    f.update(over)
    return f


def _slots(gaps):
    return {g["slot"] for g in gaps}


def test_login_method():
    # 账密框 → credential
    r = detect_login_method([{"type": "text", "name": "u"}, {"type": "password", "name": "p"}])
    assert r["method"] == "credential" and "password-field" in r["signals"], r
    # SSO 标记 → manual
    r = detect_login_method([{"type": "text"}], page_tokens=["通过 SSO 登录"])
    assert r["method"] == "manual" and "sso" in r["signals"], r
    # 跳外站 → manual
    assert detect_login_method([], redirected_offsite=True)["method"] == "manual"
    # 啥都不认 → manual 兜底(低置信)
    r = detect_login_method([])
    assert r["method"] == "manual" and r["confidence"] < 0.5, r
    # 代登框 → act_as 候选
    r = detect_login_method([{"type": "text", "name": "actas_user"},
                             {"type": "password", "name": "p"}])
    assert r["act_as_candidate"] is True, r
    print("    ✓ 登录方式探测:账密→credential / SSO·跳外站→manual / 兜底manual / 代登→act_as")


def test_scan_empty_workspace():
    set_workspace(tempfile.mkdtemp())
    rep = scan_all(URL, site="shop", code_path="/fake/src", db_name="shop_db",
                   write=False, **_fakes())
    k = rep["known"]
    assert k["login"]["method"] == "credential", k["login"]
    assert len(k["pages"]) == 1 and k["api_count"] == 1, k
    assert len(k["contracts"]) == 1, k
    gaps = _slots(rep["gaps"])
    # 扫到的两样(页面、契约)不再问;没配的该问
    assert "page_catalog" not in gaps and "api_contracts" not in gaps, gaps
    assert {"login_method", "credentials", "db_conn", "case_source"} <= gaps, gaps
    print(f"    ✓ 空workspace:扫到页面/契约不问,缺口={sorted(gaps)}")


def test_scan_populated_workspace():
    ws = Path(tempfile.mkdtemp())
    set_workspace(str(ws))
    (ws / "config").mkdir(parents=True)
    (ws / "profiles").mkdir(parents=True)
    (ws / "accounts").mkdir(parents=True)
    (ws / "cases").mkdir(parents=True)
    kb = ws / "knowledge_base"
    for sub in ("schema_map", "contracts", "sitemap", "query_mapping"):
        (kb / sub).mkdir(parents=True)
    (ws / "profiles" / "shop.yaml").write_text(
        "site: shop\nbase_url: https://shop.test.example.cn\nlogin:\n  mode: manual\n",
        encoding="utf-8")
    (ws / "accounts" / "shop.yaml").write_text("roles: {}\n", encoding="utf-8")
    (ws / "config" / "db.yaml").write_text(
        "databases:\n  shop_db:\n    host: 10.0.0.1\n    port: 3306\n    user: ro\n"
        "    password: x\n    database: shop\ndefault_readonly: shop_db\n", encoding="utf-8")
    (kb / "schema_map" / "shop.json").write_text("{}", encoding="utf-8")
    (kb / "contracts" / "shop.json").write_text("{}", encoding="utf-8")
    (kb / "sitemap" / "shop.json").write_text(
        '{"root": "https://shop.test.example.cn", "pages": [{"url": "https://shop.test.example.cn/list"}]}',
        encoding="utf-8")
    (kb / "business_rules.json").write_text("{}", encoding="utf-8")
    (ws / "cases" / "x.xlsx").write_text("stub", encoding="utf-8")

    have = inspect_workspace("shop", "shop_db")
    assert have["profile"] and have["login_mode"] == "manual" and have["db_conn"], have
    # have 全齐,即便扫不到任何东西也不该再问
    rep = scan_all(URL, site="shop", db_name="shop_db", write=False,
                   **_fakes(sitemap_fn=lambda r, s: {"pages": []},
                            contracts_fn=lambda p, c: []))
    assert rep["gaps"] == [], rep["gaps"]
    print("    ✓ 已配workspace:认得出配齐,零重复追问")


def test_login_redirect_sitemap_is_not_a_page_catalog():
    """登录态失效时爬到的只有外站登录页:不算已配目录,扫描结果也不收这类页面,并给出原因。"""
    from core.sitemap import same_site_pages
    ws = Path(tempfile.mkdtemp())
    set_workspace(str(ws))
    (ws / "knowledge_base" / "sitemap").mkdir(parents=True)
    (ws / "knowledge_base" / "sitemap" / "shop.json").write_text(
        '{"root": "https://shop.test.example.cn", "pages": [{"url": "https://sso.example.cn/login"}]}',
        encoding="utf-8")
    assert inspect_workspace("shop")["sitemap"] is False
    assert same_site_pages({"root": "https://a.example", "pages": [
        {"url": "https://a.example/x"}, {"url": "https://sso.example/login"}, {"url": "#/y"}]}) == [
        {"url": "https://a.example/x"}, {"url": "#/y"}]
    rep = scan_all(URL, site="shop", write=False, **_fakes(sitemap_fn=lambda r, s: {
        "root": r, "status": "AUTH_REQUIRED", "landed": "https://sso.example.cn/login", "pages": []}))
    assert rep["known"]["pages"] == []
    assert "page_catalog" in _slots(rep["gaps"])
    assert "登录态无效" in rep["known"]["scan_errors"]["sitemap"]


def test_auth_required_sitemap_relogins_once_then_rescans():
    """登录态失效 -> 自动续登一次 -> 用新会话重爬;续登不了则保留"登录态无效"缺口。"""
    ws = Path(tempfile.mkdtemp())
    set_workspace(str(ws))
    seen = []

    def sitemap(root, sess):
        seen.append(sess)
        if sess != "fresh.json":
            return {"root": root, "status": "AUTH_REQUIRED", "landed": "https://sso.example.cn/login", "pages": []}
        return {"root": root, "status": "OK", "pages": [{"url": root + "/list", "apis": []}]}

    rep = scan_all(URL, site="shop", session_file="old.json", write=False,
                   **_fakes(sitemap_fn=sitemap, relogin_fn=lambda site, sess: "fresh.json"))
    assert seen == ["old.json", "fresh.json"]
    assert len(rep["known"]["pages"]) == 1 and "sitemap" not in rep["known"]["scan_errors"]
    assert "page_catalog" not in _slots(rep["gaps"])
    seen.clear()
    rep = scan_all(URL, site="shop", session_file="old.json", write=False,
                   **_fakes(sitemap_fn=sitemap, relogin_fn=lambda site, sess: None))
    assert seen == ["old.json"]
    assert "登录态无效" in rep["known"]["scan_errors"]["sitemap"]
    # 落地被跳到外站登录页时,爬取起点仍是被测站点而不是登录页
    roots = []
    scan_all(URL, site="shop", write=False, **_fakes(
        detect_fn=lambda u: ("https://sso.example.cn/login", []),
        sitemap_fn=lambda root, sess: roots.append(root) or {"root": root, "pages": []}))
    assert roots == ["https://shop.test.example.cn"]
    from core.login import missing_credential_keys
    steps = [{"fill": {"selector": "#u", "value_from": "username"}},
             {"fill": {"selector": "#p", "value_from": "password"}}, {"click": {"selector": "b"}}]
    assert missing_credential_keys(steps, {"username": "u"}) == ["password"]
    assert missing_credential_keys(steps, {"username": "u", "password": "p"}) == []
    # 默认续登:无 profile / 无凭据时不登录,返回 None
    from core.onboard import _default_relogin
    assert _default_relogin("shop", None) is None


def test_scan_stage_failure_no_crash():
    set_workspace(tempfile.mkdtemp())

    def boom(u):
        raise RuntimeError("探测挂了")
    rep = scan_all(URL, site="shop", write=False, **_fakes(detect_fn=boom))
    assert "detect" in rep["known"]["scan_errors"], rep["known"]["scan_errors"]
    assert rep["known"]["base_url"] == "https://shop.test.example.cn", rep["known"]
    print("    ✓ 单路挂掉记成 scan_error、不崩,其余照常")


def test_scan_db_introspect_sqlite():
    set_workspace(tempfile.mkdtemp())
    dbf = Path(tempfile.mkdtemp()) / "t.db"
    from db.client import DbClient
    c = DbClient(dsn_readonly=f"sqlite:///{dbf}")
    c._ro.connect().close()
    with c._ro.begin() as conn:
        from sqlalchemy import text
        conn.execute(text("CREATE TABLE widget (id INTEGER PRIMARY KEY, stage TEXT)"))
        conn.execute(text("INSERT INTO widget (stage) VALUES ('OPEN'),('DONE')"))
    rep = scan_all(URL, site="shop", db_name="shop_db", write=False,
                   **_fakes(db_factory=lambda name: c))
    assert "widget" in rep["known"]["tables"], rep["known"]["tables"]
    assert "db_conn" not in _slots(rep["gaps"]) or rep["have"]["db_conn"] is False
    print("    ✓ 真sqlite自省:扫出表,db 不再记成连不上")


def test_write_report():
    ws = tempfile.mkdtemp()
    set_workspace(ws)
    rep = scan_all(URL, site="shop", write=True, **_fakes())
    p = Path(rep["report_path"])
    assert p.exists() and json.loads(p.read_text(encoding="utf-8"))["site"] == "shop"
    print(f"    ✓ gap_report 落盘可读回:{p.name}")


def test_probe_wired():
    set_workspace(tempfile.mkdtemp())
    seen = {}

    def fake_probe(eps, *, base_url, session_file):
        seen['eps'] = eps
        seen['base_url'] = base_url
        return [{'endpoint': e['url'], 'method': e['method'], 'http_status': 200 if e['url'] == '/x' else 401,
                 'reachable': e['url'] == '/x', 'error': None} for e in eps]
    rep = scan_all(URL, site='shop', write=False, **_fakes(probe_fn=fake_probe))
    pr = rep['known']['probe']
    assert pr['reachable'] == ['/x'], pr
    assert pr['host'] == 'https://shop.test.example.cn', pr
    assert seen['eps'] == [{'method': 'GET', 'url': '/x'}], seen
    # 没有登录态也没注入探测函数 -> 不探测,不臆断可达
    rep2 = scan_all(URL, site='shop', write=False, **_fakes())
    assert rep2['known']['probe']['rows'] == [] and rep2['known']['probe']['reachable'] == [], rep2['known']['probe']
    # 探测挂了 -> 记成 scan_error,其余照常
    def boom(eps, *, base_url, session_file):
        raise RuntimeError('probe down')
    rep3 = scan_all(URL, site='shop', write=False, **_fakes(probe_fn=boom))
    assert 'probe' in rep3['known']['scan_errors'] and rep3['known']['probe']['rows'] == [], rep3['known']
    print('    ✓ 探测接入 scan_all:证据进 known.probe / 无登录态不探测 / 探测挂掉不崩')


def main():
    print("接入编排器 验证:\n")
    test_login_method()
    test_scan_empty_workspace()
    test_scan_populated_workspace()
    test_scan_stage_failure_no_crash()
    test_scan_db_introspect_sqlite()
    test_write_report()
    print("\n全部通过 ✅  —— 扫一遍→对比已配→只问缺口,离线可测、零业务")


if __name__ == "__main__":
    main()



def test_page_structure_reads_table_headers_and_form_fields(tmp_path):
    from core.sitemap import page_structure
    html = tmp_path / "p.html"
    html.write_text(
        '<div class="form-item"><label>*申请日期</label><input type="date"></div>'
        '<div class="form-item"><label>备注</label><textarea></textarea></div>'
        '<div class="x-table"><table><thead><tr><th>单据编号</th><th>金额</th></tr></thead>'
        '<tbody><tr><td>R1</td><td>3</td></tr></tbody></table></div>'
        '<table><thead><tr><th> </th></tr></thead></table>', encoding="utf-8")
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto(html.as_uri())
        result = page_structure(page)
        browser.close()
    assert result["tables"] == [["单据编号", "金额"]]
    assert result["fields"] == [{"label": "申请日期", "control": "date", "required": True},
                                {"label": "备注", "control": "textarea", "required": False}]


def test_discover_records_structure_per_crawled_page(tmp_path):
    from core.sitemap import discover
    (tmp_path / "list.html").write_text(
        '<title>L</title><table><thead><tr><th>单据编号</th></tr></thead><tbody></tbody></table>', encoding="utf-8")
    root = tmp_path / "index.html"
    root.write_text('<a href="list.html">列表</a>', encoding="utf-8")
    catalog = discover(root.as_uri(), wait_ms=50)
    assert catalog["status"] == "OK"
    assert catalog["pages"][0]["structure"]["tables"] == [["单据编号"]]
