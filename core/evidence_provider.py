"""非功能证据 provider 契约与摄取骨架。

本模块只负责机制,不承载任何业务事实:
  - 统一输出结构(schema_version=1):kind / verdict / metrics / sha256 /
    reasons / command / report_path / exit_code;
  - 公共纯函数:文件与字节摘要、结果规整、证据写盘;
  - 基类 ``EvidenceProvider`` 及其收集流程(读报告 JSON、可选执行命令);
  - 三个内置样例 provider:性能、安全、兼容性;
  - 目录级摄取入口,按文件名前缀或报告内 ``kind`` 字段分派。

设计约束:纯标准库实现、结果确定性(相同输入得到相同输出)、
命令失败不向调用方抛异常而是落到 INCONCLUSIVE / 保留明确 FAIL。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

ALLOWED_VERDICTS = ("PASS", "FAIL", "INCONCLUSIVE")

# 各样例 provider 的默认判定阈值(可由 config 覆盖)。
DEFAULT_MAX_P95_MS = 800.0
DEFAULT_MAX_ERROR_RATE = 0.01

# 安全证据的严重级别顺序(保持稳定,便于 metrics 有序输出)。
SEVERITY_LEVELS = ("critical", "high", "medium", "low")

# 兼容性状态归一化集合。
PASSED_STATUSES = ("passed", "pass", "ok", "success", "succeeded")
FAILED_STATUSES = ("failed", "fail", "failure", "error")


# --------------------------------------------------------------------------- #
# 摘要与规整
# --------------------------------------------------------------------------- #
def sha256_bytes(data: bytes) -> str:
    """计算字节串的 SHA-256 十六进制摘要。"""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str | Path) -> str:
    """计算文件内容的 SHA-256 十六进制摘要;文件不存在时抛 FileNotFoundError。"""
    return sha256_bytes(Path(path).read_bytes())


def _normalize_command(command: Any) -> list[str]:
    """把命令参数规整为字符串列表;空值返回空列表。"""
    if not command:
        return []
    if isinstance(command, str):
        return [command]
    if isinstance(command, (list, tuple)):
        return [str(part) for part in command]
    return []


def normalize_result(kind: str, *, verdict: str, metrics: Any, reasons: Any,
                     report_path: str | Path | None = "",
                     command: Any = None,
                     exit_code: int | None = None) -> dict[str, Any]:
    """按统一契约规整证据结果。

    - verdict 只允许 PASS / FAIL / INCONCLUSIVE,其它取值一律落为
      INCONCLUSIVE 并追加一条 reason;
    - metrics 非 dict 时置空并追加 reason;
    - 报告文件存在时自动计算其 sha256,否则为空串。
    """
    if reasons is None:
        reason_list: list[str] = []
    elif isinstance(reasons, str):
        reason_list = [reasons]
    else:
        reason_list = [str(item) for item in reasons]
    if verdict in ALLOWED_VERDICTS:
        norm_verdict = verdict
    else:
        norm_verdict = "INCONCLUSIVE"
        reason_list.append(f"非法 verdict: {verdict!r}, 已规整为 INCONCLUSIVE")

    if isinstance(metrics, dict):
        norm_metrics = dict(metrics)
    else:
        norm_metrics = {}
        reason_list.append("metrics 不是对象, 已置为空字典")

    path_text = str(report_path) if report_path else ""
    digest = ""
    if path_text and Path(path_text).is_file():
        digest = sha256_file(path_text)

    code = exit_code if isinstance(exit_code, int) and not isinstance(exit_code, bool) else None

    return {
        "schema_version": SCHEMA_VERSION,
        "kind": str(kind),
        "verdict": norm_verdict,
        "metrics": norm_metrics,
        "sha256": digest,
        "reasons": reason_list,
        "command": _normalize_command(command),
        "report_path": path_text,
        "exit_code": code,
    }


# --------------------------------------------------------------------------- #
# 数值辅助
# --------------------------------------------------------------------------- #
def _to_number(value: Any) -> float | None:
    """把数值规整为有限浮点数;布尔值与非数值返回 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        if math.isfinite(number):
            return number
    return None


