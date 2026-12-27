"""通用页面事实 → PageProfile 草稿(只读探测,零业务)。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from core.casegen import PageProfile
from core.discovery import profile_probe


def _facts() -> dict:
    return {
        "title": "列表",
        "url": "https://example.test/app/list?tab=all",
        "tabs": ["全部", "待处理", "已完成"],
        "tables": [
            {"wrapper": "ant-picker-dropdown calendar", "headers": ["一", "二"],
             "row0": ["1", "2"], "rows": 1},
            {"wrapper": "hi-v5-table table-body", "headers": ["", "编号", "名称", "状态", "操作"],
             "row0": ["", "A001", "示例", "待处理", "查看 编辑"], "rows": 5},
        ],
        "buttons": ["查询", "重置", "新建", "导出", "确定", "取消", "查询"],
        "links": [{"text": "查看", "href": "/app/list/1"}],
        "row_actions": ["查看", "编辑", "删除"],
        "pagination": ["共 12 条", "上一页", "下一页"],
        "body_text": ["编号", "名称", "状态", "操作", "共 12 条"],
        "api_calls": [{"method": "POST", "path": "/demand/api/list", "status": 200}],
    }


def test_build_profile_draft_from_facts():
    draft = profile_probe.build_profile_draft(
        _facts(), site="demo-site", base_url="https://example.test/")
    assert draft["draft"] is True
    assert draft["site"] == "demo-site"
    assert draft["base_url"] == "https://example.test"
    assert draft["draft_notes"] and all(isinstance(n, str) and n for n in draft["draft_notes"])

    # 数据表(非日历噪音表)的表头 → columns(空表头跳过)
    assert draft["columns"] == ["编号", "名称", "状态", "操作"]
    assert draft["tabs"] == ["全部", "待处理", "已完成"]

    # 通用控件进 common,其余进 list;edit 留空待人工补
    assert draft["controls"]["common"] == ["查询", "重置", "确定", "取消"]
    assert draft["controls"]["list"] == ["新建", "导出"]
    assert draft["controls"]["edit"] == []

    assert draft["row_actions"] == ["查看", "编辑", "删除"]
    for text in ("全部", "编号", "新建", "查看", "共 12 条"):
        assert text in draft["known_texts"]
    assert len(draft["known_texts"]) == len(set(draft["known_texts"]))

    # 路由:兜底 module_regex 指向实测路径(保留 query)
    assert draft["routes"] == [{"module_regex": ".", "page": "list",
                                "url": "/app/list?tab=all"}]
    # 需人工补齐的事实留空,不猜
    assert draft["fixtures"] == {}
    assert draft["data_hooks"] == []
    assert draft["data_keywords"] == []
    assert draft["status_fixtures"] == {}
    assert draft["status_text"] == {}
    # 探测到的接口端点作为证据透传
    assert draft["api_calls"] == [{"method": "POST", "path": "/demand/api/list", "status": 200}]
    assert draft["probe"]["url"] == "https://example.test/app/list?tab=all"


def test_draft_is_loadable_by_page_profile():
    draft = profile_probe.build_profile_draft(
        _facts(), site="demo-site", base_url="https://example.test")
    profile = PageProfile(draft)
    assert profile.route_for("任意模块")["url"] == "/app/list?tab=all"
    assert "新建" in profile.controls("list")
    assert "查询" in profile.controls("common")
    assert "编号" in profile.data["columns"]
    assert profile.base_url == "https://example.test"


def test_build_profile_draft_handles_empty_facts():
    draft = profile_probe.build_profile_draft({}, site="s", base_url="https://x.test")
    assert draft["columns"] == []
    assert draft["tabs"] == []
    assert draft["row_actions"] == []
    assert draft["routes"][0]["url"] == "/"
    assert draft["draft"] is True
    assert draft["api_calls"] == []


def test_build_profile_draft_prefers_table_header_table():
    facts = {
        "url": "https://x.test/p",
        "tables": [
            {"wrapper": "table-header", "headers": ["编号", "名称"], "row0": [], "rows": 0},
            {"wrapper": "table-body", "headers": [], "row0": ["A1", "示例"], "rows": 3},
        ],
    }
    draft = profile_probe.build_profile_draft(facts, site="s", base_url="https://x.test")
    assert draft["columns"] == ["编号", "名称"]


def test_build_profile_draft_filters_record_ids_and_page_numbers():
    facts = {
        "url": "https://x.test/p",
        "tabs": ["全部", "待处理"],
        "tables": [],
        "buttons": ["查询", "新建", "REQ2026122200013"],
        "row_actions": ["REQ2026122200013", "编辑", "废弃"],
        "pagination": ["共 12 条", "1", "2", "下一页"],
    }
    draft = profile_probe.build_profile_draft(facts, site="s", base_url="https://x.test")
    assert draft["row_actions"] == ["编辑", "废弃"]
    assert draft["controls"]["list"] == ["新建"]
    assert "1" not in draft["known_texts"] and "共 12 条" in draft["known_texts"]
    assert "REQ2026122200013" not in draft["known_texts"]


def test_probe_script_offline_from_facts_json(tmp_path, capsys):
    from scripts import page_profile_probe as script

    facts_path = tmp_path / "facts.json"
    facts_path.write_text(json.dumps(_facts(), ensure_ascii=False), encoding="utf-8")
    out_json = tmp_path / "out" / "facts.json"
    out_profile = tmp_path / "profiles" / "demo.page.yaml"

    code = script.main(["--site", "demo-site", "--facts-json", str(facts_path),
                        "--out-json", str(out_json), "--out-profile", str(out_profile),
                        "--json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["site"] == "demo-site"
    assert payload["profile"] == str(out_profile)
    assert payload["counts"]["columns"] == 4

    draft = yaml.safe_load(out_profile.read_text(encoding="utf-8"))
    assert draft["draft"] is True
    assert draft["site"] == "demo-site"
    assert draft["base_url"] == "https://example.test"
    assert draft["columns"] == ["编号", "名称", "状态", "操作"]
    assert json.loads(out_json.read_text(encoding="utf-8"))["title"] == "列表"


def test_probe_script_errors(tmp_path, capsys):
    from scripts import page_profile_probe as script

    assert script.main(["--site", "demo-site"]) == 2  # 既无 --url 也无 --facts-json
    assert script.main(["--site", "demo-site", "--facts-json", str(tmp_path / "missing.json")]) == 2
    assert script.main(["--site", "demo-site", "--url", "https://x.test/p",
                        "--facts-json", "a.json"]) == 2  # 两种来源不能同时给
