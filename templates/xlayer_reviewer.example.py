"""真实 LLM-backed 跨层一致性语义复核器插件(xlayer 档位B,可选,默认关、显式开)。

crosscheck 的跨层判定(reconciler 接口↔库对账、oracle 断言)是**字面/严格值比对**:
接口层常给 camelCase/枚举码(COMPLETED)/ISO 时间,库层给 snake_case/中文状态(已完成)/
DB 时间戳——『语义等价但字面不等』处系统性误报 false mismatch。本插件判"接口值与库值
是否语义等价",补这层盲区。

与 spec_reviewer.py / oracle_extractor.py 同构的铁律:
  - 默认关(XLAYER_LLM=1 才真调模型);缺任一前提 → 返回 None → core.xlayer_review 自动降级
    确定性 base(默认 needs_human_review,不臆断等价),离线/零成本/可复现铁律不破。
  - 软门旁路:只产复核候选,绝不改 ReconcileResult.consistent / oracle.passed——真不一致仍 FAIL 暴露。
  - 只复核、不执行;杜撰的 status → 归一;非法 JSON → None。
  - 可复现靠调用方:core.xlayer_review.freeze_review 把结果冻结进快照,判定只从快照读回,
    绝不重调模型。本插件只负责"生成快照"那一次性离线动作里的真实模型调用。

启用方式(三者齐备才真调模型):
  1. 环境变量 XLAYER_LLM=1                 —— 显式总开关(不设=永远降级 base)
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

_STATUS_OK = "semantic_equivalent"
_STATUS_REVIEW = "needs_human_review"


def _enabled() -> bool:
    return os.environ.get("XLAYER_LLM", "").strip() in {"1", "true", "yes", "on"}


def _prompt(context: dict) -> str:
    return (
        "你是跨层一致性验证的语义复核器。下面一个字段在『接口返回』与『数据库』两层取值"
        "**字面不相等**,判定它们是否**语义等价**(即指向同一真实值,只是表征不同)。\n"
        "语义等价的常见情形:枚举码与其中文/本地化文案(COMPLETED 与 已完成)、"
        "日期/时间的不同格式、金额精度或千分位、ID 的大小写/前导零、布尔的 1/true/是。\n"
        "**存疑就判待人审,绝不臆断等价**——真不一致必须暴露,不得和稀泥救回。\n\n"
        f"字段: {context.get('field','')}\n"
        f"主键/定位: {context.get('pk','')}\n"
        f"接口返回值: {context.get('api_value')!r}\n"
        f"数据库值: {context.get('db_value')!r}\n\n"
        "判定规则:\n"
        "1. 只输出一个 JSON 对象,不要任何解释、不要代码围栏。\n"
        '2. 形如 {"status":"semantic_equivalent|needs_human_review",'
        '"semantic_equivalent":true|false,"reasons":["..."]}。\n'
        "3. 两值确为同一真实值的不同表征 → status=semantic_equivalent、semantic_equivalent=true。\n"
        "4. 两值可能是真实的不一致,或无法确信等价 → status=needs_human_review、"
        "semantic_equivalent=false,并在 reasons 说明。\n"
        "5. 不编造字段未提供的信息。\n"
    )


def _call_model(prompt: str) -> dict | None:
    """经共享 _llm 口子发提示词,取回文本并抠出 JSON 对象。换厂商/换 key 只改 env。"""
    text = _chat(prompt, max_tokens=500)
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
    """registry 契约入口:review(field=..., api_value=..., db_value=..., pk=...) -> dict|None。

    返回 None = 让 core.xlayer_review 降级确定性 base(待人审)。默认行为即此(未显式开)。
    """
    if not _enabled():
        return None   # 显式关:离线/零成本/可复现铁律不破
    raw = _call_model(_prompt(context))
    if not isinstance(raw, dict):
        return None
    status = str(raw.get("status") or "").lower()
    equivalent = bool(raw.get("semantic_equivalent", status == _STATUS_OK))
    if status not in {_STATUS_OK, _STATUS_REVIEW}:
        status = _STATUS_OK if equivalent else _STATUS_REVIEW
    return {
        "status": status,
        "semantic_equivalent": equivalent,
        "tier": "llm",
        "confidence": 0.5,    # LLM 复核统一中置信,人审前不拔高
        "source": f"llm:{context.get('field','')}",
        "reasons": [str(r) for r in (raw.get("reasons") or []) if str(r).strip()],
    }


register("xlayer_reviewer", "default", review)
