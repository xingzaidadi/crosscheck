# 发布放行门禁（release-gate）

`release-gate` 把已经存在的几块积木组装成一次发布放行判定，**不另起哈希与验证戳体系**：

- `core.quality_gate.build_quality_gate`：以**显式 `mode="observe"`** 调用（`quality_gate` 默认是 `enforce`，见 `docs/QUALITY_GATE.md`），阈值从 `release-policy.yaml` 的 `thresholds` 以 `release` 作用域投影（`inconclusive_max.release`，默认 `0.0`）。
- `core.manifest.freeze_manifest / verify_manifest / canonical_hash`：校验发布证据清单 `release-evidence.yaml`（`manifest_hash`、`feature_id`、`required_cases`）。
- `core.review_gate.build_review_gate`：读基线分支 `REVIEW.md` 的 diff 触发审查清单。
- `core.external_acceptance.assess`（`scripts/external_acceptance.py` 是薄 CLI 包装）：外部多系统验收证据校验，**policy 段由 `release-policy.yaml` 注入**，manifest 自带 policy 不能放宽它。
- `core.release_waiver.evaluate_waivers`：按 `owner`/`reason`/`expires_version` 自动评估 `release-waivers.yaml`，仅对 pending 的 conditional 维度生效。
- `core.release_audit`：每次运行向 append-only 审计日志追加一条哈希链记录。

验证戳沿用 `core.quality_gate._verification_stamp`（`verified_via=["release-gate"]`），报告哈希沿用 `core.manifest.canonical_hash`（`content_hash: "sha256:..."`）。

## 使用

```powershell
python crosscheck_cli.py release-gate --suite workspace/suites/<suite-id> --workspace workspace
# 或直接脚本
python scripts/release_gate.py --suite workspace/suites/<suite-id> --workspace workspace
# 校验 append-only 审计链（不跑门禁）
python scripts/release_gate.py --verify-audit workspace/suites/<suite-id>/reports/release_gate_audit.jsonl
```

常用参数：

| 参数 | 默认 | 说明 |
|---|---|---|
| `--suite` | 必填（`--verify-audit` 模式可省） | 套件目录（`suite.yaml` 所在） |
| `--workspace` | `workspace` | 工作区目录 |
| `--repo` | `.` | git 仓库，从基线分支读取 `release-policy.yaml` |
| `--base-ref` | `main` | 基线 ref |
| `--policy` | 无 | 显式策略文件路径（优先级最高） |
| `--manifest` | `<suite>/release-evidence.yaml` | 发布证据清单 |
| `--external` | `<suite>/external-acceptance.yaml` | 外部验收 manifest |
| `--waivers` | `<suite>/release-waivers.yaml` | waiver 记录文件 |
| `--current-version` | 空 | 当前发布版本（优先于 waiver 文件顶层的 `current_version`） |
| `--run-report` / `--asset-report` | 无 | 透传给 `quality_gate` |
| `--reviewed-by` | 空 | 写入验证戳 |
| `--output` / `--markdown` | `<suite>/reports/release_gate.json` / 同名 `.md` | 输出路径 |
| `--audit` | `<output 所在目录>/release_gate_audit.jsonl` | append-only 审计 JSONL 路径 |
| `--no-audit` | 关 | 不写审计留痕（仅调试用；CI 不允许） |
| `--verify-audit <path>` | 无 | 校验审计哈希链后退出：ok 退出码 `0`，不 ok `1` |

输出 `release_gate.json`（机器可读，含 `verdict` / `verdict_before_waiver` / `blockers` / `dimensions` / `waived_dimensions` / `waivers` / `components` / `verification_stamp` / `content_hash`）与 `release_gate.md`（人可读摘要）。脚本 stdout 打印 JSON 摘要（含 `waivers_applied` / `waivers_rejected` 计数与 `audit` / `audit_verified`），`warnings` 打到 stderr。

退出码：通过 `0`；不放行 `2`（不是执行异常）；`--verify-audit` 不通过 `1`。

## 判定语义

- `verdict` 三态：
  - `FAIL`：任一硬维度有 blocker；
  - `CONDITIONAL_PASS`：硬维度全过，但有 conditional 维度尚未签认（且未被有效 waiver 覆盖）；
  - `PASS`：硬维度全过且 conditional 维度全部签认通过或被有效 waiver 覆盖。
