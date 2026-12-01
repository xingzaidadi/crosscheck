# 通用可达性探测 core.reachability 验证(离线、注入假适配器、零网络)
from __future__ import annotations

import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.reachability import probe_endpoints, reachable_set  # noqa: E402


class _Fake:
    def __init__(self, statuses):
        self.statuses = statuses
        self.calls = []

    def setup(self):
        pass

    def teardown(self):
        pass

    def call(self, ep, vars):
        self.calls.append((ep['method'], ep['url']))
        return SimpleNamespace(api_status=self.statuses.get(ep['url']), error=None)


def test_probe():
    fake = _Fake({'/a': 200, '/b': 401, '/c': 200})
    res = probe_endpoints(['/a', '/b', {'method': 'POST', 'url': '/c'}],
                          base_url='x', session_file=None, adapter=fake, auto_refresh=False)
    assert reachable_set(res) == {'/a'}, res
    assert fake.calls == [('GET', '/a'), ('GET', '/b')], fake.calls
    assert res[1]['reachable'] is False and res[1]['http_status'] == 401
    assert res[2]['skipped'] == 'unsafe-method'


if __name__ == '__main__':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    test_probe()
    from core.reachability import readiness_from_probe
    probe_res = [{'endpoint': '/x/api/a', 'reachable': True}, {'endpoint': '/x/api/b', 'reachable': False}]
    rd = readiness_from_probe({'C1': ['/x/api/a'], 'C2': ['/x/api/b'], 'C3': []}, probe_res, host='h')
    assert rd['C1']['ready'] is True and rd['C1']['probe_host'] == 'h', rd
    assert rd['C2']['ready'] is False and rd['C2']['blocked_by'] == ['unprobed'], rd
    assert rd['C3']['ready'] is False, rd
    print('通过: 只读探测/401 判不可达/写方法跳过且不发请求')
    print('通过: readiness_from_probe 仅实测可达才 ready,无证据不臆断')
