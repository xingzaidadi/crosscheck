"""就绪门禁(通用、零业务):机器判定每条用例"能不能自动执行、卡在哪",
取代逐条手工撞墙。核心逻辑是跨源比对——不认识任何业务,只按通用信号判断:

一条用例要动的接口(来自路由或散文里抽的 endpoint),比对两张自发现的能力图:
  - reachable:当前已持有的登录态/角色实际够得到的接口集(rolemap 产出的并集)
  - catalog :系统里存在过的接口集(apimap 产出)
判定:
  - 已有人审路由且可建模  → ready(直接能跑)
  - 需要的接口在 reachable 里 → ready
  - 接口在 catalog 但不在 reachable → blocked_by: role(存在但当前角色够不到:缺角色账号)
  - 接口系统里都没见过      → blocked_by: action-body(从未被触发/录制,缺真实报文)
  - 规则本身未定义(标记)    → blocked_by: rule
  - 以上都判不了            → unknown(交回关键词兜底,不强判)

event/scene/file 等阻塞由后续 eventmap/envmap/fixtures 阶段补充,这里先不臆断。
"""
from __future__ import annotations

from core.observability import observe_swallowed

import re
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any

_PATH = re.compile(r"/[A-Za-z0-9_\-]+(?:/[A-Za-z0-9_\-{}]+)+")


def norm_endpoint(ep: str) -> str:
    """规整成纯 path(去域名、去查询串、去花括号参数),便于跨源比对。"""
    if not ep:
        return ""
    ep = ep.strip()
    ep = re.sub(r"^https?://[^/]+", "", ep)      # 去域名
    ep = ep.split("?", 1)[0].split("#", 1)[0]    # 去 query/fragment
    ep = re.sub(r"\{+[^{}]*\}+", "", ep)        # 去 {param},支持 {{param}} 连环占位
    return ep.rstrip("/")


def _endpoints_from_text(text: str) -> set[str]:
    return {norm_endpoint(m) for m in _PATH.findall(text or "") if "api" in m.lower()}


@dataclass
class CaseReadiness:
    case_id: str
    ready: bool
    blocked_by: list[str] = field(default_factory=list)
    note: str = ""


@dataclass
class Capabilities:
    """自发现产物汇总(都已规整为纯 path 的集合)。"""
    reachable: set[str] = field(default_factory=set)        # 当前角色实际够得到的接口(rolemap 并集)
    catalog: set[str] = field(default_factory=set)          # 系统存在过的接口(apimap)
    verified_cases: set[str] = field(default_factory=set)   # 已有人审可跑规格的 case_id
    rule_undefined: set[str] = field(default_factory=set)   # 规则待确认的 case_id


def case_endpoints(case_id: str, prose: str, route: dict | None) -> set[str]:
    """一条用例要动的接口:优先路由里显式配的(write.endpoint / request / approve / data_prep / _source),
    否则从散文里抽。注:动作类路由(转办/退回/关闭…)主接口放在 write.request,必须一并识别,
    否则明明已路由可跑的用例会被误判成『未识别到接口』。"""
    eps: set[str] = set()
    r = route or {}
    w = r.get("write") or {}
    nodes = [w.get("endpoint"), w.get("request"), w.get("approve")] + list(w.get("data_prep") or [])
    for node in nodes:
        if isinstance(node, dict) and node.get("url"):
            eps.add(norm_endpoint(node["url"]))
    src = ((r.get("_source") or {}) if isinstance(r, dict) else {})
    if src.get("url"):
        eps.add(norm_endpoint(src["url"]))
    if not eps:
        eps = _endpoints_from_text(prose)
    return {e for e in eps if e}


