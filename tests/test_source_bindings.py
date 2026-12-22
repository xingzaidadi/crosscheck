"""源码级绑定:前端选择器抽取 + 契约抽取 + 注入步骤/动作的执行链。"""
import json
from pathlib import Path

from core.case_evidence import ingest_sources
from core.case_execution import steps_to_actions
from core.source_bindings import (
    _ACTION_KINDS,
    _STEP_KINDS,
    apply_bindings_to_actions,
    apply_bindings_to_steps,
    extract_bindings,
)

VUE = """<template>
  <div class="page">
    <input data-testid="cust-name" placeholder="客户名称" />
    <input id="orderCode" name="orderCode" placeholder="订单编号" />
    <input :placeholder="dynamicLabel" />
    <input type="file" id="upload-file" aria-label="附件" />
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

# 自定义组件按钮：Element Plus / Ant Design Vue / Naive UI / Vant 的常见写法。
# 弹窗 title 与按钮同名，且刻意把弹窗放在按钮之前，用来验证匹配靠类别优先级而不是文档顺序。
VUE_CUSTOM = """<template>
  <div class="page">
    <el-dialog v-model="open" title="新建订单" data-testid="order-create-dialog"></el-dialog>
    <el-button data-testid="order-create-btn" @click="open = true">新建订单</el-button>
    <a-button type="primary" data-testid="submit-btn" @click="submit">提交</a-button>
    <n-button data-testid="cancel-btn">取消</n-button>
    <van-button data-testid="reset-btn">重置</van-button>
    <el-link data-testid="detail-link" href="/x">详情</el-link>
    <el-button :disabled="loading">{{ loading ? '加载中' : '刷新' }}</el-button>
  </div>
</template>
"""

# 嵌套标记：真实项目里按钮文本常被 el-icon / span 包裹；script/style 里的伪标签和
# 注释掉的旧代码都不应产生绑定。
VUE_NESTED = """<template>
  <div class="page">
    <el-dialog title="新建订单" data-testid="order-create-dialog"></el-dialog>
    <el-button data-testid="order-create-btn">
      <el-icon><Plus /></el-icon>
      新建订单
    </el-button>
    <a-button id="submit-id"><span>提交</span></a-button>
    <el-button data-testid="dyn-btn"><span>{{ loading }}</span></el-button>
    <el-button aria-label="更多" data-testid="more-btn" />
    <!-- <el-button data-testid="legacy-btn">已下线</el-button> -->
  </div>
</template>

<script setup>
const ok = 1 < 2 ? 'x' : 'y'
// <el-button data-testid="js-btn">脚本里的假按钮</el-button>
</script>

<style scoped>
.btn::after { content: "<el-button>样式里的假按钮</el-button>"; }
</style>
"""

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


def _custom_bindings(tmp_path: Path) -> list[dict]:
    src = tmp_path / "src" / "OrderList.vue"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text(VUE_CUSTOM, encoding="utf-8")
    return extract_bindings([str(src)])["bindings"]


def _nested_bindings(tmp_path: Path) -> list[dict]:
    src = tmp_path / "src" / "Nested.vue"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text(VUE_NESTED, encoding="utf-8")
    return extract_bindings([str(src)])["bindings"]


def test_nested_markup_inside_button_still_yields_text_label(tmp_path: Path):
    """按钮文本被 el-icon / span 包裹时仍要抽出可见文本(去掉内层标签与多余空白)。"""
    by_selector = {item["selector"]: item for item in _nested_bindings(tmp_path)}
    create = by_selector['[data-testid="order-create-btn"]']
    assert create["kind"] == "button"
    assert create["labels"] == ["新建订单"]
    submit = by_selector["#submit-id"]
    assert submit["kind"] == "button" and submit["labels"] == ["提交"]


def test_dynamic_nested_text_is_not_a_label(tmp_path: Path):
    by_selector = {item["selector"]: item for item in _nested_bindings(tmp_path)}
    assert by_selector['[data-testid="dyn-btn"]']["labels"] == []


def _table_bindings(tmp_path: Path) -> list[dict]:
    src = tmp_path / "src" / "OrderTable.vue"
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text(VUE_TABLE, encoding="utf-8")
    return extract_bindings([str(src)])["bindings"]


# 表格行内重复 testid:工具栏「编辑」与行内「编辑」同名;行内按钮在 el-table-column
# 的 #default 作用域里,同一个 testid 在 DOM 里每行都会出现。
VUE_TABLE = """<template>
  <div class="page">
    <el-button data-testid="toolbar-edit">编辑</el-button>
    <el-table :data="rows" data-testid="order-table">
      <el-table-column prop="orderNo" label="订单号" />
      <el-table-column label="操作" width="120">
        <template #default="{ row }">
          <el-button data-testid="row-edit" @click="edit(row)">编辑</el-button>
          <el-button data-testid="row-delete" @click="del(row)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>
    <div v-for="item in feed" :key="item.id">
      <button data-testid="feed-open">查看</button>
    </div>
    <el-dialog v-model="open" title="新建订单">
      <template #footer>
        <el-button data-testid="dialog-cancel">取消</el-button>
      </template>
    </el-dialog>
  </div>
