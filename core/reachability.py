'''通用接口可达性探测(框架级,零业务)。

按 endpoints 清单,用给定登录态发只读请求,以真实 HTTP 状态判定可达:
  - HTTP<400 即可达(业务层 code 非 0 不影响:说明鉴权已过、接口存在);
  - 401/403 由 ApiAdapter 自动续签后重试一次(refresh_session 缺省时按 session 文件反查
    credential profile 构造,manual 站点不会弹浏览器);
  - 只放行 GET/HEAD/OPTIONS,其余方法标记 skipped,绝不为探测发写请求。
产出可喂 core.readiness.Capabilities.reachable 的接口集合,以及可审计的逐接口证据。
'''
from __future__ import annotations

from typing import Any

_SAFE_METHODS = {'GET', 'HEAD', 'OPTIONS'}


def _norm(endpoint: Any) -> dict:
    if isinstance(endpoint, str):
        return {'method': 'GET', 'url': endpoint}
    return {'method': str(endpoint.get('method') or 'GET').upper(),
            'url': endpoint.get('url') or '/', 'body': endpoint.get('body')}


def probe_endpoints(endpoints: list, *, base_url: str, session_file: str | None,
                    refresh_session=None, auto_refresh: bool = True, adapter=None) -> list[dict]:
    '''逐接口探测,返回 [{endpoint, method, http_status, reachable, error, skipped?}]。

    adapter 可注入(测试用);缺省经 make_adapter('api') 构造并接好 401 自动续签。
    '''
    if refresh_session is None and auto_refresh and session_file:
        from core.session_ensure import build_refresh_session
        refresh_session = build_refresh_session(session_file)
    if adapter is None:
        from core.connectors import make_adapter
        adapter = make_adapter('api', base_url=base_url, session_file=session_file,
                               refresh_session=refresh_session)
    adapter.setup()
    results: list[dict] = []
    try:
        for raw in endpoints:
            ep = _norm(raw)
            row = {'endpoint': ep['url'], 'method': ep['method'], 'http_status': None,
                   'reachable': False, 'error': None}
            if ep['method'] not in _SAFE_METHODS:
                row['skipped'] = 'unsafe-method'
                results.append(row)
                continue
            res = adapter.call(ep, {})
            status = res.api_status
            row['http_status'] = status
            row['reachable'] = bool(status and status < 400)
            row['error'] = res.error
            results.append(row)
    finally:
        adapter.teardown()
    return results


def reachable_set(results: list[dict]) -> set[str]:
    '''探测结果 → 可达接口集合(喂 readiness.Capabilities.reachable)。'''
    return {r['endpoint'] for r in results if r.get('reachable')}


def readiness_from_probe(case_endpoints: dict, results: list[dict], *, host: str = '') -> dict:
    '''用例所需接口 + 实测探测结果 → readiness 行(纯函数、零业务)。

    case_endpoints: {case_id: [接口 path,...]}。只要有一个所需接口实测可达即 ready,
    note 记录命中的接口与探测主机,证据可复核。没有任何接口实测可达 → ready=False,
    blocked_by=['unprobed'](未探测到可达证据,不臆断为可跑;写接口默认不探测,需另行证明)。
    '''
    from core.readiness import norm_endpoint
    ok = {norm_endpoint(e) for e in reachable_set(results)}
    out: dict = {}
    for cid, eps in (case_endpoints or {}).items():
        wanted = {norm_endpoint(e) for e in (eps or []) if e}
        hit = sorted(wanted & ok)
        if hit:
            out[cid] = {'ready': True, 'blocked_by': [], 'probe_host': host,
                        'note': '接口实测可达: %s' % hit}
        else:
            out[cid] = {'ready': False, 'blocked_by': ['unprobed'], 'probe_host': host,
                        'note': '未获得实测可达证据(写接口默认不探测,需另行证明)'}
    return out


def case_endpoints_from_cases(cases: list) -> dict:
    '''用例集合 -> {case_id: [接口 path]}(只从用例散文里抽,纯函数、零业务)。

    兼容 CanonicalCase 对象与 dict 两种载体。'''
    from core.readiness import _endpoints_from_text
    out: dict = {}
    for c in cases or []:
        get = (lambda k: c.get(k, '')) if isinstance(c, dict) else (lambda k: getattr(c, k, ''))
        cid = str(get('case_id') or '')
        if not cid:
            continue
        text = '\n'.join(str(get(k) or '') for k in ('title', 'preconditions', 'steps', 'expected'))
        out[cid] = sorted(_endpoints_from_text(text))
    return out


def write_probe_readiness(path, case_endpoints: dict, results: list[dict], *, host: str = '') -> dict:
    '''探测结果 -> readiness 行并合并落盘。已有 ready=True 的行不降级;新证据只升不降。'''
    import yaml
    from pathlib import Path
    p = Path(path)
    old = (yaml.safe_load(p.read_text(encoding='utf-8')) or {}) if p.exists() else {}
    new = readiness_from_probe(case_endpoints, results, host=host)
    merged = dict(old)
    for cid, row in new.items():
        prev = old.get(cid) or {}
        if prev.get('ready') and not row['ready']:
            continue
        merged[cid] = {**prev, **row}
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump(merged, allow_unicode=True, sort_keys=True), encoding='utf-8')
    return merged
