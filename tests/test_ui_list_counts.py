"""列表计数断言:数字断言取代"共 N 条"文本存在性。

真实回归(sr-real-20261215):用例写"共 148 条",页面已经变成"共 149 条"。
visible_fields 把数据漂移报成 `{'共 148 条': False}`,看不出实际多少条;
text_matches 失败时把整页 body 当 actual 打印。这里锚定新行为:

- ``list_total`` 提取页面"共 N 条"的数字直接与期望比较,证据给出 expected/actual;
- 找不到"共 N 条"(空列表/无分页)判 INCONCLUSIVE,不冒充失败;
- ``grid_row_count`` 的 ``mode: min_total`` 按"min(总数, 每页条数)"核对行数,
  处理"总数 5 条但每页设置 10 条"时不再误报;
- ``text_matches`` 失败证据只给命中片段与页面上的计数文案。

页面全部用 set_content 内联 HTML,离线可跑。
"""
from __future__ import annotations

import contextlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.ui_exec import evaluate_oracle  # noqa: E402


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


def _eval(page, oracle: dict) -> dict:
    return evaluate_oracle(page, oracle)


def _rows(count: int) -> str:
    return "".join(f"<tr><td>记录{i}</td></tr>" for i in range(1, count + 1))


def _list(total_text: str, page_size_text: str, rows: int) -> str:
    return (f"<table><thead><tr><th>名称</th></tr></thead><tbody>{_rows(rows)}</tbody></table>"
            f"<div class='hi-pagination'>{total_text} {page_size_text}</div>")


# ── list_total:数值化总数 ────────────────────────────────────────────

def test_list_total_matches_expected_number():
    with _page(_list("共 149 条", "10 条/页", 10)) as page:
        row = _eval(page, {"kind": "list_total", "value": "149"})
        assert row["passed"] is True
        assert row["actual"]["total"] == 149


def test_list_total_reports_drift_instead_of_raw_text_miss():
    """数据漂移时证据必须给出两个数字,而不是 {'共 148 条': False}。"""
    with _page(_list("共 149 条", "10 条/页", 10)) as page:
        row = _eval(page, {"kind": "list_total", "value": "148"})
        assert row["passed"] is False
        assert row["actual"]["total"] == 149
        assert row["actual"]["expected"] == 148


def test_list_total_without_count_text_is_inconclusive():
    """空列表页可能只有"暂无数据",这不算断言失败,也不该假通过。"""
    with _page("<table><tbody></tbody></table><p>暂无数据</p>") as page:
        row = _eval(page, {"kind": "list_total", "value": "10"})
        assert row["passed"] is None


def test_list_total_accepts_fullwidth_digits_and_thousands_separator():
    with _page(_list("共 １,２３４ 条", "10 条/页", 10)) as page:
        assert _eval(page, {"kind": "list_total", "value": "1234"})["passed"] is True


# ── grid_row_count:默认下限语义 + min_total 一致性语义 ────────────────

def test_grid_row_count_default_still_means_at_least():
    with _page(_list("共 149 条", "10 条/页", 10)) as page:
        assert _eval(page, {"kind": "grid_row_count", "value": 10})["passed"] is True
        assert _eval(page, {"kind": "grid_row_count", "value": 11})["passed"] is False


def test_grid_row_count_min_total_uses_smaller_of_total_and_page_size():
    """总数 5 条、每页 10 条:正确行数是 5,而不是 10。"""
    with _page(_list("共 5 条", "10 条/页", 5)) as page:
        row = _eval(page, {"kind": "grid_row_count", "mode": "min_total"})
        assert row["passed"] is True
        assert row["actual"] == {"rows": 5, "total": 5, "page_size": 10,
                                 "expected_rows": 5, "mode": "min_total"}


def test_grid_row_count_min_total_fails_when_rows_short():
    with _page(_list("共 5 条", "10 条/页", 4)) as page:
        row = _eval(page, {"kind": "grid_row_count", "mode": "min_total"})
        assert row["passed"] is False
        assert row["actual"]["expected_rows"] == 5


def test_grid_row_count_min_total_without_totals_is_inconclusive():
    with _page(f"<table><tbody>{_rows(3)}</tbody></table>") as page:
        row = _eval(page, {"kind": "grid_row_count", "mode": "min_total"})
        assert row["passed"] is None


# ── text_matches:失败证据只留片段,不再整页正文 ─────────────────────

def test_text_matches_failure_evidence_is_compact():
    with _page("<nav>" + ("导航" * 200) + "</nav>" + _list("共 240 条", "10 条/页", 10)) as page:
        row = _eval(page, {"kind": "text_matches", "value": r"共\s*239\s*条"})
        assert row["passed"] is False
        assert isinstance(row["actual"], dict)
        assert "共 240 条" in row["actual"]["count_texts"]
        assert len(str(row["actual"])) < 300


def test_text_matches_pass_keeps_snippet():
    with _page(_list("共 240 条", "10 条/页", 10)) as page:
        row = _eval(page, {"kind": "text_matches", "value": r"共\s*240\s*条"})
        assert row["passed"] is True
        assert "240" in row["actual"]["snippet"]