</template>
"""


def test_row_template_and_v_for_controls_are_row_scoped(tmp_path: Path):
    by_selector = {item["selector"]: item for item in _table_bindings(tmp_path)}
    # el-table-column 的 #default 作用域和 v-for 列表项里的控件都是"每行一份"
    for selector in ('[data-testid="row-edit"]', '[data-testid="row-delete"]',
                     '[data-testid="feed-open"]'):
        assert by_selector[selector]["scope"] == "row", selector
    assert by_selector['[data-testid="row-edit"]']["kind"] == "button"
    assert "编辑" in by_selector['[data-testid="row-edit"]']["labels"]
    # 页面级按钮与弹窗 footer 按钮不是行作用域
    assert "scope" not in by_selector['[data-testid="toolbar-edit"]']
    assert "scope" not in by_selector['[data-testid="dialog-cancel"]']


def test_click_with_row_text_targets_the_row_button(tmp_path: Path):
    """第 N 行定位:步骤带 row_text 时应选行内按钮并保留 row_text(执行器按行过滤)。"""
    bindings = _table_bindings(tmp_path)
    steps = apply_bindings_to_steps(
        [{"action": "click", "target": "编辑", "row_text": "ORD-1002"}], bindings)
    assert steps[0]["selector"] == '[data-testid="row-edit"]'
    assert steps[0]["selector_source"] == "frontend_source"
    assert steps[0]["row_text"] == "ORD-1002"
    assert "row_scope" not in steps[0]
    actions = steps_to_actions(steps)
    assert actions[0]["selector"] == '[data-testid="row-edit"]'
    assert actions[0]["row_text"] == "ORD-1002"


def test_click_without_row_text_prefers_page_level_button(tmp_path: Path):
    """不带 row_text 的「编辑」应绑页面级按钮,不能被行内同名按钮劫持。"""
    bindings = _table_bindings(tmp_path)
    steps = apply_bindings_to_steps([{"action": "click", "target": "编辑"}], bindings)
    assert steps[0]["selector"] == '[data-testid="toolbar-edit"]'
    assert "row_scope" not in steps[0]


def test_row_only_button_without_row_text_is_flagged(tmp_path: Path):
    """只有行内按钮能匹配时仍注入,但必须标记 row_scope,提示补 row_text。"""
    bindings = _table_bindings(tmp_path)
    steps = apply_bindings_to_steps([{"action": "click", "target": "删除"}], bindings)
    assert steps[0]["selector"] == '[data-testid="row-delete"]'
    assert steps[0]["row_scope"] is True
    # 标记要一路带到编译计划,下游才能提示"缺 row_text"
    actions = steps_to_actions(steps)
    assert actions[0].get("row_scope") is True


def test_row_text_does_not_force_row_scope_for_page_button(tmp_path: Path):
    """row_text 只影响选择:页面级控件即使带 row_text 也不标 row_scope。"""
    bindings = _table_bindings(tmp_path)
    steps = apply_bindings_to_steps(
        [{"action": "click", "target": "取消", "row_text": "x"}], bindings)
    assert steps[0]["selector"] == '[data-testid="dialog-cancel"]'
    assert "row_scope" not in steps[0]


def test_self_closing_icon_button_uses_aria_label(tmp_path: Path):
    by_selector = {item["selector"]: item for item in _nested_bindings(tmp_path)}
    more = by_selector['[data-testid="more-btn"]']
    assert more["kind"] == "button" and "更多" in more["labels"]


def test_commented_and_script_markup_ignored(tmp_path: Path):
    selectors = {item["selector"] for item in _nested_bindings(tmp_path)}
    assert '[data-testid="legacy-btn"]' not in selectors
    assert '[data-testid="js-btn"]' not in selectors
    labels = [label for item in _nested_bindings(tmp_path) for label in item["labels"]]
    assert not any("已下线" in label or "假按钮" in label for label in labels)


def test_click_matches_nested_text_button_over_same_named_dialog(tmp_path: Path):
    bindings = _nested_bindings(tmp_path)
    steps = apply_bindings_to_steps([{"action": "click", "target": "新建订单"}], bindings)
    assert steps[0]["selector"] == '[data-testid="order-create-btn"]'
    actions = apply_bindings_to_actions([{"action": "click", "text": "提交"}], bindings)
    assert actions[0]["selector"] == "#submit-id"


def test_extract_custom_component_buttons_as_buttons_with_text_labels(tmp_path: Path):
    bindings = _custom_bindings(tmp_path)
    by_selector = {item["selector"]: item for item in bindings}
    for selector, label in (
        ('[data-testid="order-create-btn"]', "新建订单"),   # el-button
        ('[data-testid="submit-btn"]', "提交"),             # a-button
        ('[data-testid="cancel-btn"]', "取消"),             # n-button
        ('[data-testid="reset-btn"]', "重置"),              # van-button
    ):
        assert selector in by_selector, selector
        assert by_selector[selector]["kind"] == "button", selector
        assert label in by_selector[selector]["labels"], selector
    link = by_selector['[data-testid="detail-link"]']
    assert link["kind"] == "link" and "详情" in link["labels"]
    # 弹窗不是按钮，只是带同名 title 的容器
    dialog = by_selector['[data-testid="order-create-dialog"]']
    assert dialog["kind"] == "element" and "新建订单" in dialog["labels"]


def test_custom_component_dynamic_text_is_not_used_as_label(tmp_path: Path):
    bindings = _custom_bindings(tmp_path)
    assert not any(
        "加载中" in label
        for item in bindings for label in item.get("labels") or [])


def test_click_prefers_button_over_same_named_dialog(tmp_path: Path):
    """回归：el-button 的文本标签缺失时，点击「新建订单」会被绑到同名 el-dialog。"""
    bindings = _custom_bindings(tmp_path)
    steps = apply_bindings_to_steps([{"action": "click", "target": "新建订单"}], bindings)
    assert steps[0]["selector"] == '[data-testid="order-create-btn"]'
    assert steps[0]["selector_source"] == "frontend_source"
    actions = apply_bindings_to_actions([{"action": "click", "text": "新建订单"}], bindings)
    assert actions[0]["selector"] == '[data-testid="order-create-btn"]'


def test_native_button_still_wins_over_container(tmp_path: Path):
    src = tmp_path / "Native.vue"
    src.write_text(
        '<template><div><div title="提交"></div><button data-testid="ok">提交</button></div></template>',
        encoding="utf-8")
    bindings = extract_bindings([str(src)])["bindings"]
    steps = apply_bindings_to_steps([{"action": "click", "target": "提交"}], bindings)
    assert steps[0]["selector"] == '[data-testid="ok"]'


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


def test_action_kinds_cover_every_step_kind(tmp_path: Path):
    """动作表由步骤表派生:新增控件类别只改一处,不允许再次漂移。"""
    for step_kind, kinds in _STEP_KINDS.items():
        action_kind = "text" if step_kind == "fill" else step_kind
        assert _ACTION_KINDS[action_kind] == kinds


def test_apply_bindings_to_click_hover_and_upload_actions(tmp_path: Path):
    """自然语言计划的点击/悬停/上传动作也要拿到源码选择器(回归:click 曾漏配)。"""
    bindings = _bindings(tmp_path)
    actions = [
        {"action": "click", "text": "查询"},
        {"action": "hover", "text": "详情"},
        {"action": "upload", "label": "附件", "path": "a.txt"},
        {"action": "click", "text": "查询", "selector": "#manual"},
        {"action": "click", "text": "不存在的按钮"},
    ]
    out = apply_bindings_to_actions(actions, bindings)
    assert out[0]["selector"] == '[data-testid="btn-query"]'
    assert out[0]["selector_source"] == "frontend_source"
    assert out[1]["selector"] == "#detail-link"
    assert out[2]["selector"] == "#upload-file"
    assert out[3]["selector"] == "#manual"          # 既有绑定优先,不覆盖
    assert "selector" not in out[4]                 # 不猜测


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


# ---- P2 部分匹配收紧 / i18n 词典 / P3 跨文件合并、row_index ----

VUE_PARTIAL = """<template>
  <div>
    <button data-testid="bulk-submit">批量提交</button>
    <button data-testid="query-order">查询订单</button>
  </div>
