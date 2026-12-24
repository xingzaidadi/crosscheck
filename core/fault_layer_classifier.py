"""故障层分类器(FaultLayerClassifier):把执行证据归到最可能的故障层。

输入是一份可选的执行证据字典(字段都可缺失,缺失视为无信号):
  - action:          动作执行结果 {ok, error, target}
  - console:         控制台错误列表(字符串或 {text, level},level 缺省 error)
  - pageerrors:      页面异常列表(字符串或 {message})
  - failed_requests: 失败请求列表 {url, status, method, failure},status 为 None 表示网络层失败
  - api_diff:        接口数据差异列表(或 {diffs: [...]})
  - visual_diff:     视觉对比结果 {passed} 或 {score, ratio, threshold}
  - layers:          执行层结论,如 {api: "FAILED", db: "FAILED", ui: "PASSED"}

输出「主故障层 + 证据链 + 置信度」:
  {schema_version, primary_layer, confidence, chain, layers, summary}

计分规则固定且可解释:每个信号有固定权重(见模块级常量),同源信号按上限封顶,
层得分为该层证据权重之和;置信度 = 主故障层得分 / 全部层得分之和(保留两位)。
若环境层(env)得分大于 0 且不低于其他任意层,主故障层偏向 env(基础层优先)。
纯函数、只用标准库,同一输入多次调用结果完全一致。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

# 故障层词表(固定):
#   env     环境/页面导航层(基础层)
#   ui      界面交互层
#   api     接口层
#   data    数据/落库层
#   visual  视觉对比层
#   unknown 无任何信号
LAYERS = ("env", "ui", "api", "data", "visual", "unknown")
SCORED_LAYERS = ("env", "ui", "api", "data", "visual")

# ---- 固定权重(模块级常量,便于测试与解释) ----
ENV_NETWORK_FAILURE_WEIGHT = 3.0      # 网络层失败(status 为 None/0)
ENV_GATEWAY_WEIGHT = 3.0              # 网关 5xx(502/503/504)
ENV_NAVIGATION_WEIGHT = 3.0           # 动作错误指向导航/资源加载失败
ENV_TIMEOUT_WEIGHT = 2.0              # 动作错误指向超时
ENV_LAYER_FAILED_WEIGHT = 3.0         # 执行层结论 env=FAILED
UI_CONSOLE_ERROR_WEIGHT = 1.5         # 每条控制台错误
UI_CONSOLE_ERROR_CAP = 3.0            # 控制台错误封顶
UI_PAGEERROR_WEIGHT = 2.0             # 每条页面异常
UI_PAGEERROR_CAP = 3.0                # 页面异常封顶
UI_ACTION_LOCATE_WEIGHT = 2.5         # 动作失败且指向元素定位/可见性/点击
UI_ACTION_GENERIC_WEIGHT = 1.0        # 动作失败且无其他任何信号
UI_LAYER_FAILED_WEIGHT = 2.0          # 执行层结论 ui=FAILED
API_REQUEST_ERROR_WEIGHT = 2.5        # 每条 4xx/5xx 失败请求(非网关)
API_REQUEST_ERROR_CAP = 5.0           # 失败请求封顶
API_LAYER_FAILED_WEIGHT = 2.0         # 执行层结论 api=FAILED
DATA_API_DIFF_WEIGHT = 2.0            # 每条接口数据差异
DATA_API_DIFF_CAP = 4.0               # 接口数据差异封顶
DATA_DB_FAILED_WEIGHT = 2.5           # 执行层结论 db=FAILED
VISUAL_DIFF_FAILED_WEIGHT = 2.0       # 视觉对比未通过

GATEWAY_STATUSES = (502, 503, 504)

_ERROR_LEVELS = {"error", "fatal", "severe", "uncaught"}

_LAYER_EVIDENCE_LABEL = {
    "env": "环境层",
    "ui": "界面层",
    "api": "失败请求",
    "data": "数据差异",
    "visual": "视觉差异",
}

_TIMEOUT_PATTERN = re.compile(r"(?i)(timeout|timed out|超时)")
_ENV_ERROR_PATTERN = re.compile(
    r"(?i)(timeout|timed out|超时|\bnavigat|net::|err_[a-z0-9_]+|"
    r"econn[a-z]*|enotfound|connection refused|connection reset|"
    r"无法访问|连接失败|\b50[234]\b)"
)
_UI_LOCATE_PATTERN = re.compile(
    r"(?i)(not found|not visible|no safe semantic path|blocked|intercepts? pointer|"
    r"click failed|not clickable|locator|selector|obscured|"
    r"找不到|未找到|不可见|不存在|点击失败|定位失败|被遮挡|遮挡|阻止点击)"
)


def _short(value: Any, limit: int = 200) -> str:
    """压缩为一行并截断,避免证据详情过长。"""
    text = str(value if value is not None else "").replace("\r", " ").replace("\n", " ").strip()
    if len(text) <= limit:
        return text
    return text[: max(limit - 1, 0)] + "…"


def _as_list(value: Any) -> list:
    """把单个值或可迭代值规整为列表;无法规整时返回空列表。"""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    if isinstance(value, (str, dict)):
        return [value]
    return []


def _num(value: Any) -> float | None:
    """宽松解析数字;布尔与非数字返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _parse_status(value: Any) -> int | None:
    """解析 HTTP 状态码;None/0/不可解析一律视为网络层失败。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, float):
        if value.is_integer():
            number = int(value)
            return number if number > 0 else None
        return None
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit():
            number = int(text)
            return number if number > 0 else None
        match = re.search(r"\b([1-5]\d{2})\b", text)
        if match:
            return int(match.group(1))
        return None
    return None


def _console_texts(console: Any) -> list[str]:
    """提取控制台错误文本;非 error 级别(如 warning)忽略。"""
    texts: list[str] = []
    for item in _as_list(console):
        if isinstance(item, str):
            text, level = item.strip(), "error"
        elif isinstance(item, dict):
            text = str(item.get("text", item.get("message", "")) or "").strip()
            level = str(item.get("level") or "error").strip().lower()
        else:
            continue
        if not text or level not in _ERROR_LEVELS:
            continue
        texts.append(text)
    return texts


def _pageerror_texts(pageerrors: Any) -> list[str]:
    """提取页面异常文本。"""
    texts: list[str] = []
    for item in _as_list(pageerrors):
        if isinstance(item, str):
            text = item.strip()
        elif isinstance(item, dict):
            text = str(item.get("message", item.get("text", "")) or "").strip()
        else:
            continue
        if text:
            texts.append(text)
    return texts


def _api_diffs(api_diff: Any) -> list[Any]:
    """规整接口数据差异:支持列表、{diffs: [...]} 与单条差异字典。"""
    if api_diff is None:
        return []
    if isinstance(api_diff, list):
        return [item for item in api_diff if item is not None]
    if isinstance(api_diff, dict):
        if "diffs" in api_diff:
            diffs = api_diff.get("diffs")
            return list(diffs) if isinstance(diffs, (list, tuple)) else []
        if not api_diff:
            return []
        return [api_diff]
    return []


def _api_diff_detail(diff: Any) -> str:
    """生成单条接口数据差异的中文证据描述。"""
    if isinstance(diff, dict):
        path = diff.get("path") or diff.get("field") or ""
        if any(key in diff for key in ("expect", "expected", "actual")):
            expect = diff.get("expect", diff.get("expected"))
            actual = diff.get("actual")
            where = f"({path})" if path else ""
            return (f"接口数据不一致{where}: 期望 {_short(repr(expect), 80)},"
                    f" 实际 {_short(repr(actual), 80)}")
        return f"接口数据不一致: {_short(str(diff), 160)}"
    return f"接口数据不一致: {_short(str(diff), 160)}"


def _visual_diff_result(visual_diff: Any) -> tuple[bool, str]:
    """判定视觉对比是否未通过,并给出说明。显式 passed 优先于指标。"""
    if not isinstance(visual_diff, dict) or not visual_diff:
        return False, ""
    passed = visual_diff.get("passed")
    ratio = _num(visual_diff.get("ratio"))
    threshold = _num(visual_diff.get("threshold"))
    score = _num(visual_diff.get("score"))

    detail = "视觉对比未通过"
    failed_by_metric: bool | None = None
    if ratio is not None and threshold is not None:
        detail = f"视觉差异比例 {ratio:.4g} 超过阈值 {threshold:.4g}"
        failed_by_metric = ratio > threshold
    elif score is not None and threshold is not None:
        detail = f"视觉相似度 {score:.4g} 低于阈值 {threshold:.4g}"
        failed_by_metric = score < threshold

    if isinstance(passed, bool):
        if passed:
            return False, ""
        return True, detail
    if failed_by_metric is None:
        return False, ""
    return failed_by_metric, detail if failed_by_metric else ""


def _action_failed(action: dict) -> bool:
    """判断动作是否失败:ok 为 False,或 ok 缺失但带有错误文本。"""
    ok = action.get("ok")
    error = str(action.get("error") or "").strip()
    if ok is False:
        return True
    if isinstance(ok, str) and ok.strip().lower() in {"false", "fail", "failed", "no"}:
        return True
    return ok is None and bool(error)


def _action_signal(action: Any, *, other_signals: bool) -> dict | None:
    """把动作失败规整为 env/ui 证据;无其他信号时以低权重兜底归 ui。"""
    if not isinstance(action, dict) or not _action_failed(action):
        return None
    error = str(action.get("error") or "").strip()
    target = str(action.get("target") or "").strip()
    target_hint = f"({_short(target, 80)})" if target else ""

    if error and _TIMEOUT_PATTERN.search(error):
        return {
            "signal": "action_failed",
            "layer": "env",
            "detail": f"动作执行超时{target_hint}: {_short(error)}",
            "weight": round(ENV_TIMEOUT_WEIGHT, 2),
        }
    if error and _ENV_ERROR_PATTERN.search(error):
        return {
            "signal": "action_failed",
            "layer": "env",
            "detail": f"动作环境/导航异常{target_hint}: {_short(error)}",
            "weight": round(ENV_NAVIGATION_WEIGHT, 2),
        }
    if error and _UI_LOCATE_PATTERN.search(error):
        return {
            "signal": "action_failed",
            "layer": "ui",
            "detail": f"动作定位/交互失败{target_hint}: {_short(error)}",
            "weight": round(UI_ACTION_LOCATE_WEIGHT, 2),
        }
    if other_signals:
        return None
    return {
        "signal": "action_failed",
        "layer": "ui",
        "detail": f"动作执行失败{target_hint}: {_short(error or '未知错误')}",
        "weight": round(UI_ACTION_GENERIC_WEIGHT, 2),
    }


def _is_failed_verdict(value: Any) -> bool:
    """执行层结论是否表示失败。"""
    return isinstance(value, str) and value.strip().upper() in {"FAILED", "FAIL"}


def _add(entries: list[dict], layer: str, signal: str, detail: str, weight: float) -> float:
    """追加一条证据条目并返回实际计入的权重。"""
    weight = round(float(weight), 2)
    if weight <= 0:
        return 0.0
    entries.append({
        "signal": signal,
        "layer": layer,
        "detail": detail,
        "weight": weight,
    })
    return weight


def _collect_signals(evidence: Any) -> list[dict]:
    """把执行证据规整为带权重、按字段顺序排列的证据条目列表。"""
    if not isinstance(evidence, dict):
        evidence = {}

    others: list[dict] = []

    # ---- 控制台错误 → ui(每条 1.5,封顶 3.0) ----
    remaining = UI_CONSOLE_ERROR_CAP
    for text in _console_texts(evidence.get("console")):
        if remaining <= 0:
            break
        weight = _add(others, "ui", "console_error", f"控制台错误: {_short(text)}",
                      min(UI_CONSOLE_ERROR_WEIGHT, remaining))
        remaining = round(remaining - weight, 2)

    # ---- 页面异常 → ui(每条 2.0,封顶 3.0) ----
    remaining = UI_PAGEERROR_CAP
    for text in _pageerror_texts(evidence.get("pageerrors")):
        if remaining <= 0:
            break
        weight = _add(others, "ui", "pageerror", f"页面异常: {_short(text)}",
                      min(UI_PAGEERROR_WEIGHT, remaining))
        remaining = round(remaining - weight, 2)

    # ---- 失败请求 → 网关/网络失败记 env,其余 4xx/5xx 记 api ----
    remaining = API_REQUEST_ERROR_CAP
    for item in _as_list(evidence.get("failed_requests")):
        if not isinstance(item, dict):
            continue
        status = _parse_status(item.get("status"))
        method = str(item.get("method") or "GET").strip().upper()
        url = str(item.get("url") or "").strip()
        failure = str(item.get("failure") or "").strip()
        request = f"{method} {url}".strip()
        suffix = f" ({_short(failure, 120)})" if failure else ""

        if status in GATEWAY_STATUSES:
            _add(others, "env", "failed_request", f"网关错误 {status}: {request}{suffix}",
                 ENV_GATEWAY_WEIGHT)
        elif status is None:
            _add(others, "env", "failed_request", f"网络层失败: {request}{suffix}",
                 ENV_NETWORK_FAILURE_WEIGHT)
        elif status >= 400 and remaining > 0:
            weight = _add(others, "api", "failed_request", f"接口失败 {status}: {request}{suffix}",
                          min(API_REQUEST_ERROR_WEIGHT, remaining))
            remaining = round(remaining - weight, 2)

    # ---- 接口数据差异 → data(每条 2.0,封顶 4.0) ----
    remaining = DATA_API_DIFF_CAP
    for diff in _api_diffs(evidence.get("api_diff")):
        if remaining <= 0:
            break
        weight = _add(others, "data", "api_diff", _api_diff_detail(diff),
                      min(DATA_API_DIFF_WEIGHT, remaining))
        remaining = round(remaining - weight, 2)

    # ---- 视觉对比未通过 → visual ----
    visual_failed, visual_detail = _visual_diff_result(evidence.get("visual_diff"))
    if visual_failed:
        _add(others, "visual", "visual_diff", visual_detail, VISUAL_DIFF_FAILED_WEIGHT)

    # ---- 执行层结论 → 对应层 ----
    layers_evidence = evidence.get("layers") if isinstance(evidence.get("layers"), dict) else {}
    layer_verdicts = (
        ("env", "env", "env", ENV_LAYER_FAILED_WEIGHT),
        ("ui", "ui", "ui", UI_LAYER_FAILED_WEIGHT),
        ("api", "api", "api", API_LAYER_FAILED_WEIGHT),
        ("db", "data", "db", DATA_DB_FAILED_WEIGHT),
    )
    for key, layer, label, weight in layer_verdicts:
        if _is_failed_verdict(layers_evidence.get(key)):
            _add(others, layer, "layer_verdict", f"执行层结论 {label}=FAILED", weight)
    # db 的别名 data(仅在 db 未给出失败结论时生效,避免重复计分)
    if not _is_failed_verdict(layers_evidence.get("db")) \
            and _is_failed_verdict(layers_evidence.get("data")):
        _add(others, "data", "layer_verdict", "执行层结论 data=FAILED", DATA_DB_FAILED_WEIGHT)

    # ---- 动作执行结果:放在字段顺序最前 ----
    action_entry = _action_signal(evidence.get("action"), other_signals=bool(others))
    entries: list[dict] = []
    if action_entry is not None:
        entries.append(action_entry)
    entries.extend(others)
    return entries


def failure_signals(evidence: dict | None) -> dict[str, list[dict]]:
    """把执行证据规整为按层分组的证据条目。

    返回固定包含五个计分层键的字典,值为该层的证据条目列表
    (每条含 signal/layer/detail/weight);无信号时为空列表。
    """
    grouped: dict[str, list[dict]] = {layer: [] for layer in SCORED_LAYERS}
    for entry in _collect_signals(evidence):
        grouped.setdefault(entry["layer"], []).append(entry)
    return grouped


def _primary_layer(scores: dict[str, float]) -> str:
    """按得分选主故障层:env 基础层优先(>0 且不低于其他层),其余按词表顺序破平。"""
    others = [layer for layer in SCORED_LAYERS if layer != "env"]
    env_score = scores.get("env", 0.0)
    if env_score > 0 and env_score >= max((scores.get(layer, 0.0) for layer in others), default=0.0):
        return "env"
    best_layer = "unknown"
    best_score = 0.0
    for layer in SCORED_LAYERS:
        score = scores.get(layer, 0.0)
        if score > best_score:
            best_score = score
            best_layer = layer
    return best_layer if best_score > 0 else "unknown"


def _summary_text(primary: str, entries: list[dict], scores: dict[str, float],
                  confidence: float) -> str:
    """生成一句话中文结论。"""
    if primary == "unknown":
        return "主故障层 unknown：未检测到任何故障信号"
    count = sum(1 for entry in entries if entry["layer"] == primary)
    label = _LAYER_EVIDENCE_LABEL.get(primary, "故障")
    return f"主故障层 {primary}：{count} 条{label}证据得分最高（累计 {scores.get(primary, 0.0):.2f} 分，置信度 {confidence:.2f}）"


def classify_failure(evidence: dict | None) -> dict:
    """联合多源执行证据,输出主故障层、证据链与置信度。"""
    entries = _collect_signals(evidence)
    scores: dict[str, float] = {layer: 0.0 for layer in SCORED_LAYERS}
    for entry in entries:
        layer = entry["layer"]
        scores[layer] = round(scores.get(layer, 0.0) + entry["weight"], 2)

    total = round(sum(scores.values()), 2)
    if not entries or total <= 0:
        return {
            "schema_version": SCHEMA_VERSION,
            "primary_layer": "unknown",
            "confidence": 0.0,
            "chain": [],
            "layers": {layer: 0.0 for layer in SCORED_LAYERS},
            "summary": _summary_text("unknown", [], scores, 0.0),
        }

    primary = _primary_layer(scores)
    confidence = round(scores[primary] / total, 2) if total > 0 else 0.0
    # 按权重降序;Python 排序稳定,同权重保持加入顺序。
    chain = sorted(entries, key=lambda entry: entry["weight"], reverse=True)
    return {
        "schema_version": SCHEMA_VERSION,
        "primary_layer": primary,
        "confidence": confidence,
        "chain": chain,
        "layers": {layer: round(scores[layer], 2) for layer in SCORED_LAYERS},
        "summary": _summary_text(primary, entries, scores, confidence),
    }


def write_failure_report(report: dict, output: str | Path) -> Path:
    """把故障层报告写成 UTF-8 JSON 文件,返回写入路径。"""
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return path
