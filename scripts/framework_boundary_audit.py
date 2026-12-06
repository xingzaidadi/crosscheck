"""Audit framework boundaries without importing a business-specific suite."""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from urllib.parse import urlparse

# 派生词里的通用片段,不算业务词
_GENERIC = {"api", "www", "test", "dev", "uat", "prod", "com", "cn", "net", "org", "app", "web", "id",
            "mioffice", "knowledge_base", "admin", "login", "http", "https"}


def derive_terms(workspace: Path) -> dict[str, str]:
    """从 workspace 业务资产自动派生业务词 -> 来源。换系统只需换 workspace,不必手改词表。

    来源:profiles/*.yaml 的 site/suite_id/db/defaults.(db|table|feature)/base_url 主机首段;
    knowledge_base/contracts/*.json 的接口 path 首段;knowledge_base/state_recipes/*.json 的配方名。"""
    import yaml
    found: dict[str, str] = {}

    def add(value, source: str) -> None:
        for token in re.split(r"[\s/.:,]+", str(value or "")):
            if len(token) >= 3 and token.lower() not in _GENERIC and not token.isdigit():
                found.setdefault(token, source)

    for path in sorted((workspace / "profiles").glob("*.y*ml")):
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError):
            continue
        if not isinstance(data, dict):
            continue
        source = f"profiles/{path.name}"
        add(data.get("site"), source)
        add(data.get("suite_id"), source)
        db = data.get("db") or {}
        add(db.get("readonly") if isinstance(db, dict) else db, source)
        defaults = data.get("defaults") or {}
        for key in ("db", "table", "feature"):
            add(defaults.get(key) if isinstance(defaults, dict) else "", source)
        host = urlparse(str(data.get("base_url") or "")).hostname or ""
        add(host.split(".")[0], source)
    kb = workspace / "knowledge_base"
    for path in sorted((kb / "contracts").glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        endpoints = data.get("endpoints", []) if isinstance(data, dict) else data
        for item in endpoints or []:
            if isinstance(item, dict):
                add(str(item.get("path") or "").strip("/").split("/")[0], f"contracts/{path.name}")
    for path in sorted((kb / "state_recipes").glob("*.json")):
        add(path.stem, f"state_recipes/{path.name}")
    return found


def audit(root: str | Path = ".", terms_file: str | Path = "tests/fixtures/business_terms.txt",
          workspace: str | Path | None = "workspace",
          generic_file: str | Path = "tests/fixtures/generic_terms.txt") -> dict:
    root = Path(root).resolve()
    terms_path = root / terms_file
    static = [line.strip() for line in terms_path.read_text(encoding="utf-8").splitlines()
              if line.strip() and not line.lstrip().startswith("#")] if terms_path.exists() else []
    generic_path = root / generic_file
    exempted = dict((line.split("\t", 1) + [""])[:2] for line in
                    (generic_path.read_text(encoding="utf-8").splitlines() if generic_path.exists() else [])
                    if line.strip() and not line.lstrip().startswith("#"))
    exempt_lower = {term.strip().lower() for term in exempted}
    derived = derive_terms(root / workspace) if workspace else {}
    sources = {term: "static" for term in static}
    for term, source in derived.items():
        lowered = term.lower()
        if lowered not in {t.lower() for t in sources} and not any(lowered == e or lowered.startswith(e + "-")
                                                                   for e in exempt_lower):
            sources[term] = source
    terms = sorted(sources)
    hits = []
    core = root / "core"
    for path in sorted(core.rglob("*.py")):
        for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            for term in terms:
                if term.lower() in line.lower():
                    hits.append({"file": path.relative_to(root).as_posix(), "line": line_no,
                                 "term": term, "source": sources[term], "text": line.strip()[:200]})
    suite_refs = []
    for path in sorted((root / "core").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if "workspace/suites" in text or "workspace\\suites" in text:
            suite_refs.append(path.relative_to(root).as_posix())
    return {"schema_version": 1, "passed": not hits and not suite_refs,
            "business_word_hits": hits, "suite_path_references": suite_refs,
            "terms": {"static": len(static), "derived": len(terms) - len(static), "total": len(terms)},
            "exempted": {term.strip(): reason.strip() for term, reason in exempted.items()},
            "checked": ["core business terms", "workspace-derived business terms", "core suite path coupling"]}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=".")
    parser.add_argument("--workspace", default="workspace", help="workspace whose profiles/contracts/recipes seed derived terms")
    parser.add_argument("--output", default="framework_boundary_audit.json")
    args = parser.parse_args()
    result = audit(args.root, workspace=args.workspace)
    target = Path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