- `verdict_before_waiver`：应用 waiver 之前的 verdict；有效 waiver 可以把 `CONDITIONAL_PASS` 变为 `PASS`，但**不会**改变 `FAIL`。
- `mode` 取 `release-policy.yaml` 的 `gate.mode`（默认 `observe`）：
  - `observe`：`passed=true`、退出码 `0`，阻塞项只进 `would_block`（仍写入 `blockers` 供核对误报）；
  - `enforce`：有阻塞项时 `passed=false`、退出码 `2`（`enforced_block=true`）。
- 无论 `observe`/`enforce`，`verdict` 都如实给出 `FAIL` / `CONDITIONAL_PASS` / `PASS`。waiver 不影响 `blockers` / `would_block` / `hard_failed`。

## 维度：6 硬维度 + 6 conditional

硬维度（`gate.hard_block_dimensions`，硬拦截，**不可 waiver**）：

| 维度 | 来源 |
|---|---|
| `traceability` | `release-evidence.yaml` 缺失/非法/哈希不符（`manifest_missing` / `manifest_invalid`）。文件存在但未写 `manifest_hash` 时只在内存冻结（`frozen=true`），不改写原文件 |
| `functional` | `quality_gate` 的 `maturity_score` / `maturity_level` / `preparation_coverage` / `oracle_coverage`；以及 `partial_pass_not_allowed`（`thresholds.partial_pass_allowed: false` 时检测到任何 `PARTIAL_PASS`：显式 `run_report` + `<suite>/reports/runs/*/summary.json`） |
| `cross_layer` | `quality_gate` 的 `capability_pack_invalid` / `capability_coverage` / `degraded_assets` / `unhealthy_assets` |
| `stability` | `quality_gate` 的 `inconclusive_rate` / `run_evidence_missing` / `open_handoffs` |
| `external` | `external-acceptance.yaml` 缺失（`external_manifest_missing`）或 `scripts/external_acceptance.py` 校验失败（`external_acceptance`） |
| `evidence_integrity` | `quality_gate` 验证戳缺 `content_hash`（`quality_gate_stamp_missing`）、`review_gate` 缺哈希（`review_gate_hash_missing`）、策略不可信（`policy_untrusted`） |

`quality_gate` 组件本身抛异常时不吞成通过：标 `quality_gate_unavailable` 到 `functional` / `cross_layer` / `stability` 三个维度并记入 `warnings`。

conditional 维度（`gate.conditional_dimensions`）：`business_oracle_signoff`、`non_functional`、`release_engineering`、`defect_acceptance`、`compatibility_resilience_migration`、`uat`。默认 `pending`，不会硬拦截；需在 `release-evidence.yaml` 的 `dimensions.<name>` 声明 `{status: pass|passed|signed|approved, evidence: <非空>}` 才记为 `pass`（标量写法视为 `{status: <值>, evidence: "declared"}`），或者由有效 waiver 覆盖（见下节）。推荐用签认工具写回而不是手写（见「conditional 维度签认」）。

策略里声明了 `release-gate` 未支持的硬维度名时，该维度记 `dimension_not_supported` blocker（不静默放行）。

## conditional 维度签认（release-signoff）

不需要手写 `release-evidence.yaml` 的 `dimensions`：签认工具会校验输入、写回签认字段并自动重算 `manifest_hash`。

```bash
python crosscheck_cli.py release-signoff \
  --manifest examples/release-gate-smoke/release-evidence.yaml \
  --dimension uat --status signed \
  --evidence "docs/uat/2026-12-uat-report.pdf" \
  --signed-by "张三" --note "UAT 已由业务方确认"
```

等价脚本：`python scripts/release_signoff.py --manifest ... --dimension ... --status ... --evidence ... --signed-by ...`（`core/release_signoff.py::signoff_manifest` 为机制层）。

| 参数 | 说明 |
|---|---|
| `--manifest` | 必填，`release-evidence.yaml` 路径（需已有 `feature_id` 与非空 `required_cases`） |
| `--dimension` | 必填，必须属于 `gate.conditional_dimensions`；硬维度/未知维度直接拒绝（退出码 `2`） |
| `--status` | `pass` / `passed` / `signed` / `approved`，默认 `signed`（与 `CONDITIONAL_PASS_STATUSES` 同源） |
| `--evidence` | 必填且非空（报告路径 / SHA-256 / 链接） |
| `--signed-by` | 必填；具体人类负责人。AI 名称被拒绝（与 waiver 同口径，`looks_like_ai`） |
| `--note` / `--signed-at` | 可选备注 / 签认时间（ISO 8601，缺省当前 UTC） |
| `--dry-run` | 只计算不写回文件 |

