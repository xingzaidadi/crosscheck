"""可选 LLM 编译 pass:把 NOT_OBSERVABLE 预期转成受限枚举断言。

设计约束(与确定性编译保持一致):
  * 默认关闭——不传 llm 时 compile_case_with_llm 与 compile_case 完全等价;
  * 模型只输出「行 → kind/value」提案,kind 必须是编译器已知的枚举;
  * 提案必须精确命中一条 NOT_OBSERVABLE 原文行,否则拒收,绝不猜;
  * 应用结果留审计(applied/rejected),人工可复核;
  * 不在提示词里放账号、密码、令牌等任何凭据或前置环境细节。
"""
from __future__ import annotations

import copy
import json
import os
import re
import urllib.request

from core.case_compile import _oracle_from, compile_case
from core.oracle_kinds import KIND_MAP as _KIND_MAP

ALLOWED_KINDS = sorted(_KIND_MAP)
_KIND_GUIDE = {
    "visibility": "页面上可见某段文字(引号里的文案/字段名取 value)",
    "text_contains": "页面可见文字包含某片段",
    "text_matches": "页面可见文字匹配正则(value 填正则)",
    "field_value_equals": "某字段的值等于某值(value 填字段名,expected 填期望值)",
    "count": "列表/合计条数等于 value(数字)",
    "list_total": "分页总数(页面“共 N 条”)等于 value(数字)",
    "page_size": "每页条数等于 value(数字)",
    "pagination_page": "当前页码等于 value(数字)",
    "selected_row_count": "已勾选行数等于 value(数字)",
    "url_contains": "地址严格匹配 value(路径按段边界、查询参数逐 key 比对)",
    "validation_message": "页面提示/报错文案与 value 整段相等(整节点严格匹配)",
    "readonly": "页面只读、无编辑入口(value 填 page)",
    "enabled": "控件可用/禁用(value 填控件名)",
    "status_groups": "状态分组展示(value 填 status)",
    "filter_controls": "筛选控件生效(value 填 query)",
}
_NUMERIC_KINDS = {"count", "list_total", "page_size", "pagination_page", "selected_row_count"}

SYSTEM_PROMPT = (
    "你是 UI 测试用例的编译助手。任务:对给定的“未解析预期”逐行判断能否转成"
    "受限枚举断言。只能使用 allowed_kinds 里的 kind;不确定就跳过该行。"
    "只输出 JSON 数组,元素形如 "
    '{"line": "原始行", "kind": "visibility", "value": "…", "reason": "…"}。'
    "line 必须与给出的未解析行完全一致;不要编造原文没有的信息,不要输出解释性文字。"
)


def build_prompt(case: dict) -> list[dict]:
    """只带用例原文与未解析行,不带前置环境、账号或证据。"""
    unresolved = [str(issue.get("line") or "")
                  for issue in case.get("issues") or []
                  if issue.get("code") == "NOT_OBSERVABLE" and issue.get("line")]
    source = case.get("source") or {}
    payload = {
        "title": case.get("title", ""),
        "steps": source.get("steps", ""),
        "expected": source.get("expected", ""),
        "unresolved": unresolved,
        "allowed_kinds": ALLOWED_KINDS,
        "kind_guide": {kind: _KIND_GUIDE[kind] for kind in ALLOWED_KINDS if kind in _KIND_GUIDE},
    }
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


def parse_proposals(text: str) -> list[dict]:
    """从模型输出里取出 JSON 数组;容忍 ```json 围栏与前后废话。"""
    body = str(text or "").strip()
    start, end = body.find("["), body.rfind("]")
    if start == -1 or end <= start:
        return []
    try:
        data = json.loads(body[start:end + 1])
    except ValueError:
        return []
    if not isinstance(data, list):
        return []
    proposals = []
    for item in data:
        if not isinstance(item, dict):
            continue
        cleaned = {key: item[key] for key in ("line", "kind", "value", "reason")
                   if key in item and item[key] not in (None, "")}
        if cleaned:
            proposals.append(cleaned)
    return proposals


def _proposal_oracle(proposal: dict) -> dict | None:
    """把提案转成与 intent 同构的对象,复用确定性映射;非法即 None。"""
    kind = str(proposal.get("kind") or "")
    value = str(proposal.get("value") or "").strip()
    if kind not in _KIND_MAP or not value:
        return None
    if kind in _NUMERIC_KINDS and not value.isdigit():
        return None
    expected = proposal.get("expected", True)
    oracle = type("ProposalOracle", (), {})()
    oracle.kind = kind
    oracle.value = value
    oracle.expected = expected
    oracle.source = str(proposal.get("line") or "")
    oracle.fields = []
    oracle.to_dict = lambda: {"kind": kind, "value": value, "expected": expected,
                              "source": oracle.source, "fields": [],
                              "proposed_by": "llm"}
    return _oracle_from(oracle, oracle.source)


