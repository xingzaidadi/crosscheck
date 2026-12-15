"""源码级绑定:前端选择器抽取 + 契约抽取 + 注入步骤/动作的执行链。"""
import json
from pathlib import Path

from core.case_evidence import ingest_sources
from core.case_execution import steps_to_actions
from core.source_bindings import (
    apply_bindings_to_actions,
    apply_bindings_to_steps,
    extract_bindings,
)

VUE = """<template>
  <div class="page">
    <input data-testid="cust-name" placeholder="客户名称" />
    <input id="orderCode" name="orderCode" placeholder="订单编号" />
    <input :placeholder="dynamicLabel" />
    <div id="memo" aria-label="备注"></div>
    <select id="status-select" aria-label="状态"></select>
    <button data-testid="btn-query">查询</button>
    <a id="detail-link" href="/x">详情</a>
  </div>
</template>
"""

JAVA = '''@RestController
@RequestMapping("/api/orders")
public class OrderController {
    @PostMapping("/close")
    public Response<OrderResult> close(@Valid @RequestBody OrderCloseRequest request) { return null; }
}
'''

DTO = '''public class OrderCloseRequest {
    @NotBlank(message = "code 不能为空")
    private String orderCode;
}
'''

OPENAPI = json.dumps({
    "openapi": "3.0.0",
    "paths": {"/api/items": {"post": {"operationId": "createItem"}}},
})


def _bindings(tmp_path: Path) -> list[dict]:
    src = tmp_path / "src" / "Login.vue"
    src.parent.mkdir(parents=True)
    src.write_text(VUE, encoding="utf-8")
    return extract_bindings([str(src)])["bindings"]


def test_extract_prefers_testid_and_skips_dynamic_values(tmp_path: Path):
    bindings = _bindings(tmp_path)
    by_selector = {item["selector"]: item for item in bindings}
    assert '[data-testid="cust-name"]' in by_selector
    assert by_selector['[data-testid="cust-name"]']["kind"] == "input"
    assert "客户名称" in by_selector['[data-testid="cust-name"]']["labels"]
    assert by_selector['[data-testid="cust-name"]']["confidence"] >= 0.9
    assert "#orderCode" in by_selector
    assert by_selector["#status-select"]["kind"] == "select"
    assert "#memo" in by_selector and "备注" in by_selector["#memo"]["labels"]
    # 动态 placeholder 不可用:不得凭它生成锚点
    assert not any("dynamicLabel" in item["selector"] for item in bindings)


def test_extract_merges_button_text_as_label(tmp_path: Path):
    bindings = _bindings(tmp_path)
    button = next(item for item in bindings if item["selector"] == '[data-testid="btn-query"]')
    assert button["kind"] == "button"
    assert "查询" in button["labels"]
    link = next(item for item in bindings if item["selector"] == "#detail-link")
    assert link["kind"] == "link"
    assert "详情" in link["labels"]


def test_apply_bindings_injects_only_when_missing(tmp_path: Path):
    bindings = _bindings(tmp_path)
    steps = [
        {"action": "fill", "target": "客户名称", "value": "A001"},
        {"action": "select", "target": "状态", "value": "已处理"},
        {"action": "fill", "target": "客户名称", "value": "x", "selector": "#manual"},
        {"action": "fill", "target": "不存在字段", "value": "x"},
    ]
    out = apply_bindings_to_steps(steps, bindings)
    assert out[0]["selector"] == '[data-testid="cust-name"]'
    assert out[0]["selector_source"] == "frontend_source"
    assert out[1]["selector"] == "#status-select"
    assert out[2]["selector"] == "#manual"        # 既有绑定优先,不覆盖
    assert "selector" not in out[3]                # 不猜测


def test_apply_bindings_to_actions_matches_labels(tmp_path: Path):
    bindings = _bindings(tmp_path)
    actions = [{"action": "text", "label": "订单编号", "value": "A001"}]
    out = apply_bindings_to_actions(actions, bindings)
    assert out[0]["selector"] == "#orderCode"


def test_selector_survives_step_to_action_mapping(tmp_path: Path):
    bindings = _bindings(tmp_path)
    steps = apply_bindings_to_steps(
        [{"action": "fill", "target": "订单编号", "value": "A001"}], bindings)
    actions = steps_to_actions(steps)
    assert actions[0]["action"] == "text"
    assert actions[0]["selector"] == "#orderCode"


def test_ingest_sources_emits_contracts_drafts_and_bindings(tmp_path: Path):
    src = tmp_path / "project"
    (src / "web").mkdir(parents=True)
    (src / "OrderController.java").write_text(JAVA, encoding="utf-8")
    (src / "OrderCloseRequest.java").write_text(DTO, encoding="utf-8")
    (src / "openapi.json").write_text(OPENAPI, encoding="utf-8")
    (src / "web" / "Login.vue").write_text(VUE, encoding="utf-8")
    # 源码里的敏感值只允许以脱敏形式出现
    (src / "web" / "config.js").write_text('password=super-secret\n', encoding="utf-8")

    manifest = ingest_sources([str(src)], tmp_path / "out" / "source_manifest.json")

    analysis = manifest["analysis"]
    sites = {item["source"] for item in analysis["contracts"]}
    assert "java_spring" in sites and "openapi" in sites
    assert analysis["ui_bindings"]["count"] > 0
    assert Path(analysis["ui_bindings"]["path"]).is_file()
    for item in analysis["contracts"]:
        assert Path(item["path"]).is_file()
        assert Path(item["drafts_path"]).is_file()
    assert analysis["warnings"] == []
    dumped = json.dumps(manifest, ensure_ascii=False)
    assert "super-secret" not in dumped
    # 索引清单本身仍然完整(向后兼容)
    assert manifest["source_count"] >= 5


def test_ingest_sources_can_skip_analysis(tmp_path: Path):
    src = tmp_path / "a.vue"
    src.write_text(VUE, encoding="utf-8")
    manifest = ingest_sources([str(src)], tmp_path / "m.json", analyze=False)
    assert "analysis" not in manifest