def _to_count(value: Any) -> int | None:
    """把计数规整为非负整数;非法值返回 None。"""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 0 else None


# --------------------------------------------------------------------------- #
# Provider 基类
# --------------------------------------------------------------------------- #
class EvidenceProvider:
    """非功能证据 provider 基类:子类声明 kind 并实现 assess。"""

    kind: str = ""

    def assess(self, report: dict, *, config: dict | None = None
               ) -> tuple[str, dict, list[str]]:
        """基于解析后的报告字典给出 (verdict, metrics, reasons)。"""
        raise NotImplementedError("子类必须实现 assess")

    def collect(self, *, report_path: str | Path | None = None,
                command: Any = None, timeout_s: float = 120,
                config: dict | None = None) -> dict[str, Any]:
        """收集证据并输出统一结构。

        流程:
          1. 若提供 command,用 subprocess.run 执行并记录退出码(失败不抛异常);
          2. 读取 report_path 指向的 JSON(utf-8-sig);缺失或非法落为 INCONCLUSIVE;
          3. 报告合法时调用 assess,命令失败会把结论降级为至少 INCONCLUSIVE,
             但报告本身给出明确 FAIL 时保留 FAIL;
          4. 调用 normalize_result 规整并附带报告文件摘要。
        """
        reasons: list[str] = []
        cmd = _normalize_command(command)
        exit_code: int | None = None
        command_failed = False

        if cmd:
            try:
                done = subprocess.run(cmd, capture_output=True, encoding="utf-8",
                                      errors="replace", timeout=timeout_s)
                exit_code = int(done.returncode)
                if exit_code != 0:
                    command_failed = True
                    reasons.append(f"命令退出码非 0: {exit_code}")
            except subprocess.TimeoutExpired:
                command_failed = True
                reasons.append(f"命令执行超时: {timeout_s}s")
            except (OSError, ValueError) as exc:
                command_failed = True
                reasons.append(f"命令执行失败: {exc}")

        path_text = str(report_path) if report_path is not None else ""
        report: dict[str, Any] | None = None
        if not path_text:
            reasons.append("未提供报告路径")
        else:
            target = Path(path_text)
            if not target.is_file():
                reasons.append(f"报告文件不存在: {path_text}")
            else:
                try:
                    parsed = json.loads(target.read_text(encoding="utf-8-sig"))
                except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                    reasons.append(f"报告 JSON 非法: {exc}")
                else:
                    if isinstance(parsed, dict):
                        report = parsed
                    else:
                        reasons.append("报告顶层必须是 JSON 对象")

        if report is None:
            verdict = "INCONCLUSIVE"
            metrics: dict[str, Any] = {}
        else:
            verdict, metrics, assess_reasons = self.assess(report, config=config)
            reasons.extend(str(item) for item in (assess_reasons or []))
            if command_failed and verdict != "FAIL":
                verdict = "INCONCLUSIVE"

        return normalize_result(self.kind, verdict=verdict, metrics=metrics,
                                reasons=reasons, report_path=path_text,
                                command=cmd, exit_code=exit_code)


