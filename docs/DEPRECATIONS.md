# 兼容入口与弃用说明

`crosscheck` 现在是唯一推荐入口(见 `pyproject.toml` / `crosscheck_cli.py`)。根目录的
`run_*.py` 仍保留,行为不变,但在 `__main__` 下会发 `DeprecationWarning`。

| 旧入口 | 推荐命令 | 说明 |
| --- | --- | --- |
| `run_onboard.py` | `crosscheck onboard ...` | 参数原样转发 |
| `run_preflight.py` | `crosscheck doctor` | 安装自检 |
| `run_record.py` | `crosscheck record ...` | UI 录制 |
| `run_verify.py` | `crosscheck verify ...` | 证据校验 |
| `run_batch.py` | `crosscheck ui-run --batch ...` | 批量 UI 回归(推荐;支持 `--workers`) |
| `run_suite.py` | `crosscheck suite ...` | 用例套件 |
| `run_crosscheck.py` | `crosscheck run ...` | 全链路 |
| `run_bootstrap.py` | `crosscheck init` + 对应子命令 | 初始化工作区 |
| `run_three_stage.py` | `crosscheck three-stage ...` | 三段式验收 |

## 为什么保留而不是删

- 已有脚本/CI 任务仍在引用,直接删会造成静默中断;
- 兼容入口只做转发,不承载业务逻辑,维护成本低;
- 新实现都在 `crosscheck_app/` 与 `core/`,旧文件不会再次长出逻辑。

## 何时删除

至少一个大版本(或所有引用迁移完成)后再删。删除前把本表对应行标记为"已移除"，
并同步 `docs/README.md` 的入口章节。

## 其他已迁移模块

| 旧位置 | 新位置 | 兼容方式 |
| --- | --- | --- |
| `scripts/ui_test.py` 的执行逻辑 | `core/ui_replay.py` | 旧脚本保留 argparse 并 re-export 历史符号 |
| `scripts/render_ui_report.py` | `core/reporting/ui_report.py` | 旧脚本保留同名 re-export |
| `crosscheck_cli.py` 的解析/分发 | `crosscheck_app/cli.py` | 旧文件 10 行兼容壳 |
