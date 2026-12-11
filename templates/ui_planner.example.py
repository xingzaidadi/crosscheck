"""真实 LLM-backed UI planner 插件(可选,默认关、显式开)。

把自然语言用例意图 + 当前页面可见控件喂给模型,要求它只返回**一条**白名单
JSON 动作。core 侧会再用 provider.normalize_proposal + planner._provider_action_is_safe
二次校验(禁 selector/xpath/javascript、禁不可见控件、禁危险写操作),所以这里即便
模型乱答也点不出格。

启用方式:
  1. 环境变量 UI_PLANNER_LLM=1          —— 显式总开关(不设=永远回退,离线铁律)
  2. provider 口子(换厂商/换 key 全在 env,见 _llm.py):LLM_PROVIDER / *_BASE_URL /
     *_API_KEY / LLM_MODEL。本插件**不再自带** Anthropic urllib 代码,统一走共享
     `_llm.chat`——后续换其他模型 key 只改 env,不动本文件。

模型/端点/鉴权由共享 _llm 口子按 env 决定。全程标准库,无需安装任何 SDK。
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

# 只允许模型从这些**可观测、无副作用**的动作里选(与 core SAFE_PROVIDER_ACTIONS 对齐)。
_ALLOWED = {"click", "observe", "open_first_record", "go_to_page", "press",
            "text", "number", "textarea", "select", "search_select", "date"}


def _enabled() -> bool:
    return os.environ.get("UI_PLANNER_LLM", "").strip() in {"1", "true", "yes", "on"}


def _control_names(observation: dict) -> list[str]:
    names = []
    for item in observation.get("controls") or []:
        name = str(item.get("text") or item.get("label") or item.get("name") or "").strip()
        if name and name not in names:
            names.append(name)
    return names[:60]


def _field_labels(observation: dict) -> list[str]:
    labels = []
    for item in observation.get("fields") or []:
        label = str(item.get("label") or item.get("name") or "").strip()
        if label and label not in labels:
            labels.append(label)
    return labels[:40]


def _prompt(instruction: str, desired: dict, controls: list[str], fields: list[str]) -> str:
    return (
        "你是 UI 测试代理的只读导航规划器。目标是在当前页面上,为达成用例意图选出"
        "**下一个最安全、可观测的动作**。\n\n"
        f"用例意图(自然语言): {instruction}\n"
        f"当前想达成的目标动作: {json.dumps(desired, ensure_ascii=False)}\n"
        f"页面可见控件(只能从中选 text,一字不差): {json.dumps(controls, ensure_ascii=False)}\n"
        f"页面可见输入框标签(select/text 类动作只能从中选 label): {json.dumps(fields, ensure_ascii=False)}\n\n"
        "硬规则:\n"
        "1. 只输出一个 JSON 对象,不要任何解释、不要代码围栏。\n"
        '2. 形如 {"action":{"action":"click","text":"<可见控件原文>"},"confidence":0.0~1.0,"reason":"为何选它"}。\n'
        "3. text/label 必须与上面列表里的某一项**完全一致**,不得杜撰、不得改写。\n"
        "4. 禁止输出 selector / xpath / javascript / url 等字段;禁止删除/作废/提交等写操作。\n"
        "5. 若没有可观测的安全动作,返回 {\"action\":{\"action\":\"observe\"},\"confidence\":0.3,\"reason\":\"仅观察\"}。\n"
    )


def _call_model(prompt: str) -> dict | None:
    """经共享 _llm 口子发提示词,取回文本并抠出 JSON 对象。换厂商/换 key 只改 env。"""
    text = _chat(prompt, max_tokens=300)
    if not text:
        return None
    return _extract_json(text)


def _extract_json(text: str) -> dict | None:
    """从模型输出里抠出第一个 JSON 对象(容忍它多嘴加了围栏或解释)。"""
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


def plan(**context):
    """registry 契约入口。返回 None = 让确定性语义层接管(默认行为)。"""
    if not _enabled():
        return None  # 显式关:离线/零成本/可复现铁律不破
    observation = context.get("observation") or {}
    desired = context.get("desired_action") or {}
    instruction = str(context.get("instruction") or "")
    controls = _control_names(observation)
    if not controls and not _field_labels(observation):
        return None  # 没有可选控件,不浪费一次调用
    proposal = _call_model(_prompt(instruction, desired, controls, _field_labels(observation)))
    if not isinstance(proposal, dict):
        return None
    action = proposal.get("action")
    if isinstance(action, str):
        action = {"action": action}
    if not isinstance(action, dict) or action.get("action") not in _ALLOWED:
        return None
    # 交回 core 二次校验(normalize_proposal + _provider_action_is_safe)后才可能执行。
    return {"action": action,
            "confidence": proposal.get("confidence", 0.6),
            "reason": str(proposal.get("reason") or "llm planner selected a safe visible action")}


register("ui_planner", "default", plan)