</template>
"""


def _partial_bindings(tmp_path: Path) -> list[dict]:
    src = tmp_path / "Partial.vue"
    src.write_text(VUE_PARTIAL, encoding="utf-8")
    return extract_bindings([str(src)])["bindings"]


def test_partial_match_only_when_target_contains_label(tmp_path: Path):
    bindings = _partial_bindings(tmp_path)
    # label 比 target 更长(标签更具体/可能不是同一个按钮):不得模糊命中
    steps = apply_bindings_to_steps([{"action": "click", "target": "提交"}], bindings)
    assert "selector" not in steps[0]
    steps = apply_bindings_to_steps([{"action": "click", "target": "查询"}], bindings)
    assert "selector" not in steps[0]
    # target 包含 label(用户描述更具体):允许模糊命中,但必须记 partial
    steps = apply_bindings_to_steps([{"action": "click", "target": "批量提交订单"}], bindings)
    assert steps[0]["selector"] == '[data-testid="bulk-submit"]'
    assert steps[0]["match"] == "partial"


def test_cross_file_same_selector_labels_merged(tmp_path: Path):
    (tmp_path / "a.vue").write_text(
        '<template><button data-testid="save">保存</button></template>', encoding="utf-8")
    (tmp_path / "b.vue").write_text(
        '<template><button data-testid="save">提交</button></template>', encoding="utf-8")
    bindings = extract_bindings([str(tmp_path)])["bindings"]
    save = next(item for item in bindings if item["selector"] == '[data-testid="save"]')
    assert "保存" in save["labels"] and "提交" in save["labels"]
    assert sorted(save["source_files"]) == ["a.vue", "b.vue"]
    assert len([i for i in bindings if i["selector"] == '[data-testid="save"]']) == 1


VUE_I18N = """<template>
  <div>
    <el-button data-testid="create-btn">{{ t('order.create') }}</el-button>
    <el-button data-testid="missing-btn">{{ $t('order.missing') }}</el-button>
  </div>
