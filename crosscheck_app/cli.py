"""Single user-facing CLI for Crosscheck."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

from core.release_policy import MATURITY_LEVELS, quality_gate_defaults


ROOT = Path(__file__).resolve().parent.parent  # 仓库根(本文件在 crosscheck_app/ 下)

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass


def _run(script: str, arguments: list[str]) -> int:
    environment = dict(os.environ)
    environment.setdefault("PYTHONUTF8", "1")
    existing_pythonpath = environment.get("PYTHONPATH")
    environment["PYTHONPATH"] = os.pathsep.join(
        [str(ROOT), existing_pythonpath] if existing_pythonpath else [str(ROOT)]
    )
    return subprocess.call([sys.executable, str(ROOT / script), *arguments], cwd=ROOT, env=environment)


def _forward(args: argparse.Namespace, names: list[str]) -> list[str]:
    values: list[str] = []
    for name in names:
        value = getattr(args, name, None)
        option = "--" + name.replace("_", "-")
        if isinstance(value, bool):
            if value:
                values.append(option)
        elif value not in (None, ""):
            values.extend([option, str(value)])
    return values


def _write_flags(args: argparse.Namespace) -> list[str]:
    """显式关闭写操作的旗标;默认放开时不用转发任何旗标。"""
    if getattr(args, "read_only", False):
        return ["--read-only"]
    if getattr(args, "allow_write", True) is False:
        return ["--no-allow-write"]
    return []


def build_parser(policy_path: str | Path | None = None) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="crosscheck", description="企业 Web 系统自主测试与跨层验证")
    sub = parser.add_subparsers(dest="command", required=True)
    gate_defaults = quality_gate_defaults(policy_path)

    sub.add_parser("doctor", help="检查 Python、依赖和 Chromium")
    login = sub.add_parser("login", help="登录并保存可复用登录态（先体检再登录）")
    login.add_argument("--url", required=True)
    login.add_argument("--workspace", default="workspace")
    login.add_argument("--site")
    login.add_argument("--session")
    login.add_argument("--headed", action="store_true")
    login.add_argument("--force", action="store_true")
    login.add_argument("--timeout", type=int, default=240)
    login.add_argument("--json", action="store_true")
    init = sub.add_parser("init", help="创建业务 workspace")
    init.add_argument("workspace")

    onboard = sub.add_parser("onboard", help="扫描并接入新系统")
    onboard.add_argument("arguments", nargs=argparse.REMAINDER)

    flow = sub.add_parser("flow", help="统一分析、补缺、复核、READY 执行和报告闭环")
    flow.add_argument("arguments", nargs=argparse.REMAINDER)

    ui_pilot = sub.add_parser("ui-pilot", help="自动发现并执行低风险 UI-only Pilot")
    ui_pilot.add_argument("--workspace", default="workspace")
    ui_pilot.add_argument("--suite")
    ui_pilot.add_argument("--cases")
    ui_pilot.add_argument("--only")
    ui_pilot.add_argument("--pilot-size", type=int, default=3)
    ui_pilot.add_argument("--run-id")
    ui_pilot.add_argument("--plan-only", action="store_true")
    ui_pilot.add_argument("--no-session-refresh", action="store_true")
    ui_pilot.add_argument("--no-resume", action="store_true")

    ui_test = sub.add_parser("ui-test", help="给定用例和环境地址，自动建模并执行 UI 测试")
    ui_test.add_argument("--cases", required=True)
    ui_test.add_argument("--url", required=True)
    ui_test.add_argument("--workspace", default="workspace")
    ui_test.add_argument("--session")
    ui_test.add_argument("--run-id")
    ui_test.add_argument("--only")
    ui_test.add_argument("--allow-write", action=argparse.BooleanOptionalAction, default=True,
                        help="写操作默认放开;--no-allow-write 显式关闭")
    ui_test.add_argument("--read-only", action="store_true", help="显式关闭写操作")
    ui_test.add_argument("--write-scope")
    ui_test.add_argument("--headed", action="store_true")
    ui_test.add_argument("--visual-baselines")
    ui_test.add_argument("--visual-threshold", type=float, default=0.0)

    ui_run = sub.add_parser("ui-run", help="URL + 用例的一键 UI-first 测试并复用业务 Skill")
    ui_run.add_argument("--cases", required=True)
    ui_run.add_argument("--url", required=True)
    ui_run.add_argument("--workspace", default="workspace")
    ui_run.add_argument("--session")
    ui_run.add_argument("--skill")
    ui_run.add_argument("--run-id")
    ui_run.add_argument("--only")
    ui_run.add_argument("--allow-write", action=argparse.BooleanOptionalAction, default=True,
                       help="写操作默认放开;--no-allow-write 显式关闭")
    ui_run.add_argument("--read-only", action="store_true", help="显式关闭写操作")
    ui_run.add_argument("--write-scope")
    ui_run.add_argument("--headed", action="store_true")
    ui_run.add_argument("--ensure-login", action="store_true")
    ui_run.add_argument("--no-session-refresh", action="store_true")
    ui_run.add_argument("--visual-baselines")
    ui_run.add_argument("--visual-threshold", type=float, default=0.0)
    agent_test = sub.add_parser("agent-test", help="自然语言驱动的自主 UI 测试")
    agent_test.add_argument("--url", required=True)
    agent_test.add_argument("--instruction", required=True)
    agent_test.add_argument("--answer", action="append", default=[], help="回答 Agent 的澄清问题，可重复")
    agent_test.add_argument("--workspace", default="workspace")
    agent_test.add_argument("--role", default="default")
    agent_test.add_argument("--session")
    agent_test.add_argument("--site",
                            help="指定站点 profile(同一 host 多系统时避免按 URL 猜错站点)")
    agent_test.add_argument("--risk-policy", choices=("read_only", "authorized_write"),
                            default="authorized_write",
                            help="默认 authorized_write(写操作默认放开);read_only 显式关闭")
    agent_test.add_argument("--allow-write", action=argparse.BooleanOptionalAction, default=True,
                            help="写操作默认放开;--no-allow-write 显式关闭")
    agent_test.add_argument("--read-only", action="store_true", help="显式关闭写操作")
    agent_test.add_argument("--allow-destructive", action="store_true",
                            help="在写授权之上再放行删除/作废类不可逆动作(仅限测试环境)")
    agent_test.add_argument("--write-scope")
    agent_test.add_argument("--run-id")
    agent_test.add_argument("--max-steps", type=int, default=20)
    agent_test.add_argument("--scenarios", action="store_true",
                            help="场景执行闭环:逐条只读执行主流程/异常/边界场景并分别报告(写场景不自动执行)")
    agent_test.add_argument("--headed", action="store_true")
    agent_test.add_argument("--save-regression", action="store_true", help="保存成功轨迹供后续回归")
    agent_test.add_argument("--no-persist", action="store_true", help=argparse.SUPPRESS)
    agent_test.add_argument("--no-session-refresh", action="store_true")
    agent_test.add_argument("--browser", choices=("chromium", "firefox", "webkit"),
                            default="chromium", help="浏览器内核;默认 Chromium")
    agent_test.add_argument("--history", action="store_true", help="显示最近的自然语言测试历史")
    test = sub.add_parser("test", help="自然语言优先的统一测试入口")
    test.add_argument("request", nargs="*", help="URL 和自然语言目标；URL 可放在句子任意位置")
    test.add_argument("--cases", help="xlsx/csv/json/yaml 用例文件；提供后进入用例驱动模式")
    test.add_argument("--compiled", action="store_true",
                      help="--cases 指向编译后的 v2 用例(目录/文件)，按 steps/oracles 直跑")
    test.add_argument("--url", dest="url_option")
    test.add_argument("--answer", action="append", default=[], help="回答 Agent 的澄清问题，可重复")
    test.add_argument("--source", action="append", help="代码、技术方案、数据库 schema 或目录，可重复")
    test.add_argument("--only")
    test.add_argument("--plan-only", action="store_true")
    test.add_argument("--workspace", default="workspace")
    test.add_argument("--headed", action="store_true")
    test.add_argument("--max-steps", type=int, default=30)
    test.add_argument("--scenarios", action="store_true",
                      help="场景执行闭环:逐条只读执行主流程/异常/边界场景并分别报告(写场景不自动执行)")
    test.add_argument("--session")
    test.add_argument("--site",
                      help="指定站点 profile(同一 host 多系统时避免按 URL 猜错站点)")
    test.add_argument("--role", default="default")
    test.add_argument("--risk-policy", choices=("read_only", "authorized_write"),
                      default="authorized_write",
                      help="默认 authorized_write(写操作默认放开);read_only 显式关闭")
    test.add_argument("--allow-write", action=argparse.BooleanOptionalAction, default=True,
                      help="写操作默认放开;--no-allow-write 显式关闭")
    test.add_argument("--read-only", action="store_true", help="显式关闭写操作")
    test.add_argument("--write-scope")
    test.add_argument("--run-id")
    test.add_argument("--save-regression", action="store_true", help="保存成功轨迹供后续回归")
    test.add_argument("--no-persist", action="store_true", help=argparse.SUPPRESS)
    test.add_argument("--no-session-refresh", action="store_true")
    test.add_argument("--workers", type=int, default=1,
                      help="只读用例并发数;写用例始终串行(默认 1=全串行)")
    test.add_argument("--browser", choices=("chromium", "firefox", "webkit"),
                      default="chromium", help="浏览器内核;默认 Chromium")
    test.add_argument("--profiles",
                      help="多环境/多账号:逗号分隔的 profile 名,逐环境执行并写 matrix.json")
    test.add_argument("--history", action="store_true", help="显示最近的自然语言测试历史")
    maturity = sub.add_parser("maturity-acceptance", help="验收自主 UI 测试四阶段成熟度")
    maturity.add_argument("--samples", required=True)
    maturity.add_argument("--output")
    benchmark = sub.add_parser("ui-agent-benchmark", help="运行真实浏览器自主 UI 成熟度基准")
    benchmark.add_argument("--output", required=True)
    benchmark.add_argument("--repetitions", type=int, default=20)
    real_acceptance = sub.add_parser("real-ui-acceptance", help="运行真实系统自然语言 UI 验收清单")
    real_acceptance.add_argument("--manifest", required=True)
    real_acceptance.add_argument("--output", required=True)
    real_acceptance.add_argument("--workspace", default="workspace")
    case_run = sub.add_parser("case-run", help="以用例为主线执行自主 UI 测试并生成覆盖报告")
    case_run.add_argument("--cases", required=True, help="xlsx/csv/json/yaml 用例文件")
    case_run.add_argument("--url", default="")
    case_run.add_argument("--compiled", action="store_true",
                          help="按编译后的 v2 steps/oracles 直跑，不再用散文正则解析")
    case_run.add_argument("--workspace", default="workspace")
    case_run.add_argument("--source", action="append", help="代码、技术方案、数据库 schema 或目录，可重复")
    case_run.add_argument("--only")
    case_run.add_argument("--role", default="default")
    case_run.add_argument("--session")
    case_run.add_argument("--site",
                          help="指定站点 profile(同一 host 多系统时避免按 URL 猜错站点)")
    case_run.add_argument("--run-id")
    case_run.add_argument("--max-steps", type=int, default=30)
    case_run.add_argument("--workers", type=int, default=1,
                          help="只读用例并发数;写用例始终串行(默认 1=全串行)")
    case_run.add_argument("--browser", choices=("chromium", "firefox", "webkit"),
                          default="chromium", help="浏览器内核;默认 Chromium")
    case_run.add_argument("--profiles",
                          help="多环境/多账号:逗号分隔的 profile 名,逐环境执行并写 matrix.json")
    case_run.add_argument("--headed", action="store_true")
    case_run.add_argument("--plan-only", action="store_true")
    case_run.add_argument("--risk-policy", choices=("read_only", "authorized_write"),
                          default="authorized_write",
                          help="默认 authorized_write(写操作默认放开);read_only 显式关闭")
    case_run.add_argument("--allow-write", action=argparse.BooleanOptionalAction, default=True,
                          help="写操作默认放开;--no-allow-write 显式关闭")
    case_run.add_argument("--read-only", action="store_true", help="显式关闭写操作")
    case_run.add_argument("--write-scope")
    case_run.add_argument("--no-persist", action="store_true")
    case_run.add_argument("--no-session-refresh", action="store_true")
    case_run.add_argument("--min-strict-ratio", type=float, default=None,
                          help="严格断言占比下限 0~1;低于阈值整轮判 FAILED(写 summary.quality_gate)")
    case_run.add_argument("--repeat", type=int, default=None,
                          help="同一批用例重复执行轮数 1~20;跨轮 verdict 不一致记为 flaky")

    compile_case = sub.add_parser("case-compile", help="把散文用例确定性编译为 v2 steps/oracles")
    compile_case.add_argument("--cases", required=True, help="xlsx/csv/json/yaml 散文用例")
    compile_case.add_argument("--url", required=True)
    compile_case.add_argument("--workspace", default="workspace")
    compile_case.add_argument("--out", help="编译报告目录")
    compile_case.add_argument("--cases-out", dest="cases_out", help="编译后 v2 yaml 输出目录")
    compile_case.add_argument("--source", action="append", default=[],
                              help="前端源码路径(可重复):抽出选择器绑定并写进编译步骤")
    compile_case.add_argument("--llm", action="store_true",
                              help="启用 LLM 编译 pass(默认复用环境 Claude:ANTHROPIC_BASE_URL/ANTHROPIC_MODEL;VTA_LLM_* 可显式覆盖)")
    compile_case.add_argument("--proposals", help="人工复核后的提案文件,离线应用")

    case_gen = sub.add_parser("case-gen", help="散文用例 → 工具可执行的 v2 结构化用例(PageProfile 驱动)")
    case_gen.add_argument("--cases", required=True, help="xlsx/csv/json 用例文件")
    case_gen.add_argument("--profile", required=True, help="页面模型 YAML(路由/页签/列名/控件/夹具)")
    case_gen.add_argument("--out", required=True, help="结构化用例输出目录")
    case_gen.add_argument("--only", help="只生成指定 case_id,逗号分隔")
    case_gen.add_argument("--quiet", action="store_true")

    oracle_autogen = sub.add_parser("oracle-autogen", help="用例预期文本 → 结构化 Oracle 候选(候选态,人审晋级)")
    oracle_autogen.add_argument("--suite", required=True)
    oracle_autogen.add_argument("--workspace")
    oracle_autogen.add_argument("--llm", action="store_true",
                                help="开档位B(需 workspace 注册 oracle_extractor,默认降级A)")
    oracle_autogen.add_argument("--from-snapshot", dest="from_snapshot",
                                help="从候选快照报告可复现晋级(只从快照写回,不重调模型)")
    oracle_autogen.add_argument("--promote", action="append", default=[],
                                help="人审晋级的 case_key/case_id(可多次)")
    oracle_autogen.add_argument("--output", default="oracle-autogen.json")

    adversarial_gen = sub.add_parser("adversarial-gen", help="契约/约束 → 负向用例(必填/枚举/类型/状态机)")
    adversarial_gen.add_argument("--contract", help="contract-ingest 产出的契约 JSON")
    adversarial_gen.add_argument("--constraints", help="字段约束 JSON(column/required/enum/type)")
    adversarial_gen.add_argument("--out", help="负向用例 JSON 输出路径")
    adversarial_gen.add_argument("--cases-out", dest="cases_out", help="负向 v2 用例目录(可选)")

    case_review = sub.add_parser("case-review", help="人工复核用例并写回 human_verified 审批")
    case_review.add_argument("--cases", required=True, help="用例目录或文件")
    case_review.add_argument("--accept", action="append", default=[], help="通过并写 human_verified 的 case_id")
    case_review.add_argument("--reject", action="append", default=[], help="驳回的 case_id")
    case_review.add_argument("--reviewer", default="", help="复核人")
    case_review.add_argument("--note", default="")
    case_review.add_argument("--output", help="复核报告输出路径")
    case_review.add_argument("--clarifications", default=None,
                             help="澄清清单持久化目录(二.1 回填通道)")
    case_review.add_argument("--answer", action="append", default=[],
                             help="回填澄清项答案,格式 id=内容(可重复)")
    case_review.add_argument("--accept-clarification", dest="accept_clarification",
                             action="append", default=[],
                             help="接受澄清项风险并留署名,格式 id[=署名](可重复)")

    case_bind = sub.add_parser(
        "case-bind", help="v2 用例执行绑定生成 + 校验(对齐 target suite,dry-run compile_case)")
    case_bind.add_argument("--cases", required=True, help="v2 用例目录或单个 YAML 文件")
    case_bind.add_argument("--suite", required=True, help="suite 目录(含 suite.yaml)或 suite.yaml")
    case_bind.add_argument("--workspace", default=None,
                           help="workspace 根(缺省由 <workspace>/suites/ 布局推导)")
    case_bind.add_argument("--out-dir", dest="out_dir", default=None,
                           help="把绑定通过的用例写到该目录(不动原件)")
    case_bind.add_argument("--write", action="store_true", help="把绑定通过的用例写回原文件")
    case_bind.add_argument("--output", default=None, help="JSON 报告输出路径")
    case_bind.add_argument("--json", action="store_true", help="只向 stdout 输出 JSON 结果")

    case_export = sub.add_parser("case-export", help="v2 用例导出为 Markdown / xlsx 人工复核稿 / 流程文档")
    case_export.add_argument("--cases", required=True,
                             help="v2 用例目录或文件;--format flow 时为 suite 目录或 suite 文件")
    case_export.add_argument("--out", default="workspace/exports", help="输出目录(默认 workspace/exports)")
    case_export.add_argument("--format", choices=["md", "xlsx", "both", "flow"], default="md",
                             help="导出格式(默认 md)")
    case_export.add_argument("--stem", default="cases", help="输出文件名主干(默认 cases)")
    case_export.add_argument("--sheet-name", dest="sheet_name", default="cases_review",
                             help="xlsx 工作表名(默认 cases_review)")

    case_merge = sub.add_parser(
        "case-merge", help="三方语义合并:原用例 / 导出文件 / 人工修改后 → 合并结果 + 人工复核清单")
    case_merge.add_argument("--cases", required=True, help="原用例目录或文件(.yaml/.yml/.json)")
    case_merge.add_argument("--modified", required=True,
                            help="人工修改后的导出表(.xlsx / .json / .yaml)")
    case_merge.add_argument("--exported", default=None,
                            help="导出时的人工复核表(可选;缺省以原用例当前状态为基线)")
    case_merge.add_argument("--out", default="workspace/merge", help="输出目录(默认 workspace/merge)")
    case_merge.add_argument("--apply", action="store_true", help="把合并结果写回原用例文件")
    case_merge.add_argument("--json", action="store_true", help="只向 stdout 输出 JSON 结果")

    triage = sub.add_parser(
        "triage", help="失败归因人工复核队列:低置信度(<阈值,默认 0.7)失败自动入队")
    triage_sub = triage.add_subparsers(dest="triage_command")
    triage_review = triage_sub.add_parser(
        "review", help="扫描运行报告把低置信度失败写入复核队列,或对队列项做人工裁决")
    triage_review.add_argument("--run", default=None, help="case-run 报告目录或 summary.json")
    triage_review.add_argument("--queue", default="workspace/triage/review_queue.json",
                               help="复核队列 JSON 文件")
    triage_review.add_argument("--threshold", type=float, default=0.7,
                               help="置信度阈值,低于该值进人工复核(默认 0.7)")
    triage_review.add_argument("--output", default=None, help="把本次结果另存为 JSON 文件")
    triage_review.add_argument("--decide", choices=["confirmed", "reclassified", "dismissed"],
                               default=None, help="人工裁决一条复核项")
    triage_review.add_argument("--case-id", dest="case_id", default=None, help="裁决的用例 ID")
    triage_review.add_argument("--bucket", default=None, help="reclassified 时给出新桶")
    triage_review.add_argument("--reviewer", default="", help="复核人")
    triage_review.add_argument("--note", default="", help="复核说明")
    triage_review.add_argument("--json", action="store_true", help="只向 stdout 输出 JSON")

    evalset = sub.add_parser(
        "evalset", help="评测集骨架(方案 2.4):清单校验/历史失败样本抽取/指标门禁")
    evalset.add_argument("evalset_command", choices=["validate", "samples", "score"],
                         help="validate 校验清单;samples 抽失败样本;score 判定指标门禁")
    evalset.add_argument("--manifest", default=None, help="评测集清单 YAML(默认 evalset/manifest.yaml)")
    evalset.add_argument("--workspace", default=None, help="workspace 目录(默认 workspace)")
    evalset.add_argument("--out", default=None, help="输出文件(JSONL / JSON)")
    evalset.add_argument("--limit", type=int, default=None, help="失败样本条数上限(默认 50)")
    evalset.add_argument("--observations", default=None, help="score 用的观测指标 JSON")
    evalset.add_argument("--strict", action="store_true",
                         help="validate 时 workspace 引用缺失也判错")
    evalset.add_argument("--require-ready", dest="require_ready", action="store_true",
                         help="validate 时要求全部评测项 ready")
    evalset.add_argument("--allow-partial", dest="allow_partial", action="store_true",
                         help="score 时缺失指标不阻断门禁")
    evalset.add_argument("--json", action="store_true", help="只向 stdout 输出 JSON")

    case_explain = sub.add_parser("case-explain",
                                  help="解释用例判定标准与成功规则(必须过/权重/临界项/部分通过条件)")
    case_explain.add_argument("case_id", nargs="?", default="", help="case_id(省略则解释全部用例)")
    case_explain.add_argument("--cases", default="workspace/cases", help="用例目录或单个 YAML 文件")
    case_explain.add_argument("--author", default="", help="未写 provenance 时的默认署名")
    case_explain.add_argument("--json", action="store_true", help="输出完整 JSON")
    case_explain.add_argument("--output", help="解释报告 JSON 输出路径")

    def _add_intake_args(target: argparse.ArgumentParser) -> None:
        target.add_argument("--prd", required=True, help="PRD/需求文本文件(.md/.txt)")
        target.add_argument("--source", default="prd", help="来源标识(默认 prd)")
        target.add_argument("--module", default="", help="模块名(写入条目)")
        target.add_argument("--candidates",
                            help="外部候选 JSON(list 或 {\"candidates\": [...]})")
        target.add_argument("--cases", help="已有 v2 用例文件/目录(缺省用本次草稿)")
        target.add_argument("--cases-out", dest="cases_out",
                            help="用例草稿输出路径(.yaml/.json)")
        target.add_argument("--out",
                            help="输出目录(intake.json/coverage.json/coverage.md/drafts.yaml)")
        target.add_argument("--llm", action="store_true",
                            help="启用受护栏的 LLM 需求抽取(未启用/未配置时降级为确定性结果)")
        target.add_argument("--llm-config", dest="llm_config",
                            help="LLM 配置 YAML/JSON(缺省读 VTA_LLM_* / ANTHROPIC_* 环境变量)")
        target.add_argument("--draft", action="store_true",
                            help="生成 requirement_model + intent_planner v2 草稿 + 覆盖门禁 + 疑问清单")
        target.add_argument("--workspace", default=None,
                            help="workspace 目录(默认 workspace;LLM 审计/缓存放 <workspace>/.crosscheck)")
        target.add_argument("--store", default=None,
                            help="clarification_loop 存储目录(默认 <workspace>/clarifications)")
        target.add_argument("--knowledge-root", dest="knowledge_root", default=None,
                            help="知识库根目录(默认与 store 相同)")
        target.add_argument("--json", action="store_true", help="在 stdout 打印完整结果 JSON")

    requirement_intake = sub.add_parser(
        "requirement-intake", help="PRD/需求文本 → 条目、未决问题、用例草稿与覆盖报告")
    _add_intake_args(requirement_intake)

    requirement = sub.add_parser(
        "requirement", help="Phase 1 需求端:requirement intake --llm --draft(条目模型/草稿/门禁/疑问清单)")
    requirement_sub = requirement.add_subparsers(dest="requirement_command")
    requirement_intake_v2 = requirement_sub.add_parser(
        "intake", help="PRD/需求文本 → 条目模型、v2 草稿、覆盖门禁、remediation、疑问清单")
    _add_intake_args(requirement_intake_v2)

    clarification = sub.add_parser(
        "clarification",
        help="Phase 1 疑问清单:detect 检测 / list 列表 / export 导出 / answer 回填 / accept 接受 / reject 驳回")
    clarification_sub = clarification.add_subparsers(dest="clarification_command")
    clr_detect = clarification_sub.add_parser("detect", help="规则库歧义检测(+可选受限 LLM 候选)")
    clr_detect.add_argument("--prd", default=None, help="PRD/需求文本文件(.md/.txt)")
    clr_detect.add_argument("--model", dest="model", default=None,
                            help="requirement_model JSON(与 --prd 二选一)")
    clr_detect.add_argument("--module", default="", help="模块名")
    clr_detect.add_argument("--store", default=None, help="疑问清单目录(默认 workspace/clarifications)")
    clr_detect.add_argument("--knowledge-root", dest="knowledge_root", default=None,
                            help="知识库根目录(默认与 store 相同)")
    clr_detect.add_argument("--llm", action="store_true", help="附加受限 LLM 歧义候选")
    clr_detect.add_argument("--llm-config", dest="llm_config", default=None,
                            help="LLM 配置 YAML/JSON")
    clr_detect.add_argument("--workspace", default=None,
                            help="workspace 目录(LLM 审计/缓存放 <workspace>/.crosscheck)")
    clr_detect.add_argument("--json", action="store_true", help="只向 stdout 输出 JSON")
    clr_list = clarification_sub.add_parser("list", help="列出疑问清单(--gate:blocking open 时退出码 2)")
    clr_list.add_argument("--store", default=None)
    clr_list.add_argument("--status",
                          choices=["open", "answered", "accepted", "rejected"], default=None)
    clr_list.add_argument("--severity", choices=["blocking", "info"], default=None)
    clr_list.add_argument("--gate", action="store_true",
                          help="存在 blocking open 疑问时退出码 2")
    clr_list.add_argument("--json", action="store_true")
    clr_export = clarification_sub.add_parser("export", help="导出 md / xlsx / 飞书载荷")
    clr_export.add_argument("--store", default=None)
    clr_export.add_argument("--format", default="md", choices=["md", "xlsx", "feishu", "all"])
    clr_export.add_argument("--out", default=None, help="输出文件或目录")
    clr_export.add_argument("--json", action="store_true")
    clr_answer = clarification_sub.add_parser("answer", help="回填答案(open → answered)")
    clr_answer.add_argument("item_id", help="疑问 id(如 CLR-001)")
    clr_answer.add_argument("--answer", required=True, help="回答内容")
    clr_answer.add_argument("--by", dest="answered_by", required=True, help="回答人")
    clr_answer.add_argument("--evidence", default="", help="证据引用")
    clr_answer.add_argument("--store", default=None)
    clr_answer.add_argument("--knowledge-root", dest="knowledge_root", default=None)
    clr_answer.add_argument("--json", action="store_true")
    clr_accept = clarification_sub.add_parser("accept", help="接受口径(answered → accepted)")
    clr_accept.add_argument("item_id", help="疑问 id(如 CLR-001)")
    clr_accept.add_argument("--by", dest="accepted_by", required=True, help="接受人")
    clr_accept.add_argument("--note", default="", help="接受说明")
    clr_accept.add_argument("--evidence", default="", help="证据引用")
    clr_accept.add_argument("--store", default=None)
    clr_accept.add_argument("--knowledge-root", dest="knowledge_root", default=None)
    clr_accept.add_argument("--json", action="store_true")
    clr_reject = clarification_sub.add_parser(
        "reject", help="驳回非业务/无效疑问(open/answered → rejected 终态)")
    clr_reject.add_argument("item_id", help="疑问 id(如 CLR-001)")
    clr_reject.add_argument("--by", dest="rejected_by", required=True, help="驳回人")
    clr_reject.add_argument("--reason", required=True, help="驳回理由")
    clr_reject.add_argument("--evidence", default="", help="证据引用")
    clr_reject.add_argument("--store", default=None)
    clr_reject.add_argument("--knowledge-root", dest="knowledge_root", default=None)
    clr_reject.add_argument("--json", action="store_true")

    scenario = sub.add_parser(
        "scenario", help="Phase 1/2 场景端:plan 一键规划 / matrix 覆盖矩阵 / boundary 边界值 / select 执行集 / override 人工覆盖 / schedule 调度 / compile 场景编译 / state-model 页面状态机")
    scenario_sub = scenario.add_subparsers(dest="scenario_command")
    sc_plan = scenario_sub.add_parser("plan", help="一键:矩阵 + 缺口 + 执行集 + 调度(+ 可选边界用例)")
    sc_plan.add_argument("--cases", required=True, help="用例文件或目录(yaml/json)")
    sc_plan.add_argument("--model", dest="model", default=None, help="requirement_model JSON")
    sc_plan.add_argument("--change-impact", dest="change_impact", default=None,
                         help="逗号分隔的变更范围,或 JSON 文件")
    sc_plan.add_argument("--risk-config", dest="risk_config", default=None)
    sc_plan.add_argument("--top", type=int, default=None)
    sc_plan.add_argument("--min-priority", dest="min_priority", default=None,
                         choices=list(("P0", "P1", "P2", "P3")))
    sc_plan.add_argument("--workers", type=int, default=1)
    sc_plan.add_argument("--out", default=None, help="输出目录")
    sc_plan.add_argument("--json", action="store_true")
    sc_matrix = scenario_sub.add_parser("matrix", help="输出模块 × 场景类型覆盖矩阵与缺口")
    sc_matrix.add_argument("--cases", required=True)
    sc_matrix.add_argument("--out", default=None, help="输出 .md 或 .json")
    sc_matrix.add_argument("--json", action="store_true")
    sc_boundary = scenario_sub.add_parser("boundary", help="从 requirement_model 生成边界值 v2 草稿")
    sc_boundary.add_argument("--model", dest="model", default=None)
    sc_boundary.add_argument("--prd", default=None)
    sc_boundary.add_argument("--module", default="")
    sc_boundary.add_argument("--id-prefix", dest="id_prefix", default="BND")
    sc_boundary.add_argument("--out", default=None)
    sc_boundary.add_argument("--json", action="store_true")
    sc_select = scenario_sub.add_parser("select", help="推荐执行集/回归范围")
    sc_select.add_argument("--cases", required=True)
    sc_select.add_argument("--coverage", default=None)
    sc_select.add_argument("--change-impact", dest="change_impact", default=None)
    sc_select.add_argument("--risk-config", dest="risk_config", default=None)
    sc_select.add_argument("--top", type=int, default=None)
    sc_select.add_argument("--min-priority", dest="min_priority", default=None,
                           choices=list(("P0", "P1", "P2", "P3")))
    sc_select.add_argument("--out", default=None)
    sc_select.add_argument("--json", action="store_true")
    sc_override = scenario_sub.add_parser("override", help="人工 level 覆盖(必须填理由与操作人)")
    sc_override.add_argument("--case-id", dest="case_id", required=True)
    sc_override.add_argument("--level", required=True, choices=list(("P0", "P1", "P2", "P3")))
    sc_override.add_argument("--reason", required=True)
    sc_override.add_argument("--actor", required=True)
    sc_override.add_argument("--cases", default=None)
    sc_override.add_argument("--out", default=None)
    sc_override.add_argument("--audit", default=None)
    sc_override.add_argument("--json", action="store_true")
    sc_schedule = scenario_sub.add_parser("schedule", help="按风险排序后分批")
    sc_schedule.add_argument("--cases", required=True)
    sc_schedule.add_argument("--workers", type=int, default=1)
    sc_schedule.add_argument("--coverage", default=None)
    sc_schedule.add_argument("--change-impact", dest="change_impact", default=None)
    sc_schedule.add_argument("--risk-config", dest="risk_config", default=None)
    sc_schedule.add_argument("--json", action="store_true")
    sc_compile = scenario_sub.add_parser(
        "compile", help="Phase 2:场景描述 → case_v2 草稿 + sequence 草稿 + PageProfile 绑定报告")
    sc_compile.add_argument("--scenario", required=True, help="场景描述文件;'-' 读标准输入")
    sc_compile.add_argument("--profile", required=True, help="PageProfile YAML")
    sc_compile.add_argument("--module", default="")
    sc_compile.add_argument("--scenario-id", dest="scenario_id", default="")
    sc_compile.add_argument("--workspace", default=None, help="workspace 目录(附前置就绪度)")
    sc_compile.add_argument("--no-checkpoints", dest="no_checkpoints", action="store_true",
                            help="不挂默认 step_checkpoint")
    sc_compile.add_argument("--out", default=None, help="输出目录(plan.json/cases.yaml/sequence.yaml)")
    sc_compile.add_argument("--json", action="store_true")
    sc_state = scenario_sub.add_parser(
        "state-model", help="Phase 2:PageProfile → 页面状态机(states/transitions/覆盖度)")
    sc_state.add_argument("--profile", required=True, help="PageProfile YAML")
    sc_state.add_argument("--actionmap", default=None, help="actionmap JSON(可选)")
    sc_state.add_argument("--envmap", default=None, help="envmap JSON(可选)")
    sc_state.add_argument("--out", default=None, help="输出状态机 JSON 文件")
    sc_state.add_argument("--json", action="store_true")

    drift = sub.add_parser(
        "drift", help="Phase 3 三.1:detect DOM 漂移检测 / recertify 漂移触发复认证 / drill 20 种元素变更演练")
    drift_sub = drift.add_subparsers(dest="drift_command")
    dr_detect = drift_sub.add_parser("detect", help="对比基线与当前 DOM 快照,输出漂移报告")
    dr_detect.add_argument("--baseline", required=True)
    dr_detect.add_argument("--current", required=True)
    dr_detect.add_argument("--assets", default=None, help="资产清单 JSON(列表或 {assets: [...]})")
    dr_detect.add_argument("--system", default="")
    dr_detect.add_argument("--out", default=None, help="把漂移报告 JSON 写到该路径")
    dr_detect.add_argument("--json", action="store_true")
    dr_detect.add_argument("--fail-on-drift", dest="fail_on_drift", action="store_true",
                           help="严重度 ≥ major 时返回码 4")
    dr_recertify = drift_sub.add_parser("recertify", help="按漂移报告对受影响已批准资产发起复认证")
    dr_recertify.add_argument("--suite", required=True)
    dr_recertify.add_argument("--report", required=True, help="drift detect 输出的 JSON 报告")
    dr_recertify.add_argument("--requester", required=True)
    dr_recertify.add_argument("--reason", default="")
    dr_recertify.add_argument("--minimum-severity", dest="minimum_severity", default="major",
                              choices=("minor", "major", "critical"))
    dr_recertify.add_argument("--json", action="store_true")
    dr_drill = drift_sub.add_parser("drill", help="20 种元素变更演练(适配成功率 / 错误 PASS / 召回)")
    dr_drill.add_argument("--out", default=None, help="输出目录(drift_drill.json + drift_drill.txt)")
    dr_drill.add_argument("--json", action="store_true")

    ai_casegen = sub.add_parser("ai-casegen", help="AI 起草用例(带护栏,只产出待人工确认的草案)")
    ai_casegen.add_argument("--cases", required=True)
    ai_casegen.add_argument("--profile", required=True)
    ai_casegen.add_argument("--out", required=True)
    ai_casegen.add_argument("--only")
    ai_casegen.add_argument("--llm", action="store_true",
                            help="启用 LLM 起草 pass(默认复用环境 Claude:ANTHROPIC_BASE_URL/ANTHROPIC_MODEL;VTA_LLM_* 可显式覆盖)")
    ai_casegen.add_argument("--model", default="")
    ai_casegen.add_argument("--quiet", action="store_true")

    generate_and_run = sub.add_parser("generate-and-run", help="一键闭环:生成 → 审计 → 执行 → 报告")
    generate_and_run.add_argument("--url", required=True)
    generate_and_run.add_argument("--cases", required=True)
    generate_and_run.add_argument("--profile", required=True)
    generate_and_run.add_argument("--workspace", default="workspace")
    generate_and_run.add_argument("--source", action="append", default=[], help="前端源码路径(可重复)")
    generate_and_run.add_argument("--out")
    generate_and_run.add_argument("--run-id")
    generate_and_run.add_argument("--only")
    generate_and_run.add_argument("--allow-write", action=argparse.BooleanOptionalAction, default=True,
                                  help="写操作默认放开;--no-allow-write 显式关闭")
    generate_and_run.add_argument("--read-only", action="store_true", help="显式关闭写操作")
    generate_and_run.add_argument("--min-strict-ratio", type=float, default=None)
    generate_and_run.add_argument("--repeat", type=int, default=None)
    generate_and_run.add_argument("--headed", action="store_true")

    golden_regression = sub.add_parser("golden-regression", help="金标回归集:case-audit + casegen + 验收趋势")
    golden_regression.add_argument("--workspace", default="workspace")
    golden_regression.add_argument("--out")
    golden_regression.add_argument("--history")
    golden_regression.add_argument("--execute", action="store_true")

    case_feedback = sub.add_parser("case-feedback", help="执行失败归因回流到用例 issues")
    case_feedback.add_argument("--cases", required=True)
    case_feedback.add_argument("--run", required=True)
    case_feedback.add_argument("--out")

    ui_onboard = sub.add_parser("ui-onboard", help="用系统信息生成 profile、UI 应用模型和接入任务")
    ui_onboard.add_argument("--workspace", default="workspace")
    ui_onboard.add_argument("--system", required=True)
    ui_onboard.add_argument("--url", required=True)
    ui_onboard.add_argument("--cases", required=True)
    ui_onboard.add_argument("--login-mode", choices=["manual", "credential"], default="manual")
    ui_onboard.add_argument("--role", action="append", default=[])
    ui_onboard.add_argument("--source", action="append", default=[],
                            help="前端源码路径(可重复):用于生成 PageProfile 草稿")
    ui_onboard.add_argument("--allow-write", action=argparse.BooleanOptionalAction, default=True,
                           help="写操作默认放开;--no-allow-write 显式关闭")
    ui_onboard.add_argument("--cleanup")

    ui_assets = sub.add_parser("ui-assets", help="审核、激活和退役 UI binding 资产")
    ui_assets.add_argument("arguments", nargs=argparse.REMAINDER)

    gap_audit = sub.add_parser("ui-gap-audit", help="汇总 UI readiness、Binding 缺口和候选资产")
    gap_audit.add_argument("--workspace", default="workspace")
    gap_audit.add_argument("--readiness")
    gap_audit.add_argument("--output")

    plan = sub.add_parser("plan", help="评分并生成 canonical 执行计划")
    plan.add_argument("--suite", required=True)
    plan.add_argument("--workspace", default="workspace")
    plan.add_argument("--only")

    run = sub.add_parser("run", help="Pilot 后自动执行全部 READY 用例")
    run.add_argument("--suite", required=True)
    run.add_argument("--workspace", default="workspace")
    run.add_argument("--only")
    run.add_argument("--pilot-size", type=int, default=3)
    run.add_argument("--ensure-login", action="store_true")
    run.add_argument("--no-resume", action="store_true")
    run.add_argument("--run-id")
    run.add_argument("--ui-first", action="store_true")

    knowledge = sub.add_parser("knowledge", help="查询和治理项目知识")
    knowledge.add_argument("arguments", nargs=argparse.REMAINDER)

    dashboard = sub.add_parser("dashboard", help="生成或启动本地管理控制台")
    dashboard.add_argument("--workspace", default="workspace")
    dashboard.add_argument("--serve", action="store_true")
    dashboard.add_argument("--port", type=int, default=8765)

    system_map = sub.add_parser("map", help="生成 UI/API/DB/状态统一系统地图")
    system_map.add_argument("--workspace", default="workspace")
    system_map.add_argument("--output")

    readiness = sub.add_parser("readiness", help="诊断 canonical 套件 READY 缺口")
    readiness.add_argument("--suite", required=True)
    readiness.add_argument("--workspace", default="workspace")
    readiness.add_argument("--output")
    product_readiness = sub.add_parser("product-readiness", help="评估业务复杂度、自动化成熟度和生产就绪度")
    product_readiness.add_argument("--suite", required=True)
    product_readiness.add_argument("--workspace", default="workspace")
    product_readiness.add_argument("--run-report")
    product_readiness.add_argument("--output")
    product_readiness.add_argument("--markdown")
    remediation = sub.add_parser("product-remediation", help="生成前置状态和业务 Oracle 的审核草稿")
    remediation.add_argument("--suite", required=True)
    remediation.add_argument("--workspace", default="workspace")
    remediation.add_argument("--output")
    remediation.add_argument("--draft-dir")
    remediation_review = sub.add_parser("product-remediation-review", help="审核并晋级整改草稿")
    remediation_review.add_argument("--plan", required=True)
    remediation_review.add_argument("--suite", required=True)
    remediation_review.add_argument("--asset-id", required=True)
    remediation_review.add_argument("--reviewer", required=True)
    remediation_review.add_argument("--decision", choices=("approve", "reject"), required=True)
    remediation_review.add_argument("--updates")
    remediation_review.add_argument("--evidence", action="append", default=[])
    asset_health = sub.add_parser("asset-health", help="聚合 Fixture/Oracle 运行健康度")
    asset_health.add_argument("--suite", required=True)
    asset_health.add_argument("--output")
    asset_health.add_argument("--degrade-after", type=int, default=2)
    asset_health.add_argument("--unhealthy-after", type=int, default=3)
    asset_health.add_argument("--update-assets", action="store_true")
    domain_cap = sub.add_parser("domain-capability", help="评估业务域能力包覆盖率")
    domain_cap.add_argument("--suite", required=True)
    domain_cap.add_argument("--workspace", default="workspace")
    domain_cap.add_argument("--registry")
    domain_cap.add_argument("--environment", default="test")
    domain_cap.add_argument("--output")
    soak_report = sub.add_parser("soak-report", help="聚合连续运行为 soak 稳定性报告")
    soak_report.add_argument("--suite", required=True)
    soak_report.add_argument("--min-runs", type=int, default=5)
    soak_report.add_argument("--output")
    soak_report.add_argument("--summary-output")
    recertify = sub.add_parser("asset-recertify", help="重新认证 degraded/unhealthy Fixture 或 Oracle")
    recertify.add_argument("--suite", required=True)
    recertify.add_argument("--asset-type", choices=("fixture", "oracle"), required=True)
    recertify.add_argument("--asset-id", required=True)
    recertify.add_argument("action", choices=("request", "submit", "approve"))
    recertify.add_argument("--requester")
    recertify.add_argument("--reason")
    recertify.add_argument("--submitter")
    recertify.add_argument("--soak-runs", type=int)
    recertify.add_argument("--passed-runs", type=int)
    recertify.add_argument("--evidence", action="append", default=[])
    recertify.add_argument("--reviewer")
    recertify.add_argument("--minimum-soak-runs", type=int, default=5)
    quality_gate = sub.add_parser("quality-gate", help="执行统一业务质量门禁")
    quality_gate.add_argument("--suite", required=True)
    quality_gate.add_argument("--workspace", default="workspace")
    quality_gate.add_argument("--run-report")
    quality_gate.add_argument("--asset-report")
    quality_gate.add_argument("--output")
    quality_gate.add_argument("--markdown")
    quality_gate.add_argument("--policy", default=None,
                              help="release-policy.yaml 路径;阈值默认值取自该文件(缺省用仓库根)")
    quality_gate.add_argument("--min-score", type=float, default=gate_defaults["min_score"])
    quality_gate.add_argument("--min-maturity", choices=MATURITY_LEVELS,
                              default=gate_defaults["min_maturity"])
    quality_gate.add_argument("--min-preparation", type=float,
                              default=gate_defaults["min_preparation"])
    quality_gate.add_argument("--min-oracle", type=float, default=gate_defaults["min_oracle"])
    quality_gate.add_argument("--max-inconclusive", type=float,
                              default=gate_defaults["max_inconclusive"])
    quality_gate.add_argument("--max-degraded-assets", type=int,
                              default=gate_defaults["max_degraded_assets"])
    quality_gate.add_argument("--max-unhealthy-assets", type=int,
                              default=gate_defaults["max_unhealthy_assets"])
    quality_gate.add_argument("--max-open-handoffs", type=int,
                              default=gate_defaults["max_open_handoffs"],
                              help="允许保留的未处理 BLOCKED_NEEDS_HUMAN 交接单数(默认 0)")
    quality_gate.add_argument("--min-capability-coverage", type=float, default=1.0)
    quality_gate.add_argument("--allow-missing-capability-pack", action="store_true")
    quality_gate.add_argument("--allow-no-run", action="store_true")
    quality_gate.add_argument("--mode", choices=("off", "observe", "enforce"), default="enforce",
                              help="off=不判 / observe=只记录本会拦的不阻断 / enforce=拦（默认）")
    handoff_resolve = sub.add_parser("handoff-resolve", help="手工解除一条 BLOCKED_NEEDS_HUMAN 交接单")
    handoff_resolve.add_argument("--run-dir", required=True)
    handoff_resolve.add_argument("--hash", required=True)
    handoff_resolve.add_argument("--resolved-by", required=True)
    handoff_resolve.add_argument("--reason", default="")
    review_gate = sub.add_parser("review-gate", help="按基线分支 REVIEW.md 对当前改动做 diff 触发审查清单")
    review_gate.add_argument("--base-ref", default="main")
    review_gate.add_argument("--repo", default=".")
    review_gate.add_argument("--output")
    release_gate = sub.add_parser("release-gate", help="发布放行门禁 MVP：组装 quality_gate(observe)+manifest+review_gate+external_acceptance")
    release_gate.add_argument("--suite", default=None)
    release_gate.add_argument("--workspace", default="workspace")
    release_gate.add_argument("--repo", default=".")
    release_gate.add_argument("--base-ref", default="main")
    release_gate.add_argument("--policy", default=None)
    release_gate.add_argument("--manifest", default=None)
    release_gate.add_argument("--external", default=None)
    release_gate.add_argument("--waivers", default=None)
    release_gate.add_argument("--current-version", default="")
    release_gate.add_argument("--run-report")
    release_gate.add_argument("--asset-report")
    release_gate.add_argument("--reviewed-by", default="")
    release_gate.add_argument("--output")
    release_gate.add_argument("--markdown")
    release_gate.add_argument("--audit", default=None)
    release_gate.add_argument("--no-audit", action="store_true")
    release_gate.add_argument("--verify-audit", default=None)
    release_signoff = sub.add_parser(
        "release-signoff", help="conditional 维度签认：写 release-evidence.yaml 并重算 manifest_hash")
    release_signoff.add_argument("--manifest", required=True, help="release-evidence.yaml 路径")
    release_signoff.add_argument("--dimension", required=True, help="conditional 维度名（如 uat）")
    release_signoff.add_argument("--status", choices=["approved", "pass", "passed", "signed"],
                                 default="signed", help="签认状态（默认 signed）")
    release_signoff.add_argument("--evidence", required=True, help="证据引用（非空）")
    release_signoff.add_argument("--signed-by", dest="signed_by", required=True,
                                 help="签认人（具体人类负责人；AI 名称会被拒绝）")
    release_signoff.add_argument("--note", default="")
    release_signoff.add_argument("--signed-at", dest="signed_at", default="")
    release_signoff.add_argument("--dry-run", action="store_true", help="只计算不写回文件")
    rule_mine = sub.add_parser("rule-mine", help="从运行证据提炼 REVIEW.md 规则候选（默认只提议）")
    rule_mine.add_argument("--runs", required=True)
    rule_mine.add_argument("--handoffs")
    rule_mine.add_argument("--review", default="REVIEW.md")
    rule_mine.add_argument("--min-occurrences", type=int, default=2)
    rule_mine.add_argument("--output")
    rule_mine.add_argument("--apply", action="store_true")
    rule_prune = sub.add_parser("rule-prune", help="提议可清理的 REVIEW.md 规则（默认只提议，不删）")
    rule_prune.add_argument("--review", default="REVIEW.md")
    rule_prune.add_argument("--usage")
    rule_prune.add_argument("--output")
    gaps = sub.add_parser("close-gaps", help="Generate review-only bindings for suite gaps")
    gaps.add_argument("--suite", required=True)
    gaps.add_argument("--workspace", default="workspace")
    gaps.add_argument("--output")
    evidence_audit = sub.add_parser("evidence-audit", help="Audit evidence by business objective")
    evidence_audit.add_argument("--suite", required=True)
    evidence_audit.add_argument("--output")
    ui_readiness = sub.add_parser("ui-readiness", help="Build UI-first readiness matrix")
    ui_readiness.add_argument("--suite", required=True)
    ui_readiness.add_argument("--plan")
    ui_readiness.add_argument("--output")
    explore = sub.add_parser("explore", help="安全只读探索未匹配断言并生成资产候选")
    explore.add_argument("--suite", required=True)
    explore.add_argument("--workspace", default="workspace")
    explore.add_argument("--only")
    explore.add_argument("--limit", type=int, default=3)
    explore.add_argument("--output")

    test = sub.add_parser("self-test", help="运行全部离线回归")
    test.add_argument("--acceptance", action="store_true")

    demo = sub.add_parser("demo", help="运行完全本地的 UI/API/SQLite 全链路演示")
    demo.add_argument("--workspace")

    release = sub.add_parser("release", help="构建安全源码发布包")
    release.add_argument("--out")
    release.add_argument("--allow-dirty", action="store_true")

    bootstrap_env = sub.add_parser("bootstrap-env", help="一键装配可复现运行环境(依赖+浏览器+体检)")
    bootstrap_env.add_argument("--locked", action="store_true")
    bootstrap_env.add_argument("--skip-browser", action="store_true")
    bootstrap_env.add_argument("--verify", action="store_true")

    scorecard = sub.add_parser("scorecard", help="机器实测产出工具成熟度计分卡与徽章")
    scorecard.add_argument("--workspace")
    scorecard.add_argument("--suite")
    scorecard.add_argument("--coverage-json")
    scorecard.add_argument("--demo-workspace")
    scorecard.add_argument("--run-tests", action="store_true")
    scorecard.add_argument("--run-demo", action="store_true")
    scorecard.add_argument("--tests-total", type=int, default=0)
    scorecard.add_argument("--tests-passed", type=int, default=0)
    scorecard.add_argument("--output", default="scorecard.json")
    scorecard.add_argument("--markdown")

    contract = sub.add_parser("contract-ingest", help="从源码/OpenAPI 摄取接口契约并生成 ExecSpec/负例草稿")
    contract.add_argument("provider")
    contract.add_argument("source")
    contract.add_argument("--context", default="")
    contract.add_argument("--site", default="")
    contract.add_argument("--workspace", default="workspace")
    contract.add_argument("--output")

    route_assign = sub.add_parser("route-assign", help="契约端点→用例候选路由(候选态,人审晋级),补 readiness 缺的那一跳")
    route_assign.add_argument("--contracts", help="已摄取契约 json(contract_ingest 产物)")
    route_assign.add_argument("--openapi", help="OpenAPI/Swagger 文档(无契约时现摄取)")
    route_assign.add_argument("--cases", required=True, help="用例文件(xlsx/csv/json/yaml)")
    route_assign.add_argument("--keywords", help="领域动作词文件(workspace 侧,零业务由你给)")
    route_assign.add_argument("--site", default="")
    route_assign.add_argument("--workspace", default="workspace")
    route_assign.add_argument("--min-score", type=float, default=2.0)
    route_assign.add_argument("--margin", type=float, default=1.0)
    route_assign.add_argument("--context-prefix", default="")
    route_assign.add_argument("--promote", action="append", default=[], help="人审晋级的 case_id(可多次)")
    route_assign.add_argument("--output")

    task = sub.add_parser("task", help="创建、执行和查询持久化测试任务")
    task.add_argument("arguments", nargs=argparse.REMAINDER)
    gate = sub.add_parser("feature-gate", help="评估冻结的功能级 100%% 验收门禁")
    gate.add_argument("manifest")
    gate.add_argument("results")
    diff_outputs = sub.add_parser("diff", help="新旧输出接口级差分(忽略噪声/容差/无序列表)")
    diff_outputs.add_argument("--old", required=True)
    diff_outputs.add_argument("--new", required=True)
    diff_outputs.add_argument("--ignore", action="append", default=[])
    diff_outputs.add_argument("--unordered", action="append", default=[])
    diff_outputs.add_argument("--tolerance", type=float, default=0.0)
    diff_outputs.add_argument("--output")
    visual = sub.add_parser("visual-compare", help="比较视觉 baseline 与实际截图")
    visual.add_argument("reference")
    visual.add_argument("actual")
    visual.add_argument("--threshold", type=float, default=0.0)
    visual.add_argument("--mask", action="append", default=[])
    assets = sub.add_parser("assets", help="治理录制资产候选")
    assets.add_argument("arguments", nargs=argparse.REMAINDER)
    baseline = sub.add_parser("visual-baseline", help="管理视觉 baseline")
    baseline.add_argument("arguments", nargs=argparse.REMAINDER)
    arsenal = sub.add_parser("arsenal", help="检查业务能力注册表")
    arsenal.add_argument("arguments", nargs=argparse.REMAINDER)
    requirement = sub.add_parser("mock-requirement", help="运行本地 requirement G3 验收")
    requirement.add_argument("--repetitions", type=int, default=5)
    requirement.add_argument("--output")
    audit = sub.add_parser("case-audit", help="审计 Case v2 质量与 READY 缺口")
    audit.add_argument("arguments", nargs=argparse.REMAINDER)
    g4 = sub.add_parser("mock-g4", help="运行本地 requirement→strategy G4 累计验收")
    g4.add_argument("--output")
    g5 = sub.add_parser("mock-g5", help="运行本地 requirement→strategy→delivery G5 累计验收")
    g5.add_argument("--output")
    g5_accept = sub.add_parser("mock-g5-acceptance", help="运行本地 G5 soak/故障/幂等验收")
    g5_accept.add_argument("--repetitions", type=int, default=5)
    g5_accept.add_argument("--output")
    local_accept = sub.add_parser("local-delivery-acceptance", help="生成统一本地交付验收 artifact")
    local_accept.add_argument("--repetitions", type=int, default=5)
    local_accept.add_argument("--output", required=True)
    return parser


def dispatch(args: argparse.Namespace) -> int:

    if args.command == "doctor":
        return _run("scripts/preflight_install.py", [])
    if args.command == "login":
        return _run("scripts/login.py", ["connect"] + _forward(args, [
            "url", "workspace", "site", "session", "headed", "force", "timeout", "json"]))
    if args.command == "init":
        return _run("scripts/init_workspace.py", [args.workspace])
    if args.command == "onboard":
        return _run("run_onboard.py", args.arguments)
    if args.command == "flow":
        return _run("scripts/onboarding_flow.py", args.arguments)
    if args.command == "ui-pilot":
        return _run("scripts/ui_pilot.py", _forward(args, ["workspace", "suite", "cases", "only",
                                                              "pilot_size", "run_id", "plan_only",
                                                              "no_session_refresh", "no_resume"]))
    if args.command == "ui-test":
        return _run("scripts/ui_test.py", _forward(args, ["cases", "url", "workspace", "session",
                                                            "run_id", "only", "write_scope", "headed",
                                                            "visual_baselines", "visual_threshold"])
                    + _write_flags(args))
    if args.command == "ui-run":
        return _run("scripts/ui_run.py", _forward(args, ["cases", "url", "workspace", "session",
                                                           "skill", "run_id", "only", "write_scope",
                                                           "headed", "ensure_login", "no_session_refresh",
                                                           "visual_baselines", "visual_threshold"])
                    + _write_flags(args))
    if args.command == "agent-test":
        if args.history:
            from core.ui_agent.capabilities import history_summary
            import json
            print(json.dumps(history_summary(args.workspace), ensure_ascii=False, indent=2))
            return 0
        return _run("scripts/agent_test.py", _forward(args, ["url", "instruction", "workspace", "role",
                                                                "session", "site", "allow_destructive", "write_scope",
                                                                "run_id", "max_steps", "scenarios", "headed", "save_regression", "no_persist",
                                                                "no_session_refresh", "interactive_login", "browser"])
                     + sum((["--answer", answer] for answer in args.answer or []), [])
                     + _write_flags(args))
    if args.command == "test":
        if args.history:
            from core.ui_agent.capabilities import history_summary
            import json
            print(json.dumps(history_summary(args.workspace), ensure_ascii=False, indent=2))
            return 0
        request_text = " ".join(args.request or []).strip()
        url_match = __import__("re").search(r"(?:https?://|file:)[^\s，。；;]+", request_text)
        target_url = args.url_option or (url_match.group(0) if url_match else "")
        instruction = request_text
        if url_match:
            instruction = " ".join(
                (request_text[:url_match.start()] + " " + request_text[url_match.end():]).split()
            )
        if args.cases:
            if not target_url and not getattr(args, "compiled", False):
                parser.error("test --cases requires --url")
            values = ["--cases", args.cases,
                      "--workspace", args.workspace, "--max-steps", str(args.max_steps),
                      "--role", args.role, "--risk-policy", args.risk_policy]
            if target_url:
                values.extend(["--url", target_url])
            if getattr(args, "compiled", False):
                values.append("--compiled")
            for name in ("session", "site", "write_scope", "run_id"):
                value = getattr(args, name, None)
                if value:
                    values.extend(["--" + name.replace("_", "-"), str(value)])
            values.extend(_write_flags(args))
            for name in ("no_persist", "no_session_refresh"):
                if getattr(args, name, False):
                    values.append("--" + name.replace("_", "-"))
            if args.only:
                values.extend(["--only", args.only])
            if args.headed:
                values.append("--headed")
            if getattr(args, "workers", 1) != 1:
                values.extend(["--workers", str(args.workers)])
            if getattr(args, "browser", "chromium") != "chromium":
                values.extend(["--browser", args.browser])
            if getattr(args, "profiles", None):
                values.extend(["--profiles", args.profiles])
            if args.plan_only:
                values.append("--plan-only")
            for source in args.source or []:
                values.extend(["--source", source])
            return _run("scripts/case_run.py", values)
        if not target_url or not instruction:
            parser.error("test requires a URL and a natural-language goal, for example: crosscheck test https://test.example.com 查询订单1001")
        return _run("scripts/agent_test.py", ["--url", target_url,
                                                "--instruction", instruction,
                                               "--workspace", args.workspace,
                                               "--role", args.role,
                                               "--risk-policy", args.risk_policy,
                                                "--max-steps", str(args.max_steps)]
                     + sum((["--answer", answer] for answer in args.answer or []), [])
                    + (["--session", args.session] if args.session else [])
                    + (["--site", args.site] if getattr(args, "site", None) else [])
                    + (["--write-scope", args.write_scope] if args.write_scope else [])
                    + (["--run-id", args.run_id] if args.run_id else [])
                    + _write_flags(args)
                    + (["--headed"] if args.headed else [])
                    + (["--save-regression"] if args.save_regression else [])
                    + (["--scenarios"] if getattr(args, "scenarios", False) else [])
                    + (["--no-persist"] if args.no_persist else [])
                    + (["--no-session-refresh"] if args.no_session_refresh else []))
    if args.command == "maturity-acceptance":
        return _run("scripts/maturity_acceptance.py", _forward(args, ["samples", "output"]))
    if args.command == "ui-agent-benchmark":
        return _run("scripts/ui_agent_benchmark.py", _forward(args, ["output", "repetitions"]))
    if args.command == "real-ui-acceptance":
        return _run("scripts/real_ui_acceptance.py", _forward(args, ["manifest", "output", "workspace"]))
    if args.command == "case-run":
        values = _forward(args, ["cases", "url", "workspace", "only", "role", "session", "site", "run_id",
                                 "max_steps", "workers", "browser", "profiles", "headed",
                                 "plan_only", "compiled", "write_scope",
                                 "no_persist", "no_session_refresh",
                                 "min_strict_ratio", "repeat"])
        values.extend(_write_flags(args))
        for source in args.source or []:
            values.extend(["--source", source])
        return _run("scripts/case_run.py", values)
    if args.command == "case-compile":
        values = _forward(args, ["cases", "url", "workspace", "out", "cases_out",
                                 "llm", "proposals"])
        for source in args.source or []:
            values.extend(["--source", source])
        return _run("scripts/case_compile.py", values)
    if args.command == "case-gen":
        return _run("scripts/casegen.py", _forward(args, ["cases", "profile", "out", "only", "quiet"]))
    if args.command == "oracle-autogen":
        values = _forward(args, ["suite", "workspace", "llm", "from_snapshot", "output"])
        for case_id in args.promote:
            values.extend(["--promote", str(case_id)])
        return _run("scripts/oracle_autogen.py", values)
    if args.command == "adversarial-gen":
        return _run("scripts/adversarial_gen.py",
                    _forward(args, ["contract", "constraints", "out", "cases_out"]))
    if args.command == "case-review":
        values = _forward(args, ["cases", "reviewer", "note", "output", "clarifications"])
        for case_id in args.accept:
            values.extend(["--accept", str(case_id)])
        for case_id in args.reject:
            values.extend(["--reject", str(case_id)])
        for answer in args.answer:
            values.extend(["--answer", str(answer)])
        for item in args.accept_clarification:
            values.extend(["--accept-clarification", str(item)])
        return _run("scripts/case_review.py", values)
    if args.command == "case-bind":
        return _run("scripts/case_bind.py",
                    _forward(args, ["cases", "suite", "workspace", "out_dir",
                                    "write", "output", "json"]))
    if args.command == "case-export":
        return _run("scripts/case_export.py",
                    _forward(args, ["cases", "out", "format", "stem", "sheet_name"]))
    if args.command == "case-merge":
        return _run("scripts/case_merge.py",
                    _forward(args, ["cases", "modified", "exported", "out", "json", "apply"]))
    if args.command == "triage":
        if getattr(args, "triage_command", None) == "review":
            return _run("scripts/triage_review.py",
                        _forward(args, ["run", "queue", "threshold", "output", "decide",
                                        "case_id", "bucket", "reviewer", "note", "json"]))
        print("用法: crosscheck triage review --run <报告目录|summary.json> "
              "[--queue workspace/triage/review_queue.json] [--threshold 0.7] [--json]\n"
              "       crosscheck triage review --queue ... --decide reclassified "
              "--case-id <id> --bucket product_bug --reviewer <name> --note <说明>",
              file=sys.stderr)
        return 2
    if args.command == "evalset":
        return _run("scripts/evalset.py",
                    [args.evalset_command] + _forward(
                        args, ["manifest", "workspace", "out", "limit", "observations",
                               "strict", "require_ready", "allow_partial", "json"]))
    if args.command == "case-explain":
        values = ([args.case_id] if args.case_id else []) + _forward(
            args, ["cases", "author", "json", "output"])
        return _run("scripts/case_explain.py", values)
    if args.command == "requirement-intake":
        return _run("scripts/requirement_intake.py",
                    _forward(args, ["prd", "source", "module", "candidates", "cases",
                                    "cases_out", "out", "llm", "llm_config", "draft",
                                    "workspace", "store", "knowledge_root", "json"]))
    if args.command == "requirement":
        if getattr(args, "requirement_command", None) == "intake":
            return _run("scripts/requirement_intake.py",
                        _forward(args, ["prd", "source", "module", "candidates", "cases",
                                        "cases_out", "out", "llm", "llm_config", "draft",
                                        "workspace", "store", "knowledge_root", "json"]))
        print("用法: crosscheck requirement intake --prd <文件> [--llm] [--llm-config <yaml>] "
              "[--draft] [--out <目录>] [--workspace workspace] [--store <目录>] [--json]",
              file=sys.stderr)
        return 2
    if args.command == "clarification":
        sub = getattr(args, "clarification_command", None)
        if sub == "detect":
            return _run("scripts/clarification_loop.py",
                        ["detect"] + _forward(args, ["prd", "model", "module", "store",
                                                     "knowledge_root", "llm", "llm_config",
                                                     "workspace", "json"]))
        if sub == "list":
            return _run("scripts/clarification_loop.py",
                        ["list"] + _forward(args, ["store", "status", "severity", "gate", "json"]))
        if sub == "export":
            return _run("scripts/clarification_loop.py",
                        ["export"] + _forward(args, ["store", "format", "out", "json"]))
        if sub == "answer":
            return _run("scripts/clarification_loop.py",
                        ["answer", args.item_id, "--answer", args.answer,
                         "--by", args.answered_by]
                        + _forward(args, ["evidence", "store", "knowledge_root", "json"]))
        if sub == "accept":
            return _run("scripts/clarification_loop.py",
                        ["accept", args.item_id, "--by", args.accepted_by]
                        + _forward(args, ["note", "evidence", "store", "knowledge_root", "json"]))
        if sub == "reject":
            return _run("scripts/clarification_loop.py",
                        ["reject", args.item_id, "--by", args.rejected_by,
                         "--reason", args.reason]
                        + _forward(args, ["evidence", "store", "knowledge_root", "json"]))
        print("用法: crosscheck clarification detect|list|export|answer <id>|accept <id>|"
              "reject <id> ...", file=sys.stderr)
        return 2
    if args.command == "scenario":
        sub = getattr(args, "scenario_command", None)
        if sub == "plan":
            return _run("scripts/scenario_taxonomy.py",
                        ["plan"] + _forward(args, ["cases", "model", "change_impact",
                                                   "risk_config", "top", "min_priority",
                                                   "workers", "out", "json"]))
        if sub == "matrix":
            return _run("scripts/scenario_taxonomy.py",
                        ["matrix"] + _forward(args, ["cases", "out", "json"]))
        if sub == "boundary":
            return _run("scripts/scenario_taxonomy.py",
                        ["boundary"] + _forward(args, ["model", "prd", "module", "id_prefix",
                                                       "out", "json"]))
        if sub == "select":
            return _run("scripts/scenario_taxonomy.py",
                        ["select"] + _forward(args, ["cases", "coverage", "change_impact",
                                                     "risk_config", "top", "min_priority",
                                                     "out", "json"]))
        if sub == "override":
            return _run("scripts/scenario_taxonomy.py",
                        ["override"] + _forward(args, ["case_id", "level", "reason", "actor",
                                                       "cases", "out", "audit", "json"]))
        if sub == "schedule":
            return _run("scripts/scenario_taxonomy.py",
                        ["schedule"] + _forward(args, ["cases", "workers", "coverage",
                                                       "change_impact", "risk_config", "json"]))
        if sub == "compile":
            return _run("scripts/scenario_plan.py",
                        ["compile"] + _forward(args, ["scenario", "profile", "module",
                                                      "scenario_id", "workspace",
                                                      "no_checkpoints", "out", "json"]))
        if sub == "state-model":
            return _run("scripts/scenario_plan.py",
                        ["state-model"] + _forward(args, ["profile", "actionmap", "envmap",
                                                          "out", "json"]))
        print("用法: crosscheck scenario plan|matrix|boundary|select|override|schedule|"
              "compile|state-model ...", file=sys.stderr)
        return 2
    if args.command == "drift":
        sub = getattr(args, "drift_command", None)
        if sub == "detect":
            return _run("scripts/drift_report.py",
                        ["detect"] + _forward(args, ["baseline", "current", "assets", "system",
                                                     "out", "json", "fail_on_drift"]))
        if sub == "recertify":
            return _run("scripts/drift_report.py",
                        ["recertify"] + _forward(args, ["suite", "report", "requester", "reason",
                                                        "minimum_severity", "json"]))
        if sub == "drill":
            return _run("scripts/drift_report.py", ["drill"] + _forward(args, ["out", "json"]))
        print("用法: crosscheck drift detect|recertify|drill ...", file=sys.stderr)
        return 2
    if args.command == "ai-casegen":
        return _run("scripts/ai_casegen.py",
                    _forward(args, ["cases", "profile", "out", "only", "llm", "model", "quiet"]))
    if args.command == "generate-and-run":
        values = _forward(args, ["url", "cases", "profile", "workspace", "out", "run_id",
                                 "only", "min_strict_ratio", "repeat", "headed"])
        values.extend(_write_flags(args))
        for source in args.source or []:
            values.extend(["--source", source])
        return _run("scripts/generate_and_run.py", values)
    if args.command == "golden-regression":
        return _run("scripts/golden_regression.py",
                    _forward(args, ["workspace", "out", "history", "execute"]))
    if args.command == "case-feedback":
        return _run("scripts/case_feedback.py", _forward(args, ["cases", "run", "out"]))
    if args.command == "ui-onboard":
        values = _forward(args, ["workspace", "system", "url", "cases", "login_mode", "cleanup"])
        values.extend(_write_flags(args))
        for role in args.role:
            values.extend(["--role", role])
        for source in args.source or []:
            values.extend(["--source", source])
        return _run("scripts/ui_onboard.py", values)
    if args.command == "ui-assets":
        return _run("scripts/ui_assets.py", args.arguments)
    if args.command == "ui-gap-audit":
        return _run("scripts/ui_gap_audit.py", _forward(args, ["workspace", "readiness", "output"]))
    if args.command == "plan":
        values = ["--suite", args.suite, "--workspace", args.workspace, "--plan-only"]
        if args.only:
            values.extend(["--only", args.only])
        return _run("run_suite.py", values)
    if args.command == "run":
        values = ["--suite", args.suite, "--workspace", args.workspace]
        values += _forward(args, ["only", "pilot_size", "ensure_login", "no_resume", "run_id", "ui_first"])
        return _run("run_suite.py", values)
    if args.command == "knowledge":
        return _run("scripts/knowledge.py", args.arguments)
    if args.command == "dashboard":
        return _run("scripts/dashboard.py", _forward(args, ["workspace", "serve", "port"]))
    if args.command == "map":
        return _run("scripts/system_map.py", _forward(args, ["workspace", "output"]))
    if args.command == "readiness":
        return _run("scripts/suite_readiness.py", _forward(args, ["suite", "workspace", "output"]))
    if args.command == "product-readiness":
        return _run("scripts/product_readiness.py", _forward(args, ["suite", "workspace", "run_report", "output", "markdown"]))
    if args.command == "product-remediation":
        return _run("scripts/product_remediation.py", _forward(args, ["suite", "workspace", "output", "draft_dir"]))
    if args.command == "product-remediation-review":
        values = _forward(args, ["plan", "suite", "asset_id", "reviewer", "decision", "updates"])
        for evidence in args.evidence:
            values.extend(["--evidence", evidence])
        return _run("scripts/product_remediation_review.py", values)
    if args.command == "asset-health":
        return _run("scripts/asset_health.py", _forward(args, ["suite", "output", "degrade_after",
                                                               "unhealthy_after", "update_assets"]))
    if args.command == "domain-capability":
        return _run("scripts/domain_capability.py", _forward(args, ["suite", "workspace", "registry",
                                                                    "environment", "output"]))
    if args.command == "soak-report":
        return _run("scripts/soak_report.py", _forward(args, ["suite", "min_runs", "output", "summary_output"]))
    if args.command == "asset-recertify":
        values = _forward(args, ["suite", "asset_type", "asset_id"])
        values.append(args.action)
        values += _forward(args, ["requester", "reason", "submitter", "soak_runs", "passed_runs",
                                   "reviewer", "minimum_soak_runs"])
        for evidence in args.evidence:
            values.extend(["--evidence", evidence])
        return _run("scripts/asset_recertify.py", values)
    if args.command == "quality-gate":
        return _run("scripts/quality_gate.py", _forward(args, ["suite", "workspace", "run_report",
                                                               "asset_report", "output", "markdown",
                                                               "policy", "min_score",
                                                               "min_maturity", "min_preparation", "min_oracle",
                                                               "max_inconclusive", "max_degraded_assets",
                                                               "max_unhealthy_assets", "max_open_handoffs",
                                                               "min_capability_coverage",
                                                               "allow_missing_capability_pack", "allow_no_run",
                                                               "mode"]))
    if args.command == "handoff-resolve":
        return _run("scripts/handoff_resolve.py", _forward(args, ["run_dir", "hash", "resolved_by", "reason"]))
    if args.command == "review-gate":
        return _run("scripts/review_gate.py", _forward(args, ["base_ref", "repo", "output"]))
    if args.command == "release-gate":
        return _run("scripts/release_gate.py", _forward(
            args, ["suite", "workspace", "repo", "base_ref", "policy", "manifest",
                   "external", "waivers", "current_version", "run_report", "asset_report",
                   "reviewed_by", "output", "markdown", "audit", "no_audit",
                   "verify_audit"]))
    if args.command == "release-signoff":
        return _run("scripts/release_signoff.py", _forward(
            args, ["manifest", "dimension", "status", "evidence", "signed_by", "note",
                   "signed_at", "dry_run"]))
    if args.command == "rule-mine":
        return _run("scripts/rule_mine.py", _forward(args, ["runs", "handoffs", "review",
                                                            "min_occurrences", "output", "apply"]))
    if args.command == "rule-prune":
        return _run("scripts/rule_prune.py", _forward(args, ["review", "usage", "output"]))
    if args.command == "close-gaps":
        return _run("scripts/gap_closure.py", _forward(args, ["suite", "workspace", "output"]))
    if args.command == "evidence-audit":
        return _run("scripts/evidence_audit.py", _forward(args, ["suite", "output"]))
    if args.command == "ui-readiness":
        return _run("scripts/ui_first_readiness.py", _forward(args, ["suite", "plan", "output"]))
    if args.command == "explore":
        return _run("scripts/explore.py", _forward(args, ["suite", "workspace", "only", "limit", "output"]))
    if args.command == "demo":
        return _run("scripts/local_demo.py", _forward(args, ["workspace"]))
    if args.command == "release":
        values = ["--out", args.out] if args.out else []
        if args.allow_dirty:
            values.append("--allow-dirty")
        return _run("scripts/build_release.py", values)
    if args.command == "bootstrap-env":
        values = []
        if args.locked:
            values.append("--locked")
        if args.skip_browser:
            values.append("--skip-browser")
        if args.verify:
            values.append("--verify")
        return _run("scripts/bootstrap_env.py", values)
    if args.command == "scorecard":
        values = _forward(args, ["workspace", "suite", "coverage_json", "demo_workspace",
                                 "run_tests", "run_demo", "tests_total", "tests_passed",
                                 "output", "markdown"])
        return _run("scripts/scorecard.py", values)
    if args.command == "contract-ingest":
        values = [args.provider, args.source]
        values += _forward(args, ["context", "site", "workspace", "output"])
        return _run("scripts/contract_ingest.py", values)
    if args.command == "route-assign":
        values = _forward(args, ["contracts", "openapi", "cases", "keywords", "site",
                                 "workspace", "min_score", "margin", "context_prefix", "output"])
        for cid in args.promote:
            values.extend(["--promote", str(cid)])
        return _run("scripts/route_assign.py", values)
    if args.command == "task":
        return _run("scripts/task.py", args.arguments)
    if args.command == "feature-gate":
        return _run("scripts/feature_gate.py", [args.manifest, args.results])
    if args.command == "diff":
        return _run("scripts/diff_outputs.py", _forward(args, ["old", "new", "ignore", "unordered",
                                                                "tolerance", "output"]))
    if args.command == "visual-compare":
        values = [args.reference, args.actual, "--threshold", str(args.threshold)]
        for mask in args.mask:
            values.extend(["--mask", mask])
        return _run("scripts/visual_compare.py", values)
    if args.command == "assets":
        return _run("scripts/assets.py", args.arguments)
    if args.command == "visual-baseline":
        return _run("scripts/visual_baseline.py", args.arguments)
    if args.command == "arsenal":
        return _run("scripts/arsenal.py", args.arguments)
    if args.command == "mock-requirement":
        values = ["--repetitions", str(args.repetitions)]
        if args.output:
            values.extend(["--output", args.output])
        return _run("scripts/mock_requirement_acceptance.py", values)
    if args.command == "case-audit":
        return _run("scripts/case_audit.py", args.arguments)
    if args.command == "mock-g4":
        values = []
        if args.output:
            values.extend(["--output", args.output])
        return _run("scripts/mock_g4.py", values)
    if args.command == "mock-g5":
        values = []
        if args.output:
            values.extend(["--output", args.output])
        return _run("scripts/mock_g5.py", values)
    if args.command == "mock-g5-acceptance":
        values = ["--repetitions", str(args.repetitions)]
        if args.output:
            values.extend(["--output", args.output])
        return _run("scripts/mock_g5_acceptance.py", values)
    if args.command == "local-delivery-acceptance":
        return _run("scripts/local_delivery_acceptance.py", ["--repetitions", str(args.repetitions), "--output", args.output])
    result = _run("run_tests.py", [])
    if result or not args.acceptance:
        return result
    return _run("scripts/acceptance_matrix.py", [])


def _prescan_quality_gate_policy(argv: list[str]) -> str | None:
    """quality-gate 子命令带 --policy 时,让 parser 的阈值默认值跟随该 policy 文件。"""
    if "quality-gate" not in argv:
        return None
    scanner = argparse.ArgumentParser(add_help=False)
    scanner.add_argument("--policy", default=None)
    known, _ = scanner.parse_known_args(argv)
    return known.policy


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser(_prescan_quality_gate_policy(argv))
    return dispatch(parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
