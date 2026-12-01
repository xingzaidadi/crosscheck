"""真实 LLM-backed CP-1' 语义复核器插件(档位B,可选,默认关、显式开)。

把『用例原文(steps/expected/title)』与『转出的操作(ui/request/endpoints/assertions)』
一起喂模型,判定**转出操作是否忠实于用例原意**——补档位A词法覆盖的语义盲区
(用例"下单" vs spec"提交订单",词面零重合被档位A 误报"覆盖不足/臆造")。

与 oracle_extractor.py / ui_planner.py 同构的铁律:
  - 默认关(SPEC_LLM=1 才真调模型);缺任一前提 → 返回 None → spec_checker 自动降级
    档位A(词法覆盖),离线/零成本/可复现铁律不破。
  - 产物一律候选:confidence=0.5、tier="llm";最终信不信由人审(软门)。
  - 只复核、不执行、不改 exec_spec;杜撰的 status → 归一;非法 JSON → None。
  - 可复现靠调用方:spec_checker.freeze_review 把结果冻结进快照,判定只从快照读回,
    绝不重调模型。本插件只负责"生成快照"那一次性离线动作里的真实模型调用。

启用方式(三者齐备才真调模型):
  1. 环境变量 SPEC_LLM=1                  —— 显式总开关(不设=永远降级档位A)
  2. 环境变量 ANTHROPIC_BASE_URL          —— Anthropic 兼容网关地址(本机已注入)
  3. (可选)ANTHROPIC_API_KEY             —— 网关需鉴权时才带;本地网关免 key 可留空

模型/端点/鉴权由共享 _llm 口子按 env 决定(换厂商/换 key 只改 env,不动本文件)。
全程标准库,无需安装任何 SDK。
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

_STATUS_OK = "semantic_ok"
_STATUS_REVIEW = "needs_human_review"


def _enabled() -> bool:
    return os.environ.get("SPEC_LLM", "").strip() in {"1", "true", "yes", "on"}


def _prompt(context: dict) -> str:
    operation = {
        "ui": context.get("ui") or {},
        "request": context.get("request") or {},
        "endpoints": context.get("endpoints") or [],
        "assertions": context.get("assertions") or {},
    }
    return (
        "你是测试用例的语义复核器。判定下面『转出的自动化操作』是否**忠实于用例原意**。\n"
        "只看语义是否对齐,不计较措辞是否逐字相同(如'下单'与'提交订单'语义一致即忠实)。\n\n"
        f"用例ID: {context.get('case_id','')}\n"
        f"用例标题: {context.get('title','')}\n"
        f"用例步骤(原文): {context.get('steps','')}\n"
        f"用例预期(原文): {context.get('expected','')}\n\n"
        f"转出的操作(JSON):\n{json.dumps(operation, ensure_ascii=False)}\n\n"
        "判定规则:\n"
        "1. 只输出一个 JSON 对象,不要任何解释、不要代码围栏。\n"
        '2. 形如 {"status":"semantic_ok|needs_human_review","faithful":true|false,'
        '"reasons":["..."],"semantic_gaps":["..."]}。\n'
        "3. 操作语义忠实于用例原意(含同义表达)→ status=semantic_ok、faithful=true。\n"
        "4. 操作遗漏了用例要求的关键动作/预期,或引入了用例没有的操作 → "
        "status=needs_human_review、faithful=false,并在 reasons/semantic_gaps 说明。\n"
        "5. 只做语义忠实度判定,不编造用例未提及的事实。\n"
    )


def _call_model(prompt: str) -> dict | None:
    """经共享 _llm 口子发提示词,取回文本并抠出 JSON 对象。换厂商/换 key 只改 env。"""
    text = _chat(prompt, max_tokens=600)
    if not text:
        return None
    return _extract_json_object(text)


def _extract_json_object(text: str) -> dict | None:
    """从模型输出里抠出第一个 JSON 对象(容忍围栏/解释)。"""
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


def review(**context):
    """registry 契约入口:review(case_id=..., steps=..., expected=..., ui=..., ...) -> dict|None。

    返回 None = 让 core.spec_checker 降级档位A(词法覆盖)。默认行为即此(未显式开)。
    """
    if not _enabled():
        return None   # 显式关:离线/零成本/可复现铁律不破
    raw = _call_model(_prompt(context))
    if not isinstance(raw, dict):
        return None
    status = str(raw.get("status") or "").lower()
    faithful = bool(raw.get("faithful", status == _STATUS_OK))
    if status not in {_STATUS_OK, _STATUS_REVIEW}:
        status = _STATUS_OK if faithful else _STATUS_REVIEW
    return {
        "status": status,
        "faithful": faithful,
        "tier": "llm",
        "confidence": 0.5,    # LLM 复核统一中置信,人审前不拔高
        "source": f"llm:{context.get('case_id','')}",
        "reasons": [str(r) for r in (raw.get("reasons") or []) if str(r).strip()],
        "semantic_gaps": [str(g) for g in (raw.get("semantic_gaps") or []) if str(g).strip()],
    }


register("spec_reviewer", "default", review)
