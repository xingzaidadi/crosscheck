"""真实 LLM-backed ReAct UI 规划器(P1 新增;可选,默认关、显式开)。

与同目录 ui_planner.py 的区别:ui_planner 只在**既定 desired_action 弱匹配**时消歧一个动作;
本插件是 ReAct 闭环的大脑——直接看『自然语言目标 + 当前页面实时观察 + 已做过的历史动作』,
自主决定**下一步**该做什么,支撑"给自然语言就自己探页面、自己点"的用户诉求。

core 侧 core/ui_agent/react_loop.ReactLoop 会对返回动作再做
normalize_proposal + SAFE_PROVIDER_ACTIONS 白名单 + action_grounded_in grounding 校验
(禁 selector/xpath/javascript、禁不可见控件、禁危险写),所以模型即便乱答也点不出格、判不出假绿。

启用方式:
  1. 环境变量 UI_PLANNER_LLM=1          —— 复用同一总开关(不设=永远回退,离线铁律)
  2. provider 口子(换厂商/换 key 全在 env,见 _llm.py):LLM_PROVIDER / *_BASE_URL /
     *_API_KEY / LLM_MODEL。本插件**不再自带** Anthropic urllib 代码,统一走共享
     `_llm.chat`——后续换其他模型 key 只改 env,不动本文件。

模型/端点/鉴权由共享 _llm 口子按 env 决定。全程标准库,无需任何 SDK。
"""
from __future__ import annotations

import importlib.util
import json
import os
import re

from core.registry import register


def _load_chat():
    """导入同目录共享口子 _llm.chat(下划线文件不被 registry 当插件加载,可直接导)。"""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_llm.py")
    spec = importlib.util.spec_from_file_location("ws_llm_shared", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.chat


# 模块级可替身的口子引用(测试可把 _chat 换成假函数,离线验证)。
_chat = _load_chat()

# 只允许模型从这些**可观测/无副作用**的动作里选,外加 done(主动收尾)。与 react_loop
# 的 SAFE_PROVIDER_ACTIONS 对齐(填值/点击/翻页/观察),绝不含删除·提交·作废等破坏性写。
_ALLOWED = {"click", "observe", "open_first_record", "go_to_page", "press",
            "text", "number", "textarea", "select", "search_select", "date", "done"}


def _enabled() -> bool:
    return os.environ.get("UI_PLANNER_LLM", "").strip() in {"1", "true", "yes", "on"}


def _control_names(observation: dict) -> list[str]:
    names: list[str] = []
    for item in observation.get("controls") or []:
        name = str(item.get("text") or item.get("label") or item.get("name") or "").strip()
        if name and name not in names:
            names.append(name)
    return names[:60]


def _field_labels(observation: dict) -> list[str]:
    labels: list[str] = []
    for item in observation.get("fields") or []:
        label = str(item.get("label") or item.get("name") or "").strip()
        if label and label not in labels:
            labels.append(label)
    return labels[:40]


def _history_brief(history: list) -> list[str]:
    out: list[str] = []
    for item in history[-8:]:
        action = item.get("action") if isinstance(item, dict) else {}
        kind = str((action or {}).get("action") or "")
        label = str((action or {}).get("text") or (action or {}).get("label") or "").strip()
        outcome = str(item.get("outcome") or "") if isinstance(item, dict) else ""
        out.append(f"{kind}:{label}->{outcome}" if label else f"{kind}->{outcome}")
    return out


def _prompt(goal: str, observation: dict, controls: list[str],
            fields: list[str], history: list[str]) -> str:
    title = str(observation.get("title") or "")
    headings = [str(h) for h in (observation.get("headings") or [])][:8]
    has_table = bool(observation.get("tables") or observation.get("rows"))
    return (
        "你是一个只读优先的 UI 测试探索代理。你的任务:在真实页面上,一步步把自然语言测试"
        "目标走通,每次只决定**下一个最安全、可观测**的动作。不要一次规划多步,只给下一步。\n\n"
        f"测试目标(自然语言): {goal}\n"
        f"当前页面标题: {title}\n"
        f"当前页面主要标题: {json.dumps(headings, ensure_ascii=False)}\n"
        f"当前是否已渲染数据表格: {has_table}\n"
        f"当前可见可点控件(click 的 text 只能从中逐字选): {json.dumps(controls, ensure_ascii=False)}\n"
        f"当前可见输入框标签(text/select 等填值动作的 label 只能从中逐字选): {json.dumps(fields, ensure_ascii=False)}\n"
        f"你已经做过的动作(别重复无效动作): {json.dumps(history, ensure_ascii=False)}\n\n"
        "硬规则:\n"
        "1. 只输出一个 JSON 对象,无解释、无代码围栏。\n"
        '2. 形如 {"action":{"action":"click","text":"<可见控件原文>"},"confidence":0.0~1.0,"reason":"为何选它"}。\n'
        "3. click 的 text、填值动作的 label 必须与上面列表里的某一项**完全一致**,不得杜撰、不得改写。\n"
        "4. 禁止输出 selector / xpath / javascript / url 字段;禁止删除/作废/提交/保存等写操作。\n"
        '5. 若目标已达成或只需看当前页即可判断,返回 {"action":{"action":"done"},"confidence":0.8,"reason":"目标已达成,交由断言层核验"}。\n'
        '6. 若需要先打开第一条记录详情且已有表格,用 {"action":{"action":"open_first_record"}}。\n'
        '7. 什么都不确定时,返回 {"action":{"action":"observe"},"confidence":0.3,"reason":"再观察一次"}。\n'
    )


def _extract_json(text: str) -> dict | None:
    if not text:
        return None
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        return None
    try:
        obj = json.loads(match.group(0))
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def _call_model(prompt: str) -> dict | None:
    """经共享 _llm 口子发提示词,取回文本并抠出 JSON 对象。换厂商/换 key 只改 env。"""
    text = _chat(prompt, max_tokens=400)
    if not text:
        return None
    return _extract_json(text)


def plan(**context):
    """registry 契约入口(ReactLoop 调用)。返回 None = 让确定性层接管(默认行为)。"""
    if not _enabled():
        return None  # 显式关:离线/零成本/可复现铁律不破
    goal = str(context.get("goal") or context.get("instruction") or "")
    observation = context.get("observation") or {}
    history = context.get("history") or []
    controls = _control_names(observation)
    fields = _field_labels(observation)
    if not controls and not fields and not (observation.get("tables") or observation.get("rows")):
        return None  # 页面上没有任何可操作对象,不浪费一次调用
    proposal = _call_model(_prompt(goal, observation, controls, fields, _history_brief(history)))
    if not isinstance(proposal, dict):
        return None
    action = proposal.get("action")
    if isinstance(action, str):
        action = {"action": action}
    if not isinstance(action, dict) or action.get("action") not in _ALLOWED:
        return None
    # 交回 core react_loop 二次校验(normalize_proposal + SAFE_PROVIDER_ACTIONS + grounding)。
    return {"action": action,
            "confidence": proposal.get("confidence", 0.6),
            "reason": str(proposal.get("reason") or "react planner selected a safe grounded action")}


register("ui_react_planner", "default", plan)
