"""Ingest supporting project materials without turning them into manual config."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any


TEXT_EXTENSIONS = {
    ".py", ".java", ".kt", ".js", ".ts", ".tsx", ".jsx", ".vue", ".html", ".htm", ".wxml",
    ".go", ".rs", ".cs",
    ".sql", ".yaml", ".yml", ".json", ".md", ".txt", ".xml", ".properties", ".ini",
    ".toml", ".csv", ".graphql", ".proto", ".http",
}
IGNORED_DIRS = {".git", "node_modules", ".venv", "venv", "dist", "build", "target", "__pycache__"}
SECRET_PATTERN = re.compile(r"(?i)(password|passwd|secret|token|api[_-]?key|authorization)\s*[:=]\s*[^\s,;]+")


def _files(value: str | Path | None) -> list[Path]:
    if not value:
        return []
    root = Path(value).resolve()
    if root.is_file():
        return [root]
    if not root.is_dir():
        return []
    return [p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in TEXT_EXTENSIONS
            and not any(part in IGNORED_DIRS for part in p.parts)]


def _signals(text: str, suffix: str) -> list[str]:
    lowered = text.lower()
    patterns = {
        "api_contract": ("openapi", "swagger", "@requestmapping", "@getmapping", "@postmapping", "/api/"),
        "database": ("create table", "alter table", "select ", "insert into", "数据库", "db.yaml"),
        "authorization": ("permission", "role", "scope", "权限", "角色", "越权"),
        "state_machine": ("status", "state", "状态", "审批", "approved", "rejected"),
        "validation": ("required", "maxlength", "校验", "必填", "正则", "validation"),
        "async": ("message", "mq", "kafka", "rabbit", "event", "异步", "队列"),
    }
    return [name for name, terms in patterns.items() if any(term in lowered for term in terms)]


def ingest_sources(values: list[str] | None, output: str | Path,
                   *, analyze: bool = True) -> dict[str, Any]:
    """Index code/design/database inputs as traceable evidence.

    This is deliberately read-only. It creates an inventory and short excerpts;
    later planners can use the inventory to enrich cases without executing source.

    ``analyze=True`` 时顺带做源码级抽取:Java/OpenAPI → 接口契约 + ExecSpec 草稿,
    前端源码 → UI 绑定(标签→选择器),产物落 ``<output 目录>/source_analysis/``。
    抽取失败只记 warning,不阻断清单本身。
    """
    output_path = Path(output).resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    records: list[dict[str, Any]] = []
    for value in values or []:
        for path in _files(value):
            try:
                raw = path.read_bytes()
                text = raw.decode("utf-8", errors="replace")
            except OSError as exc:
                records.append({"path": str(path), "status": "UNREADABLE", "error": str(exc)})
                continue
            records.append({
                "path": str(path), "relative_name": path.name, "extension": path.suffix.lower(),
                "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw),
                "signals": _signals(text, path.suffix.lower()),
                "excerpt": SECRET_PATTERN.sub(r"\1=<redacted>", text[:1200]), "status": "INDEXED",
            })
    manifest = {"schema_version": 1, "source_count": len(records), "sources": records}
    if analyze and records:
        analysis = analyze_sources(values or [], output_path.parent / "source_analysis")
        manifest["schema_version"] = 2
        manifest["analysis"] = analysis
    output_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def _slug(value: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in str(value))[:80] or "source"


def _write_contract(contract, drafts: dict[str, Any], out_dir: Path) -> dict[str, Any]:
    site = _slug(contract.site or contract.source or "contract")
    contract_path = out_dir / "contracts" / f"{site}.json"
    contract_path.parent.mkdir(parents=True, exist_ok=True)
    contract_path.write_text(json.dumps(contract.to_dict(), ensure_ascii=False, indent=2),
                             encoding="utf-8")
    drafts_path = out_dir / "contract_drafts" / f"{site}.json"
    drafts_path.parent.mkdir(parents=True, exist_ok=True)
    drafts_path.write_text(json.dumps(drafts, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"site": contract.site, "source": contract.source,
            "endpoint_count": len(contract.endpoints),
            "path": str(contract_path), "drafts_path": str(drafts_path),
            "draft_endpoint_count": drafts.get("endpoint_count", 0),
            "draft_negative_count": drafts.get("negative_count", 0),
            "verify_status": "draft"}


def _looks_like_openapi(path: Path) -> bool:
    try:
        head = path.read_text(encoding="utf-8", errors="replace")[:4000].lower()
    except OSError:
        return False
    return '"openapi"' in head or "'openapi'" in head or "swagger" in head


def analyze_sources(values: list[str], out_dir: Path) -> dict[str, Any]:
    """源码级抽取:接口契约(Java/OpenAPI)+ 前端选择器绑定。异常收敛成 warning。"""
    from core.contract_ingest import contract_to_drafts, ingest
    from core.source_bindings import IGNORED_DIRS, extract_bindings

    analysis: dict[str, Any] = {"contracts": [], "contract_drafts": [], "warnings": [],
                                "ui_bindings": {"count": 0, "path": ""}}
    java_roots: list[Path] = []
    openapi_files: list[Path] = []
    for value in values:
        root = Path(value).resolve()
        if not root.exists():
            continue
        if root.is_file():
            suffix = root.suffix.lower()
            if suffix == ".java":
                java_roots.append(root.parent)
            elif suffix in {".json", ".yaml", ".yml"} and _looks_like_openapi(root):
                openapi_files.append(root)
        elif root.is_dir():
            if any(root.rglob("*Controller*.java")):
                java_roots.append(root)
            # 目录内的 OpenAPI/Swagger 文档一并识别(跳过构建产物与依赖目录)
            spec_candidates = [p for p in root.rglob("*")
                               if p.is_file() and p.suffix.lower() in {".json", ".yaml", ".yml"}
                               and not any(part in IGNORED_DIRS for part in p.parts)][:50]
            openapi_files.extend(p for p in spec_candidates if _looks_like_openapi(p))
    seen: set[str] = set()
    targets: list[tuple[str, Path, str]] = [
        ("java_spring", root, root.name or "java") for root in java_roots]
    targets += [("openapi", path, path.stem) for path in openapi_files]
    for provider, path, site in targets:
        key = f"{provider}:{path}"
        if key in seen:
            continue
        seen.add(key)
        try:
            contract = ingest(provider, str(path), site=site)
            if not contract.endpoints:
                continue
            drafts = contract_to_drafts(contract)
            entry = _write_contract(contract, drafts, out_dir)
            analysis["contracts"].append(entry)
            analysis["contract_drafts"].append({
                "site": entry["site"], "path": entry["drafts_path"],
                "endpoint_count": entry["draft_endpoint_count"],
                "negative_count": entry["draft_negative_count"],
                "verify_status": "draft"})
        except Exception as exc:  # noqa: BLE001 单个来源失败不阻断其他来源
            analysis["warnings"].append({"source": str(path), "provider": provider,
                                         "error": f"{type(exc).__name__}: {exc}"[:200]})
    front = extract_bindings([str(Path(value).resolve()) for value in values if value])
    for item in front.get("warnings") or []:
        analysis["warnings"].append({"source": str(item.get("file") or ""),
                                     "error": str(item.get("error") or "")})
    unresolved = list(front.get("unresolved_labels") or [])
    # 缺口和绑定同样重要:没有绑定但有"文案没解析出来"时,也必须落盘,
    # 否则报告会表现为"扫描了源码但一切正常",把真实缺口悄悄吞掉。
    if front.get("bindings") or unresolved:
        binding_path = out_dir / "ui_bindings.json"
        binding_path.parent.mkdir(parents=True, exist_ok=True)
        binding_path.write_text(json.dumps(front, ensure_ascii=False, indent=2), encoding="utf-8")
        analysis["ui_bindings"] = {"count": len(front.get("bindings") or []),
                                   "files_scanned": front.get("files_scanned", 0),
                                   "unresolved_count": len(unresolved),
                                   "unresolved_labels": unresolved[:20],
                                   "path": str(binding_path)}
    return analysis
