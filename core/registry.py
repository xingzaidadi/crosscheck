"""通用插件注册表(零业务):把框架的可插拔实现收口到**一处**,一处注册、一处查找。

过去四类扩展点各写各的分发,风格不一(字典 / if-elif / 写死 import / 外部数据):
  case_reader  用例读取器(按文件扩展名分发)        —— 换用例格式不改 core
  login_mode   登录模式(manual / credential / …)     —— 换鉴权方式不改 core
  adapter      操作·感知适配器(api / ui / …)          —— 换驱动方式不改 core(兑现 Adapter ABC 开闭承诺)
  ui_kit       UI 套件选择器预设(数据态)             —— 换前端框架不改 core
  evidence_reader  onboard 证据读取器(见 core/onboard_plugins)  —— 加证据来源不改 run_onboard
  gap_drafter      onboard 缺口草稿生成器(只起草、不闭合)       —— 加起草能力不改 run_onboard
  gap_rule         缺口判定规则:证据类型→凭什么算闭合(见 core/gap_rules) —— 加证据类型不改 framework

现在统一成 kind→key→impl 的三层表:core 启动时登记内置实现;workspace/plugins/*.py
在首次查找时被执行,可追加实现而**不碰框架码**(接入新业务零改框架码);
每个文件登记了什么、是否加载失败,由 workspace_plugin_files() 给出。
各 kind 的 key 语义与 impl 形态由调用方约定(函数 / 工厂 / 数据皆可),registry 只管登记与查找。
"""
from __future__ import annotations

import importlib.util
import threading
from typing import Any

from core.security import workspace_scripts_allowed

_REG: dict[str, dict[str, Any]] = {}
_WS_LOADED = False
_WS_FILES: list[dict] = []
# 注册表会被并发执行(run_pool / 多线程采集)读写;RLock 保证 register/get/惰性加载互斥,
# 且插件在加载期间回调 register 也能重入。_LOADING 是线程本地重入标记:插件在模块体内
# 查询注册表时不能再次触发加载(否则会死循环)。
_LOCK = threading.RLock()
_LOADING = threading.local()


def register(kind: str, key: str, impl: Any = None):
    """登记实现。两种用法:
      register("adapter", "api", factory)        直接登记
      @register("case_reader", ".md")            当装饰器(被装饰对象即 impl)
    """
    def _put(obj):
        with _LOCK:
            _REG.setdefault(kind, {})[key] = obj
        return obj
    return _put if impl is None else _put(impl)


def _load_workspace_plugins() -> None:
    """惰性执行 workspace/plugins/*.py(仅一次):让 workspace 用 registry.register 追加实现,
    无需改动 core。workspace 脚本默认不执行,需 ``VTA_ALLOW_WORKSPACE_SCRIPTS=1`` 显式放行;
    无 plugins 目录、未放行或个别文件加载失败都不致命(框架照常用内置实现),并逐项记账。

    并发语义:整个加载在 RLock 内完成,其他线程要么等它结束,要么看到已完成;
    插件在模块体内查询注册表时命中线程本地重入标记,直接返回已登记部分。
    """
    global _WS_LOADED
    if _WS_LOADED:
        return
    if getattr(_LOADING, "active", False):
        return
    with _LOCK:
        if _WS_LOADED:
            return
        _LOADING.active = True
        try:
            try:
                from core.workspace import workspace_root
                pdir = workspace_root() / "plugins"
                if not pdir.is_dir():
                    return
                allowed = workspace_scripts_allowed()
                for f in sorted(pdir.glob("*.py")):
                    if f.name.startswith("_"):
                        continue
                    if not allowed:
                        _WS_FILES.append({
                            "file": f.name,
                            "skipped": True,
                            "reason": "workspace scripts disabled; set VTA_ALLOW_WORKSPACE_SCRIPTS=1 to trust them",
                        })
                        continue
                    before = {kind: dict(impls) for kind, impls in _REG.items()}
                    row: dict = {"file": f.name}
                    try:
                        spec = importlib.util.spec_from_file_location(f"ws_plugin_{f.stem}", f)
                        if spec and spec.loader:
                            mod = importlib.util.module_from_spec(spec)
                            spec.loader.exec_module(mod)  # 执行即注册(模块体内调 registry.register)
                    except Exception as exc:  # noqa: BLE001  单个插件坏了不连累其余,但记账
                        row["error"] = f"{type(exc).__name__}: {exc}"
                    # 出错前已登记的照样生效,一并列出;覆盖内置同名 key 也算
                    row["registered"] = sorted(
                        f"{kind}:{key}" for kind, impls in _REG.items() for key, impl in impls.items()
                        if before.get(kind, {}).get(key) is not impl)
                    _WS_FILES.append(row)
            except Exception as exc:  # noqa: BLE001
                from core.observability import observe_swallowed
                observe_swallowed("registry.load_workspace_plugins", exc)
        finally:
            _LOADING.active = False
            _WS_LOADED = True


def get(kind: str, key: str, default: Any = None) -> Any:
    """查实现;无则返回 default(适合有兜底的 kind,如 reader 回退 xlsx)。"""
    _load_workspace_plugins()
    with _LOCK:
        return _REG.get(kind, {}).get(key, default)


def resolve(kind: str, key: str) -> Any:
    """查实现;无则抛错并列出已注册 key(适合无兜底的 kind,如 adapter / login_mode)。"""
    _load_workspace_plugins()
    with _LOCK:
        impl = _REG.get(kind, {}).get(key)
        if impl is None:
            raise KeyError(f"未注册的 {kind}:{key!r}(已注册:{sorted(_REG.get(kind, {}))})")
        return impl


def keys(kind: str) -> list[str]:
    """某 kind 下已注册的 key(可发现性:一处看全某类插件)。"""
    _load_workspace_plugins()
    with _LOCK:
        return sorted(_REG.get(kind, {}))


def workspace_plugin_files() -> list[dict]:
    """workspace/plugins 下每个文件的加载结果:[{file, registered:[kind:key], error?, skipped?}]。
    语法错误等加载失败不致命,但会在这里留痕,供 onboard_plugins.json 排查。"""
    _load_workspace_plugins()
    with _LOCK:
        return [dict(row) for row in _WS_FILES]


def reset_workspace_plugins_for_tests() -> None:
    """仅测试使用:重置惰性加载状态,便于在进程内切换 workspace / 放行开关。"""
    global _WS_LOADED
    with _LOCK:
        _WS_LOADED = False
        _WS_FILES.clear()
