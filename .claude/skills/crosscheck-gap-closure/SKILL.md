---
name: crosscheck-gap-closure
description: onboard 之后把缺口一轮轮闭合下去——看缺口分布、调框架工具补证据/起草候选、交人审核、批准后重跑验收,缺能力就补框架而不是改用例。触发场景:用户说"看下还剩哪些缺口/继续闭合缺口/补框架能力/把造数配方起草出来/审完了帮我重跑"。不触发:第一次接入站点(用 crosscheck-onboard)、跑已就绪用例(用 crosscheck)、批量推用例(用 crosscheck-autopilot)。
---

# crosscheck-gap-closure:看缺口 → 调工具起草 → 交人审 → 批准后重跑验收

onboard 产出的每个缺口都说明"框架还缺一种证据或能力"。你的活是**让框架补上这种能力**,把缺口变成人只需"确认"、不需"从零写"的候选。工具负责每次都一样的部分(读证据、起草、判定),你负责判断和编排。

## 铁律
1. **只修框架,不修用例。** 用例和站点数据只用来检验框架。缺口闭不上,先问"框架缺哪种证据/起草能力",不要改用例文字去凑。
2. **草稿永远不闭合缺口。** 起草出的候选(ui 判定、造数配方)只进 `gap_resolutions.template.yaml` 的 `value.drafted_candidates`,status 保持 `pending`。只有人把 status 改成 `approved` 并填 `approved_by`,重跑时才算闭合。不准替人批准。
3. **凭据零落盘。** 账号密码只经环境变量 `VTA_CRED_<SITE>__<KEY>` 注入;不写进任何文件、不在对话里索要。缺凭据就如实报"缺哪个环境变量"。
4. **诚实。** 造不出的状态(如异步完成态)标"待触发",不靠直接改库冒充;草稿里 `unknown_intermediate: true` / `unbound_vars` 非空的要原样告诉审核人。
5. **框架零业务。** core 里不写业务词,由边界审计兜底;业务数据只落 workspace。

## 流程

### 1. 看缺口
```bash
python run_onboard.py onboard --cases <用例文件> --profile <profile> --workspace <ws> \
  [--contracts <契约>] [--specs <已核验规格目录,逗号分隔>] [--suite-assets <套件>]
```
读输出目录的 `gap_report.json`,按 `(layer, type)` 统计分布,从最大的一类下手。

### 2. 每类缺口,查工具能不能补
| 缺口 | 框架已有的证据/起草工具 | 你要做的 |
|---|---|---|
| api BINDING | 接口探测 `scan --evidence-out`(PROBED)、录制流量 `<ws>/runs/**/<用例键>/api_request.json`(RECORDED,该用例实测发出的调用,按目录名对 `source_key`)、已核验规格 `--specs`(SPEC)、契约 `--contracts`(CONTRACT) | 补证据后重跑 |
| 判定优先级 | 同一层按 priority 先试:探测 10 > **录制 15** > 规格 20 > 契约 30 > 页面结构/库表 | 录制到的调用比文字推断可靠,又不如探测权威;状态 `RECORDED` 置信度 0.85 |
| 录制主接口 | 一个用例录到多个调用时,`RECORDED` 的 target 按"正文点名的接口 > 写方法(POST/PUT/PATCH/DELETE)> 读方法 > 路径排序"选;全部录制调用仍可复核 | 选错就补规格或人工改绑定 |
| db BINDING | `knowledge_base/schema_map`(dbmap 自省)自动注入 | 缺库表结构就先跑库自省 |
| ui BINDING | 已核验 ui 规格;`knowledge_base/sitemap` 的页面结构(PAGE_MODEL)自动注入 | 站点地图是登录页就先续登再扫描 |
| ui ORACLE | `ui_oracle_drafts.json` 判定候选(只起草) | 交人审 |
| db ORACLE | `db_oracle_drafts.json`:按用例正文点名的表 + 录制响应里能对上表列的字段,起草 `db_row` 行存在性候选(只起草)。`where` 是录制时的静态值,`needs_review` 非空说明缺证据或缺少标识列 | 交人审并参数化 |
| FIXTURE | 已核验规格的 data_prep / prepare_state;`state_recipes`;**录制流量起草的配方** `fixture_recipe_drafts.json`(只起草)。只在查询/列表响应里见过、没有对应写调用的状态会标 `requires_trigger: true`、`steps: []`,需要人补造数或安排触发 | 交人审 |

