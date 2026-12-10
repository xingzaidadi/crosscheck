"""
UI 判定原语矩阵:core/ui_exec.evaluate_oracle 每种 kind 的 PASS / FAIL / INCONCLUSIVE 分支。

断言的是**当前行为**,作为执行层重构(BrowserSession / WaitPolicy)的回归锚点:
重构后任何 kind 的 passed 三态变化都会在这里红灯,而不是到真实站点才发现。
页面全部用 set_content 内联 HTML,与任何业务无关,离线可跑。

跑:python tests/test_ui_exec_oracle_matrix.py(需本地已装 Playwright Chromium)
"""
from __future__ import annotations

import contextlib
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.ui_exec import evaluate_oracle, label_locator, normalize_label_text  # noqa: E402


@contextlib.contextmanager
def _page(html: str):
    """每个用例独立起停 sync Playwright:两个模块同线程常驻驱动会互斥报错。"""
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


def test_normalize_label_text_strips_decoration():
    assert normalize_label_text("估算名称：") == "估算名称"
    assert normalize_label_text(" Amount (CNY) * ") == "amountcny"
    assert normalize_label_text(None) == ""


def test_label_locator_falls_back_to_normalized_container():
    with _page("<p>估算名称说明文字</p>"
               "<div class='form-item'><label>估算名称：</label><input value='x'></div>") as page:
        assert label_locator(page, "估算名称").inner_text() == "估算名称："
        # 完全没有匹配时退回 exact.first(count 为 0),不漂到无关正文
        assert label_locator(page, "不存在的字段").count() == 0


def test_page_health():
    with _page("<h1>欢迎</h1><p>列表</p>") as page:
        assert _passes(page, {"kind": "page_health", "value": "page"}) is True
    with _page("<p>500 Internal Server Error</p>") as page:
        assert _passes(page, {"kind": "page_health", "value": "page"}) is False


def test_detail_page():
    with _page("<h2>记录详情</h2>") as page:
        assert _passes(page, {"kind": "detail_page", "value": "详情"}) is True
    with _page("<div role='dialog'>x</div>") as page:
        assert _passes(page, {"kind": "detail_page", "value": "详情"}) is True
    with _page("<input readonly value='1'>") as page:
        assert _passes(page, {"kind": "detail_page", "value": "详情"}) is True
    with _page("<h2>单据：AB12345</h2>") as page:
        assert _passes(page, {"kind": "detail_page", "value": "详情"}) is True
    with _page("<table><tr><td>行</td></tr></table>") as page:
        assert _passes(page, {"kind": "detail_page", "value": "详情"}) is False


def test_field_text_equals_is_strict_and_never_fakes_pass():
    with _page("<label>估算名称：<input value='A1'></label>") as page:
        assert _passes(page, {"kind": "field_text_equals", "value": "估算名称", "expected": "A1"}) is True
        # 子串不算等值
        assert _passes(page, {"kind": "field_text_equals", "value": "估算名称", "expected": "A"}) is False
    # 字段定位不到 → INCONCLUSIVE,即使正文别处出现期望值
    with _page("<p>A1</p>") as page:
        assert _passes(page, {"kind": "field_text_equals", "value": "估算名称", "expected": "A1"}) is None


def test_field_value_equals():
    with _page("<div><span>金额</span><input value='5'></div>") as page:
        assert _passes(page, {"kind": "field_value_equals", "value": "金额", "expected": "5"}) is True
        assert _passes(page, {"kind": "field_value_equals", "value": "金额", "expected": "50"}) is False
    with _page("<p>无</p>") as page:
        assert _passes(page, {"kind": "field_value_equals", "value": "金额", "expected": ""}) is None


def test_api_kinds_are_left_to_the_runner():
    with _page("<p>x</p>") as page:
        assert _passes(page, {"kind": "api_status", "value": 200}) is None
        assert _passes(page, {"kind": "api_observed", "value": "/api"}) is None


def test_url_contains():
    with _page("<p>x</p>") as page:
        assert _passes(page, {"kind": "url_contains", "value": "about:"}) is True
        assert _passes(page, {"kind": "url_contains", "value": "/orders"}) is False


def test_readonly():
    with _page("<p>只读文本</p>") as page:
        assert _passes(page, {"kind": "readonly", "value": "page", "expected": True}) is True
    with _page("<input value='1'>") as page:
        assert _passes(page, {"kind": "readonly", "value": "page", "expected": True}) is False
    with _page("<button>编辑</button>") as page:
        assert _passes(page, {"kind": "readonly", "value": "page", "expected": True}) is False
    # 弹窗存在时只看弹窗范围
    with _page("<input value='1'><div role='dialog'><p>详情</p></div>") as page:
        assert _passes(page, {"kind": "readonly", "value": "page", "expected": True}) is True


