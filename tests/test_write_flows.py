# -*- coding: utf-8 -*-
"""授权写链路：策略放行、v2 新动作编译与下载资产解析。"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.case_execution import STEP_ACTION_MAP  # noqa: E402
from core.case_v2 import _validate_steps  # noqa: E402
from core.ui_actions import json_asset_url  # noqa: E402
from core.ui_agent.risk_policy import assess_action  # noqa: E402

SCOPE = "https://migou.test.mioffice.cn"


def test_authorized_scope_allows_ui_destructive_click():
    action = {"action": "row_click", "row_text": "自动化测试部", "name": "删除"}
    decision = assess_action(action, policy="authorized_write", allow_write=True,
                             write_scope=SCOPE)
    assert decision.allowed and decision.level == "authorized_write"


def test_destructive_click_still_blocked_by_default_and_without_scope():
    action = {"action": "click", "text": "删除"}
    assert not assess_action(action, policy="read_only").allowed
    assert not assess_action(action, policy="authorized_write", allow_write=True).allowed
    assert not assess_action(action, policy="authorized_write", write_scope=SCOPE).allowed


def test_http_delete_still_blocked_under_authorized_scope():
    action = {"action": "api", "method": "DELETE", "url": "/sourcing/api/x/1"}
    decision = assess_action(action, policy="authorized_write", allow_write=True,
                             write_scope=SCOPE)
    assert not decision.allowed and decision.level == "destructive"


def test_read_only_row_click_is_not_treated_as_write():
    action = {"action": "row_click", "row_text": "中铁建工", "name": "查看"}
    assert assess_action(action, policy="read_only").allowed


def test_write_steps_compile_to_executor_actions():
    assert STEP_ACTION_MAP["radio"]({"target": "风险状态", "value": "风险关闭"}) == {
        "action": "radio", "label": "风险状态", "value": "风险关闭"}
    assert STEP_ACTION_MAP["search_select"]({"target": "账号", "value": "刘四星"}) == {
        "action": "search_select", "label": "账号", "value": "刘四星"}
    assert STEP_ACTION_MAP["row_click"]({"target": "删除", "row_text": "自动化测试部"}) == {
        "action": "row_click", "name": "删除", "row_text": "自动化测试部"}
    assert STEP_ACTION_MAP["dialog_click"]({"target": "确定"}) == {
        "action": "dialog_click", "name": "确定"}


def test_write_steps_validate_required_fields():
    assert _validate_steps([{"action": "radio", "target": "风险状态"}])
    assert _validate_steps([{"action": "row_click", "target": "删除"}])
    assert _validate_steps([{"action": "dialog_click"}])
    assert not _validate_steps([
        {"action": "radio", "target": "风险状态", "value": "风险关闭"},
        {"action": "search_select", "target": "账号", "value": "刘四星"},
        {"action": "row_click", "target": "删除", "row_text": "自动化测试部"},
        {"action": "dialog_click", "target": "确定"},
    ])


def test_json_asset_url_reads_fds_payload():
    payload = {"code": 200, "message": "success",
               "data": "https://staging-cnbj2-fds.api.xiaomi.net/ebuy/x.xlsx"}
    assert json_asset_url(payload) == payload["data"]
    assert json_asset_url({"code": 200, "data": ""}) == ""
    assert json_asset_url({"code": 500, "data": "https://x/y.xlsx"}) == ""
    assert json_asset_url([1, 2]) == ""
    assert json_asset_url(None) == ""
