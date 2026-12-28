# 模块地图

> 由 `scripts/gen_module_map.py` 从源码生成,不要手改。每行:模块 · 一句话职责 · 公开函数/类数量。

| 模块 | 职责 | 公开 API |
| --- | --- | --- |
| `core/__init__.py` | (无模块说明) | — |
| `core/acceptance_gate.py` | 验收入口:按预期台账逐条对账,而不是"至少一条断言过了就算过"。 | 函数 2 |
| `core/actionmap.py` | 动作报文自发现(通用、零业务):很多写/动作接口盲构报文必 500——只有被真实触发过才知道 | 函数 8 |
| `core/adversarial.py` | 对抗/边界用例生成(optimization 3):从库约束(db_intel.table_constraints)与 | 函数 5 |
| `core/agent_test_intake.py` | Natural-language intake for autonomous, safety-bounded UI tests. | 函数 4 · 类 2 |
| `core/ai_casegen.py` | P0-2:AI 写用例产品化 —— 受护栏的 AI 草案通道。 | 函数 5 |
| `core/api_events.py` | 统一网络证据采集器(P0-2)。 | 类 1 |
| `core/api_execution.py` | API 执行器(R1.3 只读 → W2 受控写)。 | 函数 2 · 类 2 |
| `core/apimap.py` | 接口目录(前置探索的另一半):把已见过的接口(历次抓包/运行证据/站点发现)聚合成一张 | 函数 2 |
| `core/approved_asset_execution.py` | Adapt approved remediation assets into the existing deterministic executor. | 函数 1 |
| `core/approved_assets.py` | Load human-approved remediation assets without mutating canonical cases. | 函数 3 |
| `core/arsenal.py` | Business-arsenal domain primitives: capabilities, objects, leases and plans. | 函数 5 · 类 6 |
| `core/assertion_knowledge.py` | Conservative knowledge-first matching for canonical expectations. | 函数 1 |
| `core/asset_health.py` | Aggregate execution outcomes into approved-asset health reports. | 函数 3 |
| `core/asset_pipeline.py` | Promote captured UI/API assets through explicit review states. | 函数 6 |
| `core/asset_recertification.py` | Re-certify degraded or unhealthy approved assets with explicit evidence. | 函数 5 |
| `core/asset_review.py` | Build review queues and safely promote replay-proven UI assets. | 函数 3 |
| `core/asset_store.py` | Filesystem-backed asset registry with atomic state transitions. | 类 1 |
| `core/autodrive.py` | 统一 autodrive 编排器（步骤3）：给 url+用例 → 识别断言缺口 → 自动补候选断言 → 诚实判定就绪度。 | 函数 1 · 类 1 |
| `core/autodrive_batch.py` | 批量 autodrive 编排（步骤收尾 #3）：一个用例清单跑 N 条 + 聚合诚实就绪度报告。 | 函数 1 · 类 1 |
| `core/binding_candidates.py` | Generate reviewable execution bindings from observed assets. | 函数 3 |
| `core/bootstrap.py` | 极简自举(通用、零业务):用户只给一个 URL + 浏览器登一次,工具自动识别并**替用户写好** | 函数 6 |
| `core/bpm_key.py` | BPM businessKey 解析(通用、零业务):审批前统一拿 businessKey 的单一入口。 | 函数 1 |
| `core/browser_explorer.py` | Safe, read-only browser exploration for unresolved UI assertion candidates. | 函数 1 |
| `core/browser_session.py` | 统一的浏览器会话入口:launch / context / page / 关停只在这里定义一次。 | 函数 3 · 类 2 |
| `core/business_capabilities.py` | Business-neutral adapters for declarative business capability packs. | 类 1 |
| `core/business_oracle.py` | B2 业务 Oracle DSL + 模板库。 | 函数 9 |
| `core/business_skill.py` | Discover and validate reusable business skill packs in a workspace. | 函数 3 · 类 1 |
| `core/case_auditor.py` | Deterministic case quality and readiness auditor. | 函数 2 |
| `core/case_compile.py` | Compile prose cases into the v2 contract with typed unresolved reasons. | 函数 3 |
| `core/case_contract.py` | v2 用例合同的结构校验(无第三方依赖)。 | 函数 2 |
| `core/case_evidence.py` | Ingest supporting project materials without turning them into manual config. | 函数 2 |
| `core/case_execution.py` | Compiled v2 case -> executable agent plan (no prose re-parsing). | 函数 13 |
| `core/case_execution_binding.py` | v2 用例执行绑定:通用生成器 + 校验链。 | 函数 4 |
| `core/case_export_merge.py` | 三.3 三方语义合并:原用例 / 导出文件(人工修改前) / 人工修改后 → 合并结果。 | 函数 3 |
| `core/case_feedback.py` | P2-10 失败归因回流:把 case-run 的失败行归因成 step/selector/assertion 类 issue 写回用例。 | 函数 3 |
| `core/case_identity.py` | Stable case identity across suite versions and recycled display IDs. | 函数 3 |
| `core/case_orchestration.py` | Use-case-first planning and coverage accounting for UI Agent runs. | 函数 4 · 类 1 |
| `core/case_review.py` | P1-6:用例人工复核(case-review)—— 接受/驳回并写回 approval。 | 函数 2 |
| `core/case_schedule.py` | 用例执行排程(阶段 D):只读用例可并发,写用例强制串行。 | 函数 2 |
| `core/case_source.py` | 用例接入层:把各种格式的用例文件读成 RawCase(散文原样,不做语义解析)。 | 函数 1 · 类 1 |
| `core/case_v2.py` | Case v2 contract, migration and deterministic validation. | 函数 8 |
| `core/casegen.py` | 用例生成器:把散文用例编译成"工具可执行"的 v2 结构化用例。 | 函数 4 · 类 4 |
| `core/circuit_breaker.py` | Global circuit breaker: deterministic stop condition for AI self-heal loops. | 函数 8 · 类 3 |
| `core/clarification_lists.py` | 风险 / 假设 / 疑问三清单结构化(clarifications)。 | 函数 9 · 类 1 |
| `core/clarification_loop.py` | Phase 1 二.1 clarification_loop:歧义检测 → 结构化疑问 → 导出 → 回填 → 状态机 → 知识闭环 → 审计。 | 函数 4 · 类 1 |
| `core/cleaner.py` | 清理 + 登记册:数据隔离三件套之一,外加"清理失败兜底"。 | 类 1 |
| `core/config.py` | 读取 <workspace>/config/db.yaml、credentials.yaml。真实值不入库(见 .gitignore)。 | 函数 6 |
| `core/connectors.py` | 适配器(操作·感知层)工厂收口:把 adapter 的构造从各处写死的 `ApiAdapter(...)` | 函数 1 |
| `core/contract_ingest/__init__.py` | 契约摄取(通用、零业务):统一入口 + provider 注册表。 | 函数 3 |
| `core/contract_ingest/canonical.py` | 契约规范层(通用、零业务):把不同来源(Java 源码 / OpenAPI)的接口契约统一成 | 函数 1 · 类 3 |
| `core/contract_ingest/node_express.py` | Node/Express 路由 provider(通用、零业务):静态正则抽取 ``router.get(...)`` 一类注册。 | 函数 1 |
| `core/contract_ingest/openapi.py` | OpenAPI / Swagger provider(通用、零业务):无后端源码时,从 openapi.json/swagger.json | 函数 1 |
| `core/contract_ingest/python_http.py` | Python 后端路由 provider(通用、零业务):静态 AST 解析 FastAPI / Flask 路由。 | 函数 1 |
| `core/contract_ingest/to_execspec.py` | 契约 → ExecSpec 草稿 + 负例草稿(通用、零业务):把 canonical 契约确定性翻成 | 函数 2 |
| `core/control_plane.py` | Read-only local control-plane snapshot and dashboard. | 函数 2 |
| `core/coverage_policy.py` | 按模块覆盖率分线:全局阈值之外,给高风险模块和入口单独立线。 | 函数 3 |
| `core/cross_layer_diagnostics.py` | Diagnose common UI/API/DB reconciliation mismatches. | 函数 2 |
| `core/db_oracle_draft.py` | db 判定草稿(通用、零业务):库表结构 + 该用例录制到的响应字段 → 行存在性断言候选。 | 函数 3 |
| `core/dbmap.py` | 库映射(前置探索的一部分):开工先把库探一遍,建一张"系统知识地图"——全表结构 + | 函数 4 |
| `core/diff_oracle.py` | 差异测试 oracle(通用、零业务):旧系统即 oracle。 | 函数 2 · 类 2 |
| `core/differential.py` | 接口级差分:比较旧/新实现的输出(JSON 可序列化),产出稳定、可定位、可复核的差异清单。 | 函数 1 · 类 1 |
| `core/discovery/__init__.py` | 自发现 + 自进化:通用地探索"某功能的表单要填什么、怎么填",并把学到的攒进知识库。 | — |
| `core/discovery/autofill.py` | 自动填表(通用):按字段标签定位控件并填入解析出的值。文本/数字/文本域直接填; | 函数 2 |
| `core/discovery/db_intel.py` | 库约束探针(通用,任意表):从 schema 读出"哪些列必填、合法枚举、类型",再抽老数据当样例值。 | 函数 2 |
| `core/discovery/docs.py` | 文档源(PRD / 技术方案):把 .docx 解成段落并建关键词检索,给自发现提供"业务口径"。 | 函数 1 · 类 1 |
| `core/discovery/fields.py` | 前端探针(通用,任意表单):枚举控件(标签/类型/必填/占位/可选值)+ 读校验报错。 | 函数 2 |
| `core/discovery/knowledge.py` | 自进化字段知识库:每个功能一份 <workspace>/knowledge_base/field_intel/<feature>.json。 | 类 1 |
| `core/discovery/page_probe.py` | 表格结构探测(前置操作·通用):给一个列表/明细页,自动产出 UI 断言要用的 | 函数 7 |
| `core/discovery/profile_probe.py` | 通用页面事实探测 → PageProfile 草稿(只读、零业务)。 | 函数 2 |
| `core/discovery/resolver.py` | 值解析器(通用):给一个已发现的字段,按来源优先级决定"该填什么值"。 | 函数 1 |
| `core/discovery/srcmap.py` | 源码图·接口契约自发现(通用、零业务):从 Spring/Java 后端源码读出"接口契约"—— | 函数 4 |
| `core/disposition.py` | 用例去向(CaseDisposition)一等公民(零业务):把一条用例"最终落在哪、球在谁手里" | 函数 2 · 类 1 |
| `core/domain_capability_readiness.py` | Assess whether a suite's preconditions are backed by a real capability pack. | 函数 3 |
| `core/engine.py` | 写入类执行编排(ExecSpec 驱动): | 函数 2 |
| `core/environments.py` | 多环境/多账号(阶段 D):一个 profile = 一个环境,同一套用例逐环境执行。 | 函数 5 · 类 1 |
| `core/envmap.py` | 多步向导枚举自发现(通用、零业务):有些入口是"多步选择",后一步的选项依赖前面所选 | 函数 4 |
| `core/envneeds.py` | 通用环境待补清单生成器(零业务):把每条"没通过"的用例按**该谁补**归类—— | 函数 4 |
| `core/evalset.py` | 评测集骨架(方案 v1.6 §2.4):版本化清单 + 指标计算 + 门禁判定。 | 函数 14 |
| `core/eventmap.py` | 异步事件口径自发现(通用、零业务):很多写动作的下游效果是**异步**落地的(事件消费→事件表、 | 函数 5 |
| `core/events.py` | 异步/事件校验(通用,两源):等异步动作产生的"事件/通知"落地,再按标记断言。 | 函数 1 |
| `core/evidence_model.py` | B1 统一断言 / 证据模型。 | 函数 9 |
| `core/evidence_provider.py` | 非功能证据 provider 契约与摄取骨架。 | 函数 7 · 类 4 |
| `core/evidence_sufficiency.py` | Decide whether available evidence proves the stated test objective. | 函数 4 |
| `core/execution_guard.py` | B5 执行守卫:默认执行链路强制门禁。 | 函数 5 |
| `core/executor.py` | 执行器 —— 一条用例的生命周期编排。控制流写死,不让 AI 驱动。 | 类 1 |
| `core/expectation_ledger.py` | 预期台账:业务用例的每条预期都必须有去向。 | 函数 4 |
| `core/exploration_actions.py` | Pure helpers for deriving safe, read-only UI action candidates. | 函数 2 |
| `core/exploration_plan.py` | Turn unresolved assertions into safe browser or information-gathering tasks. | 函数 2 |
| `core/exploration_promotion.py` | Promote reviewed exploration assets into suite-local assertion bindings. | 函数 1 |
| `core/external_acceptance.py` | Validate evidence from three real, unrelated external-system acceptance runs. | 函数 2 |
| `core/external_adapters.py` | Plugin contracts for external events, object storage and callbacks. | 函数 1 · 类 4 |
| `core/failure_class.py` | Canonical failure taxonomy shared by runners, reports, and acceptance gates. | 函数 11 · 类 1 |
| `core/fault_layer_classifier.py` | 故障层分类器(FaultLayerClassifier):把执行证据归到最可能的故障层。 | 函数 3 |
| `core/feature_gate.py` | Feature-level frozen acceptance gate. | 函数 1 · 类 1 |
| `core/fidelity.py` | 走单对账·执行保真度打分(通用基建,零业务,纯函数)。 | 函数 6 · 类 2 |
| `core/file_expectations.py` | 从散文预期里确定性提取导出文件断言。 | 函数 2 |
| `core/file_ops.py` | 下载文件的本地编辑:把「下载 → 修改 → 回传」闭包变成确定性动作。 | 函数 1 · 类 1 |
| `core/file_oracles.py` | 下载文件内容断言（阶段 A2）。 | 函数 1 · 类 1 |
| `core/fixture_draft.py` | 造数配方起草(通用、零业务):从已录制的接口流量(每次调用的请求 + 响应)归纳 | 函数 8 |
| `core/fixture_registry.py` | Suite-local fixture registry for reusable, auditable data preconditions. | 函数 13 |
| `core/fixtures.py` | 测试文件夹具生成(通用、零业务):上传/导入/大小限制类用例要现成文件(指定类型+大小)。 | 函数 4 |
| `core/formula_oracle.py` | 数值公式:把「字段A = 字段B×字段C」变成可计算的严格断言。 | 函数 5 |
| `core/framework.py` | Business-neutral onboarding models and deterministic planning primitives. | 函数 8 · 类 10 |
| `core/g4.py` | Local G4 cumulative requirement -> strategy acceptance. | 函数 1 |
| `core/g5.py` | Local 1+2+3+4+5 cumulative delivery acceptance. | 函数 1 |
| `core/g5_acceptance.py` | G5 soak, idempotency and fault-injection acceptance artifact. | 函数 1 |
| `core/gap_resolutions.py` | Validate and apply reviewed onboarding gap resolutions as configuration assets. | 函数 5 |
| `core/gap_rules.py` | 缺口判定规则(零业务),收口到 registry 的 "gap_rule" kind:证据类型 → 判定规则。 | 函数 1 · 类 2 |
| `core/gates.py` | Unified G0/G1/G2/G-A/G-L gate evaluator. | 函数 1 |
| `core/golden_regression.py` | P1-8 金标回归集:规则/生成器变更后跑 case-audit + casegen + acceptance,输出趋势。 | 函数 3 |
| `core/intent_planner.py` | Phase 1 一.3 intent_planner:RequirementItem → TestIntent → case v2 草稿 → Oracle 候选。 | 函数 4 |
| `core/interfaces.py` | 通用内核的抽象与数据结构 —— 整个框架的架构核心。 | 类 7 |
| `core/invariants.py` | 通用计算不变量(optimization 2):断言"落库某字段 == 提交字段的公式"。 | 函数 3 |
| `core/knowledge.py` | Persistent, scoped project knowledge used by planning and execution. | 函数 3 · 类 1 |
| `core/layer_assertions.py` | API/DB oracle 判定(P0-1)。 | 函数 4 |
| `core/layer_subplans.py` | Independent execution plans for UI, API and DB verification layers. | 函数 2 · 类 2 |
| `core/layered_execution.py` | Independent UI/API/DB subplan result aggregation. | 函数 1 · 类 2 |
| `core/layers.py` | 三管齐下·验证层分类(通用、零业务):判定每条用例需要哪几层验证—— | 函数 2 |
| `core/lineage.py` | Execution variable and object lineage tracking. | 类 2 |
| `core/llm_compile.py` | 可选 LLM 编译 pass:把 NOT_OBSERVABLE 预期转成受限枚举断言。 | 函数 7 |
| `core/llm_requirement.py` | Phase 1 一.3 llm_requirement:受护栏约束的 LLM 条目抽取(G1–G9)。 | 函数 12 |
| `core/local_case_runner.py` | Local Case v2 runner for deterministic business-arsenal acceptance. | 函数 1 |
| `core/local_delivery_acceptance.py` | Unified local delivery acceptance report for G3/G4/G5 and gates. | 函数 1 |
| `core/login.py` | 登录态获取。两种模式(由 profile 的 login.mode 决定): | 函数 7 · 类 2 |
| `core/login_steps.py` | Generate declarative ``login.steps`` drafts from a login page DOM inventory. | 函数 3 |
| `core/manifest.py` | Frozen acceptance manifest identity and integrity checks. | 函数 3 |
| `core/manual_confirmations.py` | 人工确认回填:让 manual 预期有可追溯证据,而不是长期悬空。 | 函数 2 |
| `core/mapping_builder.py` | 自动建模器:把一次捕获样本(请求参数 + 返回 JSON)+ 库表字段,推成 query_mapping 草稿。 | 函数 2 |
| `core/marker.py` | 唯一标记值:所有造数带 AUTOTEST_ 前缀,用于隔离 + 清理 + diff 排除。 | 函数 2 |
| `core/maturity_acceptance.py` | Offline maturity gates for the four autonomous UI delivery phases. | 函数 1 · 类 1 |
| `core/mock_delivery.py` | Local sourcing/contract/order capability pack for the G5 slice. | 函数 1 · 类 1 |
| `core/mock_requirement.py` | Deterministic local requirement capability pack for G3 acceptance. | 函数 1 · 类 1 |
| `core/mock_strategy.py` | Local strategy capability pack for the G4 requirement-to-strategy slice. | 函数 1 · 类 1 |
| `core/modeler.py` | 通用自动建模器:散文用例(RawCase)→ 可执行规格(ExecSpec),尽量不靠人手写 spec。 | 函数 4 |
| `core/object_lifecycle.py` | Search, create-if-missing, lease and cleanup planning for test objects. | 函数 2 · 类 1 |
| `core/observability.py` | 统一可观测性:结构化日志、上下文、脱敏与"被吞异常"记账。 | 函数 11 |
| `core/onboard.py` | 接入编排器(通用、零业务):把已有的各路自发现(站点/登录/页面/库/源码契约)串成 | 函数 5 |
| `core/onboard_plugins.py` | onboard 的两类可插拔能力(零业务),收口到 registry: | 函数 3 · 类 1 |
| `core/oracle.py` | Deterministic Case v2 oracle evaluation. | 函数 5 |
| `core/oracle_autogen.py` | 业务 Oracle 自动生成器(通用、零业务、纯函数、确定性)。 | 函数 5 · 类 1 |
| `core/oracle_drafting.py` | xlsx/csv 用例 + 抓包/DOM → draft oracle(阶段 D)。 | 函数 5 |
| `core/oracle_kinds.py` | 跨编译入口共享的 oracle 词汇表与正则(单一事实来源)。 | 函数 5 |
| `core/oracle_readiness.py` | Audit business-oracle declarations before a case is executed. | 函数 2 |
| `core/orchestrator.py` | 三段式流水线编排器(DSH 总控,通用、零业务)。 | 函数 1 · 类 3 |
| `core/parallel.py` | 保序并发池(通用)。workers<=1 退化为顺序执行(默认,等价原行为)。 | 函数 1 |
| `core/path_limits.py` | Windows 长路径预算:工作区/证据目录离 260 字符上限太近时,开跑前给出可执行提示。 | 函数 3 |
| `core/pipeline_runner.py` | Deterministic pilot/batch runner with checkpoints and circuit breaking. | 函数 1 · 类 1 |
| `core/plugins.py` | Small, explicit extension contracts for non-core protocols and databases. | 函数 4 · 类 3 |
| `core/ports.py` | 跨层端口协议。 | 类 2 |
| `core/precondition_readiness.py` | Assess whether case preconditions can be prepared safely and repeatably. | 函数 2 |
| `core/preflight.py` | Preflight 环境自发现编排器(通用、零业务):从一个 Site Profile 把现有发现库跑成一趟, | 函数 2 |
| `core/prep.py` | C 前置造数参数化(通用、零业务):按"目标态 + 是否带模板"生成 data_prep 步骤流水线, | 函数 1 |
| `core/prober.py` | 摸底探针(摸底建模器的抓取组件)。 | 函数 1 · 类 2 |
| `core/product_readiness.py` | Unified business complexity and automation readiness assessment. | 函数 3 |
| `core/profile.py` | Site Profile:把"某个站点"的身份(登录方式 / 基础 URL / 库绑定 / 知识库目录 / 抓取默认值) | 函数 2 · 类 2 |
| `core/profile_draft.py` | 从现有资产自动生成 PageProfile 草稿(零业务、只读、确定性)。 | 函数 2 |
| `core/provenance.py` | 用例来源追踪(provenance):谁生成的、用什么模型、来自源文件哪一行、哪次提交。 | 函数 3 |
| `core/quality_gate.py` | Unified CI quality gate for business-suite readiness and asset health. | 函数 4 |
| `core/query_mapper.py` | 核心:把检索接口的请求参数,按 query_mapping 知识,确定性地翻译成 SQL WHERE 条件。 | 函数 1 · 类 2 |
| `core/query_mapping_draft.py` | 只读库探库 → query_mapping 草稿(阶段 C)。 | 函数 1 |
| `core/query_steps.py` | Query-input classification shared by step compilers and the replay adapter. | 函数 5 |
| `core/reachability.py` | 通用接口可达性探测(框架级,零业务)。 | 函数 5 |
| `core/readiness.py` | 就绪门禁(通用、零业务):机器判定每条用例"能不能自动执行、卡在哪", | 函数 18 · 类 2 |
| `core/real_capability_pack.py` | Declarative bindings for real-system capability packs. | 函数 1 · 类 1 |
| `core/reconciler.py` | 核对器:接口返回 vs 数据库,当场对账。 | 类 2 |
| `core/recorded_calls.py` | 已录制流量 → 用例实际调用过的接口(零业务、只读)。 | 函数 1 |
| `core/registry.py` | 通用插件注册表(零业务):把框架的可插拔实现收口到**一处**,一处注册、一处查找。 | 函数 6 |
| `core/release_audit.py` | Append-only audit trail for release-gate decisions (hash-chained JSONL). | 函数 4 |
| `core/release_gate.py` | Release-gate MVP: aggregate existing building blocks into one release verdict. | 函数 4 |
| `core/release_policy.py` | Release policy loader and validator (release-policy.yaml is the single source of truth). | 函数 9 |
| `core/release_signoff.py` | conditional 维度签认:写 release-evidence.yaml 的 dimensions.<name> 并重算 manifest_hash。 | 函数 1 · 类 1 |
| `core/release_waiver.py` | Release waiver evaluation: auto-apply conditional-dimension waivers. | 函数 4 |
| `core/remediation_generator.py` | Generate reviewable remediation tasks for blocked business test cases. | 函数 3 |
| `core/remediation_review.py` | Review and safely promote remediation drafts into approved assets. | 函数 3 |
| `core/report.py` | 测试报告(HTML,自包含)。把一次运行的四类证据串成一页: | 函数 1 |
| `core/reporter.py` | 报告:汇总每条用例的判定,输出人能读的控制台文本 + 一页 HTML。 | 类 1 |
| `core/reporting/__init__.py` | 报表门面:调用方从 core.reporting 取,不必记各模块各自导出什么。 | — |
| `core/reporting/case_exporter.py` | 用例导出器:把 v2 用例导出成 Markdown / xlsx 人工复核表。 | 函数 12 |
| `core/reporting/ui_report.py` | UI-only 摘要 → 规范报告:把 summary.json 里的用例行渲染成 HTML。 | 函数 2 |
| `core/requirement_intake.py` | P1-3:requirement_intake —— PRD 材料 → 编号条目(规则抽取/候选校验/用例草稿/覆盖统计)。 | 函数 6 |
| `core/requirement_model.py` | Phase 1 一.3 requirement_model:多源材料 → 带溯源的结构化条目模型。 | 函数 16 |
| `core/residue.py` | 残留哨兵(通用、零业务):跑后扫各表的标记列,揪出"本该清掉却留下"的造数行。 | 函数 1 |
| `core/review_gate.py` | Diff-triggered review gate: match base-branch rules against the current change. | 函数 2 |
| `core/review_rules.py` | Diff-triggered reliability checklist, read immutably from the base branch. | 函数 4 |
| `core/risk_score.py` | 可解释风险评分(risk_score):按规则把用例分成 P0–P3,人工 level 永远优先。 | 函数 8 |
| `core/rolemap.py` | 角色能力自发现(通用、零业务):给 N 个角色的登录态,各自跑一遍发现,得出每个角色 | 函数 6 |
| `core/roundtrip.py` | 全字段对账(round-trip,通用):写入后把"提交了什么"与"详情接口返回的持久化记录"逐字段比。 | 函数 1 |
| `core/route_assign.py` | 契约端点 → 用例候选路由自动分配(通用、零业务)。 | 函数 5 · 类 1 |
| `core/route_draft.py` | B 契约→路由自动草拟(通用、零业务):读 srcmap 契约目录,为写端点批量生成 case_routes 的 | 函数 2 |
| `core/rule_compiler.py` | Compile approved generic rule knowledge into canonical assertion drafts. | 函数 1 |
| `core/rule_lifecycle.py` | Propose mined rule candidates (dedup vs existing) and suggest prunes — suggest only. | 函数 2 |
| `core/rule_mining.py` | Mine recurring failure patterns from run evidence into REVIEW.md rule candidates. | 函数 2 |
| `core/run_budget.py` | 运行预算:时间/用例数/失败数/环境错误数四条硬线,超了确定性停止。 | 函数 1 · 类 1 |
| `core/run_events.py` | Append-only run event facts used by reports, recovery, and audit. | 函数 2 |
| `core/run_quality.py` | 运行质量分:从一次 case-run 的 summary.json 折算"这次跑得有多可判"。 | 函数 2 |
| `core/run_registry.py` | Transactional registry for arsenal runs, objects, leases and steps. | 类 1 |
| `core/run_report.py` | 富测试报告渲染:一次运行一个文件夹,report.html 详列每条用例的 | 函数 5 |
| `core/scenario_selector.py` | Phase 1 二.2 scenario_selector:risk_score × 覆盖缺口 × 历史缺陷 × 变更影响 → 推荐执行集/回归范围。 | 函数 7 |
| `core/scenario_taxonomy.py` | Phase 1 二.2 scenario_taxonomy:场景类型 taxonomy、覆盖矩阵与边界值批量生成。 | 函数 12 |
| `core/scorecard.py` | 计分卡(通用、零业务):把工具成熟度从"人写自评"变成"机器实测产出"。 | 函数 8 · 类 1 |
| `core/security.py` | Security boundaries shared by database cleanup and workspace script execution. | 函数 4 |
| `core/session_ensure.py` | 登录态自动续期:跑批前,对本批用例用到的会话逐个"检活 → 失效则按 B 模式重登"。 | 函数 4 |
| `core/session_keepalive.py` | 登录态保活与登录墙分类:无人值守跑批时,登录态过期要能自动恢复或给出可执行兜底。 | 函数 4 · 类 1 |
| `core/sitemap.py` | 站点发现(通用):给一个根 URL(带登录态),自动爬出同站可测页面 + 各页触发的接口, | 函数 5 |
| `core/snapshot.py` | 哨兵快照 + DB Diff 安全网。 | 类 1 |
| `core/soak.py` | Repeated local acceptance runner with residue and fault checks. | 函数 2 |
| `core/soak_report.py` | Aggregate consecutive suite runs into a soak stability report. | 函数 3 |
| `core/source_bindings.py` | 源码级 UI 绑定抽取:从前端源码里抽出稳定的控件定位,自动注入编译后的步骤。 | 函数 3 |
| `core/spec.py` | 建模层:把散文用例(RawCase)建模成可执行规格 ExecSpec。 | 函数 4 · 类 1 |
| `core/spec_checker.py` | CP-1 语义复核 checker(档位A:确定性词法覆盖,零业务、纯函数)。 | 函数 3 · 类 1 |
| `core/sqlsafe.py` | SQL 标识符收口:表名/列名拼进 SQL 前统一从这里过。 | 函数 3 |
| `core/stage_adapters.py` | 真实适配器:把现有三模块产出"翻译"成三段式契约产物(通用、零业务)。 | 函数 1 · 类 3 |
| `core/stage_batch.py` | 三段式批量入口(通用、零业务):对多条用例逐条跑三段,复用全局熔断器。 | 函数 2 · 类 1 |
| `core/stage_contracts.py` | 阶段产物契约(通用、零业务、纯函数、可测)。 | 函数 6 · 类 2 |
| `core/stage_report.py` | 三段式产物报告(通用、零业务、纯渲染)。 | 函数 3 |
| `core/stage_runner.py` | 子 Agent 协议 + 写作用域隔离门禁(通用、零业务、可测)。 | 函数 4 · 类 4 |
| `core/state_recipe.py` | 状态配方(通用):声明式"要某状态的单,先跑哪几步"。把"前置状态造法"从每条用例手写 | 函数 2 |
| `core/step_checkpoint.py` | Per-step checkpoints for Case v2 steps. | 函数 3 |
| `core/success_rule.py` | 二.6 成功规则(success_rule)统一解析与解释。 | 函数 5 |
| `core/suite_acceptance.py` | 验收自检:把一次 case-run 的 summary 判成"可否交付"。 | 函数 1 |
| `core/suite_bindings.py` | Resolve suite-local actors, fixture recipes, actions and assertion bindings. | 函数 1 |
| `core/suite_compiler.py` | Compile approved canonical cases into deterministic ExecSpec objects. | 函数 4 |
| `core/suite_context.py` | Isolated suite context and path policy. | 类 1 |
| `core/suite_dsl.py` | Canonical suite DSL: validate, score, and compile structured cases. | 函数 13 |
| `core/suite_execution.py` | Unify canonical cases and reviewed execution bindings into one suite plan. | 函数 11 |
| `core/suite_plan.py` | Plan a test suite before execution: identity, intent, required layers and gaps. | 函数 6 |
| `core/suite_sequence.py` | Suite `sequences`: 多条用例按声明顺序串成一条业务流。 | 函数 9 |
| `core/system_map.py` | Aggregate UI, API, database, role, state, and rule knowledge into one map. | 函数 2 |
| `core/task/__init__.py` | Persistent task runtime used by CLI and external agent hosts. | — |
| `core/task/model.py` | Versioned task contracts for long-running Crosscheck operations. | 函数 1 · 类 3 |
| `core/task/service.py` | Task lifecycle, validation, transition rules, and execution bookkeeping. | 类 3 |
| `core/task/store.py` | Filesystem task store with atomic records and append-only events. | 类 2 |
| `core/three_stage_wiring.py` | 三段式装配:把 SpecAgent/ActionsAgent/EvidenceAgent 的注入闭包接到真实组件 | 函数 6 |
| `core/triage.py` | 失败自动归因(optimization 4):失败用例自动分三桶,减少人判"是 bug 还是我配错"。 | 函数 9 |
| `core/ui_actions.py` | 语义 UI 动作回放(通用,UI 深水区):把页面操作记成"按标签/表头语义定位"的步骤, | 函数 1 |
| `core/ui_agent/__init__.py` | Autonomous, evidence-first UI test agent. | — |
| `core/ui_agent/acceptance.py` | Real-application acceptance metrics for autonomous UI testing. | 函数 1 |
| `core/ui_agent/auth.py` | Scored login-page detection and one-time human handoff for profile-free runs. | 函数 3 · 类 1 |
| `core/ui_agent/benchmark.py` | Executable scenario benchmark for autonomous UI exploration maturity. | 函数 1 |
| `core/ui_agent/capabilities.py` | Built-in P0-P2 capabilities used by the natural-language UI agent. | 函数 13 |
| `core/ui_agent/connectors.py` | Optional cross-layer connector façade for natural-language runs. | 函数 8 |
| `core/ui_agent/hardening.py` | Persist successful exploratory runs as reusable regression assets. | 函数 3 |
| `core/ui_agent/observer.py` | Structured browser observation without application-specific selectors. | 函数 3 · 类 1 |
| `core/ui_agent/path_codifier.py` | 把一次成功的自主探索(ReAct/确定性)固化成 reviewed-spec **候选** yaml(P2 新增,零业务)。 | 函数 1 |
| `core/ui_agent/planner.py` | Observation-driven planner for safe autonomous UI exploration. | 函数 1 · 类 3 |
| `core/ui_agent/planner_facade.py` | 统一规划façade:ReAct(LLM 自主)优先、确定性 ObservationPlanner 兜底(P1 接线)。 | 类 1 |
| `core/ui_agent/provider.py` | Optional workspace-provided planner without making an LLM mandatory. | 函数 3 |
| `core/ui_agent/react_loop.py` | ReAct 驱动的自主 UI 探索循环(P1 新增,零业务、默认走可选 provider)。 | 函数 1 · 类 3 |
| `core/ui_agent/recovery.py` | Bounded recovery strategies for semantic UI actions. | 函数 3 |
| `core/ui_agent/risk_policy.py` | Safety policy for autonomous browser actions. | 函数 3 · 类 2 |
| `core/ui_agent/runtime.py` | Observe-plan-act-verify runtime with bounded recovery and evidence. | 函数 1 · 类 2 |
| `core/ui_agent/scenario_runner.py` | 场景执行闭环驱动器:把 scenario_execution_drafts 的草稿逐条只读真跑、分别报告。 | 函数 1 |
| `core/ui_agent/semantic.py` | Deterministic semantic normalization for autonomous UI planning. | 函数 2 |
| `core/ui_agent/verifier.py` | Evidence-bound UI oracle evaluation. | 函数 3 |
| `core/ui_application_model.py` | Versioned application model shared by UI onboarding and execution tooling. | 函数 4 · 类 1 |
| `core/ui_autospec.py` | UI 规格自动装配(前置总编排的一环):把 page_probe 探到的页面结构 + 已有功能库映射, | 函数 2 |
| `core/ui_check.py` | 三层一致性校验(库 ↔ 接口 ↔ 页面渲染)的编排。 | 函数 2 |
| `core/ui_exec.py` | Deterministic UI execution primitives shared by every UI entry point. | 函数 4 |
| `core/ui_field.py` | UI 字段状态断言(通用):验"某字段被联动带出成期望值"+"字段是否只读/不可编辑"。 | 函数 1 |
| `core/ui_first.py` | UI-first readiness and verdict semantics. | 函数 3 |
| `core/ui_fixture_lifecycle.py` | Safe declarative fixture creation and cleanup ledger for UI runs. | 函数 2 |
| `core/ui_heal.py` | 选择器自愈(通用):按标签定位输入控件时,主策略失效就依次退到备用策略, | 函数 1 |
| `core/ui_oracle_draft.py` | UI 判定候选起草(通用、零业务):把用例期望散文按条款拆开,按通用 UI 词汇归到 | 函数 1 |
| `core/ui_readiness.py` | Shared readiness calculations for UI-first onboarding and CI gates. | 函数 2 |
| `core/ui_record.py` | UI 录制(record→page_model):录一次页面操作,蒸馏成语义 page_model 喂给 ui_actions 回放。 | 函数 4 |
| `core/ui_replay.py` | UI 回放执行(从 scripts/ui_test.py 下沉到 core,入口脚本只留 CLI 薄壳)。 | 函数 1 |
| `core/ui_state_patterns.py` | 通用 UI 状态句式 → oracle 草案(共享给 agent_test_intake 与 casegen)。 | 函数 1 |
| `core/ui_task_queue.py` | Turn readiness gaps into deterministic, assignable remediation tasks. | 函数 2 |
| `core/ui_test_intake.py` | Turn prose UI cases into conservative browser execution intents. | 函数 3 · 类 2 |
| `core/ui_validation.py` | 前端校验断言(通用):验页面在非法输入后给出了预期校验报错。 | 函数 1 |
| `core/ui_value.py` | 页面数值断言(通用):验页面某处显示的"计算值"(状态页签计数、按钮合计、汇总金额…) | 函数 1 |
| `core/ui_verifier.py` | UI 渲染校验:页面"实际显示"的行(DOM 抽取)vs 接口返回的行,逐字段比。 | 函数 1 · 类 1 |
| `core/ui_visibility.py` | UI 元素可见性断言(通用、零业务)。 | 函数 1 |
| `core/uicapture.py` | UI 证据采集(通用基建)。 | 函数 1 · 类 3 |
| `core/unchanged.py` | 副作用防护(optimization 5):守卫/负向用例要"数据不变"。操作前拍一张记录字段快照, | 函数 3 |
| `core/verifier.py` | 校验:API 响应断言 + DB 精确断言 + 页面预期(diff 安全网在 SnapshotGuard 里)。 | 类 1 |
| `core/visual_gate.py` | Deterministic image comparison primitives used by visual acceptance. | 函数 2 |
| `core/visual_store.py` | Visual baseline storage with explicit approval metadata. | 类 1 |
| `core/vocabulary.py` | 页面文案词表:从真实渲染证据学习,自动闭合"存在性列表"里的未登记文案。 | 函数 9 |
| `core/wait_policy.py` | 统一的 UI 稳定等待预算:让每次"等多久"有名字、可审计、可统一调整。 | 函数 3 · 类 2 |
| `core/workspace.py` | Workspace 路径解析器。框架只放通用代码 + 模板;站点配置、库连接、知识库、抓取样本等 | 函数 10 |
| `core/write_cleanup.py` | 写用例清理契约与残留核对（阶段 B）。 | 函数 13 |
| `core/write_policy.py` | Validate explicit, bounded write-test permissions. | 函数 4 · 类 1 |
| `core/xlayer_contract.py` | Cross-layer contract checks (generic, zero-business): request-vs-response-vs-dictionary. | 函数 5 · 类 1 |
| `core/xlayer_review.py` | 跨层一致性语义复核(xlayer 档位B,软门旁路,零业务)。 | 函数 5 |
| `core/xsource.py` | 跨源不变式对账(通用):用于『服务派生视图』类列表——列表由后端服务按某个派生状态 | 函数 2 |

## 分层约定

- `core/` 只依赖 `core.ports` 协议,不在模块顶层 import `db.*` / `adapters.*` / playwright(见 `tests/test_layering.py`)。
- 所有拼进 SQL 的表/列/主键必须经 `core.sqlsafe.ident()`(见 `tests/test_sql_interpolation_lint.py`)。
- 结构化日志与吞异常记账统一走 `core.observability`。