# --------------------------------------------------------------------------- #
# 样例 provider:性能
# --------------------------------------------------------------------------- #
class PerformanceEvidenceProvider(EvidenceProvider):
    """性能证据:解析 p95/p99/错误率/吞吐,按阈值给出结论。"""

    kind = "performance"

    def assess(self, report: dict, *, config: dict | None = None
               ) -> tuple[str, dict, list[str]]:
        cfg = config if isinstance(config, dict) else {}
        max_p95 = _to_number(cfg.get("max_p95_ms"))
        if max_p95 is None:
            max_p95 = DEFAULT_MAX_P95_MS
        max_error_rate = _to_number(cfg.get("max_error_rate"))
        if max_error_rate is None:
            max_error_rate = DEFAULT_MAX_ERROR_RATE

        p95 = _to_number(report.get("p95_ms"))
        p99 = _to_number(report.get("p99_ms"))
        error_rate = _to_number(report.get("error_rate"))
        throughput = _to_number(report.get("throughput_rps"))

        metrics = {
            "p95_ms": p95,
            "p99_ms": p99,
            "error_rate": error_rate,
            "throughput_rps": throughput,
            "max_p95_ms": max_p95,
            "max_error_rate": max_error_rate,
        }
        reasons: list[str] = []

        if p95 is None and error_rate is None:
            reasons.append("缺少 p95_ms 与 error_rate 指标")
            return "INCONCLUSIVE", metrics, reasons

        failed = False
        if p95 is not None and p95 > max_p95:
            failed = True
            reasons.append(f"p95_ms {p95} 超过阈值 {max_p95}")
        if error_rate is not None and error_rate > max_error_rate:
            failed = True
            reasons.append(f"error_rate {error_rate} 超过阈值 {max_error_rate}")

        if failed:
            return "FAIL", metrics, reasons
        reasons.append("性能指标均满足阈值")
        return "PASS", metrics, reasons


# --------------------------------------------------------------------------- #
# 样例 provider:安全
# --------------------------------------------------------------------------- #
class SecurityEvidenceProvider(EvidenceProvider):
    """安全证据:解析 findings 列表或各严重级别计数。"""

    kind = "security"

    def assess(self, report: dict, *, config: dict | None = None
               ) -> tuple[str, dict, list[str]]:
        counts = {level: 0 for level in SEVERITY_LEVELS}
        unknown = 0
        reasons: list[str] = []

        if "findings" in report:
            findings = report.get("findings")
            if not isinstance(findings, list):
                return ("INCONCLUSIVE", {**counts, "total": 0, "unknown": 0},
                        ["findings 字段不是列表"])
            for item in findings:
                severity = ""
                if isinstance(item, dict):
                    severity = str(item.get("severity") or "").strip().lower()
                if severity in counts:
                    counts[severity] += 1
                else:
                    unknown += 1
        else:
            present = [level for level in SEVERITY_LEVELS if level in report]
            if not present:
                return ("INCONCLUSIVE", {**counts, "total": 0, "unknown": 0},
                        ["缺少 findings 字段或严重级别计数"])
            for level in SEVERITY_LEVELS:
                if level not in report:
                    continue
                value = _to_count(report.get(level))
                if value is None:
                    return ("INCONCLUSIVE", {**counts, "total": 0, "unknown": 0},
                            [f"{level} 计数非法: {report.get(level)!r}"])
                counts[level] = value

        metrics = {**counts, "total": sum(counts.values()) + unknown, "unknown": unknown}

        if counts["critical"] > 0:
            reasons.append(f"存在 critical 级别问题: {counts['critical']}")
        if counts["high"] > 0:
            reasons.append(f"存在 high 级别问题: {counts['high']}")
        if reasons:
            return "FAIL", metrics, reasons
        reasons.append("未发现 critical/high 级别问题")
        return "PASS", metrics, reasons


