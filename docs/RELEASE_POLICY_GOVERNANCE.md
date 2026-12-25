# 发布策略治理规范（Release Policy Governance）

> 适用文件：仓库根目录 `release-policy.yaml`（`version: 1`）
> 相关实现：`core/release_policy.py`、`scripts/quality_gate.py`、`scripts/external_acceptance.py`、`scripts/validate_case_freeze.py`
> 目标：明确 policy owner、双签规则、策略变更流程与 override / waiver 治理，确保策略不可被被测分支篡改、所有例外可追溯。

## 1. 角色与责任

| 角色 | 标识 | 责任 |
| --- | --- | --- |
| policy owner / `policy_owner`（策略所有者） | `test_architecture_owner`（测试架构负责人） | 维护 `release-policy.yaml` 的内容与版本；发起策略变更；主持 waiver 评审；对策略口径的完整性与一致性负责 |
| 共同签署人 | `release_manager`（发布经理） | 与测试架构负责人共同签署策略变更与 waiver；确认发布窗口与版本约束；对发布放行负责 |
| 平台 / 后端 | platform / backend | 负责执行校验脚本、采集与归档证据、维护审计记录；不得代替人类签署人批准策略或 waiver |
| AI 助手 | `advisory_only` | 只提供建议与证据整理，不批准、不签署、不给自己发证；不得作为审批人 |

### 1.1 AI 角色边界（advisory_only）

依据 `release-policy.yaml` 中的 `owner_approval.ai_role: advisory_only`：

- AI 只出建议，只做证据汇总、风险提示与一致性检查；
- AI 不批准任何策略变更，也不批准任何 override / waiver；
- AI 不给自己或他人发证，不得充当签名人；
- **AI 不得作为审批人**：所有 `signed_off` / `signers` 记录中的 `name` 必须是人类负责人，不得填写 AI 或自动化代理名称。

### 1.2 双签要求（owner_approval.required_signers）

- `owner_approval.required_signers` 固定为 `[test_architecture_owner, release_manager]`；
- 任何策略变更、override 与 waiver 均须上述两个角色**双签**（两个角色各签一次，缺一不可）；
- 策略归属见 `owner_approval.policy_home: baseline-branch`：策略文件放在独立仓或独立**基线分支**，被测分支不可修改策略。

## 2. 责任人名单

> 下表由平台 / 测试架构在双签时填写，当前留空占位，禁止编造真实姓名。

| 角色 | 职责 | 当前负责人（待填） | 备份（待填） |
| --- | --- | --- | --- |
| 测试架构负责人（policy owner，`test_architecture_owner`） | 维护策略、主持评审、签署变更与 waiver |  |  |
| 发布经理（共同签署人，`release_manager`） | 共同签署、确认发布窗口与版本 |  |  |
| 平台 / 后端执行人 | 执行脚本、采集证据、维护 append-only 审计记录 |  |  |

填表规则：双签时由测试架构负责人与发布经理分别填写本人及备份人姓名；`signed_off` / `signers` 中的 `name` 与 `signed_at` 必须与表中负责人一致；AI 不得填入此表。

## 3. 策略变更流程

1. **提出**：由 policy owner（测试架构负责人）或任何成员提出变更请求，说明变更点、影响的阈值或维度、回滚方式。
2. **评审**：评审变更是否符合规划口径与既有证据；平台 / 后端核对 `validate_release_policy` 及相关校验脚本通过。
3. **双签**：`test_architecture_owner` 与 `release_manager` 双签，按 `docs/release-policy-signoff.template.yaml` 留痕：填写 `policy_sha256`（`release-policy.yaml` 的 sha256）、`name`、`signed_at`，并将 `status` 置为 `APPROVED`。
4. **合入**：变更只允许合入**基线分支**（`owner_approval.policy_home: baseline-branch`，独立仓或基线分支）。**被测分支不可修改 policy**；被测分支若改动 `release-policy.yaml`，该改动无效并按违规处理。

## 4. override / waiver 流程

### 4.1 何时使用

- 仅当 `conditional_dimensions`（条件维度）中的维度失败，且具备**明确到期版本**时，才允许申请 waiver；
- `hard_block_dimensions`（硬阻断维度）不允许 waiver，也不允许 override；
- 不满足上述条件时不得走 override，必须修复后重新验证。

### 4.2 必填字段（waiver.requires）

`release-policy.yaml` 中 `waiver.requires` 为 `[owner, reason, expires_version]`，三者必填：

