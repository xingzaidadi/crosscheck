"""真实 LLM-backed Oracle 抽取器插件(可选,默认关、显式开)。

把用例预期的中文散文喂模型,要求它抽成 core.oracle.py 格式的**结构化断言**
(subject/operator/expected/layer),覆盖确定性正则抽不出的 ui/db 层语义预期。

与 ui_planner.py 同构的铁律:
  - 默认关(ORACLE_LLM=1 才真调模型);缺任一前提 → 返回 [] → scripts/oracle_autogen.py
    自动降级档位A(确定性),离线/零成本/可复现铁律不破。
  - 产物一律候选:调用方(oracle_autogen.run)已强制 status=candidate,绝不自动过闸。
  - operator 限 core.oracle 支持的白名单;subject 为点路径;杜撰的算子被丢弃。
  - 只抽取、不执行、不碰网络以外的副作用。

启用方式:
  1. 环境变量 ORACLE_LLM=1               —— 显式总开关(不设=永远降级档位A)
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

# 只认 core.oracle.py 支持的算子(与 _SUPPORTED_OPERATORS 对齐);模型给别的就丢。
_ALLOWED_OPS = {"equals", "not_equals", "contains", "exists", "matches", "gte", "lte", "in"}
_ALLOWED_LAYERS = {"ui", "api", "db"}


def _enabled() -> bool:
    return os.environ.get("ORACLE_LLM", "").strip() in {"1", "true", "yes", "on"}


def _prompt(expected_text: str, case_id: str) -> str:
    return (
        "你是接口/数据测试的断言抽取器。把下面用例的『预期结果』散文,抽成结构化断言,"
        "供自动化框架逐条判定。\n\n"
        f"用例ID: {case_id}\n"
        f"预期结果(散文):\n{expected_text}\n\n"
        "抽取规则:\n"
        "1. 只输出一个 JSON 数组,不要任何解释、不要代码围栏。\n"
        '2. 每条形如 {"layer":"api|ui|db","subject":"点路径","operator":"equals|exists|contains|matches|in|gte|lte|not_equals","expected":<值或null>}。\n'
        "3. layer:接口返回判定用 api(如 code/状态/字段值);页面可见性判定用 ui;库落数据判定用 db。\n"
        "4. subject 用点路径(如 data.requestStatus、response.code);expected 能确定就填,"
        '不能确定(如"生成单号"只能判存在)用 operator=exists、expected=null。\n'
        "5. 只抽**可确定性判定**的预期;模糊的、主观的(如\"体验良好\")不要抽。\n"
        "6. 抽不出任何结构化断言时返回 []。\n"
    )


def _call_model(prompt: str) -> list | None:
    """经共享 _llm 口子发提示词,取回文本并抠出 JSON 数组。换厂商/换 key 只改 env。"""
    text = _chat(prompt, max_tokens=800)
    if not text:
        return None
    return _extract_json_array(text)


def _extract_json_array(text: str) -> list | None:
    """从模型输出里抠出第一个 JSON 数组(容忍围栏/解释)。"""
    if not text:
        return None
    match = re.search(r"\[.*\]", text, re.S)
    if not match:
        return None
    try:
        obj = json.loads(match.group(0))
    except ValueError:
        return None
    return obj if isinstance(obj, list) else None


def extract(**context):
    """registry 契约入口:plan(expected_text=..., case_id=...) -> list[dict] 候选。

    返回 [] 或 None = 让 scripts/oracle_autogen.py 降级档位A(确定性)。默认行为即此。
    """
    if not _enabled():
        return []  # 显式关:离线/零成本/可复现铁律不破
    text = str(context.get("expected_text") or "").strip()
    case_id = str(context.get("case_id") or "")
    if not text:
        return []
    raw = _call_model(_prompt(text, case_id))
    if not isinstance(raw, list):
        return []
    out = []
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        layer = str(item.get("layer") or "").lower()
        op = str(item.get("operator") or "").lower()
        subject = str(item.get("subject") or "").strip()
        if layer not in _ALLOWED_LAYERS or op not in _ALLOWED_OPS or not subject:
            continue  # 杜撰的 layer/算子/空 subject 一律丢
        out.append({
            "id": f"llm-{layer}-{i+1}",
            "layer": layer, "subject": subject, "operator": op,
            "expected": item.get("expected"),
            "confidence": 0.5,  # LLM 抽取统一中置信,人审前不拔高
            "source": f"llm:{case_id}",
            "status": "candidate",
        })
    return out


register("oracle_extractor", "default", extract)