# --------------------------------------------------------------------------- #
# 样例 provider:兼容性
# --------------------------------------------------------------------------- #
class CompatibilityEvidenceProvider(EvidenceProvider):
    """兼容性证据:解析 matrix 映射或 results 列表。"""

    kind = "compatibility"

    def assess(self, report: dict, *, config: dict | None = None
               ) -> tuple[str, dict, list[str]]:
        empty_metrics = {"passed": 0, "failed": 0, "total": 0}
        pairs: list[tuple[str, Any]] = []

        if "matrix" in report:
            matrix = report.get("matrix")
            if not isinstance(matrix, dict) or not matrix:
                return "INCONCLUSIVE", dict(empty_metrics), ["matrix 为空或不是对象"]
            for name, value in matrix.items():
                status = value.get("status") if isinstance(value, dict) else value
                pairs.append((str(name), status))
        elif "results" in report:
            results = report.get("results")
            if not isinstance(results, list) or not results:
                return "INCONCLUSIVE", dict(empty_metrics), ["results 为空或不是列表"]
            for item in results:
                if isinstance(item, dict):
                    pairs.append((str(item.get("name") or ""), item.get("status")))
                else:
                    pairs.append(("", item))
        else:
            return "INCONCLUSIVE", dict(empty_metrics), ["缺少 matrix 或 results 字段"]

        passed = 0
        failed = 0
        for _name, status in pairs:
            text = str(status or "").strip().lower()
            if text in PASSED_STATUSES:
                passed += 1
            elif text in FAILED_STATUSES:
                failed += 1

        metrics = {"passed": passed, "failed": failed, "total": len(pairs)}
        reasons: list[str] = []
        if failed > 0:
            reasons.append(f"存在兼容性失败项: {failed}")
            return "FAIL", metrics, reasons
        reasons.append("兼容性检查全部通过")
        return "PASS", metrics, reasons


# --------------------------------------------------------------------------- #
# 注册表与顶层入口
# --------------------------------------------------------------------------- #
def default_providers() -> dict[str, EvidenceProvider]:
    """返回内置 provider 注册表(kind -> 实例,顺序稳定)。"""
    return {
        "performance": PerformanceEvidenceProvider(),
        "security": SecurityEvidenceProvider(),
        "compatibility": CompatibilityEvidenceProvider(),
    }


def collect_evidence(kind: str, *, report_path: str | Path | None = None,
                     command: Any = None, timeout_s: float = 120,
                     config: dict | None = None) -> dict[str, Any]:
    """按 kind 选择 provider 并收集证据;未知 kind 抛 ValueError。"""
    providers = default_providers()
    key = str(kind or "").strip()
    if key not in providers:
        raise ValueError(f"未知的证据类型 kind: {kind!r}, 可选: {sorted(providers)}")
    return providers[key].collect(report_path=report_path, command=command,
                                  timeout_s=timeout_s, config=config)


def write_evidence(result: dict[str, Any], output: str | Path) -> Path:
    """把证据结果写成 JSON 文件并返回目标路径。"""
    target = Path(output)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                      encoding="utf-8")
    return target


def _peek_report(path: Path) -> dict[str, Any] | None:
    """尽最大努力读取报告 JSON;失败或顶层非对象返回 None。"""
    try:
        parsed = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _dispatch_kind(path: Path, providers: dict[str, EvidenceProvider]) -> str | None:
    """按文件名前缀或报告内 kind 字段猜测证据类型。"""
    stem = path.stem
    tokens = [stem] + [part for part in re.split(r"[_\-.]+", stem) if part]
    for token in tokens:
        if token in providers:
            return token
    report = _peek_report(path)
    if report is not None:
        kind = str(report.get("kind") or "").strip()
        if kind in providers:
            return kind
    return None


def assess_evidence_dir(directory: str | Path) -> list[dict[str, Any]]:
    """遍历目录下 *.json,按文件名前缀或 kind 字段分派 provider 并返回结果列表。

    文件按名称排序以保证输出顺序确定;无法识别类型的文件落为 INCONCLUSIVE。
    目录不存在时返回空列表。
    """
    root = Path(directory)
    if not root.is_dir():
        return []
    providers = default_providers()
    results: list[dict[str, Any]] = []
    for path in sorted(item for item in root.glob("*.json") if item.is_file()):
        kind = _dispatch_kind(path, providers)
        if kind is not None:
            results.append(providers[kind].collect(report_path=path))
            continue
        report = _peek_report(path)
        kind_name = str((report or {}).get("kind") or path.stem)
        results.append(normalize_result(
            kind_name, verdict="INCONCLUSIVE", metrics={},
            reasons=[f"无法识别证据类型: {path.name}"],
            report_path=str(path),
        ))
    return results
