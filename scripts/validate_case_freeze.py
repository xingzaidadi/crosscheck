"""校验三系统 × 20 用例冻结清单（P0-3）。

校验项对齐 release-policy.yaml 的 external 与 owner_approval 口径：
  - systems >= 3；每系统 cases >= 20；
  - 业务域去重 >= 3；ui_kit 去重 >= 2；
  - 每系统用例 layers 并集覆盖 ui/api/db；
  - auth_mode 至少 1 个 credential 且至少 1 个 sso/mfa/manual；
  - signed_off 同时含 test_architecture_owner 与 release_manager，且各带 name 与 signed_at；
  - case_id 全局唯一；priority 属于 {P0,P1,P2,P3}；layers 非空且为 {ui,api,db} 子集。

用法：
  python scripts/validate_case_freeze.py [--input <yaml>] [--output <json>]
缺省输入为 docs/three-system-case-list.template.yaml；ok 时退出码 0，否则 1。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DEFAULT_INPUT = ROOT / "docs" / "three-system-case-list.template.yaml"

REQUIRED_SIGNERS = ("test_architecture_owner", "release_manager")
MIN_SYSTEMS = 3
MIN_CASES_PER_SYSTEM = 20
MIN_BUSINESS_DOMAINS = 3
MIN_UI_KITS = 2
REQUIRED_LAYERS = ("ui", "api", "db")
VALID_LAYERS = frozenset(REQUIRED_LAYERS)
VALID_AUTH_MODES = ("credential", "sso", "mfa", "manual")
PRIMARY_AUTH_MODES = frozenset({"credential"})
SECONDARY_AUTH_MODES = frozenset({"sso", "mfa", "manual"})
VALID_PRIORITIES = ("P0", "P1", "P2", "P3")


def _non_empty(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def validate_freeze(data: dict) -> list[str]:
    """校验冻结核对清单；返回错误列表（空列表表示通过）。"""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["冻结清单必须是 YAML/JSON 映射对象"]

    systems = data.get("systems")
    if not isinstance(systems, list):
        errors.append("systems 必须是列表")
        systems = []

    # ---- 双签 signed_off ----
    signed_off = data.get("signed_off")
    if not isinstance(signed_off, list):
        errors.append("signed_off 必须是列表，且同时包含 test_architecture_owner 与 release_manager 双签")
        signed_off = []
    elif len(signed_off) < len(REQUIRED_SIGNERS):
        errors.append(
            f"signed_off 双签记录不足：至少需要 {len(REQUIRED_SIGNERS)} 条签名，当前 {len(signed_off)} 条"
        )
    by_role: dict[str, list[dict]] = {}
    for index, entry in enumerate(signed_off, 1):
        if not isinstance(entry, dict):
            errors.append(f"signed_off[{index}] 必须是对象")
            continue
        role = entry.get("role")
        if role not in REQUIRED_SIGNERS:
            errors.append(f"signed_off[{index}].role 非法：{role!r}，允许 {list(REQUIRED_SIGNERS)}")
            continue
        by_role.setdefault(role, []).append(entry)
    for role in REQUIRED_SIGNERS:
        entries = by_role.get(role) or []
        if not entries:
            errors.append(f"signed_off 缺少签名角色 {role}")
            continue
        if not any(_non_empty(entry.get("name")) for entry in entries):
            errors.append(f"signed_off 角色 {role} 缺少 name")
        if not any(_non_empty(entry.get("signed_at")) for entry in entries):
            errors.append(f"signed_off 角色 {role} 缺少 signed_at")

    # ---- 系统数量 ----
    if len(systems) < MIN_SYSTEMS:
        errors.append(
            f"系统数量不足：至少需要 {MIN_SYSTEMS} 个系统，当前 {len(systems)} 个"
        )

    business_domains: set[str] = set()
    ui_kits: set[str] = set()
    auth_modes: set[str] = set()
    seen_system_ids: set[str] = set()
    seen_case_ids: set[str] = set()

    for index, system in enumerate(systems, 1):
        prefix = f"systems[{index}]"
        if not isinstance(system, dict):
            errors.append(f"{prefix} 必须是对象")
            continue

        system_id = system.get("system_id")
        if not _non_empty(system_id):
            errors.append(f"{prefix}.system_id 缺失或为空")
            system_id = prefix
        elif system_id in seen_system_ids:
            errors.append(f"system_id 重复：{system_id}")
        else:
            seen_system_ids.add(system_id)

        domain = system.get("business_domain")
        if not _non_empty(domain):
            errors.append(f"系统 {system_id} 的 business_domain 缺失或为空")
        else:
            business_domains.add(domain)

        ui_kit = system.get("ui_kit")
        if not _non_empty(ui_kit):
            errors.append(f"系统 {system_id} 的 ui_kit 缺失或为空")
        else:
            ui_kits.add(ui_kit)

        auth_mode = system.get("auth_mode")
        if auth_mode not in VALID_AUTH_MODES:
            errors.append(
                f"系统 {system_id} 的 auth_mode 非法：{auth_mode!r}，允许 {list(VALID_AUTH_MODES)}"
            )
        else:
            auth_modes.add(auth_mode)

        cases = system.get("cases")
        if not isinstance(cases, list):
            errors.append(f"系统 {system_id} 的 cases 必须是列表")
            continue
        if len(cases) < MIN_CASES_PER_SYSTEM:
            errors.append(
                f"系统 {system_id} 用例数量不足：至少需要 {MIN_CASES_PER_SYSTEM} 条，当前 {len(cases)} 条"
            )

        covered_layers: set[str] = set()
        for case_index, case in enumerate(cases, 1):
            if not isinstance(case, dict):
                errors.append(f"系统 {system_id} 的 cases[{case_index}] 必须是对象")
                continue
            case_id = case.get("case_id")
            if not _non_empty(case_id):
                errors.append(f"系统 {system_id} 的 cases[{case_index}] 缺少 case_id")
                case_id = f"{system_id}#cases[{case_index}]"
            elif case_id in seen_case_ids:
                errors.append(f"case_id 重复：{case_id}")
            else:
                seen_case_ids.add(case_id)

            priority = case.get("priority")
            if priority not in VALID_PRIORITIES:
                errors.append(
                    f"用例 {case_id} 的 priority 非法：{priority!r}，允许 {list(VALID_PRIORITIES)}"
                )

            layers = case.get("layers")
            if not isinstance(layers, list) or not layers:
                errors.append(f"用例 {case_id} 的 layers 必须是非空列表")
                continue
            invalid_layers = [layer for layer in layers if layer not in VALID_LAYERS]
            if invalid_layers:
                errors.append(
                    f"用例 {case_id} 的 layers 含非法层级：{invalid_layers}，允许 {list(REQUIRED_LAYERS)}"
                )
            covered_layers.update(layer for layer in layers if layer in VALID_LAYERS)

        missing_layers = [layer for layer in REQUIRED_LAYERS if layer not in covered_layers]
        if missing_layers:
            errors.append(
                f"系统 {system_id} 层级覆盖不足：缺少 {', '.join(missing_layers)}"
            )

    # ---- 跨系统聚合约束 ----
    if len(business_domains) < MIN_BUSINESS_DOMAINS:
        errors.append(
            f"业务域数量不足：至少需要 {MIN_BUSINESS_DOMAINS} 个不同业务域，当前 {len(business_domains)} 个"
        )
    if len(ui_kits) < MIN_UI_KITS:
        errors.append(
            f"ui_kit 数量不足：至少需要 {MIN_UI_KITS} 个不同 ui_kit，当前 {len(ui_kits)} 个"
        )
    if not (auth_modes & PRIMARY_AUTH_MODES):
        errors.append("auth_mode 至少需要 1 个 credential 系统")
    if not (auth_modes & SECONDARY_AUTH_MODES):
        errors.append("auth_mode 至少需要 1 个 sso/mfa/manual 系统")

    return errors


def summarize_freeze(data: dict) -> dict:
    """统计冻结清单的系统数、用例总数及各维度去重数。"""
    systems = data.get("systems") if isinstance(data, dict) else []
    if not isinstance(systems, list):
        systems = []
    normalized = [system for system in systems if isinstance(system, dict)]
    cases_total = 0
    business_domains: set[str] = set()
    ui_kits: set[str] = set()
    auth_modes: set[str] = set()
    for system in normalized:
        cases = system.get("cases")
        if isinstance(cases, list):
            cases_total += len(cases)
        if _non_empty(system.get("business_domain")):
            business_domains.add(system["business_domain"])
        if _non_empty(system.get("ui_kit")):
            ui_kits.add(system["ui_kit"])
        if system.get("auth_mode") in VALID_AUTH_MODES:
            auth_modes.add(system["auth_mode"])
    return {
        "systems": len(systems),
        "cases_total": cases_total,
        "business_domains": len(business_domains),
        "ui_kits": len(ui_kits),
        "auth_modes": len(auth_modes),
    }


def assess_freeze(data: dict) -> dict:
    """返回 {ok, errors, stats} 结构的校验结果。"""
    errors = validate_freeze(data)
    return {"ok": not errors, "errors": errors, "stats": summarize_freeze(data)}


def _empty_result(message: str) -> dict:
    return {
        "ok": False,
        "errors": [message],
        "stats": {"systems": 0, "cases_total": 0, "business_domains": 0, "ui_kits": 0, "auth_modes": 0},
    }


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="校验三系统 × 20 用例冻结清单")
    parser.add_argument(
        "--input", default=str(DEFAULT_INPUT),
        help="冻结清单 YAML 路径（默认 docs/three-system-case-list.template.yaml）",
    )
    parser.add_argument("--output", default=None, help="结果 JSON 输出路径（缺省输出到 stdout）")
    args = parser.parse_args(argv)

    input_path = Path(args.input)
    if not input_path.is_absolute():
        candidate = Path.cwd() / input_path
        input_path = candidate if candidate.exists() else ROOT / input_path

    try:
        data = yaml.safe_load(input_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        result = _empty_result(f"输入文件不存在：{input_path}")
    except yaml.YAMLError as exc:
        result = _empty_result(f"YAML 解析失败：{exc}")
    else:
        result = assess_freeze(data)

    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