- `owner`：waiver 责任人（人类负责人，不得为 AI）；
- `reason`：豁免理由与风险说明；
- `expires_version`：明确到期版本，到期自动失效。

### 4.3 生命周期与审批

- 最长生命周期：**1 个发布周期**（`waiver.max_lifetime: 1_release_cycle`），到期或跨发布版本必须重新申请；
- 审批：需**测试架构负责人 + 发布经理双签**；
- **AI 不得作为审批人**；AI 仅以 `advisory_only` 身份提供建议，不得签署。

### 4.4 审计（append-only）

- `waiver.audit: append_only`：审计只追加新记录，不改写既有记录（append-only）；
- 不得改写原始判定字段（如 `passed`、`blockers`、`would_block`、`dimensions`）；
- 必须保留 `quality_gate._verification_stamp` 原值（含 `reviewed_by`、`verified_via`、`mode`、`passed`、`at`、`content_hash`）；override 结果以追加记录表达，禁止覆盖原始 stamp；
- waiver 记录与审计记录一并归档，可追溯提出时间、签名人与到期版本。

## 5. 记录模板

### 5.1 waiver 记录（YAML 片段，append-only 追加）

```yaml
waiver:
  waiver_id: "WV-YYYYMMDD-001"
  owner: ""                 # 必填（waiver.requires）：waiver 责任人（人类）
  reason: ""                # 必填（waiver.requires）：豁免理由与风险
  expires_version: ""       # 必填（waiver.requires）：到期版本
  scope: conditional        # 仅允许 conditional_dimensions
  failed_dimensions: []     # 触发豁免的条件维度
  created_at: ""
  signers:
    - {role: test_architecture_owner, name: "", signed_at: ""}
    - {role: release_manager, name: "", signed_at: ""}
  original_verification_stamp:
    # 原样保留 quality_gate._verification_stamp 的完整内容，不得改写
```

该片段必填字段与 `release-policy.yaml` 的 `waiver.requires`（`owner`、`reason`、`expires_version`）保持一致。

### 5.1.1 机器可读文件与自动生效

`release-gate` 读取的是 suite 目录下的 `release-waivers.yaml`（可用 `--waivers` 指定），结构与上节模板一一对应：

```yaml
current_version: "2026.12"        # 当前发布版本；--current-version 优先
waivers:                          # append-only：只追加新记录，不改写旧记录
  - waiver_id: "WV-YYYYMMDD-001"
    owner: ""
    reason: ""
    expires_version: ""
    granted_version: ""           # 可选；跨发布版本必须重新申请
    scope: conditional
    failed_dimensions: []
    created_at: ""
    original_verification_stamp: {}
    signers:
      - {role: test_architecture_owner, name: "", signed_at: ""}
      - {role: release_manager, name: "", signed_at: ""}
```

- 仅 `conditional_dimensions` 可被 waiver，硬维度绝不生效；
- `owner` / `reason` / `expires_version` 任一缺失、双签不齐、签署人为 AI、`current_version >= expires_version` 到期、`granted_version` 与当前版本不一致，整条 waiver 记为 rejected 不生效；
- 生效只体现在报告追加的 `waived` 注解、`waived_dimensions` 与审计记录里；`original_verification_stamp` 与报告的 `quality_gate._verification_stamp` 原值不得改写；
- 每次 `release-gate` 运行向 `release_gate_audit.jsonl` 追加一条哈希链审计记录（`seq` + `prev_hash` + `entry_hash`），`--verify-audit` 可校验链条完整性；审计文件只追加不改写，与 waiver 记录一并归档。

### 5.2 签名表

| 角色 | 姓名 | 签署时间 | 备注 |
| --- | --- | --- | --- |
| 测试架构负责人（test_architecture_owner） |  |  |  |
| 发布经理（release_manager） |  |  |  |

## 6. 评审与复核节奏

- **每发布周期复核一次**：复核全部 waiver、override 记录与负责人名单，过期记录立即关闭；
- **observe 阶段（2–4 周）**：按 `gate.mode: observe` 采集误报清单（`would_block` 与实际阻断对照），逐项闭环；
- **enforce 切换条件**：满足以下条件后，由测试架构负责人 + 发布经理双签将 `gate.mode` 切换为 `enforce`：
  1. observe 阶段满 2–4 周；
  2. 误报清单已闭环，无未处理的误报项；
  3. 硬阻断维度与阈值口径与 `release-policy.yaml` 对齐，且 `validate_release_policy` 校验通过。
