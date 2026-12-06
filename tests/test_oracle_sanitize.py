"""oracle 候选净化 core.oracle_autogen.sanitize_candidates 验证(纯函数、离线、零业务)。

跑:python tests/test_oracle_sanitize.py
"""
from __future__ import annotations

import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.oracle_autogen import sanitize_candidates  # noqa: E402


def _c(layer, subject, op, expected=None):
    return {'layer': layer, 'subject': subject, 'operator': op, 'expected': expected}


def main():
    print('oracle 候选净化验证:\n')
    good = _c('api', 'data.requestStatus', 'equals', 'DRAFT')
    cands = [
        good,
        _c('ui', '中文描述字段', 'exists'),
        _c('ui', 'form.a.value', 'equals', '${currentUser}'),
        _c('api', 'response.code', 'not_equals'),
        dict(good),
        _c('api', 'data.requestStatus', 'not_equals', 'DRAFT'),
        _c('api', 'data.id', 'exists'),
    ]
    kept, dropped = sanitize_candidates(cands)
    assert [(c['subject'], c['operator']) for c in kept] == [
        ('data.requestStatus', 'equals'), ('data.id', 'exists')], kept
    assert dropped == {'subject非标识符': 1, '含模板变量': 1, '期望值为空': 1,
                       '重复': 1, '自相矛盾': 1}, dropped
    print('    ✓ 非标识符/模板变量/空期望/重复/自相矛盾 五类噪声被剔除,丢弃原因可审计')
    print('    ✓ 合法 equals 与无需期望值的 exists 保留')

    kept2, dropped2 = sanitize_candidates([])
    assert kept2 == [] and dropped2 == {}
    print('    ✓ 空输入 → 空输出')
    print('\n全部通过 ✅')


if __name__ == '__main__':
    main()