写回规则：已有 `manifest_hash` 与内容不一致时拒绝签认（不在被动过的清单上背书）；写回时去掉旧 hash 并以 `core.manifest.freeze_manifest` 重算，签认后 `verify_manifest` 必须通过。签认后的条目形态 `{status, evidence, signed_by, signed_at, note?}` 被 `release-gate` 直接判定为 `dimensions.<name>.status = pass`，该维度不再出现在 `conditional_pending`。模板见 `docs/release-evidence-signoff.template.yaml`。回归：`tests/test_release_signoff.py`。

## waiver 自动生效（仅 conditional 维度）

治理规则见 `docs/RELEASE_POLICY_GOVERNANCE.md` §4。waiver 记录放在 `<suite>/release-waivers.yaml`（或 `--waivers`）：

```yaml
current_version: "2026.12"        # 当前发布版本；--current-version 可覆盖
waivers:
  - waiver_id: "WV-20261225-001"
    owner: "张三"                  # 必填（人类；AI 不得作为 owner）
    reason: "UAT 排期延后至下个版本，风险已评估"   # 必填
    expires_version: "2027.01"     # 必填；current_version >= expires_version 自动失效
    granted_version: "2026.12"     # 可选；给了就必须等于 current_version（跨发布版本须重新申请）
    scope: conditional             # 仅允许 conditional（缺省即 conditional）
    failed_dimensions: ["uat"]     # 必须非空且全部属于 conditional_dimensions
    created_at: "2026-12-25T00:00:00Z"
    signers:                       # 双签：test_architecture_owner + release_manager，人类、不同名、带 signed_at
      - {role: test_architecture_owner, name: "李四", signed_at: "2026-12-25T00:00:00Z"}
      - {role: release_manager, name: "王五", signed_at: "2026-12-25T00:00:00Z"}
```

生效规则与保留边界：

- 一条 waiver 记录必须通过**全部**校验才生效；任一校验失败整条记为 `rejected`（不部分生效、不影响 verdict），`reasons` 给出机器可读原因码：
  - `missing_required_field:<owner|reason|expires_version>`、`ai_owner_forbidden:<owner>`
  - `missing_signers`、`missing_signer:<role>`、`signer_missing_name:<role>`、`signer_missing_signed_at:<role>`、`duplicate_signer`、`ai_signer_forbidden:<name>`
  - `current_version_missing`（fail-closed，未给当前版本不生效）、`waiver_expired:<expires>`、`waiver_cross_release_version:<granted>`、`invalid_expires_version:<expires>`
  - `invalid_scope:<scope>`、`no_target_dimensions`、`hard_dimension_not_waivable:<dim>`、`unknown_dimension:<dim>`
- 生效只针对**仍为 pending** 的目标 conditional 维度：`waived_dimensions` 列出被覆盖维度，`dimensions.<name>` 追加 `waived: {waiver_id, owner, expires_version, reason}`；
- **不改写原始判定字段**：`dimensions.<name>.status` 仍是 `pending`，`blockers` / `would_block` / `hard_failed` / `verification_stamp` 原值保留；
- 目标维度已 `pass` 的记录记为 `unused`（`reasons: ["already_passed"]`）；已被前一条 waiver 覆盖的记为 `unused`（`already_waived`）；
- `conditional_pending` 排除已 waiver 的维度；`conditional_pending_before_waiver` 与 `verdict_before_waiver` 保留原始值；
- waiver 文件不可解析时 `waivers.error` 非空并写入 `warnings`，不崩溃、不改 verdict；文件不存在时 `waivers.present=false`，无影响。

## append-only 审计留痕

每次运行（未加 `--no-audit`）在 report/markdown 写完之后，向 `release_gate_audit.jsonl`（`--audit` 指定，缺省 `<output 所在目录>/release_gate_audit.jsonl`）**只追加**一行 JSON：

