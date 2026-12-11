"""把一次成功的自主探索(ReAct/确定性)固化成 reviewed-spec **候选** yaml(P2 新增,零业务)。

审计里 B 的缺口:agent 自主探出的路径(runtime 的动作行 / ReactState.history)只存内存、跑完即丢,
没有「探路 → spec 候选 → promote → 可复现 binding」的桥。本模块就是这座桥的**导出端**:

  输入:一次 run 的 (自然语言目标, 已成功执行的 UI 动作序列, 终态 url, base_url, 可选 session)
  输出:一个 `mode: ui` 的 spec dict,形状与 workspace/specs_ui_auto/*.yaml 对齐,可被
        scripts/promote_reviewed_bindings.py 识别。

**不假通过铁律(本模块最硬的红线):** 导出的 spec 一律 `verify_status: candidate`,**绝不**写
`human_verified`。promote 脚本只晋级 `human_verified`(promote_reviewed_bindings.py:46),所以候选
spec **无法**绕过人审闸自动进 binding——必须有人看过、改状态,才会被固化。导出器只负责"把探出的
路径摆成可复核的候选",判定权仍在人审 + 既有断言层,导出器自己从不判 PASS、从不晋级。

零业务:只认通用动作字段(action/text/label/value/page/key),不认任何业务词;表名/字段名由调用方
从真实观察传入,不在 core 里硬编码。
"""
from __future__ import annotations

from typing import Any

# 允许进入候选 spec 的安全动作(与 react_loop.SAFE_PROVIDER_ACTIONS 同口径:可观测/无破坏性写)。
# 导出器再兜一道:即便上游漏过,带 selector/xpath/javascript 或危险写的动作也不会落进候选。
_EXPORTABLE_ACTIONS = {
    "click", "hover", "observe", "open_first_record", "go_to_page", "press",
    "text", "number", "textarea", "select", "search_select", "date",
}
_FORBIDDEN_KEYS = ("selector", "xpath", "javascript")


def _clean_action(action: dict[str, Any]) -> dict[str, Any] | None:
    """把一条执行过的动作裁成可复现的最小安全形态;不合格返回 None(丢弃,不进候选)。"""
    if not isinstance(action, dict):
        return None
    kind = str(action.get("action") or "").strip()
    if kind not in _EXPORTABLE_ACTIONS:
        return None
    if any(action.get(bad) for bad in _FORBIDDEN_KEYS):
        return None
    out: dict[str, Any] = {"action": kind}
    # 只保留复现该动作必需的、确定性的定位字段(文字/标签/值/页码/按键),其余一律丢。
    for key in ("text", "label", "value", "page", "key"):
        if action.get(key) not in (None, ""):
            out[key] = action[key]
    return out


def build_explored_spec(
    *,
    goal: str,
    actions: list[dict[str, Any]],
    final_url: str = "",
    base_url: str = "",
    session: str = "",
    case_id: str = "",
    title: str = "",
) -> dict[str, Any] | None:
    """把一次成功探索导出成 `mode: ui` 的候选 spec dict。

    actions: runtime 执行过且 ok 的动作序列(每项含 "action" 等字段)。会逐条 _clean_action,
             只有通过白名单+无危险字段的步骤才进候选;**全被丢光 → 返回 None**(没有可复现路径,
             不产空候选)。
    返回的 spec 一律 verify_status=candidate(待人审),绝不 human_verified。
    """
    steps: list[dict[str, Any]] = []
    for action in actions or []:
        cleaned = _clean_action(action)
        if cleaned is not None:
            steps.append(cleaned)
    if not steps:
        return None
    spec: dict[str, Any] = {
        "case_id": str(case_id or "").strip(),
        "title": str(title or goal or "").strip(),
        "mode": "ui",
        "verify_status": "candidate",  # 硬红线:候选态,promote 脚本不会自动晋级
        "goal": str(goal or "").strip(),
        "ui": {
            "page_url": str(final_url or "").strip(),
            "explored_steps": steps,
        },
        "needs_review": [
            "自主探索候选:由 agent 吃自然语言自行探出的可复现路径,待人工复核后改 "
            "verify_status=human_verified 才能被 promote 固化为 binding。",
        ],
    }
    if base_url:
        spec["base_url"] = str(base_url).strip()
    if session:
        spec["session"] = str(session).strip()
    return spec