def test_pagination_selection_and_page_size():
    with _page("<div class='hi-pagination'><button>1</button><button>2</button></div>") as page:
        assert _passes(page, {"kind": "pagination_page", "value": "2", "expected": True}) is True
    with _page("<input type=checkbox checked><input type=checkbox checked><input type=checkbox>") as page:
        assert _passes(page, {"kind": "selected_row_count", "value": 2}) is True
        assert _passes(page, {"kind": "selected_row_count", "value": 1}) is False
    with _page("<span>10 条／页</span>") as page:
        assert _passes(page, {"kind": "page_size", "value": 10, "expected": True}) is True
    with _page("<span>100条/页</span>") as page:
        assert _passes(page, {"kind": "page_size", "value": 10, "expected": True}) is False


# --- 断言归一化:空白差异/全半角差异不应造成误判;控件缺失应 INCONCLUSIVE ---

def test_visibility_ignores_whitespace_and_fullwidth():
    # WS-144 TC05:产品渲染「成本测算 ID 无效」,用例写「成本测算ID无效」
    with _page("<p>成本测算 ID 无效</p>") as page:
        assert _passes(page, {"kind": "visibility", "value": "成本测算ID无效", "expected": True}) is True
    with _page("<p>总额 １００ 元</p>") as page:
        assert _passes(page, {"kind": "visibility", "value": "总额100元", "expected": True}) is True
    with _page("<p>其他文案</p>") as page:
        assert _passes(page, {"kind": "visibility", "value": "成本测算ID无效", "expected": True}) is False


def test_visibility_exact_can_be_relaxed_for_composite_cells():
    # 真实站点单元格会把组织路径拼成一段文本;exact:false 允许包含匹配,
    # 默认仍保持整段精确匹配,避免放宽后误判。
    with _page("<td>自动化测试部/财经数字化部/财务研发部/自动化测试组</td>") as page:
        assert _passes(page, {"kind": "visibility", "value": "自动化测试部",
                              "expected": True}) is False
        assert _passes(page, {"kind": "visibility", "value": "自动化测试部",
                              "exact": False, "expected": True}) is True
    with _page("<td>别的部门</td>") as page:
        assert _passes(page, {"kind": "visibility", "value": "自动化测试部",
                              "exact": False, "expected": True}) is False


def test_field_equals_ignores_whitespace_and_fullwidth():
    with _page("<div><span>金额</span><input value=' ５０ '></div>") as page:
        assert _passes(page, {"kind": "field_value_equals", "value": "金额", "expected": "50"}) is True
    with _page("<div><span>金额</span><input value='50'></div>") as page:
        assert _passes(page, {"kind": "field_value_equals", "value": "金额", "expected": "5 0"}) is True
        assert _passes(page, {"kind": "field_value_equals", "value": "金额", "expected": "60"}) is False


def test_text_comparisons_ignore_whitespace_and_fullwidth():
    with _page("<div id=t>合计 ４２</div>") as page:
        assert _passes(page, {"kind": "text_equals", "selector": "#t", "value": "合计42"}) is True
        assert _passes(page, {"kind": "text_contains", "selector": "#t", "value": "合计 42"}) is True


def test_page_size_fullwidth_and_unmeasurable():
    with _page("<span>１０ 条／页</span>") as page:
        assert _passes(page, {"kind": "page_size", "value": 10, "expected": True}) is True
    # 空结果页不渲染每页条数控件 → 无法量测,而不是判失败
    with _page("<p>暂无数据</p>") as page:
        assert _passes(page, {"kind": "page_size", "value": 10, "expected": True}) is None


def test_pagination_page_requires_real_control():
    with _page("<p>暂无数据</p>") as page:
        assert _passes(page, {"kind": "pagination_page", "value": "2", "expected": True}) is None
    with _page("<div class='hi-pagination'><button>1</button><button>2</button></div>") as page:
        assert _passes(page, {"kind": "pagination_page", "value": "2", "expected": True}) is True
    with _page("<div class='hi-pagination'><button>1</button></div>") as page:
        assert _passes(page, {"kind": "pagination_page", "value": "2", "expected": True}) is False


def test_visible_fields_and_visibility():
    with _page("<span>名称</span><span style='display:none'>隐藏项</span>") as page:
        assert _passes(page, {"kind": "visible_fields", "fields": ["名称"]}) is True
        assert _passes(page, {"kind": "visible_fields", "fields": ["名称", "金额"]}) is False
        assert _passes(page, {"kind": "visibility", "value": "名称", "expected": True}) is True
        assert _passes(page, {"kind": "visibility", "value": "隐藏项", "expected": False}) is True


