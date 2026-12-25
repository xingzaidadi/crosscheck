# release-gate-smoke（CI 冒烟夹具）

`examples/release-gate-smoke/suite.yaml` 是 `.github/workflows/tests.yml` 里
`scripts/release_gate.py` 步骤使用的冒烟 suite，**仅用于验证 release-gate 能在 CI 跑通并
写出 append-only 审计链**，不包含任何真实验收证据：

- 没有 `release-evidence.yaml`、没有 `external-acceptance.yaml`、没有运行报告；
- `release-policy.yaml` 以基线分支（`origin/main`）为准，基线尚未合入时回退到工具仓库默认
  策略并标记 `policy_untrusted`；
- 默认 `gate.mode: observe`，门禁判定预期为 `FAIL`（硬维度缺证据），但 observe 只记
  `would_block`、退出码 0，不会阻断 CI；策略合入基线并切 `enforce` 后，同一命令会以退出码
  2 阻断；
- 每次运行向 `release-gate-out/release_gate_audit.jsonl` 追加一条带哈希链的审计记录，
  并由 `--verify-audit` 步骤校验链条完整性。

真实发布放行必须在真实 suite 上提供 release-evidence / external-acceptance 证据，并按
`docs/RELEASE_POLICY_GOVERNANCE.md` 完成双签；本夹具不代表发布可以放行。
