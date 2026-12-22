# 故障诊断

## 安装与浏览器

- `crosscheck doctor` 报依赖缺失：重新安装 wheel 或执行 `python -m pip install -r requirements.txt`。
- Chromium 缺失：执行 `python -m playwright install chromium`，然后再次运行 `crosscheck doctor`。
- 先运行 `crosscheck demo --workspace <目录>`；本地演示失败时不要接真实系统。

## Windows 路径过长

- 报 `FileNotFoundError` / `OSError [WinError 206] 文件名或扩展名太长`：工作区或证据目录
  总长超过 Windows 传统上限 260。`case-run` / `agent-test` 会在开跑前做路径预算检查，
  越线直接返回 `ENV_ERROR` 并列出最深的那条路径，不会等到写证据时才崩。
- 处理：把 `--workspace`（或 `VTA_WORKSPACE`）指向更短目录，例如 `C:\vta` 或 `%TEMP%\vta`，
  不要放在云盘同步目录、任务产物目录等长前缀下。用例号越长，`reports/agent-tests/<run_id>/evidence`
  下的证据路径也越长。
- 路径接近上限但未越线时只提示不阻断，`summary.json` 里的 `path_budget` 会记录最深的几条路径。

## 门禁判 FAILED 但用例本身看起来都过了

- 整轮 `status == "FAILED"` 且 `summary.quality_gate.status == "FAILED"`：触发了
  `--min-strict-ratio`。按 `quality_gate.message` 把弱断言（`contains` / `exists` 等）
  改成严格算子，或补可判定的验收断言；也可以调低阈值或去掉该参数。
- 整轮 `status` 看起来正常但 `summary.stability.flaky_count > 0`：`--repeat` 多轮
  执行时同一用例跨轮结论不一致，`stability.flaky` 里列出了各轮 verdict 和
  证据子目录 `cases/<case_id>/round-<n>`，按现场判断是偶发还是被测系统不稳定。

## 运行质量分覆盖率里的 "PRD 条目" 行不出现

- 只有 v2 用例声明了 `traceability.requirements` 才会统计并渲染该行；未声明时
  `requirements.total == 0`，Markdown/HTML 都不显示空行。

## 登录失效

- 删除对应 workspace 下 `.auth/<site>.json` 后重新执行登录。
- SSO/MFA/验证码使用 `login.mode: manual`，不得把 Token、密码或 Cookie 粘贴到对话或套件文件。
- 简单账密页报"缺少凭据"时三选一：在 `credentials.yaml` 配 `sites.<site>`；用
  `VTA_CRED_<SITE>__<KEY>` 环境变量注入（不落盘，优先级更高）；或改 `login.mode: manual` 人工登一次。
- 若登录后仍被打回登录页，检查 `liveness_url` 和 `logged_in_selector`。

## 导出文件断言失败

- 报文"下载文件不存在"：确认步骤里有 `download` 动作且真的触发了下载，或给断言显式写 `file`。
- "表头列数不一致"：工作簿末尾的空格式列会被裁掉，先核对表头实际有内容的列数。
- "表头缺少字段"：`columns_contains` 是辅助证据，不单独判绿；要当门禁请写 `columns_equals`
  全列清单或 `columns_count_equals` 列数。
- "数据行数不一致"：`rows_equals` 不含表头行，`row` 指定表头所在行（默认第 1 行）。

## UI 找不到元素

- 优先重新录制 page model，使用标签、角色和可见文本，不固定易变 class。
- 检查页面是否位于 iframe、Shadow DOM 或 Canvas；这些场景需要专用插件或 PoC。
- 发布门禁中 Chromium 不可用会直接失败，不再把 UI 测试跳过当成成功。

## API 或抓包错误

- 检查 `url_pattern` 是否命中过宽或过窄。
- 确认写接口确实由 UI 动作触发；只抓到查询 POST 不能作为写入证据。
- 401/403 先刷新登录态；404 检查环境 base URL 和路由版本。

## 数据库无权限

- 查询使用只读账号；造数和清理使用独立最小权限写账号。
- 内置正式支持 MySQL；其他数据库不得直接套用 MySQL 元数据 SQL。
- DB 不可用时需要 DB 证据的用例必须 BLOCKED/ENV_ERROR，不能降级为 PASS。

## 清理失败

- 立即停止相同写入范围的后续测试。
- 根据 marker 和 cleanup registry 人工核对残留；不要直接清空整表。
- 修复清理配方并确认残留归零后，使用新 run id 重跑。

## 映射或知识未审批

- pending、stale、conflicted 的知识不能进入正式执行计划。
- 修改用例、连接器、身份或业务规则后必须重新计算内容哈希并审批。
- readiness 报告中的缺口没有关闭前，用例只能保持 DRAFT/BLOCKED/INVALID_SPEC。

## 发布失败

- 正式 `crosscheck release` 要求 Git 工作树干净。
- 本地候选验证可以使用 `--allow-dirty`，该包的 manifest 会标记 `dirty_build: true`，不得对外交付。
- 发布产物必须同时交付 ZIP、`.sha256`、`RELEASE_MANIFEST.json` 和对应 Git commit。
