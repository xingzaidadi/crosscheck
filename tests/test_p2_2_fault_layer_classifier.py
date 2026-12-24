"""P2-2 故障层分类器(FaultLayerClassifier)单测。

覆盖:
- 空证据 → unknown / 置信度 0;
- 仅 console error → ui;pageerror + 点击定位失败 → ui;
- failed_request 500 → api;502/网络失败/超时动作 → env;
- 接口 200 但 api_diff 非空 → data;layers.api FAILED → api;layers.db FAILED → data;
- 仅 visual_diff 未通过 → visual;
- api 500 + console error 混合证据 → api 为主且 chain 同含两类证据;
- chain 按 weight 降序、同权重稳定、确定性、封顶生效、write_failure_report 写文件。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import fault_layer_classifier as flc  # noqa: E402

SCORED_KEYS = ("env", "ui", "api", "data", "visual")


def test_empty_evidence_returns_unknown():
    report = flc.classify_failure({})
    assert report["schema_version"] == 1
    assert report["primary_layer"] == "unknown"
    assert report["confidence"] == 0.0
    assert report["chain"] == []
    assert report["layers"] == {key: 0.0 for key in SCORED_KEYS}
    assert "unknown" in report["summary"]
    # 缺省/None 同样视为无信号,结果一致
    assert flc.classify_failure(None) == report


def test_console_error_only_is_ui():
    report = flc.classify_failure({"console": [{"text": "TypeError: x is undefined"}]})
    assert report["primary_layer"] == "ui"
    assert report["layers"]["ui"] == 1.5
    assert report["confidence"] == 1.0
    assert report["chain"][0]["signal"] == "console_error"
    assert report["chain"][0]["layer"] == "ui"
    assert report["chain"][0]["weight"] == 1.5
    assert "TypeError" in report["chain"][0]["detail"]
    assert report["summary"].startswith("主故障层 ui")


def test_console_level_filter_and_cap():
    # 非 error 级别不计分(缺省 level 视为 error)
    report = flc.classify_failure({"console": [{"text": "warn only", "level": "warning"}]})
    assert report["primary_layer"] == "unknown"
    # 多条 console error 封顶 3.0,最多保留两条证据
    report = flc.classify_failure({"console": ["e1", "e2", "e3", "e4"]})
    assert report["primary_layer"] == "ui"
    assert report["layers"]["ui"] == 3.0
    assert len(report["chain"]) == 2
    assert sum(entry["weight"] for entry in report["chain"]) == 3.0


def test_pageerror_and_action_locate_failure_is_ui():
    evidence = {
        "pageerrors": [{"message": "Uncaught ReferenceError: foo"}],
        "action": {"ok": False, "error": "Element not visible: no safe semantic path",
                   "target": "提交按钮"},
    }
    report = flc.classify_failure(evidence)
    assert report["primary_layer"] == "ui"
    assert report["layers"]["ui"] == 4.5
    assert report["confidence"] == 1.0
    signals = [entry["signal"] for entry in report["chain"]]
    assert "pageerror" in signals
    assert "action_failed" in signals
    # 2.5(动作定位失败) 排在 2.0(页面异常) 之前
    assert [entry["weight"] for entry in report["chain"]] == [2.5, 2.0]
    # 仅 pageerror 也归 ui
    only_pageerror = flc.classify_failure({"pageerrors": ["Uncaught Error: boom"]})
    assert only_pageerror["primary_layer"] == "ui"
    assert only_pageerror["layers"]["ui"] == 2.0


def test_failed_request_500_is_api():
    report = flc.classify_failure({
        "failed_requests": [{"url": "/api/orders", "status": 500, "method": "POST"}],
    })
    assert report["primary_layer"] == "api"
    assert report["layers"]["api"] == 2.5
    assert report["confidence"] == 1.0
    assert report["chain"][0]["signal"] == "failed_request"
    assert report["chain"][0]["layer"] == "api"
    assert "500" in report["chain"][0]["detail"]


def test_failed_request_502_and_network_failure_are_env():
    report = flc.classify_failure({
        "failed_requests": [{"url": "/api/x", "status": 502, "method": "GET"}],
    })
    assert report["primary_layer"] == "env"
    assert report["layers"]["env"] == 3.0
    assert report["chain"][0]["layer"] == "env"

    report = flc.classify_failure({
        "failed_requests": [{"url": "/api/x", "status": None, "method": "GET",
                             "failure": "ERR_CONNECTION_REFUSED"}],
    })
    assert report["primary_layer"] == "env"
    assert report["layers"]["env"] == 3.0
    assert "ERR_CONNECTION_REFUSED" in report["chain"][0]["detail"]

    report = flc.classify_failure({
        "failed_requests": [{"url": "/api/x", "status": 504}],
    })
    assert report["primary_layer"] == "env"
    assert report["layers"]["env"] == 3.0

    # 动作错误含 timeout → env(权重 2.0)
    report = flc.classify_failure({
        "action": {"ok": False, "error": "page.goto: Timeout 30000ms exceeded", "target": "/home"},
    })
    assert report["primary_layer"] == "env"
    assert report["layers"]["env"] == 2.0
    assert report["chain"][0]["signal"] == "action_failed"
    assert report["chain"][0]["layer"] == "env"

    # 动作错误含导航/资源加载失败 → env
    report = flc.classify_failure({
        "action": {"ok": False, "error": "net::ERR_NAME_NOT_RESOLVED during navigation"},
    })
    assert report["primary_layer"] == "env"
    assert report["layers"]["env"] == 3.0


def test_api_200_with_api_diff_is_data():
    evidence = {
        "failed_requests": [{"url": "/api/detail", "status": 200, "method": "GET"}],
        "api_diff": {
            "diffs": [
                {"expect": 1, "actual": 2, "path": "data.total"},
                {"expect": "paid", "actual": "pending", "path": "data.status"},
            ],
        },
    }
    report = flc.classify_failure(evidence)
    assert report["primary_layer"] == "data"
    assert report["layers"]["data"] == 4.0
    assert report["confidence"] == 1.0
    assert all(entry["signal"] == "api_diff" for entry in report["chain"])
    assert "data.total" in report["chain"][0]["detail"]

    # 直接传差异列表
    report = flc.classify_failure({"api_diff": [{"path": "a", "expect": 1, "actual": 2}]})
    assert report["primary_layer"] == "data"
    assert report["layers"]["data"] == 2.0


def test_visual_diff_only_is_visual():
    report = flc.classify_failure({
        "visual_diff": {"score": 0.72, "ratio": 0.28, "threshold": 0.05},
    })
    assert report["primary_layer"] == "visual"
    assert report["layers"]["visual"] == 2.0
    assert report["confidence"] == 1.0
    assert report["chain"][0]["signal"] == "visual_diff"

    report = flc.classify_failure({"visual_diff": {"passed": False}})
    assert report["primary_layer"] == "visual"
    assert report["layers"]["visual"] == 2.0

    # 通过或无有效判定 → 无信号
    assert flc.classify_failure({"visual_diff": {"passed": True}})["primary_layer"] == "unknown"
    assert flc.classify_failure(
        {"visual_diff": {"score": 0.99, "ratio": 0.01, "threshold": 0.05}}  # 比例未超阈
    )["primary_layer"] == "unknown"
    # 仅有 score+threshold 时按相似度低于阈值判定未通过
    assert flc.classify_failure({"visual_diff": {"score": 0.98, "threshold": 0.95}})["primary_layer"] == "unknown"
    assert flc.classify_failure({"visual_diff": {"score": 0.90, "threshold": 0.95}})["primary_layer"] == "visual"
    assert flc.classify_failure({"visual_diff": {"score": 0.90, "threshold": 0.95, "passed": False}})["primary_layer"] == "visual"


def test_api_500_and_console_error_prefers_api_with_both_chain_entries():
    evidence = {
        "failed_requests": [{"url": "/api/save", "status": 500, "method": "POST"}],
        "console": ["Uncaught (in promise) Error: request failed"],
    }
    report = flc.classify_failure(evidence)
    assert report["primary_layer"] == "api"
    assert report["layers"]["api"] == 2.5
    assert report["layers"]["ui"] == 1.5
    assert report["confidence"] == round(2.5 / 4.0, 2)
    signal_set = {entry["signal"] for entry in report["chain"]}
    assert {"failed_request", "console_error"} <= signal_set
    assert [entry["weight"] for entry in report["chain"]] == [2.5, 1.5]


def test_layer_verdict_api_failed_is_api():
    report = flc.classify_failure({"layers": {"api": "FAILED"}})
    assert report["primary_layer"] == "api"
    assert report["layers"]["api"] == 2.0
    assert report["confidence"] == 1.0
    assert report["chain"][0]["signal"] == "layer_verdict"
    assert report["chain"][0]["layer"] == "api"

    # db=FAILED → data,api PASSED 不计分
    report = flc.classify_failure({"layers": {"api": "PASSED", "db": "FAILED", "ui": "PASSED"}})
    assert report["primary_layer"] == "data"
    assert report["layers"]["data"] == 2.5
    assert report["chain"][0]["signal"] == "layer_verdict"


def test_env_priority_and_env_tie_bias():
    # env 3.0 > api 2.5 → env 主故障层
    report = flc.classify_failure({
        "failed_requests": [
            {"url": "/api/a", "status": 500},
            {"url": "/api/b", "status": 502},
        ],
    })
    assert report["layers"]["env"] == 3.0
    assert report["layers"]["api"] == 2.5
    assert report["primary_layer"] == "env"
    assert report["confidence"] == round(3.0 / 5.5, 2)

    # env 2.0 与 ui 2.0 平局 → 基础层 env 优先
    report = flc.classify_failure({
        "pageerrors": ["Uncaught Error"],
        "action": {"ok": False, "error": "Timeout 5000ms exceeded"},
    })
    assert report["layers"]["env"] == 2.0
    assert report["layers"]["ui"] == 2.0
    assert report["primary_layer"] == "env"


def test_action_generic_failure_only_scores_without_other_signals():
    report = flc.classify_failure({
        "action": {"ok": False, "error": "assertion mismatch", "target": "form"},
    })
    assert report["primary_layer"] == "ui"
    assert report["layers"]["ui"] == 1.0
    assert report["chain"][0]["signal"] == "action_failed"
    assert report["chain"][0]["weight"] == 1.0

    # 已有其他信号时,泛化动作失败不再单独计分
    report = flc.classify_failure({
        "action": {"ok": False, "error": "assertion mismatch", "target": "form"},
        "console": ["console boom"],
    })
    assert report["layers"]["ui"] == 1.5
    assert [entry["signal"] for entry in report["chain"]] == ["console_error"]

    # 动作成功/缺失均无信号
    assert flc.classify_failure({"action": {"ok": True}})["primary_layer"] == "unknown"
    assert flc.classify_failure({"action": {"ok": True, "error": "ignored"}})["primary_layer"] == "unknown"


def test_chain_sorted_by_weight_descending_with_stable_ties():
    evidence = {
        "console": ["c1"],
        "pageerrors": ["p1"],
        "failed_requests": [
            {"url": "/api/a", "status": 500},
            {"url": "/api/b", "status": 500},
        ],
        "api_diff": [{"path": "a", "expect": 1, "actual": 2}],
        "visual_diff": {"passed": False},
    }
    report = flc.classify_failure(evidence)
    weights = [entry["weight"] for entry in report["chain"]]
    assert weights == sorted(weights, reverse=True)
    # 同为 2.0 的证据保持加入顺序:pageerror → api_diff → visual_diff
    tied = [entry["signal"] for entry in report["chain"] if entry["weight"] == 2.0]
    assert tied == ["pageerror", "api_diff", "visual_diff"]
    assert report["layers"] == {"env": 0.0, "ui": 3.5, "api": 5.0, "data": 2.0, "visual": 2.0}
    assert report["primary_layer"] == "api"
    assert report["confidence"] == round(5.0 / 12.5, 2)


def test_signal_caps_are_enforced():
    report = flc.classify_failure({
        "failed_requests": [{"url": f"/api/{i}", "status": 500} for i in range(4)],
    })
    assert report["layers"]["api"] == 5.0
    assert len(report["chain"]) == 2

    report = flc.classify_failure({
        "api_diff": [{"path": f"p{i}", "expect": 1, "actual": 2} for i in range(3)],
    })
    assert report["layers"]["data"] == 4.0
    assert len(report["chain"]) == 2

    report = flc.classify_failure({"pageerrors": ["e1", "e2"]})
    assert report["layers"]["ui"] == 3.0
    assert [entry["weight"] for entry in report["chain"]] == [2.0, 1.0]


def test_deterministic_same_input_twice_equal():
    evidence = {
        "action": {"ok": False, "error": "element not found", "target": "save"},
        "console": ["err1", {"text": "err2", "level": "error"}],
        "pageerrors": [{"message": "boom"}],
        "failed_requests": [{"url": "/api/x", "status": 500}, {"url": "/api/y", "status": None}],
        "api_diff": {"diffs": [{"path": "p", "expect": 1, "actual": 2}]},
        "visual_diff": {"ratio": 0.3, "threshold": 0.1, "score": 0.7},
        "layers": {"api": "FAILED", "db": "FAILED", "ui": "PASSED"},
    }
    first = flc.classify_failure(evidence)
    second = flc.classify_failure(evidence)
    assert first == second
    assert json.dumps(first, ensure_ascii=False, sort_keys=True) == \
        json.dumps(second, ensure_ascii=False, sort_keys=True)


def test_failure_signals_groups_by_layer():
    grouped = flc.failure_signals({
        "console": ["boom"],
        "failed_requests": [{"url": "/api/x", "status": 500}],
        "api_diff": [{"path": "p", "expect": 1, "actual": 2}],
    })
    assert set(grouped) == set(SCORED_KEYS)
    assert [entry["signal"] for entry in grouped["ui"]] == ["console_error"]
    assert [entry["layer"] for entry in grouped["api"]] == ["api"]
    assert grouped["data"][0]["signal"] == "api_diff"
    assert grouped["env"] == []
    assert grouped["visual"] == []
    # 无信号时每层均为空列表
    empty = flc.failure_signals({})
    assert all(empty[key] == [] for key in SCORED_KEYS)


def test_malformed_evidence_is_tolerated():
    # 裸字符串按单条处理
    assert flc.classify_failure({"console": "boom"})["primary_layer"] == "ui"
    # 字符串状态码可解析
    report = flc.classify_failure({"failed_requests": [{"url": "/api/x", "status": "500"}]})
    assert report["primary_layer"] == "api"
    # 非字典请求条目被忽略
    assert flc.classify_failure(
        {"failed_requests": ["not-a-dict", None]})["primary_layer"] == "unknown"
    # 非法字段类型不报错
    assert flc.classify_failure(
        {"visual_diff": {}, "api_diff": {}, "layers": "bad", "pageerrors": 123})["primary_layer"] == "unknown"
    # 未知类型 evidence 不报错
    assert flc.classify_failure("not-a-dict")["primary_layer"] == "unknown"


def test_constants_exposed():
    assert flc.LAYERS == ("env", "ui", "api", "data", "visual", "unknown")
    assert flc.ENV_NETWORK_FAILURE_WEIGHT == 3.0
    assert flc.ENV_GATEWAY_WEIGHT == 3.0
    assert flc.ENV_TIMEOUT_WEIGHT == 2.0
    assert flc.UI_CONSOLE_ERROR_WEIGHT == 1.5
    assert flc.UI_CONSOLE_ERROR_CAP == 3.0
    assert flc.UI_PAGEERROR_WEIGHT == 2.0
    assert flc.UI_ACTION_LOCATE_WEIGHT == 2.5
    assert flc.UI_ACTION_GENERIC_WEIGHT == 1.0
    assert flc.API_REQUEST_ERROR_WEIGHT == 2.5
    assert flc.API_REQUEST_ERROR_CAP == 5.0
    assert flc.API_LAYER_FAILED_WEIGHT == 2.0
    assert flc.DATA_API_DIFF_WEIGHT == 2.0
    assert flc.DATA_DB_FAILED_WEIGHT == 2.5
    assert flc.VISUAL_DIFF_FAILED_WEIGHT == 2.0


def test_write_failure_report_writes_file(tmp_path):
    report = flc.classify_failure({"console": ["boom"]})
    target = tmp_path / "nested" / "fault_report.json"
    written = flc.write_failure_report(report, target)
    assert written == target
    assert target.exists()
    loaded = json.loads(target.read_text(encoding="utf-8"))
    assert loaded == report
    assert loaded["primary_layer"] == "ui"
    assert loaded["schema_version"] == 1
