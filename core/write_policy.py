"""Validate explicit, bounded write-test permissions.

The browser runner must never infer a cleanup scope from prose.  A write
scope is a small declarative contract carried in the run report and attached
to every mutating case.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, asdict
from typing import Any


# 写操作默认放开:无人值守跑测试时,写用例不该先被"未授权"卡成 NEEDS_INPUT。
# 关闭只有两条显式路径:--read-only / --no-allow-write(或 risk_policy=read_only)。
# 破坏性动作(删除/作废)仍默认拦截,必须额外 --allow-destructive 才放行。
DEFAULT_RISK_POLICY = "authorized_write"
DEFAULT_WRITE_SCOPE = (
    "environment=test; marker=AUTOTEST; "
    "actions=create,update,submit,upload,import,publish; "
    "cleanup=按 AUTOTEST 标记核对并清理本批测试数据"
)


def effective_write_policy(risk_policy: str | None = None,
                           allow_write: bool | None = None,
                           write_scope: str | None = None) -> tuple[str, bool, str]:
    """把三个写开关归一化成 (risk_policy, allow_write, write_scope)。

    - 默认 authorized_write + 允许写 + 默认 scope;
    - risk_policy=read_only 或 allow_write=False 显式关闭;
    - 显式给的 scope 原样保留,空串才补默认 scope。
    """
    policy = str(risk_policy or DEFAULT_RISK_POLICY).strip() or DEFAULT_RISK_POLICY
    if policy not in {"read_only", "authorized_write"}:
        policy = DEFAULT_RISK_POLICY
    scope = str(write_scope or "").strip()
    if policy == "read_only":
        return "read_only", False, scope
    allowed = True if allow_write is None else bool(allow_write)
    if allowed and not scope:
        scope = DEFAULT_WRITE_SCOPE
    return policy, allowed, scope


def normalize_write_args(args: Any) -> Any:
    """就地归一化 CLI/脚本入参,让所有入口共享同一套写默认值。

    缺省属性视为"未指定"→ 默认放开;``read_only=True`` 强制关闭。
    """
    risk_policy = getattr(args, "risk_policy", None)
    allow_write = getattr(args, "allow_write", None)
    if getattr(args, "read_only", False):
        risk_policy, allow_write = "read_only", False
    policy, allowed, scope = effective_write_policy(
        risk_policy, allow_write, getattr(args, "write_scope", None))
    args.risk_policy = policy
    args.allow_write = allowed
    args.write_scope = scope
    return args


@dataclass(frozen=True)
class WritePolicy:
    environment: str
    marker: str
    allowed_actions: tuple[str, ...]
    cleanup: str
    actor: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def parse_write_scope(value: str | dict[str, Any] | None) -> WritePolicy | None:
    if isinstance(value, dict):
        data = value
    else:
        text = str(value or "").strip()
        if not text:
            return None
        data: dict[str, Any] = {}
        for key, raw in re.findall(r"(environment|env|marker|actions?|cleanup|actor)\s*[:=]\s*([^;]+)", text, re.I):
            data["environment" if key.lower() in {"environment", "env"} else
                 "allowed_actions" if key.lower().startswith("action") else key.lower()] = raw.strip()
        if not data:
            data = {"environment": text, "marker": "", "allowed_actions": [], "cleanup": ""}
    actions = data.get("allowed_actions", data.get("actions", []))
    if isinstance(actions, str):
        actions = tuple(item.strip() for item in re.split(r"[,，/|]", actions) if item.strip())
    else:
        actions = tuple(str(item).strip() for item in actions or [] if str(item).strip())
    return WritePolicy(environment=str(data.get("environment") or "").strip(),
                       marker=str(data.get("marker") or "").strip(),
                       allowed_actions=actions,
                       cleanup=str(data.get("cleanup") or "").strip(),
                       actor=str(data.get("actor") or "").strip())


def validate_write_policy(value: str | dict[str, Any] | None) -> list[dict[str, str]]:
    policy = parse_write_scope(value)
    if policy is None:
        return [{"field": "write_scope", "message": "写操作必须提供环境、数据标记、允许动作和清理策略"}]
    errors = []
    if not policy.environment:
        errors.append({"field": "environment", "message": "必须明确非生产测试环境"})
    if not policy.marker or len(policy.marker) < 3:
        errors.append({"field": "marker", "message": "必须提供至少 3 个字符的测试数据标记"})
    if not policy.allowed_actions:
        errors.append({"field": "allowed_actions", "message": "必须列出允许的写操作"})
    if not policy.cleanup:
        errors.append({"field": "cleanup", "message": "必须提供清理、撤回或补偿策略"})
    if re.search(r"prod|生产|线上", policy.environment, re.I):
        errors.append({"field": "environment", "message": "禁止在生产环境执行 UI 写测试"})
    return errors
