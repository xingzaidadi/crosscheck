"""统一的 UI 稳定等待预算:让每次"等多久"有名字、可审计、可统一调整。

背景:迁移前 page.wait_for_timeout(<魔法数>) 散落在 13 个模块、几十处,
既无法统一调参,也无法在评审时一眼看出"这 3 秒是在等什么"。
这里给每个已知时长一个语义名;数值保持迁移前的原值,行为不变。

约定:
* 新代码不得直接写 wait_for_timeout(<数字>) 或 time.sleep(<数字>),
  一律走 ``pause(page, WAIT.<名字>)``;
* 需要在数据参数里传入等待时长的(如 wait_ms / poll_seconds),仍按参数使用;
* ``tests/test_wait_discipline.py`` 是护栏:出现新的裸等待会红灯。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class WaitPolicy:
    """按交互语义命名的等待预算(毫秒)。调参只改这里。"""

    micro: int = 150       # 一次微交互(勾选/输入后的即时渲染)
    tick: int = 250        # 点击后一个渲染节拍
    dropdown: int = 400    # 下拉/浮层展开
    settle: int = 500      # 区域稳定(截图/读状态前)
    expand: int = 600      # 联动带出内容
    render: int = 800      # 区块渲染
    animation: int = 900   # 动画/弹层收起
    region: int = 1200     # 较大区域加载
    list: int = 1500       # 列表/详情加载
    page_boot: int = 2000  # 页面首屏
    nav: int = 2500        # 导航/登录跳转
    login: int = 3000      # 登录后首屏
    crawl_boot: int = 3500  # 采集:列表页首屏+异步渲染完成


WAIT = WaitPolicy()


def pause(page: Any, budget_ms: int) -> None:
    """在页面上等待一个命名预算(毫秒)。固定等待的唯一入口。"""
    page.wait_for_timeout(int(budget_ms))
