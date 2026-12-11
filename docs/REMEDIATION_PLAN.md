# 框架整改方案与执行记录(P0–P6)

> 基线:`feat/scorecard-contract-ingest-diff-oracle` @ `ca3fa83`
> 整改日期:2026-12-06
> 用途:下次核对时按本表逐项比对代码、测试与验收命令;状态列只写"已验证"——凡是没跑通或只在部分路径生效的,在"遗留"列如实标注。

## 0. 背景

对 vendor-test-agent 的框架审计得出结论:工具链本身能跑通"URL + 用例 + 账密 → UI 自动化 → 报告",但框架层面有 8 类结构性问题:

1. 可观测性缺失——大量 `except: pass` 吞异常,失败只有截图没有根因;
2. 测试可信度——`run_tests.py` 用"文件里有没有 `def test_`"决定是否走 pytest,113 个脚本式测试长期不跑;
3. 入口/执行重复——`crosscheck_cli.py` 680 行、60 个分支,执行逻辑在 `scripts/ui_test.py` 和 `core/` 各写一份;
4. 并发与规模——批量回归无预算上限、无分片;
5. 安全边界——SQL 表名/列名直接字符串拼接,`QueryMapper` 接受任意映射;
6. 分层泄漏——`core/` 模块顶层直接 import `db.client`、`adapters`、playwright;
7. 注册表全局状态——清理注册表非线程安全,插件可绕过工作区授权;
8. 文档与模块蔓延——没有模块地图,兼容入口无弃用说明。

整改按 P0–P6 分阶段执行,每阶段先加机器可校验的守卫(测试/CI 脚本),再改实现,避免"改完靠人肉记得"。

## 1. 总览

| 阶段 | 目标 | 状态 | 守卫/证明 |
| --- | --- | --- | --- |
| P0 | 基线、技术债预算、CI 一致性 | 已完成 | `tests/test_tech_debt_budget.py`、`scripts/ci_parity.py` |
| P1 | 可观测性,消灭静默吞异常 | 已完成 | `tests/test_observability.py`、债务预算 82→0 |
| P2 | 测试统一入口与覆盖 | 已完成 | `run_tests.py` 重写、`tests/test_script_gates.py` |
| P3 | 入口/报告/执行三层合并 | 已完成 | `tests/test_cli_parser.py`、`core/ui_replay.py`、`core/reporting/` |
| P4 | 并发与规模预算 | 已完成 | `tests/test_run_budget.py`、`tests/test_pipeline_budget.py` |
| P5 | SQL 安全与分层守卫 | 已完成 | `tests/test_sqlsafe.py`、`tests/test_sql_interpolation_lint.py`、`tests/test_layering.py` |
| P6 | 文档:模块地图、弃用、基线 | 已完成 | `scripts/gen_module_map.py --check`、本文件 |

## 2. P0 — 基线与技术债预算

**做了什么**

- `run_tests.py` 原有逻辑是"文件里有 `def test_` 就 pytest,否则当脚本 subprocess 跑",但判定用子串,且脚本式测试从不进 CI。改为 AST/正则精确拆分:`split_tests()` 返回 `(pytestable, script)`;pytest 部分统一 `-q -p no:cacheprovider`,脚本部分逐个 subprocess,任一失败即整体失败。
- 新增 `tests/fixtures/tech_debt_budget.json`:把"不允许变多"的指标固化——
  - `core_print_calls_outside_observability`: 0
  - `swallowed_except_bodies`: 82(整改后降到 0,见 P1)
  - `script_style_tests`: 113
  - `core_module_level_impl_imports`: 0
- 新增 `tests/test_tech_debt_budget.py`:数出实际值,断言 `actual <= budget`;`UPDATE_DEBT_BUDGET=1` 可重写预算(只允许往下调,靠人审)。
- 新增 `scripts/ci_parity.py`:本地一条命令复刻 CI(含覆盖率合并),避免"本地绿、CI 红"。

**验收**

```bash
python run_tests.py
python -m pytest tests/test_tech_debt_budget.py -q
```

## 3. P1 — 可观测性

**做了什么**

