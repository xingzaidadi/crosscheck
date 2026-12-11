'''BPM businessKey 解析(通用、零业务):审批前统一拿 businessKey 的单一入口。

来源按优先级依次回退,任一命中即返回,全部落空返回 None(由调用方记原因,不崩):
  1. response:从主动作响应按路径取(如 data.businessKey)——最干净,提交即带回
  2. db:按单号/marker 查库取最新一条(对齐 isc-scm 的 queryBusinessKeyByPurchaseNo:按单号过滤、id 倒序取 1)
  3. vars:前置步骤已抓进变量表的键(如 db_capture 抓到的 bk)
  4. probe:调用方注入的探测函数(页面/接口兜底,如读待办列表),core 不认具体页面

配置(approve.business_key_from,全部可选,可组合):
  response: data.businessKey
  db: {table, column, where, order_by?}   # where 支持 {{marker}}/{{AUTOTEST_标记值}}/{{任意var}}
  vars: bk
  order: [response, db, vars, probe]       # 缺省即此顺序
'''
from __future__ import annotations

from typing import Any, Callable

from core.sqlsafe import ident
from core.verifier import _dig, _MISSING

DEFAULT_ORDER = ('response', 'db', 'vars', 'probe')


def _empty(v: Any) -> bool:
    return v is None or v is _MISSING or (isinstance(v, str) and not v.strip())


def _render(text: str, marker: str, vars: dict | None) -> str:
    out = text.replace('{{AUTOTEST_标记值}}', marker).replace('{{marker}}', marker)
    for k, v in (vars or {}).items():
        out = out.replace('{{' + str(k) + '}}', str(v))
    return out


def _from_response(path: str | None, action: Any) -> Any:
    if not path or action is None:
        return None
    v = _dig(action.api_body, path)
    return None if _empty(v) else v


def _from_db(q: dict | None, db: Any, marker: str, vars: dict | None) -> Any:
    if not q or db is None:
        return None
    column, table = q['column'], q['table']
    where = _render(q['where'], marker, vars)
    sql = f'SELECT {ident(column, label="column")} AS bk FROM {ident(table, label="table")} WHERE {where}'
    order_by = q.get('order_by')
    if order_by and 'ORDER BY' not in where.upper():
        sql += f' ORDER BY {order_by} LIMIT 1'
    rows = db.query(sql)
    if not rows:
        return None
    v = rows[0]['bk']
    return None if _empty(v) else v


def resolve_business_key(spec: dict | None, action: Any = None, db: Any = None, marker: str = '',
                         vars: dict | None = None,
                         probe: Callable[[], Any] | None = None) -> Any:
    '''按 spec(business_key_from)的优先级回退链解析 businessKey;全部落空返回 None。'''
    spec = spec or {}
    order = spec.get('order') or DEFAULT_ORDER
    for src in order:
        if src == 'response':
            v = _from_response(spec.get('response'), action)
        elif src == 'db':
            v = _from_db(spec.get('db'), db, marker, vars)
        elif src == 'vars':
            name = spec.get('vars')
            v = (vars or {}).get(name) if name else None
            v = None if _empty(v) else v
        elif src == 'probe':
            v = probe() if probe else None
            v = None if _empty(v) else v
        else:
            v = None
        if v is not None:
            return v
    return None