</template>
"""


def test_i18n_label_resolved_from_locale_dictionary(tmp_path: Path):
    project = tmp_path / "proj"
    (project / "src" / "locales").mkdir(parents=True)
    (project / "src" / "views").mkdir(parents=True)
    (project / "src" / "locales" / "zh-CN.json").write_text(
        json.dumps({"order": {"create": "新建订单"}}, ensure_ascii=False), encoding="utf-8")
    (project / "src" / "views" / "OrderList.vue").write_text(VUE_I18N, encoding="utf-8")

    result = extract_bindings([str(project)])
    by_selector = {item["selector"]: item for item in result["bindings"]}
    assert by_selector['[data-testid="create-btn"]']["labels"] == ["新建订单"]
    # 词典里没有的 key:不猜,进 unresolved,标签为空
    assert by_selector['[data-testid="missing-btn"]']["labels"] == []
    unresolved = {item["selector"] for item in result["unresolved_labels"]}
    assert '[data-testid="missing-btn"]' in unresolved
    assert '[data-testid="create-btn"]' not in unresolved


def test_i18n_without_dictionary_reports_unresolved(tmp_path: Path):
    src = tmp_path / "OrderList.vue"
    src.write_text(VUE_I18N, encoding="utf-8")
    result = extract_bindings([str(src)])
    by_selector = {item["selector"]: item for item in result["bindings"]}
    assert by_selector['[data-testid="create-btn"]']["labels"] == []
    texts = {item["text"] for item in result["unresolved_labels"]}
    assert any("order.create" in text for text in texts)


def test_row_index_hint_binds_row_button_without_row_scope(tmp_path: Path):
    bindings = _table_bindings(tmp_path)
    steps = apply_bindings_to_steps(
        [{"action": "click", "target": "删除", "row_index": 2}], bindings)
    assert steps[0]["selector"] == '[data-testid="row-delete"]'
    assert steps[0]["row_index"] == 2
    assert "row_scope" not in steps[0]
    actions = steps_to_actions(steps)
    assert actions[0]["row_index"] == 2