def apply_proposals(case: dict, issues: list[dict], proposals: list[dict]) -> dict:
    """校验并应用提案;返回新合同 + applied/rejected/already_resolved 审计,不改入参。

    ``already_resolved`` 是确定性编译器已经覆盖的行:提案没有用上,但也不算
    非法提案——它说明确定性能力已经补上了这一块,不应混进 rejected。
    """
    result_case = copy.deepcopy(case)
    eligible = {str(issue.get("line") or "") for issue in result_case.get("issues") or []
                if issue.get("code") == "NOT_OBSERVABLE" and issue.get("line")}
    covered = {str(oracle.get("source") or "")
               for oracle in result_case.get("oracles") or []}
    applied: list[dict] = []
    rejected: list[dict] = []
    already_resolved: list[dict] = []
    consumed: set[str] = set()
    for proposal in proposals or []:
        line = str(proposal.get("line") or "") if isinstance(proposal, dict) else ""
        if not line or line not in eligible:
            if line and line in covered:
                already_resolved.append({"proposal": proposal,
                                         "reason": "确定性规则已覆盖该行,提案未使用"})
            else:
                rejected.append({"proposal": proposal, "reason": "line 不在未解析预期中"})
            continue
        if line in consumed:
            rejected.append({"proposal": proposal, "reason": "同一行重复提案"})
            continue
        oracle = _proposal_oracle(proposal)
        if oracle is None:
            rejected.append({"proposal": proposal, "reason": "kind 不在允许枚举或取值非法"})
            continue
        result_case["oracles"].append(oracle)
        consumed.add(line)
        applied.append({"line": line, "kind": proposal.get("kind"), "value": proposal.get("value")})
    if applied:
        for index, oracle in enumerate(result_case["oracles"], 1):
            oracle["id"] = f"A-{index:03d}"
        result_case["issues"] = [issue for issue in result_case.get("issues") or []
                                 if not (issue.get("code") == "NOT_OBSERVABLE"
                                         and issue.get("line") in consumed)]
        messages = {issue["message"] for issue in result_case["issues"]}
        result_case["open_questions"] = [question for question in result_case.get("open_questions") or []
                                         if question in messages]
    return {"case": result_case, "applied": applied, "rejected": rejected,
            "already_resolved": already_resolved}


def compile_case_with_llm(raw, base_url: str, llm=None) -> tuple[dict, list[dict], dict]:
    """确定性编译 + 可选 LLM 提案。llm(messages) -> 模型输出文本。"""
    case, issues = compile_case(raw, base_url)
    if llm is None:
        return case, issues, {"applied": 0, "rejected": [], "already_resolved": [],
                              "enabled": False}
    proposals = parse_proposals(llm(build_prompt(case)))
    result = apply_proposals(case, issues, proposals)
    audit = {"applied": len(result["applied"]), "rejected": result["rejected"],
             "already_resolved": result["already_resolved"],
             "enabled": True, "proposals": len(proposals)}
    return result["case"], result["case"]["issues"], audit


def _parse_custom_headers(raw: str) -> dict[str, str]:
    """ANTHROPIC_CUSTOM_HEADERS:每行 `Name: Value` → 请求头字典(空行/无冒号行忽略)。"""
    out: dict[str, str] = {}
    for line in str(raw or "").splitlines():
        name, sep, value = line.partition(":")
        name, value = name.strip(), value.strip()
        if sep and name and value:
            out[name] = value
    return out