- 以追加模式打开，绝不重写已有行；
- `schema_version: 1`、`seq`（从 1 递增）、`at`（UTC `Z`）、`prev_hash`（首条 `GENESIS`，其后为上一条 `entry_hash`）、`entry_hash = "sha256:" + canonical_hash(除 entry_hash 外的全部字段)`；
- 记录 `suite_id` / `verdict` / `verdict_before_waiver` / `mode` / `passed` / `enforced_block` / `hard_failed` / `conditional_pending` / `waived_dimensions` / `blockers` 摘要 / `would_block_count` / `waivers_applied` / `waivers_rejected` / `policy_source` / `policy_trusted`，以及 `report_content_hash`（等于报告 `content_hash`）与报告 `verification_stamp` 的原样拷贝；
- 已有末行损坏时拒绝追加（退出码 `1`，stderr 报错），不悄悄断链。

`--verify-audit <path>`（或 `verify_audit_log`）逐行校验 `seq == 行号`、`prev_hash == 上一条 entry_hash`、`entry_hash` 与内容一致；改写、删行、乱序、空文件、文件不存在都返回 `{"ok": false, "errors": [...]}`。UI/脚本最短做法：每次运行后附加 `--verify-audit` 一步（CI 已内置）。

## CI 接入

`.github/workflows/tests.yml` 的 `offline-tests` job（ubuntu/windows × 3.11/3.12）：

1. `actions/checkout@v4` 设 `fetch-depth: 0`，使 `origin/main` 可读——策略仍从基线分支 `origin/main:release-policy.yaml` 取，被测分支改不到；
2. 运行 `python scripts/release_gate.py --suite examples/release-gate-smoke --workspace workspace --repo . --base-ref origin/main --output release-gate-out/release_gate.json --markdown release-gate-out/release_gate.md --audit release-gate-out/release_gate_audit.jsonl --reviewed-by ci`；
3. 运行 `python scripts/release_gate.py --verify-audit release-gate-out/release_gate_audit.jsonl` 校验哈希链；
4. 上传 `release-gate.json` / `release-gate.md` / `release_gate_audit.jsonl` 工件（`if: always()`）。

`examples/release-gate-smoke` 只是 CI 冒烟夹具（不含任何真实验收证据，详见其 README）。当前 `release-policy.yaml` 为 `gate.mode: observe`，且基线 `main` 尚无 `release-policy.yaml`（回退默认策略标 `policy_untrusted`），所以 CI 中判定为 `FAIL`、只记 `would_block`、退出码 `0`，不阻断合入；策略合入 `main` 并双签切 `enforce` 后，同一命令自动以退出码 `2` 阻断。

## policy 具有基线分支权威（被测分支改不到）

`resolve_release_policy(repo, base_ref, policy_path)` 的优先级：

1. 显式 `--policy` 文件；
2. `git show <base-ref>:release-policy.yaml`（基线分支版本）——改动分支工作区里对 `release-policy.yaml` 的增删改**不参与判定**；
3. 基线分支没有该文件时，回退到工具仓库默认 `release-policy.yaml`，但标记 `trusted=false` 并告警；此时 `evidence_integrity` 会加 `policy_untrusted` blocker，所以 `observe` 只进 `would_block`，`enforce` 直接拦。

Fail-closed：策略缺失、不可读、YAML 非法、`validate_release_policy` 校验失败、`min_maturity` 不在 `MATURITY_LEVELS`、或 `--base-ref` 指向的 ref 不存在时，输出 `verdict=FAIL`、`passed=false`、`mode=enforce`、blocker `evidence_integrity/policy_invalid`，退出码 `2`。

## 当前局限

- conditional 维度的「签认通过」用 `crosscheck release-signoff` / `scripts/release_signoff.py` 写回 `dimensions` 并重算 `manifest_hash`（只认人工负责人，AI 禁签；硬维度不可签认）；签认本身仍要求真实证据引用，`release-gate` 只校验声明字段与哈希，不判断证据内容是否充分。waiver 记录本身已做必填字段/双签/AI 禁签/到期与跨版本校验并写入报告与审计。
- 外部验收、长稳 soak、双签仍需真实外部证据；`release-gate` 只校验证据格式与门禁规则，不代表已获得外部通过。
- CI 中目前是 observe 阶段（冒烟夹具 + 基线 `main` 尚无 `release-policy.yaml`）；把 `release-policy.yaml` 合入 `main`、由测试架构负责人 + 发布经理双签切 `enforce` 属于人工治理动作，不在代码里自动完成。切 `enforce` 前硬维度必须真实通过（当前冒烟夹具会以退出码 `2` 阻断），否则 CI 会直接变红。
- 回归：`tests/test_p3_1_release_gate.py`、`tests/test_p3_3_release_gate_enforce.py`、`tests/test_release_signoff.py`。
