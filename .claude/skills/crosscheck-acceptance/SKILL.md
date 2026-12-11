---
name: crosscheck-acceptance
description: 端到端跑一批 v2 验收用例并做交付自检(URL + 用例 + 前后端代码 → UI/接口/库执行 → 报告 + 质量分 + PASS/FAIL/INCONCLUSIVE)。触发场景:用户说"跑验收/做验收/这批用例跑一下/出验收报告/自验收/crosscheck acceptance"。不触发:只改框架代码、只问框架怎么用。
---

# crosscheck-acceptance:跑验收 + 自验收

一条命令完成:**执行 v2 用例 → 生成报告 → 折算质量分 → 判定这次结果能不能交付**。
执行与判定都由框架确定性完成,不靠临场发挥。

## 输入

| 输入 | 怎么给 | 说明 |
|---|---|---|
| 被测 URL | `--url` | 用例 `page` 步骤里的 URL 优先 |
| 用例 | `--cases` | v2 用例目录/文件(唯一执行契约);散文用例先编译成 v2 |
| 前后端代码 | `--source`(可重复) | 只读证据,编入 `source_manifest.json` 留档,不参与执行 |
| 登录态 | `--session` | 已有 `storage_state` 文件;没有则按 profile 的 `login.steps` 尝试凭据登录 |
| 账密 | **不经过对话** | 只从 `workspace/config/credentials.yaml` 或 `VTA_CRED_<SITE>__<KEY>` 环境变量读取 |

**红线**:不向用户索取账号密码,不在命令、日志、回复里打印任何凭据;只允许测试环境,
写操作必须显式 `--allow-write --write-scope <范围>` 且用例带 `allowed_tables` 与清理策略。

## 命令

```bash
python scripts/acceptance_run.py \
  --cases tests/fixtures/acceptance/ebuy-demand \
  --url https://migou.test.mioffice.cn/purchase/demand/management \
  --source <前端代码目录> --source <后端代码目录> \
  --workspace workspace \
  --session workspace/.auth/<site>.json \
  --no-session-refresh \
  --run-id acceptance-<site>-<YYYYMMDD>
```

- 默认只读(`--risk-policy read_only`),默认不做人工登录接管(`--interactive-login` 显式开启)。
- `--plan-only` 只编译不执行,用于先看动作/断言是否符合预期。
- 退出码:`0`=PASS,`1`=FAIL,`4`=INCONCLUSIVE。

## 产物(都在报告目录)

- `report.html`:人看的执行报告
- `summary.json` / `coverage.json`:逐用例结果、断言、预期台账、跨层执行
- `run_quality.md` / `run_quality.json`:六维质量分(执行/可判/预期/严格/跨层/证据)
- `acceptance_verdict.json`:本次验收判定与原因、指标
- `cases/<case_id>/trace.json`、`api-events.json`、`api-bodies/`:定位失败用的证据

## 判定口径

`PASS` 必须同时满足:

1. 所有用例 PASS,没有 FAIL/BLOCKED/跳过;
2. 没有 `NEEDS_INPUT`、`DEFERRED`,用例数大于 0;
3. 弱断言为 0,严格断言占比 100%;
4. 预期全部可判定(`unresolved=0`,`coverage=1.0`);
5. 请求的跨层校验全部真实执行;
6. 运行质量分 ≥ `--min-quality`(默认 90)。

任一业务失败或质量不达标 → `FAIL`;缺输入/凭据/会话、用例被阻断 → `INCONCLUSIVE`。
不允许把 `INCONCLUSIVE` 说成通过,也不允许手工改判定文件。

## 失败处理

1. 打开 `acceptance_verdict.json` 看原因,再按 `case_id` 看 `trace.json` 与 `api-events.json`。
2. 区分三类:
   - 用例/数据问题(快照变了、断言写错)→ 改用例后重跑;
   - 框架问题(定位器、风险策略、详情识别、DB 连接)→ 补回归测试后修框架;
   - 环境问题(登录态过期、库不可达)→ 更新会话/配置,不改判定。
3. 修复后必须重跑**全量**用例,不拿单条通过代替整体结论。

## 写场景(默认不做)

只读验收不需要任何写授权。确需写流程时,必须由用户明确授权、给出写范围,用例带
`allowed_tables` 和可执行清理;否则一律拒绝执行,不扩大到未授权数据。
