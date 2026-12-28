"""crosscheck clarification —— 疑问清单检测 / 导出 / 回填 / 接受(方案 v1.6 §3.5 二.1)。

用法:
  # 规则库歧义检测(+可选受限 LLM 候选),追加进疑问清单(带 source_quote)
  python scripts/clarification_loop.py detect --prd docs/prd.md [--module order]
         [--store workspace/clarifications] [--llm] [--llm-config llm.yaml] [--json]
  # 列出疑问清单(可按状态/级别过滤;--gate 存在 blocking open 时退出码 2)
  python scripts/clarification_loop.py list [--store ...]
         [--status open|answered|accepted|rejected]
         [--severity blocking|info] [--gate] [--json]
  # 导出 md / xlsx / 飞书多维表格载荷
  python scripts/clarification_loop.py export [--store ...] [--format md|xlsx|feishu|all]
         [--out path] [--json]
  # 回填答案(open → answered,记录回答人/时间/证据引用,沉淀待审知识 + 审计)
  python scripts/clarification_loop.py answer CLR-001 --answer 文本 --by 回答人
         [--evidence 证据引用] [--store ...] [--knowledge-root ...] [--json]
  # 接受口径(answered → accepted,审批知识记录)
  python scripts/clarification_loop.py accept CLR-001 --by 接受人 [--note 说明]
         [--evidence 证据引用] [--store ...] [--knowledge-root ...] [--json]
  # 驳回非业务/无效疑问(open|answered → rejected 终态,写 history/审计,待审知识标 stale)
  python scripts/clarification_loop.py reject CLR-001 --by 驳回人 --reason 理由
         [--evidence 证据引用] [--store ...] [--knowledge-root ...] [--json]

退出码:0 成功;2 输入/状态错误(list --gate 时存在 blocking open 疑问也返回 2)。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import requirement_model as rm  # noqa: E402
from core.clarification_loop import ClarificationLoop  # noqa: E402

DEFAULT_STORE = "workspace/clarifications"
DEFAULT_WORKSPACE = "workspace"


def _open_loop(store: str | Path | None = None,
               knowledge_root: str | Path | None = None) -> ClarificationLoop:
    return ClarificationLoop(Path(store) if store else Path(DEFAULT_STORE),
                             knowledge_root=knowledge_root).load()


def _audit_paths(workspace: str | Path | None) -> tuple[Path | None, Path | None]:
    if not workspace:
        return None, None
    base_dir = Path(workspace) / ".crosscheck"
    return base_dir / "llm_audit.jsonl", base_dir / "llm_cache"


def run_detect(*, prd: str | Path | None = None, model_path: str | Path | None = None,
               module: str = "", store: str | Path | None = None,
               knowledge_root: str | Path | None = None, llm: bool = False,
               llm_config: str | Path | dict | None = None,
               workspace: str | Path | None = None, llm_callable=None,
               env: dict | None = None, now: str | None = None) -> dict:
    if model_path:
        model = json.loads(Path(model_path).read_text(encoding="utf-8-sig"))
        if not isinstance(model, (dict, list)):
            raise ValueError("--model 必须是 requirement_model JSON")
        source_text = str(model.get("source_text") or "") if isinstance(model, dict) else ""
    elif prd:
        prd_path = Path(prd)
        if not prd_path.is_file():
            raise FileNotFoundError(f"PRD 文件不存在: {prd_path}")
        source_text = prd_path.read_text(encoding="utf-8-sig")
        model = rm.extract_items(source_text, source_type="prd", module=module)
    else:
        raise ValueError("detect 需要 --prd 或 --model")
    loop = _open_loop(store, knowledge_root)
    added = loop.add_questions(model, module=module, ts=now)
    llm_block = None
    if llm:
        audit_path, cache_dir = _audit_paths(workspace)
        res = loop.detect_with_llm(source_text, llm=llm_callable, config=llm_config,
                                   env=env, module=module, audit_path=audit_path,
                                   cache_dir=cache_dir, now=now)
        llm_block = {
            "enabled": bool(res["enabled"]),
            "reason": res.get("reason", ""),
            "accepted": len(res.get("accepted") or []),
            "rejected": len(res.get("rejected") or []),
            "cache_hit": bool(res.get("cache_hit")),
            "attempts": int(res.get("attempts") or 0),
            "model": res.get("model", ""),
            "audit_path": res.get("audit_path", ""),
            "tokens": res.get("tokens") or {},
        }
    return {
        "schema_version": 1,
        "store": str(loop.store_path),
        "audit": str(loop.audit_path),
        "added": added,
        "added_count": len(added),
        "llm": llm_block,
        "summary": loop.summary(),
        "items": loop.items,
    }


def run_list(*, store: str | Path | None = None, status: str | None = None,
             severity: str | None = None) -> dict:
    loop = _open_loop(store)
    items = list(loop.items)
    if status:
        items = [item for item in items if item.get("status") == status]
    if severity:
        items = [item for item in items if item.get("severity") == severity]
    return {
        "schema_version": 1,
        "store": str(loop.store_path),
        "filters": {"status": status or "", "severity": severity or ""},
        "summary": loop.summary(),
        "items": items,
        "blocked": bool(loop.blocking_open()),
        "block_reason": loop.block_reason(),
    }


def _resolve_out(out: str | Path | None, default_dir: Path, name: str) -> Path:
    if not out:
        return default_dir / name
    target = Path(out)
    if target.is_dir() or str(out).endswith(("/", "\\")) or not target.suffix:
        return target / name
    return target


def run_export(*, store: str | Path | None = None, fmt: str = "md",
               out: str | Path | None = None) -> dict:
    if fmt not in ("md", "xlsx", "feishu", "all"):
        raise ValueError(f"不支持的导出格式: {fmt!r}(允许 md/xlsx/feishu/all)")
    loop = _open_loop(store)
    base_dir = Path(store) if store else Path(DEFAULT_STORE)
    written: dict[str, str] = {}
    result: dict = {"schema_version": 1, "store": str(loop.store_path),
                    "format": fmt, "summary": loop.summary(), "written": written}
    if fmt in ("md", "all"):
        target = _resolve_out(out, base_dir, "clarifications.md")
        content = loop.export_markdown(target)
        written["markdown"] = str(target)
        result["markdown"] = content
    if fmt in ("xlsx", "all"):
        target = _resolve_out(out, base_dir, "clarifications.xlsx")
        written["xlsx"] = str(loop.export_xlsx(target))
    if fmt in ("feishu", "all"):
        target = _resolve_out(out, base_dir, "clarifications.feishu.json") if out else None
        payload = loop.export_feishu(target)
        result["feishu"] = payload
        if target:
            written["feishu"] = str(target)
    return result


def run_answer(item_id: str, answer: str, *, answered_by: str, evidence: str = "",
               store: str | Path | None = None,
               knowledge_root: str | Path | None = None,
               now: str | None = None) -> dict:
    loop = _open_loop(store, knowledge_root)
    item = loop.answer(item_id, answer, answered_by=answered_by, evidence=evidence, now=now)
    return {"schema_version": 1, "store": str(loop.store_path), "item": item,
            "summary": loop.summary(), "blocked": bool(loop.blocking_open())}


def run_accept(item_id: str, *, accepted_by: str, note: str = "", evidence: str = "",
               store: str | Path | None = None,
               knowledge_root: str | Path | None = None,
               now: str | None = None) -> dict:
    loop = _open_loop(store, knowledge_root)
    item = loop.accept(item_id, accepted_by=accepted_by, note=note, evidence=evidence, now=now)
    return {"schema_version": 1, "store": str(loop.store_path), "item": item,
            "summary": loop.summary(), "blocked": bool(loop.blocking_open())}


def run_reject(item_id: str, *, rejected_by: str, reason: str, evidence: str = "",
               store: str | Path | None = None,
               knowledge_root: str | Path | None = None,
               now: str | None = None) -> dict:
    loop = _open_loop(store, knowledge_root)
    item = loop.reject(item_id, rejected_by=rejected_by, reason=reason, evidence=evidence,
                       now=now)
    return {"schema_version": 1, "store": str(loop.store_path), "item": item,
            "summary": loop.summary(), "blocked": bool(loop.blocking_open())}


def _print_summary(summary: dict) -> None:
    print(f"疑问总数 {summary['total']}：open {summary['open']} / answered {summary['answered']} "
          f"/ accepted {summary['accepted']} / rejected {summary['rejected']}；"
          f"blocking open {summary['blocking_open']}；info {summary['info_total']}")
    if summary.get("blocked"):
        reason = str(summary.get("block_reason", ""))
        if len(reason) > 300:
            reason = (reason[:300] + f"...(共 {summary.get('blocking_open', 0)} 条 blocking open，"
                      "完整清单用 --json 查看)")
        print(f"阻断: {reason}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="疑问清单检测 / 导出 / 回填 / 接受")
    sub = parser.add_subparsers(dest="command", required=True)

    detect = sub.add_parser("detect", help="规则库歧义检测(+可选受限 LLM 候选)并写入疑问清单")
    detect.add_argument("--prd", default=None, help="PRD/需求文本文件(.md/.txt)")
    detect.add_argument("--model", dest="model_path", default=None,
                        help="requirement_model JSON(与 --prd 二选一)")
    detect.add_argument("--module", default="", help="模块名")
    detect.add_argument("--store", default=None,
                        help=f"疑问清单目录(默认 {DEFAULT_STORE})")
    detect.add_argument("--knowledge-root", dest="knowledge_root", default=None,
                        help="知识库根目录(默认与 store 相同)")
    detect.add_argument("--llm", action="store_true", help="附加受限 LLM 歧义候选")
    detect.add_argument("--llm-config", dest="llm_config", default=None,
                        help="LLM 配置 YAML/JSON")
    detect.add_argument("--workspace", default=None,
                        help="workspace 目录(LLM 审计/缓存放 <workspace>/.crosscheck)")
    detect.add_argument("--json", action="store_true", help="只向 stdout 输出 JSON")

    list_cmd = sub.add_parser("list", help="列出疑问清单")
    list_cmd.add_argument("--store", default=None)
    list_cmd.add_argument("--status",
                          choices=["open", "answered", "accepted", "rejected"], default=None)
    list_cmd.add_argument("--severity", choices=["blocking", "info"], default=None)
    list_cmd.add_argument("--gate", action="store_true",
                          help="存在 blocking open 疑问时退出码 2")
    list_cmd.add_argument("--json", action="store_true")

    export = sub.add_parser("export", help="导出 md / xlsx / 飞书载荷")
    export.add_argument("--store", default=None)
    export.add_argument("--format", default="md", choices=["md", "xlsx", "feishu", "all"])
    export.add_argument("--out", default=None, help="输出文件或目录")
    export.add_argument("--json", action="store_true")

    answer = sub.add_parser("answer", help="回填答案(open → answered)")
    answer.add_argument("item_id", help="疑问 id(如 CLR-001)")
    answer.add_argument("--answer", required=True, help="回答内容")
    answer.add_argument("--by", dest="answered_by", required=True, help="回答人")
    answer.add_argument("--evidence", default="", help="证据引用(文档/链接/截图)")
    answer.add_argument("--store", default=None)
    answer.add_argument("--knowledge-root", dest="knowledge_root", default=None)
    answer.add_argument("--json", action="store_true")

    accept = sub.add_parser("accept", help="接受口径(answered → accepted)")
    accept.add_argument("item_id", help="疑问 id(如 CLR-001)")
    accept.add_argument("--by", dest="accepted_by", required=True, help="接受人")
    accept.add_argument("--note", default="", help="接受说明")
    accept.add_argument("--evidence", default="", help="证据引用")
    accept.add_argument("--store", default=None)
    accept.add_argument("--knowledge-root", dest="knowledge_root", default=None)
    accept.add_argument("--json", action="store_true")

    reject = sub.add_parser("reject", help="驳回非业务/无效疑问(open/answered → rejected 终态)")
    reject.add_argument("item_id", help="疑问 id(如 CLR-001)")
    reject.add_argument("--by", dest="rejected_by", required=True, help="驳回人")
    reject.add_argument("--reason", required=True, help="驳回理由")
    reject.add_argument("--evidence", default="", help="证据引用(文档/章节/截图)")
    reject.add_argument("--store", default=None)
    reject.add_argument("--knowledge-root", dest="knowledge_root", default=None)
    reject.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.command == "detect":
            result = run_detect(prd=args.prd, model_path=args.model_path, module=args.module,
                                store=args.store, knowledge_root=args.knowledge_root,
                                llm=args.llm, llm_config=args.llm_config,
                                workspace=args.workspace)
        elif args.command == "list":
            result = run_list(store=args.store, status=args.status, severity=args.severity)
        elif args.command == "export":
            result = run_export(store=args.store, fmt=args.format, out=args.out)
        elif args.command == "answer":
            result = run_answer(args.item_id, args.answer, answered_by=args.answered_by,
                                evidence=args.evidence, store=args.store,
                                knowledge_root=args.knowledge_root)
        elif args.command == "reject":
            result = run_reject(args.item_id, rejected_by=args.rejected_by, reason=args.reason,
                                evidence=args.evidence, store=args.store,
                                knowledge_root=args.knowledge_root)
        else:
            result = run_accept(args.item_id, accepted_by=args.accepted_by, note=args.note,
                                evidence=args.evidence, store=args.store,
                                knowledge_root=args.knowledge_root)
    except (FileNotFoundError, ValueError, KeyError, json.JSONDecodeError) as exc:
        message = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
        print(message, file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.command == "list":
        _print_summary(result["summary"])
        for item in result["items"]:
            print(f"{item['id']} [{item.get('severity')}] {item.get('status')} "
                  f"{item.get('category')} {item.get('requirement_id')} | {item.get('text')}")
    elif args.command == "export":
        _print_summary(result["summary"])
        for key, path in result["written"].items():
            print(f"已写入 {key}: {path}")
        if not result["written"]:
            print("(未指定 --out,仅输出内容到 stdout JSON 时请加 --json)")
    elif args.command == "detect":
        _print_summary(result["summary"])
        print(f"本次新增疑问 {result['added_count']} 条")
        if result.get("llm"):
            llm = result["llm"]
            print(f"LLM 候选: enabled={llm['enabled']} accepted={llm['accepted']} "
                  f"rejected={llm['rejected']} cache_hit={llm['cache_hit']}"
                  + (f" reason={llm['reason']}" if llm.get("reason") else ""))
        for item in result["added"]:
            print(f"+ {item['id']} [{item.get('severity')}] {item.get('category')} "
                  f"{item.get('requirement_id')} | {item.get('text')}")
    else:
        item = result["item"]
        _print_summary(result["summary"])
        signer = (item.get("answered_by") or item.get("accepted_by")
                  or item.get("rejected_by") or "")
        print(f"{item['id']} → {item.get('status')} (by {signer})")
    if args.command == "list" and args.gate and result.get("blocked"):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