- 新增 `core/observability.py`:
  - `configure(run_dir=...)`:结构化 JSONL 日志落到 `<run_dir>/events/run.log.jsonl`;
  - `redact()`:对 token/密码/Bearer 等做脱敏;
  - `contextvars` 绑定 run_id/case_id,日志天然带上下文;
  - `observe_swallowed(where, exc)` / `snapshot()` / `reset()`:吞异常不再是无痕的,统一记账;
  - `notify()`:面向用户的轻量提示。
- 48 处 `except ...: pass`(27 个 core 文件)迁移为 `observe_swallowed(...)`,涉及 actionmap、apimap、browser_session、control_plane、engine、login、pipeline_runner、prober、sitemap、snapshot、ui_agent/*、uicapture 等。
- `core/ui_replay.py`、`scripts/ui_run.py`、`run_batch.py` 在创建 run_dir 后调用 `configure(run_dir=...)`;summary 里输出 `run_log` 与 `swallowed_events`,报告可直接看到"哪里被吞了"。
- `core/executor.py` 增加 `errors.json` 与上下文绑定;`core/reporter.py` 汇总 `swallowed_events`。

**效果**:债务预算从 82 降到 0。首轮 48 处 `pass` 迁移后剩 34 处 `continue/return` 形态,第二轮用 AST 迁移脚本全部改为 `observe_swallowed(...)`,预算收紧为 0,防止回涨。

**验收**:`python -m pytest tests/test_tech_debt_budget.py tests/test_observability.py -q`(实际值 0 ≤ 预算 0)。

**熔断交接单门禁(后续补齐)**:`core/quality_gate.py` 扫描 `reports/runs/**/blocked_needs_human.jsonl`,未解除的交接单计入 `open_handoffs` 阻塞项(默认上限 0);人工解除用 `crosscheck handoff-resolve --run-dir <run> --hash sha256:... --resolved-by <name>`,写入 append-only 的 `handoff_resolutions.jsonl`,解除后才放行。回归:`tests/test_handoff_resolution_gate.py`。

**遗留**:无。

## 4. P2 — 测试入口统一与覆盖

**做了什么**

- `run_tests.py` 重写(见 P0),pytest 与脚本式测试都进入同一条命令;零业务门槛测试(`tests/test_no_business_in_core.py`)被强制包含且必须绿。
- 新增 `tests/test_script_gates.py`:
  - 断言拆分完整(113 个脚本式文件 + pytest 部分 = 全部测试文件);
  - 对 113 个脚本式测试提供参数化 subprocess 执行,默认跳过,`VTA_RUN_SCRIPT_GATES=1` 时全跑;
  - `scripts/ci_parity.py` 设置该变量,CI 侧不会被"默认跳过"糊弄过去。
- `.coveragerc` 的 `source` 增加 `crosscheck_app`,覆盖率覆盖新入口层。

**验收**

```bash
python scripts/ci_parity.py
VTA_RUN_SCRIPT_GATES=1 python -m pytest tests/test_script_gates.py -k script_gate -q
```

**覆盖率阈值**:实测整体(分支覆盖,含 scripts)72%,`.coveragerc` 设 `fail_under = 70` 留余量;`scripts/ci_parity.py --coverage` 低于阈值即失败。

**遗留**:阈值只约束总量,未按模块分别设线。

## 5. P3 — 入口、执行、报告三层合并

**做了什么**

- 入口:`crosscheck_cli.py`(680 行)拆为 `crosscheck_app/cli.py`(解析器 + 60 分支 dispatch 原样搬移,可 import、可单测)+ `crosscheck_app/__init__.py`;`crosscheck_cli.py` 变为 10 行兼容壳。`pyproject.toml` 增加 `crosscheck_app*` 打包。
- 执行:`scripts/ui_test.py` 中的用例执行/判定/报告逻辑整体迁到 `core/ui_replay.py`(412 行);脚本只保留 argparse,并 re-export 历史符号(`_run_case`、`_decide_verdict` 等)保证老测试不破。执行层现在可被 `ui-run`、批量入口、单测共同复用。
- 报告:新增 `core/reporting/` 门面,统一导出 `build_report / Reporter / render / render_index / summarize / aggregate_soak` 等稳定 API。
- 9 个旧入口(`run_*.py`)在 `__main__` 下发 `DeprecationWarning`,指向 `crosscheck <command>`,文档见 `docs/DEPRECATIONS.md`。

**验收**

```bash
python -m pytest tests/test_cli_parser.py tests/test_cli_scenarios_switch.py tests/test_natural_language_cli.py -q
python crosscheck_cli.py doctor --help
```

## 6. P4 — 并发与规模预算

**做了什么**

- 新增 `core/run_budget.py`:
  - `RunBudget(max_seconds, max_cases, max_failures, max_env_errors)`;
  - `record()` 按失败分类记数,环境类错误(ENV_ERROR/AUTH_FAILED/PREREQUISITE_FAILED/ASSET_MISSING)与业务失败分开计数,安全拦截单独记 `blocked`;
  - `exceeded()` 确定性顺序:环境错误 > 失败 > 用例数 > 耗时;
  - `snapshot()` 输出可进报告/JSON;
  - `shard(items, index, count)`:确定性连续分片,各片长度差 ≤ 1,参数非法时报 `ValueError`。
- `core/pipeline_runner.run_pipeline` 增加 `budget` 参数:每条用例完成后记账,超线即停、注册表标 `stopped`、`PipelineOutcome` 保留已完成的部分结果。
- 并行读路径维持既有 `--workers` + `core.parallel.run_pool`(opt-in);`run_pipeline` 的熔断器改为**默认开启**(模块级 `DEFAULT_BREAKER_POLICY`,默认阈值 3、环境错误 2),需要旧语义时显式传 `breaker_policy=None`。

**验收**

```bash
python -m pytest tests/test_run_budget.py tests/test_pipeline_budget.py -q
```

**熔断默认开启**:同一 `(case_id, failure_class)` 在同一 run_dir 上重复失败到阈值即停止并写 `BLOCKED_NEEDS_HUMAN` 交接单;`resume=True` 跨次运行同样累计。回归见 `tests/test_pipeline_breaker.py`(默认开启触发、显式 `None` 关闭)。

**遗留**:无。

## 7. P5 — SQL 安全与分层守卫

**做了什么**

- `core/sqlsafe.py` 的 `ident()` 从"存在但没人用"变为强制执行:
  - 所有拼表名/列名/主键的调用点插入 `ident(...)`:`bpm_key`、`engine`、`dbmap`、`unchanged`、`events`、`residue`、`verifier`、`discovery/db_intel`、`cleaner`、`reconciler`、`ui_agent/connectors`、`mock_delivery`;
  - `QueryMapper.__init__` 在构造期校验 table/alias/pk/join,非法映射直接报错,不再带病运行;
  - `like_value()` 统一转义 `%`/`_`/转义符。
- 新增 `tests/test_sqlsafe.py`:合法标识符通过;`"users; DROP TABLE orders"`、`"--"`、`"a b"`、空串、None、数字等一律拒绝;错误信息带 label;LIKE 转义断言。
- 新增 `tests/test_sql_interpolation_lint.py`:AST 扫描 `core/**/*.py` 所有 SQL 关键字 f-string,`FormattedValue` 必须是 `ident()/int()` 或白名单片段(`where`、`from_clause`),否则需要 `# sql-ok` 显式豁免。这条 lint 现在能阻止未来重新引入裸拼接。
- 新增 `core/ports.py`:`DbPort`、`PagePort` 两个 `runtime_checkable` 协议。
- 7 个 core 模块(`cleaner`、`discovery/db_intel`、`engine`、`reconciler`、`snapshot`、`ui_check`、`verifier`)的 `db.client` 顶层 import 改为 `TYPE_CHECKING`;`engine` 的 `adapters.api_adapter` 同样处理。
- 新增 `tests/test_layering.py`:AST 守卫 `core/` 顶层不得 import `db.*/adapters.*/playwright/openai/anthropic`;协议运行时 `isinstance` 可用;报告门面 API 稳定。