def resolve_llm_config(env: dict | None = None, *, base_url: str = "", api_key: str = "",
                       auth_token: str = "", model: str = "",
                       custom_headers: dict | None = None) -> dict:
    """统一 LLM 配置解析:显式参数 > VTA_LLM_* > ANTHROPIC_*,端点统一 /v1/messages。

    优先级(方案 2.3):
      base   : 参数 → VTA_LLM_BASE_URL → ANTHROPIC_BASE_URL
      model  : 参数 → VTA_LLM_MODEL → ANTHROPIC_MODEL → ANTHROPIC_CUSTOM_MODEL_OPTION
      auth   : 参数 auth_token → VTA_LLM_AUTH_TOKEN → VTA_LLM_API_KEY(旧行为,按 Bearer)
               → ANTHROPIC_AUTH_TOKEN(Authorization: Bearer)
               否则 参数 api_key → ANTHROPIC_API_KEY(x-api-key)
      headers: ANTHROPIC_CUSTOM_HEADERS,再被显式 custom_headers 覆盖
    """
    source = os.environ if env is None else env

    def _get(key: str) -> str:
        return str(source.get(key) or "").strip()

    base = (base_url or _get("VTA_LLM_BASE_URL") or _get("ANTHROPIC_BASE_URL")).strip().rstrip("/")
    name = (model or _get("VTA_LLM_MODEL") or _get("ANTHROPIC_MODEL")
            or _get("ANTHROPIC_CUSTOM_MODEL_OPTION"))
    token = auth_token or _get("VTA_LLM_AUTH_TOKEN") or _get("VTA_LLM_API_KEY") \
        or _get("ANTHROPIC_AUTH_TOKEN")
    key = api_key or ("" if token else _get("ANTHROPIC_API_KEY"))
    headers = _parse_custom_headers(_get("ANTHROPIC_CUSTOM_HEADERS"))
    if custom_headers:
        headers.update({str(k): str(v) for k, v in custom_headers.items()})
    endpoint = ""
    if base:
        if base.endswith("/v1/messages"):
            endpoint = base
        elif base.endswith("/v1"):
            endpoint = f"{base}/messages"
        else:
            endpoint = f"{base}/v1/messages"
    return {"base_url": base, "endpoint": endpoint, "model": name,
            "auth_token": token, "api_key": key, "custom_headers": headers,
            "configured": bool(endpoint and name)}


def _anthropic_payload(messages: list[dict], model: str, max_tokens: int) -> dict:
    """把 system 消息抽到顶层 system 字段,其余按 user/assistant 原样传给 /v1/messages。"""
    system_parts: list[str] = []
    chat: list[dict] = []
    for message in messages or []:
        role = str(message.get("role") or "user")
        content = message.get("content")
        if role == "system":
            if content:
                system_parts.append(str(content))
            continue
        chat.append({"role": "assistant" if role == "assistant" else "user",
                     "content": content})
    payload: dict = {"model": model, "max_tokens": int(max_tokens), "messages": chat}
    if system_parts:
        payload["system"] = "\n\n".join(system_parts)
    return payload


def _extract_text(payload: dict) -> str:
    """解析 /v1/messages 响应:content[].text 拼接;兼容 choices[0].message.content。"""
    blocks = payload.get("content")
    if isinstance(blocks, list):
        texts = [str(block.get("text") or "") for block in blocks
                 if isinstance(block, dict) and block.get("type", "text") == "text"]
        if texts:
            return "".join(texts)
    choices = payload.get("choices")
    if isinstance(choices, list) and choices:
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        if isinstance(message, dict):
            return str(message.get("content") or "")
    return ""


def llm_from_env(messages: list[dict], *, base_url: str = "", api_key: str = "",
                 auth_token: str = "", model: str = "", custom_headers: dict | None = None,
                 timeout: float = 60, max_tokens: int = 1024, env: dict | None = None) -> str:
    """统一 LLM 适配器:复用当前环境 Claude(ANTHROPIC_*),端点 /v1/messages。

    未配置地址/模型时明确拒绝,不发请求(上层降级到确定性规则)。
    """
    config = resolve_llm_config(env, base_url=base_url, api_key=api_key,
                                auth_token=auth_token, model=model,
                                custom_headers=custom_headers)
    if not config["configured"]:
        raise RuntimeError(
            "未配置 LLM(需要 ANTHROPIC_BASE_URL/ANTHROPIC_MODEL 或 VTA_LLM_BASE_URL/VTA_LLM_MODEL),"
            "LLM 编译 pass 保持关闭")
    headers = {"content-type": "application/json", "anthropic-version": "2023-06-01"}
    if config["auth_token"]:
        headers["Authorization"] = f"Bearer {config['auth_token']}"
    elif config["api_key"]:
        headers["x-api-key"] = config["api_key"]
    headers.update(config["custom_headers"])
    body = json.dumps(_anthropic_payload(messages, config["model"], max_tokens)).encode("utf-8")
    request = urllib.request.Request(config["endpoint"], data=body, headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    return _extract_text(payload)


def openai_compatible_llm(messages: list[dict], *, base_url: str = "", api_key: str = "",
                          model: str = "", timeout: float = 60) -> str:
    """兼容旧名:已按方案 2.3 统一到 /v1/messages(ANTHROPIC_* 回退)。新代码请用 llm_from_env。"""
    return llm_from_env(messages, base_url=base_url, api_key=api_key, model=model,
                        timeout=timeout)
