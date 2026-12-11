# 基线快照

> 记录整改前后的数字,用于判断"是否真的变好"和"下次核对从哪比"。
> 生成命令见文末;数字以本机 Python 3.14 / Windows 11 实测为准。

## 提交

- 分支:`feat/scorecard-contract-ingest-diff-oracle`
- 整改前 HEAD:`ca3fa83af95c7294d25ccaa066b453617ad83553`
- 整改提交:见 `git log --oneline -1`(本文件随整改一起提交)

## 测试规模

| 指标 | 整改前 | 整改后 |
| --- | --- | --- |
| 收集用例(pytest) | ~869 通过 / 少量未收集 | 1051 收集 |
| 测试文件 | 294 | 299 |
| pytest 型文件 | ~181 | 186 |
| 脚本式文件(原先不跑) | 113 | 113(已纳入 `ci_parity` 闸门) |

## 技术债预算

`tests/fixtures/tech_debt_budget.json`:

| 指标 | 整改前 | 预算 | 实测(整改后) |
| --- | --- | --- | --- |
| core 中绕开 observability 的 print | 多处 | 0 | 0 |
| 吞异常的 except 体 | 82 | 0 | 0 |
| 脚本式测试文件 | 113 | 113 | 113 |
| 覆盖率(分支,含 scripts 与 crosscheck_app) | 未测 | ≥ 70% + 模块分线 | 72%(`fail_under=70`);按模块:`adapters/`≥85、`core/`≥80、`db/`≥65、`scripts/`≥25、`crosscheck_app/`≥50,`core/sqlsafe.py`=100、`core/query_mapper.py`≥90 |
| core 顶层 import 具体实现 | 若干 | 0 | 0 |

## 已知限制(不在本轮范围)

- 熔断器已默认开启(重复同类失败达阈值即停并交接);显式传 `breaker_policy=None` 可关闭;
- 外部多系统验收依赖真实环境与证据,不在框架整改内;
- `workspace/plugins/*.py` 必须显式放行(`VTA_ALLOW_WORKSPACE_SCRIPTS=1`)才执行,这是安全约定而非缺陷。

## 复现命令

```bash
python -m pytest tests -q --co          # 收集数
python scripts/gen_module_map.py         # 模块地图
python -m pytest tests/test_tech_debt_budget.py -q   # 债务预算
python scripts/ci_parity.py              # 全量 CI 对齐
```
