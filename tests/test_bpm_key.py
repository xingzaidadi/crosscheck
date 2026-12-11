import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.bpm_key import resolve_business_key


class _A:
    api_body = {'data': {'bpmBusinessKey': 'BK1'}}


class _Db:
    def __init__(self, rows):
        self.rows = rows
        self.sql = []

    def query(self, sql):
        self.sql.append(sql)
        return self.rows


def main():
    spec = {'response': 'data.bpmBusinessKey',
            'db': {'table': 't', 'column': 'bk', 'where': 'code={{marker}}', 'order_by': 'id DESC'},
            'vars': 'bk'}

    db = _Db([{'bk': 'DB1'}])
    assert resolve_business_key(spec, action=_A(), db=db, marker='M') == 'BK1'
    assert db.sql == [], 'response 命中时不应查库'
    print('    ✓ 响应优先: 取到 bpmBusinessKey=BK1,未查库')

    db = _Db([{'bk': 'DB1'}])
    assert resolve_business_key(spec, action=None, db=db, marker='M') == 'DB1'
    assert 'code=M' in db.sql[0] and 'ORDER BY id DESC LIMIT 1' in db.sql[0], db.sql
    print('    ✓ 无响应回退查库: 按 marker 过滤、id 倒序取最新一条')

    db = _Db([])
    assert resolve_business_key(spec, action=None, db=db, marker='M', vars={'bk': 'V1'}) == 'V1'
    print('    ✓ 库无行回退前置变量 bk=V1')

    assert resolve_business_key({'order': ['probe']}, probe=lambda: 'P1') == 'P1'
    print('    ✓ 探测函数兜底: P1')

    assert resolve_business_key(spec, action=None, db=_Db([{'bk': ''}]), marker='M') is None
    assert resolve_business_key(None) is None
    print('    ✓ 全部落空返回 None(空串视为未取到)')
    print('\n全部通过 ✅')


if __name__ == '__main__':
    main()
