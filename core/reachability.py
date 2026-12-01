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