单独看造数草稿:`python run_onboard.py draft-fixtures --workspace <ws> [--state A,B] [--output <file>]`。它读 `<ws>/runs/**/api_request.json + api_response.json`,同输入同输出。

工具补不上时,判断是**框架缺能力**:写成通用、可测试的代码(新证据读取/新起草器),不要临场手搓一次性的数据。

新能力一律做成插件,不改 `run_onboard.py`(接口见 `core/onboard_plugins.py`):
- **证据读取器**:`register("evidence_reader", "<名>", fn)`,`fn(ctx) -> {证据键: 值}`,ctx 含 `workspace / contracts / spec_dirs`。
- **判定规则**(新证据类型必配,接口见 `core/gap_rules.py`):`register("gap_rule", "<层>.<名>", GapRule(stage, layer, priority, prepare, match, status, confidence))`。stage 取 binding / oracle / fixture;priority 越小越先试,先命中者生效;已导入的人工核验资产恒优先。证据读取器 + 判定规则放同一个插件文件,不改 framework。
- **草稿生成器**:`register("gap_drafter", "<名>", GapDrafter(draft=fn, inputs=fn))`。`inputs` 产出的素材会进输入指纹;`draft` 返回 `{"drafts": {gap_id: [候选]}, ...}`,候选进模板 `drafted_candidates`(仍 pending),整份结果写到 `<名>_drafts.json`。
- 通用能力放 core 并登记;只属某站点的放 `<ws>/plugins/*.py`。每次 onboard 的 `onboard_plugins.json` 列出各插件贡献了什么、哪个报错;其 `gap_rule` 段逐条列出规则的 `active`(本次有无该证据)、`hits`(闭合了几处)、`errors`(prepare/match 报错,出错按未命中处理)。新规则不生效时先看这里:`active=false` 是证据没进来,`hits=0` 是匹配没对上,`errors` 非空是规则本身有 bug。插件根本没出现在报告里时,看 `plugin_file` 段:`<ws>/plugins` 下每个文件一行,列出它登记了哪些 `kind:key`,加载失败(语法错误、导入失败等)记 `error`;出错前已登记的实现仍然生效。

### 3. 交人审核
告诉审核人:模板路径、哪些缺口有候选、每个候选的依据(`observed_from` 录制来源)和风险(`unknown_intermediate`、`unbound_vars`)。审核人在模板里改 `status: approved`、填 `approved_by`,必要时改写 `value`(造数缺口的 value 至少要有 strategy/recipe/steps 之一)。

### 4. 批准后重跑验收
```bash
python run_onboard.py onboard ... --resolutions <审过的模板>
```
确认 `resolution_audit.json` 的 approved 数和缺口下降数一致。框架补上证据后自动闭合的缺口,旧模板里对应的未批准行会列进 `stale`(不报错);已批准的行对不上缺口仍报错,要人确认。改过框架代码时,收尾必须全过:
- 全量测试 `pytest tests -q`;
- 同输入跑两次 onboard,输出目录与 `gap_report.json` 一致(确定性);
- 边界审计 `python scripts/framework_boundary_audit.py --root . --output <输出目录>/framework_boundary_audit.json` 通过;
- 打分 `python scripts/framework_score.py <输出目录>`(跨系统迁移项需先 `scripts/cross_system_onboarding.py A B`)。
- 只提交相关文件。

## 产出给用户
缺口前后数字与分布变化;补了哪种框架能力;哪些候选等人审(模板路径);限制与下一个框架缺口。不复述全过程。
