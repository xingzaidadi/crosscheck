"""录制资产回放写守卫:含写资产必须 --allow-write + 非生产 --write-scope。"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scripts.ui_record import _write_guard  # noqa: E402

SCOPE = ("environment=migou.test 非生产测试环境; marker=AUTOTEST_P0_20261211; "
         "actions=新建测算单,保存基本信息; cleanup=记录 CREQ 编号,业务侧作废")


def test_read_only_asset_passes_without_scope():
    assert _write_guard({"write_risk": False}, False, None) is None


def test_write_asset_requires_allow_write():
    guard = _write_guard({"write_risk": True}, False, SCOPE)
    assert guard and guard["status"] == "BLOCKED" and "--allow-write" in guard["reason"]


def test_write_asset_requires_scope():
    guard = _write_guard({"write_risk": True}, True, None)
    assert guard and guard["status"] == "BLOCKED" and guard["errors"]
    fields = {item["field"] for item in guard["errors"]}
    assert {"write_scope"} <= fields


def test_write_asset_rejects_production_scope():
    guard = _write_guard({"write_risk": True}, True,
                         "environment=生产环境; marker=AUTOTEST_P0; actions=新建; cleanup=作废")
    assert guard and guard["status"] == "BLOCKED"
    assert any(item["field"] == "environment" for item in guard["errors"])


def test_write_asset_accepts_non_production_scope():
    assert _write_guard({"write_risk": True}, True, SCOPE) is None