def compute_one(case_id: str, prose: str, route: dict | None, caps: Capabilities) -> CaseReadiness:
    if case_id in caps.rule_undefined:
        return CaseReadiness(case_id, False, ["rule"], "规则未定义,无处可探")
    if case_id in caps.verified_cases:
        return CaseReadiness(case_id, True, [], "已有可跑规格")
    eps = case_endpoints(case_id, prose, route)
    if not eps:
        return CaseReadiness(case_id, False, [], "unknown:未识别到接口,交关键词兜底")
    if eps & caps.reachable:
        return CaseReadiness(case_id, True, [], f"接口可达: {sorted(eps & caps.reachable)[:2]}")
    if eps & caps.catalog:
        return CaseReadiness(case_id, False, ["role"], "接口存在但当前角色够不到(缺角色账号)")
    return CaseReadiness(case_id, False, ["action-body"], "接口从未在流量里出现(缺真实报文/触发)")


def _case_field(c: Any, *names: str) -> str:
    """从用例里取一个文本字段,兼容两种载体:
      - 对象(RawCase):属性 .name/.steps_text/...
      - dict(load_suite 产物):顶层键,或嵌套在 actions/assertions 下的 source_text。
    任一命名命中即返回;都没有则空串。不认任何业务语义。"""
    if isinstance(c, dict):
        for n in names:
            if n in c and isinstance(c[n], str) and c[n]:
                return c[n]
            # dict 用例把散文放在 actions.source_text / assertions.source_text
            for sec in ("actions", "assertions"):
                sub = c.get(sec)
                if isinstance(sub, dict) and n in sub and isinstance(sub[n], str) and sub[n]:
                    return sub[n]
        return ""
    for n in names:
        v = getattr(c, n, "")
        if v:
            return str(v)
    return ""


def _case_prose(c: Any) -> str:
    """拼一条用例的全部可检索散文,兼容对象与 dict 两种载体。"""
    return "\n".join([
        _case_field(c, "name", "title"),
        _case_field(c, "steps_text", "source_text"),      # dict: actions.source_text
        _case_field(c, "expected_text"),                   # dict: assertions.source_text(经 actions 落空后由下一项兜)
        _case_field(c, "assertions_text", "source_text"),  # 冗余兜底:断言散文
        _case_field(c, "preconditions"),
        _case_field(c, "notes"),
    ])


def compute_readiness(cases: list[Any], caps: Capabilities,
                      routes: dict | None = None) -> list[CaseReadiness]:
    """cases: 用例集合,元素可为 RawCase 对象或 load_suite 返回的 dict。
    routes: by_case_id 路由表(可选);逐条算就绪。
    注:dict 用例的接口字面量多在 actions.source_text,必须从该字段抽,
    否则所有 dict 用例会因读空散文被误判 unknown(历史 getattr-on-dict 缺陷)。"""
    by_id = (routes or {}).get("by_case_id") or {}
    out = []
    for c in cases:
        cid = _case_field(c, "case_id") or ""
        prose = _case_prose(c)
        out.append(compute_one(cid, prose, by_id.get(cid), caps))
    return out


def write_readiness(path: str | Path, items: list[CaseReadiness]) -> None:
    import yaml
    data = {it.case_id: {"ready": it.ready, "blocked_by": it.blocked_by, "note": it.note} for it in items}
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=True), encoding="utf-8")


def load_readiness(path: str | Path) -> dict[str, dict]:
    import yaml
    p = Path(path)
    if not p.exists():
        return {}
    return yaml.safe_load(p.read_text(encoding="utf-8")) or {}


def _endpoint_covered(ep: str, contract_eps: set[str]) -> bool:
    """一个用例接口是否被契约覆盖(规整后比对)。

    精确相等;或契约 path 是用例接口的前缀(用例接口把 {param} 填成了字面量,
    如 /svc/api/order/detail/R001 对应契约 /svc/api/order/detail);
    或反向前缀(用例接口更粗)。全部在 norm_endpoint 规整(去域名/query/{param})之上判,
    不认任何业务语义,纯 path 结构匹配。"""
    if not ep:
        return False
    if ep in contract_eps:
        return True
    for c in contract_eps:
        if not c:
            continue
        if ep == c or ep.startswith(c + "/") or c.startswith(ep + "/"):
            return True
    return False