def test_enabled():
    with _page("<button>提交</button>") as page:
        assert _passes(page, {"kind": "enabled", "value": "提交", "expected": True}) is True
    with _page("<button disabled>提交</button>") as page:
        assert _passes(page, {"kind": "enabled", "value": "提交", "expected": True}) is False


def test_text_kinds_and_count():
    html = ("<div id=t> 合计 42 </div>"
            "<table><tbody><tr><td>a</td></tr><tr><td>b</td></tr></tbody></table>")
    with _page(html) as page:
        assert _passes(page, {"kind": "text_matches", "value": r"合计\s*\d+"}) is True
        assert _passes(page, {"kind": "text_equals", "selector": "#t", "value": "合计 42"}) is True
        assert _passes(page, {"kind": "text_equals", "selector": "#t", "value": "合计"}) is False
        assert _passes(page, {"kind": "text_contains", "selector": "#t", "value": "42"}) is True
        assert _passes(page, {"kind": "count", "value": 2}) is True
        assert _passes(page, {"kind": "count", "value": 3}) is False


def test_count_only_counts_visible_data_rows():
    """真实表格(hi-v5/antd)带 aria-hidden 零高量测行与空态行,不能算成数据行。

    migou 真机抽检(2026-12-10):查询结果「共 1 条」,tbody 里却多一行
    aria-hidden 零高量测行,旧 count 直接数 tr 得 2 → 假 FAIL。
    """
    html = ("<table><tbody>"
            "<tr aria-hidden='true' style='height:0'>"
            "<td style='height:0;padding:0'></td></tr>"
            "<tr><td>CREQ001</td><td>2026-12-09</td></tr>"
            "</tbody></table>")
    with _page(html) as page:
        assert _passes(page, {"kind": "count", "value": 1}) is True
        assert _passes(page, {"kind": "count", "value": 2}) is False
    with _page("<table><tbody><tr><td>a</td></tr><tr><td>b</td></tr>"
               "<tr style='display:none'><td>c</td></tr></tbody></table>") as page:
        assert _passes(page, {"kind": "count", "value": 2}) is True
    # 空态占位行不是数据行:「共 0 条」不能被占位行判成 1 条。
    with _page("<table><tbody><tr><td>暂无数据</td></tr></tbody></table>") as page:
        assert _passes(page, {"kind": "count", "value": 0}) is True


def test_validation_message_uses_message_containers_and_visible_text():
    with _page("<div class='hi-v5-message'>请先选择数据</div>") as page:
        assert _passes(page, {"kind": "validation_message", "value": "请先选择数据"}) is True
    # 没有标准消息容器时,可见文本元素仍可作为弱证据。
    with _page("<p>请先选择数据</p>") as page:
        assert _passes(page, {"kind": "validation_message", "value": "请先选择数据"}) is True
    with _page("<p>其他内容</p>") as page:
        assert _passes(page, {"kind": "validation_message", "value": "请先选择数据"}) is False
    # 没有期望文案就没有可判定对象。
    with _page("<p>x</p>") as page:
        assert _passes(page, {"kind": "validation_message", "value": ""}) is None


def test_filter_controls_anchor_on_query_region():
    with _page("<form><label>名称</label><input><button>查询</button></form>") as page:
        assert _passes(page, {"kind": "filter_controls", "fields": ["名称"]}) is True
        assert _passes(page, {"kind": "filter_controls", "fields": ["金额"]}) is False
    # 有触发器但区域内无输入
    with _page("<form><button>查询</button></form>") as page:
        assert _passes(page, {"kind": "filter_controls"}) is False
    # 连查询触发都没有 → INCONCLUSIVE
    with _page("<input>") as page:
        assert _passes(page, {"kind": "filter_controls"}) is None


def test_status_groups():
    with _page("<span>待处理</span><span>草稿</span>") as page:
        assert _passes(page, {"kind": "status_groups"}) is True
    # 空状态不判业务 FAIL
    with _page("<p>暂无数据</p>") as page:
        assert _passes(page, {"kind": "status_groups"}) is None


def test_default_kind_is_text_visibility():
    with _page("<p>保存成功</p>") as page:
        assert _passes(page, {"kind": "toast", "value": "保存成功", "expected": True}) is True
    with _page("<p>x</p>") as page:
        assert _passes(page, {"kind": "toast", "value": "保存成功", "expected": True}) is False


def main():
    tests = [value for name, value in sorted(globals().items())
             if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"    ✓ {test.__name__}")
    print(f"\n全部通过 ✅  —— evaluate_oracle {len(tests)} 组判定分支")


if __name__ == "__main__":
    main()
