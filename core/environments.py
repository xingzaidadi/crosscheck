"""多环境/多账号(阶段 D):一个 profile = 一个环境,同一套用例逐环境执行。

profile 可在 YAML 里追加两个可选键:

* ``workspace: <路径>`` —— 该环境绑定的 workspace;登录态、报告都落在它自己的
  ``.auth/`` 与 ``reports/`` 下,环境之间互不污染;
* ``account: <别名>`` —— 同一站点多账号并存:登录态文件变成 ``<site>.<account>.json``,
  凭据仍按站点从 ``credentials.yaml`` / ``VTA_CRED_<SITE>__<KEY>`` 读取。

环境切换只换被测 origin(协议+主机),页面路径与查询参数原样保留 ——
同一套用例在不同环境里跑同一条路径,结果才可比。
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from core.profile import Profile, load_profile


@dataclass(frozen=True)
class Environment:
    name: str                     # profile 名,同时是报告子目录名
    profile: Profile
    workspace: Path               # 该环境绑定的 workspace
    base_url: str
    session_file: str             # 该环境(账号)独立的登录态路径
    profile_file: Path            # profile 源文件,供环境 workspace 复制发现

    def to_dict(self) -> dict:
        return {"name": self.name, "base_url": self.base_url,
                "workspace": str(self.workspace), "account": self.profile.account,
                "session_file": self.session_file}


def split_profiles(value: str | None) -> list[str]:
    return [item.strip() for item in str(value or "").split(",") if item.strip()]


def _session_path(profile: Profile, workspace: Path) -> Path:
    suffix = f".{profile.account}" if profile.account else ""
    return workspace / ".auth" / f"{profile.site}{suffix}.json"


def resolve_environments(value: str | None, *, workspace: Path) -> list[Environment]:
    """``--profiles a,b`` → 环境列表;profile 不存在时报出可执行的信息。"""
    envs: list[Environment] = []
    for name in split_profiles(value):
        try:
            profile = load_profile(name)
        except FileNotFoundError as exc:
            raise ValueError(str(exc)) from exc
        env_workspace = (Path(profile.workspace).expanduser().resolve()
                         if profile.workspace else Path(workspace).resolve())
        source = Path(name)
        profile_file = source if source.suffix in (".yaml", ".yml") and source.exists() \
            else (Path(workspace).resolve() / "profiles" / f"{name}.yaml")
        envs.append(Environment(name=name, profile=profile, workspace=env_workspace,
                                base_url=profile.base_url,
                                session_file=str(_session_path(profile, env_workspace)),
                                profile_file=profile_file))
    return envs


def retarget_url(url: str, base_url: str) -> str:
    """把 URL 的 origin 换到环境 base_url,路径/查询/锚点原样保留。"""
    if not url or not base_url:
        return url
    source = urlsplit(url)
    target = urlsplit(base_url)
    if not source.netloc or not target.netloc:
        return url
    return urlunsplit((target.scheme or source.scheme, target.netloc,
                       source.path, source.query, source.fragment))


def retarget_cases(cases: list[dict], base_url: str) -> list[dict]:
    """编译用例里的绝对 URL(页面步骤、case 级 url)统一换到环境 origin。

    返回深拷贝,不改调用方手里的原始用例(报告仍能引用原 URL)。
    """
    if not base_url:
        return cases
    retargeted = copy.deepcopy(cases)
    for case in retargeted:
        for step in case.get("steps") or []:
            if not isinstance(step, dict):
                continue
            for key in ("target", "value"):
                value = step.get(key)
                if isinstance(value, str) and value.startswith(("http://", "https://")):
                    step[key] = retarget_url(value, base_url)
        inputs = (case.get("action") or {}).get("inputs") or {}
        if isinstance(inputs, dict) and isinstance(inputs.get("url"), str):
            inputs["url"] = retarget_url(inputs["url"], base_url)
    return retargeted


def ensure_profile_available(env: Environment, *, main_workspace: Path) -> None:
    """环境 workspace 不等于主 workspace 时,把 profile 文件带进环境里供自动发现。"""
    if env.workspace == Path(main_workspace).resolve():
        return
    target = env.workspace / "profiles" / env.profile_file.name
    if target.exists():
        return
    source = env.profile_file
    if not source.is_file():
        source = Path(main_workspace).resolve() / "profiles" / env.profile_file.name
    if not source.is_file():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