def _note_endpoints(note: str) -> set[str]:
    """从 readiness note 里回捞接口字面量(『接口可达: ['/x/api/y']』形态)。"""
    eps: set[str] = set()
    for m in re.findall(r"'(/[^']+)'", note or ""):
        eps.add(norm_endpoint(m))
    for m in _PATH.findall(note or ""):
        if "api" in m.lower():
            eps.add(norm_endpoint(m))
    return {e for e in eps if e}


def contract_endpoints(contracts: Any) -> set[str]:
    """从契约产物抽出规整后的 path 集合。接受三种载体:
      - Contract 对象(有 .endpoints,元素有 .path)
      - dict(契约 to_dict,endpoints 列表)
      - list[dict](srcmap/落盘 json,元素含 path)
    全部规整为 norm_endpoint,幂等、零业务。"""
    raw: list = []
    if contracts is None:
        return set()
    eps_attr = getattr(contracts, "endpoints", None)
    if eps_attr is not None:
        raw = list(eps_attr)
    elif isinstance(contracts, dict) and "endpoints" in contracts:
        raw = list(contracts.get("endpoints") or [])
    elif isinstance(contracts, list):
        raw = contracts
    out: set[str] = set()
    for ep in raw:
        path = getattr(ep, "path", None)
        if path is None and isinstance(ep, dict):
            path = ep.get("path") or ep.get("url")
        if path:
            out.add(norm_endpoint(str(path)))
    return {e for e in out if e}


_LAYER_SUFFIX = re.compile(r'-(?:ui|api|db|event|mq)$', re.I)


def _spec_case_key(data: dict, path: Path) -> str:
    """规格对应的用例键:canonical_case_key 优先,否则 case_id/文件名去掉分层后缀(如 X-UI -> X)。"""
    if data.get('canonical_case_key'):
        return str(data['canonical_case_key'])
    return _LAYER_SUFFIX.sub('', str(data.get('case_id') or path.stem))


def spec_endpoints(spec_dirs) -> dict[str, set[str]]:
    '''可跑规格目录 -> {case_id: 接口集合}(读 request.url / endpoints,纯读、零业务)。
    与其余规格读取同口径:只认人工核验过的规格,草稿规格里的接口不能当闭合证据。'''
    import yaml
    out: dict[str, set[str]] = {}
    for d in spec_dirs or []:
        p = Path(d)
        if not p.is_dir():
            continue
        for f in sorted(p.glob('*.yaml')):
            try:
                data = yaml.safe_load(f.read_text(encoding='utf-8')) or {}
            except Exception as exc:
                observe_swallowed("readiness.spec_endpoints", exc)
                continue
            if not isinstance(data, dict) or str(data.get('verify_status') or '').lower() not in _VERIFIED:
                continue
            cid = _spec_case_key(data, f)
            eps: set[str] = set()
            req = data.get('request')
            if isinstance(req, dict) and req.get('url'):
                eps.add(norm_endpoint(str(req['url'])))
            for e in data.get('endpoints') or []:
                u = (e.get('url') or e.get('path')) if isinstance(e, dict) else e
                if u:
                    eps.add(norm_endpoint(str(u)))
            eps.discard('')
            if eps:
                out.setdefault(cid, set()).update(eps)
    return out


# 断言键 -> 所属层。只认结构键,不认业务字段。
_ASSERTION_LAYER = {'db': 'db', 'response': 'api', 'roundtrip': 'api', 'idempotent': 'api',
                    'api': 'api', 'ui': 'ui', 'event': 'event', 'mq': 'mq'}