**验收**

```bash
python -m pytest tests/test_sqlsafe.py tests/test_sql_interpolation_lint.py tests/test_layering.py -q
```

**遗留**:`from_clause`、`where` 片段仍按"受信片段"处理(它们可能来自用户定义的 mapping),由映射作者负责;下一步可把 mapping 写入口也做一次 schema 校验。

## 8. P6 — 文档

**做了什么**

- `scripts/gen_module_map.py`:从源码 docstring + AST 生成 `docs/MODULE_MAP.md`(模块职责、公开 API 数量),`--check` 可进 CI 防文档漂移。
- `docs/DEPRECATIONS.md`:记录旧 `run_*.py` 入口与推荐替代命令。
- `docs/BASELINE.md`:固化基线提交、测试数量、技术债指标与验收命令。
- 本文件作为整改方案的长期核对表。

## 9. 验收总命令

```bash
python scripts/ci_parity.py
python scripts/gen_module_map.py --check
```

`ci_parity.py` 依次执行:全量 pytest → 脚本式测试闸门 → 零业务检查;任一失败即非零退出。

## 10. 增量能力(整改完成后追加)

整改 P0–P6 关闭后,按"不依赖外部输入"原则继续补齐的能力。它们不改变原有验收基线,各自带独立回归。

**熔断交接单门禁**:见 3. P1 节。`quality-gate` 默认对被解除前的交接单判阻塞,`crosscheck handoff-resolve` 记录处理人与原因后放行。

