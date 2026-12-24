# 发布放行门禁（release-gate MVP）

`release-gate` 把已经存在的四块积木组装成一次发布放行判定，**不另起哈希与验证戳体系**：

- `core.quality_gate.build_quality_gate`：以**显式 `mode="observe"`** 调用（`quality_gate` 默认是 `enforce`，见 `docs/QUALITY_GATE.md`），阈值从 `release-policy.yaml` 的 `thresholds` 以 `release` 作用域投影（`inconclusive_max.release`，默认 `0.0`）。
- `core.manifest.freeze_manifest / verify_manifest / canonical_hash`：校验发布证据清单 `release-evidence.yaml`（`manifest_hash`、`feature_id`、`required_cases`）。
- `core.review_gate.build_review_gate`：读基线分支 `REVIEW.md` 的 diff 触发审查清单。
- `core.external_acceptance.assess`（`scripts/external_acceptance.py` 是薄 CLI 包装）：外部多系统验收证据校验，**policy 段由 `release-policy.yaml` 注入**，manifest 自带 policy 不能放宽它。

验证戳沿用 `core.quality_gate._verification_stamp`（`verified_via=["release-gate"]`），报告哈希沿用 `core.manifest.canonical_hash`（`content_hash: "sha256:..."`）。

## 使用

```powershell
python crosscheck_cli.py release-gate --suite workspace/suites/<suite-id> --workspace workspace
# 或直接脚本
python scripts/release_gate.py --suite workspace/suites/<suite-id> --workspace workspace
```

常用参数：

| 参数 | 默认 | 说明 |
|---|---|---|
| `--suite` | 必填 | 套件目录（`suite.yaml` 所在） |
| `--workspace` | `workspace` | 工作区目录 |
| `--repo` | `.` | git 仓库，从基线分支读取 `release-policy.yaml` |
| `--base-ref` | `main` | 基线 ref |
| `--policy` | 无 | 显式策略文件路径（优先级最高） |
| `--manifest` | `<suite>/release-evidence.yaml` | 发布证据清单 |
| `--external` | `<suite>/external-acceptance.yaml` | 外部验收 manifest |
| `--run-report` / `--asset-report` | 无 | 透传给 `quality_gate` |
| `--reviewed-by` | 空 | 写入验证戳 |
| `--output` / `--markdown` | `<suite>/reports/release_gate.json` / 同名 `.md` | 输出路径 |

输出 `release_gate.json`（机器可读，含 `verdict` / `blockers` / `dimensions` / `components` / `verification_stamp` / `content_hash`）与 `release_gate.md`（人可读摘要）。脚本 stdout 打印 JSON 摘要，`warnings` 打到 stderr。

退出码：通过 `0`；不放行 `2`（不是执行异常）。

## 判定语义

- `verdict` 三态：
  - `FAIL`：任一硬维度有 blocker；
  - `CONDITIONAL_PASS`：硬维度全过，但有 conditional 维度尚未签认；
  - `PASS`：硬维度全过且 conditional 维度全部签认通过。
- `mode` 取 `release-policy.yaml` 的 `gate.mode`（默认 `observe`）：
  - `observe`：`passed=true`、退出码 `0`，阻塞项只进 `would_block`（仍写入 `blockers` 供核对误报）；
  - `enforce`：有阻塞项时 `passed=false`、退出码 `2`（`enforced_block=true`）。
- 无论 `observe`/`enforce`，`verdict` 都如实给出 `FAIL` / `CONDITIONAL_PASS` / `PASS`。

## 维度：6 硬维度 + 6 conditional

硬维度（`gate.hard_block_dimensions`，硬拦截）：

| 维度 | 来源 |
|---|---|
| `traceability` | `release-evidence.yaml` 缺失/非法/哈希不符（`manifest_missing` / `manifest_invalid`）。文件存在但未写 `manifest_hash` 时只在内存冻结（`frozen=true`），不改写原文件 |
| `functional` | `quality_gate` 的 `maturity_score` / `maturity_level` / `preparation_coverage` / `oracle_coverage`；以及 `partial_pass_not_allowed`（`thresholds.partial_pass_allowed: false` 时检测到任何 `PARTIAL_PASS`：显式 `run_report` + `<suite>/reports/runs/*/summary.json`） |
| `cross_layer` | `quality_gate` 的 `capability_pack_invalid` / `capability_coverage` / `degraded_assets` / `unhealthy_assets` |
| `stability` | `quality_gate` 的 `inconclusive_rate` / `run_evidence_missing` / `open_handoffs` |
| `external` | `external-acceptance.yaml` 缺失（`external_manifest_missing`）或 `scripts/external_acceptance.py` 校验失败（`external_acceptance`） |
| `evidence_integrity` | `quality_gate` 验证戳缺 `content_hash`（`quality_gate_stamp_missing`）、`review_gate` 缺哈希（`review_gate_hash_missing`）、策略不可信（`policy_untrusted`） |

`quality_gate` 组件本身抛异常时不吞成通过：标 `quality_gate_unavailable` 到 `functional` / `cross_layer` / `stability` 三个维度并记入 `warnings`。

conditional 维度（`gate.conditional_dimensions`）：`business_oracle_signoff`、`non_functional`、`release_engineering`、`defect_acceptance`、`compatibility_resilience_migration`、`uat`。MVP 阶段它们**默认 `pending`**，不会硬拦截；需在 `release-evidence.yaml` 的 `dimensions.<name>` 声明 `{status: pass|passed|signed|approved, evidence: <非空>}` 才记为 `pass`（标量写法视为 `{status: <值>, evidence: "declared"}`）。

策略里声明了 `release-gate` 未支持的硬维度名时，该维度记 `dimension_not_supported` blocker（不静默放行）。

## policy 具有基线分支权威（被测分支改不到）

`resolve_release_policy(repo, base_ref, policy_path)` 的优先级：

1. 显式 `--policy` 文件；
2. `git show <base-ref>:release-policy.yaml`（基线分支版本）——改动分支工作区里对 `release-policy.yaml` 的增删改**不参与判定**；
3. 基线分支没有该文件时，回退到工具仓库默认 `release-policy.yaml`，但标记 `trusted=false` 并告警；此时 `evidence_integrity` 会加 `policy_untrusted` blocker，所以 `observe` 只进 `would_block`，`enforce` 直接拦。

Fail-closed：策略缺失、不可读、YAML 非法、`validate_release_policy` 校验失败、`min_maturity` 不在 `MATURITY_LEVELS`、或 `--base-ref` 指向的 ref 不存在时，输出 `verdict=FAIL`、`passed=false`、`mode=enforce`、blocker `evidence_integrity/policy_invalid`，退出码 `2`。

## 当前局限（MVP）

- conditional 维度的签认通过 `release-evidence.yaml` 的 `dimensions` 声明，没有单独的签认工具/留痕校验；`owner_approval` 双签模板见 `docs/RELEASE_POLICY_GOVERNANCE.md`。
- `waiver` 只回显在 `policy.waiver`，不会自动豁免任何 blocker。
- 外部验收、长稳 soak、双签仍需真实外部证据；`release-gate` 只校验证据格式与门禁规则，不代表已获得外部通过。
- 未集成 CI 流水线配置，目前通过命令行 / 脚本调用。
- 回归：`tests/test_p3_1_release_gate.py`。