_VERIFIED = {'human_verified', 'approved', 'verified'}
# 执行器认可的 UI 判定键(与 suite_execution 的 ui_oracle 判定同口径)
_UI_ORACLE_KEYS = ('extract', 'visibility_asserts', 'value_asserts', 'field_asserts', 'expect_validation')


def spec_oracle_layers(spec_dirs) -> dict[str, list[str]]:
    '''可跑规格目录 -> {case_id: [有断言的层]}(纯读、零业务)。

    只认人工核验过的规格(verify_status ∈ human_verified/approved/verified),
    且断言键非空才算该层有断言来源;ui 层另认 ui.<extract|visibility_asserts|value_asserts|
    field_asserts|expect_validation>。未核验或空断言不计,避免把草稿当判定依据。'''
    import yaml
    out: dict[str, set[str]] = {}
    for d in spec_dirs or []:
        p = Path(d)
        if not p.is_dir():
            continue
        for f in sorted(p.glob('*.yaml')):
            try:
                data = yaml.safe_load(f.read_text(encoding='utf-8')) or {}
            except Exception as exc:
                observe_swallowed("readiness.spec_oracle_layers", exc)
                continue
            if not isinstance(data, dict) or str(data.get('verify_status') or '').lower() not in _VERIFIED:
                continue
            asr = data.get('assertions') or data.get('engine_assertions') or {}
            layers = {_ASSERTION_LAYER[k] for k, v in asr.items() if k in _ASSERTION_LAYER and v} \
                if isinstance(asr, dict) else set()
            ui = data.get('ui')
            if isinstance(ui, dict) and any(ui.get(k) for k in _UI_ORACLE_KEYS):
                layers.add('ui')
            if layers:
                out.setdefault(_spec_case_key(data, f), set()).update(layers)
    return {cid: sorted(v) for cid, v in out.items()}


def spec_ui_entries(spec_dirs) -> dict[str, str]:
    '''可跑规格目录 -> {case_id: 页面入口 path}(纯读、零业务)。

    只认人工核验过、且 ui.page_url 与 ui.actions/page_model 都齐的规格:有入口没操作不算可绑定。'''
    import yaml
    from urllib.parse import urlparse
    out: dict[str, str] = {}
    for d in spec_dirs or []:
        p = Path(d)
        if not p.is_dir():
            continue
        for f in sorted(p.glob('*.yaml')):
            try:
                data = yaml.safe_load(f.read_text(encoding='utf-8')) or {}
            except Exception as exc:
                observe_swallowed("readiness.spec_ui_entries", exc)
                continue
            if not isinstance(data, dict) or str(data.get('verify_status') or '').lower() not in _VERIFIED:
                continue
            ui = data.get('ui')
            if not isinstance(ui, dict) or not ui.get('page_url') or not (ui.get('actions') or ui.get('page_model')):
                continue
            page = urlparse(str(ui['page_url']))
            out.setdefault(_spec_case_key(data, f), (page.path or '/') + (f'#{page.fragment}' if page.fragment else ''))
    return out


def spec_fixture_cases(spec_dirs, recipes_dir=None) -> dict[str, str]:
    '''可跑规格目录 -> {case_id: 造数来源}(纯读、零业务)。

    只认人工核验过的规格:自带非空 data_prep 记 'data_prep';
    声明 prepare_state 且能在 state_recipes/<feature>.json 解析出步骤记 'state_recipe:<state>'。
    声明了但配方缺失的不算,避免把悬空引用当造数能力。'''
    import yaml
    from core.state_recipe import recipe_steps
    out: dict[str, str] = {}
    for d in spec_dirs or []:
        p = Path(d)
        if not p.is_dir():
            continue
        for f in sorted(p.glob('*.yaml')):
            try:
                data = yaml.safe_load(f.read_text(encoding='utf-8')) or {}
            except Exception as exc:
                observe_swallowed("readiness.spec_fixture_cases", exc)
                continue
            if not isinstance(data, dict) or str(data.get('verify_status') or '').lower() not in _VERIFIED:
                continue
            cid = _spec_case_key(data, f)
            state = str(data.get('prepare_state') or '')
            if data.get('data_prep'):
                out.setdefault(cid, 'data_prep')
            elif state and recipe_steps(str(data.get('feature') or ''), state, recipes_dir=recipes_dir):
                out.setdefault(cid, f'state_recipe:{state}')
    return out