**接口级差分测试**:`core/differential.py` + `crosscheck diff --old <json> --new <json>`,用于迁移/重构时对比旧实现与新实现的响应体或落库文档:

```bash
crosscheck diff --old before.json --new after.json \
  --ignore '$.request_id' --ignore '$.items[*].updated_at' \
  --unordered '$.tags' --tolerance 0.01 --output diff_report.json
```

- 差异按 JSON 路径定位(`$.a.b[1]`),类型区分 `value/type/missing/length/list` 五类,不会把布尔和整数混为一谈。
- `--ignore` 按完整路径匹配,`[*]` 可匹配任意下标,命中即整棵子树跳过(计入 `ignored` 计数)。
- `--unordered` 把列表按多重集合比较:顺序不同不算差异,重复元素数量不同算差异。
- `--tolerance` 只作用于数值,吸收浮点噪声。
- 报告按路径+类型排序,可直接进 CI;有差异 exit 2。与截图比对(`visual-compare`)互补:一个比结构化输出,一个比像素。

**验收**:`python -m pytest tests/test_differential.py tests/test_handoff_resolution_gate.py -q`(实际 19 passed)。

**按模块覆盖率分线**:全局 72% 里 `core/` 约 84%、`scripts/` 约 29%,平均数会掩盖高风险模块回退。现在 `tests/fixtures/coverage_policy.json` 按最长前缀给每个包/文件单独立线(如 `core/sqlsafe.py`=100、`core/query_mapper.py`≥90、`core/`≥80、`scripts/`≥25),未命中任何条目的新文件走 `default_min=70`,声明了条目却没有数据直接判失败。`python scripts/ci_parity.py --coverage` 在全局报告后执行 `scripts/coverage_gate.py`;`crosscheck_app` 也纳入统计(此前 `run_tests.py --coverage` 漏了它)。阈值取当前实测值下方 3–5 个点作棘轮,只升不降。

**验收**:`python -m pytest tests/test_coverage_policy.py -q`(10 passed);`python scripts/ci_parity.py --coverage`(全部模块达标)。

**Case v2 原生绑定**:投影不再依赖 connector——v2 `steps` 复用 `steps_to_actions` 映射为可回放的 UI 语义动作,ui/api/manual oracle 直接绑定 `oracle_results.<id>`,由 `run_batch._attach_v2_oracles` 用 `api/ui/db/event/manual` 证据命名空间评估,`run_ui_spec` 在报告里暴露 `api_response` 与 `ui_evidence`(渲染行/取值)供 subject 取值;db/event oracle 仍要求 connector 绑定,缺失时编译期直接报错而不是静默跳过。`page` 直接作为 `ui.page_url`,`prepare_filter` 映射为 `observe` 占位,其余动词(含 `switch_tabs`/`go_to_page`)均有动作映射;未知动词在 `validate_v2` 阶段即被拒绝。

**验收**:`python -m pytest tests/test_case_v2_native_bindings.py -q`(6 passed)。
