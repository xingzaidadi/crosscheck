"""P0-3:从现有资产(前端源码绑定 + UI 应用模型)自动生成 PageProfile 草稿。"""
from __future__ import annotations

import json
from pathlib import Path

import yaml

from core.profile_draft import draft_page_profile
from scripts.ui_onboard import onboard

SOURCE = """<template>
  <div>
    <el-button @click="create">新建测算</el-button>
    <el-button data-testid="save-btn">保存</el-button>
    <el-input placeholder="搜索测算名称" />
    <el-table>
      <el-table-column prop="code" label="成本测算编号" />
      <template v-for="row in rows">
        <el-button data-testid="row-edit" @click="edit(row)">编辑</el-button>
        <el-button data-testid="row-delete" @click="remove(row)">删除</el-button>
      </template>
    </el-table>
  </div>
</template>
"""


def _write_source(tmp_path: Path) -> Path:
    source = tmp_path / "src" / "BaselineList.vue"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(SOURCE, encoding="utf-8")
    return source


def test_draft_page_profile_from_bindings_and_application_model(tmp_path):
    source = _write_source(tmp_path)
    model = {
        "schema_version": 1, "system": "Demo", "base_url": "https://example.test",
        "pages": {
            "list": {"page_id": "list", "route": "/app/list", "entry": "https://example.test/app/list"},
            "detail": {"page_id": "detail", "route": "/app/detail", "entry": "https://example.test/app/detail"},
        },
    }
    draft = draft_page_profile(site="demo", base_url="https://example.test/app",
                               sources=[str(source)], application_model=model)
    assert draft["draft"] is True
    assert draft["site"] == "demo"
    assert draft["base_url"] == "https://example.test/app"
    routes = draft["routes"]
    assert any(route.get("url") == "/app/list" for route in routes)
    assert any(route.get("url") == "/app/detail" for route in routes)
    assert any(route.get("module_regex") == "." for route in routes), "必须带兜底路由"
    controls = draft["controls"]
    flat_controls = {item for values in controls.values() for item in values}
    assert "新建测算" in flat_controls or "保存" in flat_controls
    assert "编辑" in draft["row_actions"] or "删除" in draft["row_actions"]
    assert "保存" in draft["known_texts"] or "新建测算" in draft["known_texts"]
    assert draft["source_bindings"]["files_scanned"] >= 1
    assert "data-testid" in json.dumps(draft.get("selector_hints") or {}, ensure_ascii=False)


def test_draft_page_profile_without_sources_still_has_routes(tmp_path):
    draft = draft_page_profile(site="empty", base_url="https://example.test",
                               sources=None, application_model=None)
    assert draft["draft"] is True
    assert draft["routes"], "无模型时也给出兜底路由"
    assert draft["routes"][0]["module_regex"] == "."
    assert draft["source_bindings"]["files_scanned"] == 0


def test_ui_onboard_emits_page_profile_draft(tmp_path):
    source = _write_source(tmp_path)
    cases = tmp_path / "cases.csv"
    cases.write_text("case_id,name,steps,expected\nTC1,查询,打开页面,显示列表\n", encoding="utf-8")
    result = onboard(workspace=str(tmp_path / "ws"), system="Demo System",
                     url="https://example.test/app", cases=str(cases), roles=["operator"],
                     sources=[str(source)])
    page_path = Path(result["page_profile"])
    assert page_path.is_file()
    assert page_path.name == "demo-system.page.yaml"
    draft = yaml.safe_load(page_path.read_text(encoding="utf-8"))
    assert draft["draft"] is True
    assert draft["site"] == "demo-system"
    assert draft["routes"]
    assert draft["source_bindings"]["files_scanned"] >= 1