def recipe_states(recipes_dir) -> set[str]:
    '''state_recipes 目录里有非空步骤的状态名(小写),纯读。'''
    import json
    out: set[str] = set()
    p = Path(recipes_dir) if recipes_dir else None
    if not p or not p.is_dir():
        return out
    for f in sorted(p.glob('*.json')):
        try:
            data = json.loads(f.read_text(encoding='utf-8'))
        except Exception as exc:
            observe_swallowed("readiness.recipe_states", exc)
            continue
        states = data.get('states', data) if isinstance(data, dict) else {}
        out |= {str(k).lower() for k, v in (states or {}).items() if isinstance(v, dict) and v.get('steps')}
    return out


def schema_tables(schema_dir) -> dict[str, list[str]]:
    '''schema_map 目录(dbmap 自省产物)-> {表: [列]},多库合并,纯读。'''
    import json
    out: dict[str, list[str]] = {}
    p = Path(schema_dir) if schema_dir else None
    if not p or not p.is_dir():
        return out
    for f in sorted(p.glob('*.json')):
        try:
            data = json.loads(f.read_text(encoding='utf-8'))
        except Exception as exc:
            observe_swallowed("readiness.schema_tables", exc)
            continue
        for table, meta in (data.items() if isinstance(data, dict) else ()):
            cols = (meta or {}).get('columns') if isinstance(meta, dict) else None
            if isinstance(cols, list):
                out.setdefault(str(table), sorted({str(c) for c in cols}))
    return out


_WORD = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')


def prose_tables(prose: str, tables: dict[str, list[str]]) -> list[str]:
    '''散文点名的真实表:先认表名原文;没有则认"只属于一张表"的列名(驼峰转下划线后比对)。
    多表共有的列(如通用版本号)不作证据。纯结构匹配、零业务。'''
    if not prose or not tables:
        return []
    words = set(_WORD.findall(prose))
    named = sorted(t for t in tables if t in words)
    if named:
        return named
    owners: dict[str, set[str]] = {}
    for table, cols in tables.items():
        for col in cols:
            owners.setdefault(col, set()).add(table)
    snake = {re.sub(r'(?<=[a-z0-9])([A-Z])', r'_\1', w).lower() for w in words}
    return sorted({next(iter(owners[w])) for w in snake if len(owners.get(w, ())) == 1})


def sitemap_page_models(sitemap_dir) -> dict[str, list[str]]:
    '''sitemap 目录(站点发现产物)-> {页面入口 path[#路由]: [表头列名 + 表单字段名]},纯读。
    只认与根同主机的页面(登录态失效落到外站登录页的不算),没采到结构的页面不计。'''
    import json
    from urllib.parse import urlparse
    from core.sitemap import same_site_pages
    out: dict[str, set[str]] = {}
    p = Path(sitemap_dir) if sitemap_dir else None
    if not p or not p.is_dir():
        return {}
    for f in sorted(p.glob('*.json')):
        try:
            data = json.loads(f.read_text(encoding='utf-8'))
        except Exception as exc:
            observe_swallowed("readiness.sitemap_page_models", exc)
            continue
        if not isinstance(data, dict):
            continue
        for page in same_site_pages(data):
            st = page.get('structure') or {}
            terms = {str(h).strip() for heads in (st.get('tables') or []) for h in (heads or [])}
            terms |= {str(x.get('label') or '').strip() for x in (st.get('fields') or []) if isinstance(x, dict)}
            terms.discard('')
            if not terms:
                continue
            u = urlparse(str(page.get('url') or ''))
            out.setdefault((u.path or '/') + (f'#{u.fragment}' if u.fragment else ''), set()).update(terms)
    return {k: sorted(v) for k, v in out.items()}


def prose_page(prose: str, models: dict[str, list[str]], min_hits: int = 2) -> tuple[str, list[str]]:
    '''散文点名的唯一页面:只认"只出现在一个页面上"的列名/字段名(至少 2 字),
    某页命中至少 min_hits 个且仅此一页命中才算,返回 (入口, 命中词);否则 ("", [])。
    多页共有的通用词(查询/操作/状态…)不作证据。纯结构匹配、零业务。'''
    if not prose or not models:
        return "", []
    owners: dict[str, set[str]] = {}
    for entry, terms in models.items():
        for t in terms:
            if len(t) >= 2:
                owners.setdefault(t, set()).add(entry)
    hits: dict[str, list[str]] = {}
    for term, pages in owners.items():
        if len(pages) == 1 and term in prose:
            hits.setdefault(next(iter(pages)), []).append(term)
    hits = {e: sorted(ts) for e, ts in hits.items() if len(ts) >= min_hits}
    if len(hits) != 1:
        return "", []
    return next(iter(hits.items()))


_CLAUSE = re.compile(r'(?:^|\s)\d+[.、)]\s*')
_IDENT = re.compile(r'[A-Za-z][A-Za-z_]*')
# 去掉状态名后,条款里只允许剩下这类纯状态描述用词与分隔符
_STATE_FILLER = re.compile(r'分别|准备|构造|单据|处于|状态|存在|一张|一条|的|和|及|[、,，/\s]')


def condition_recipe_states(condition: str, states: set[str]) -> list[str]:
    '''前置条件能否完全由状态配方造出:按编号拆条款,每条款点名的英文标识符须全是已有配方状态,
    且去掉状态名和纯状态描述用词后不剩任何别的诉求(权限/外部系统/多会话等交人工)。
    满足返回用到的状态,否则空列表。纯结构匹配、零业务。'''
    if not condition or not states:
        return []
    used: set[str] = set()
    for clause in (c.strip() for c in _CLAUSE.split(condition) if c.strip()):
        idents = {t.lower() for t in _IDENT.findall(clause)}
        if not idents or idents - states or _STATE_FILLER.sub('', _IDENT.sub('', clause)):
            return []
        used |= idents
    return sorted(used)


def contract_direct_cases(readiness: dict[str, dict], contract_eps: set[str],
                          routes: dict | None = None,
                          spec_eps: dict | None = None) -> set[str]:
    """『零人工路由直出』的 case_id 集合(确定性、纯函数、可复算)。

    定义(诚实口径):一条 **ready** 用例,其需要的接口能被 **已摄取的契约** 覆盖——
    即该用例的 ExecSpec 可从契约直接建出,无需人工撰写路由。这正是 autobuild 维里
    『零人工路由』的分子:不是把 note 里塞个 'contract' 字样凑数,而是拿用例真实接口
    与契约真实接口做结构比对,比中才算。

    用例接口来源(优先级):显式路由(write/_source)> readiness note 回捞的接口字面量。
    两处都拿不到接口(如纯『已有可跑规格』但无接口痕迹的用例)→ 不计入零路由,如实排除。
    """
    if not contract_eps:
        return set()
    by_id = (routes or {}).get("by_case_id") or {}
    out: set[str] = set()
    for cid, row in (readiness or {}).items():
        if not isinstance(row, dict) or not row.get("ready"):
            continue
        eps: set[str] = set()
        route = by_id.get(cid)
        if route:
            eps |= case_endpoints(cid, "", route)
        eps |= _note_endpoints(str(row.get("note", "")))
        eps |= set((spec_eps or {}).get(cid) or ())
        if any(_endpoint_covered(e, contract_eps) for e in eps):
            out.add(cid)
    return out

