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


def test_write_probe_readiness(tmp_path):
    import yaml
    from core.reachability import case_endpoints_from_cases, write_probe_readiness
    cases = [{'case_id': 'C1', 'title': 'GET /x/api/a 查询', 'steps': '', 'expected': ''},
             {'case_id': 'C2', 'title': '调用 /x/api/b', 'steps': '', 'expected': ''},
             {'case_id': 'C3', 'title': '纯散文无接口', 'steps': '', 'expected': ''}]
    eps = case_endpoints_from_cases(cases)
    assert eps['C1'] == ['/x/api/a'] and eps['C3'] == [], eps
    fp = tmp_path / 'r.yaml'
    fp.write_text(yaml.safe_dump({'C2': {'ready': True, 'note': '人工已证'}}), encoding='utf-8')
    res = [{'endpoint': '/x/api/a', 'reachable': True}]
    merged = write_probe_readiness(fp, eps, res, host='h')
    assert merged['C1']['ready'] is True and merged['C1']['probe_host'] == 'h', merged
    assert merged['C2']['ready'] is True, merged
    assert merged['C3']['ready'] is False and merged['C3']['blocked_by'] == ['unprobed'], merged
    assert yaml.safe_load(fp.read_text(encoding='utf-8'))['C1']['ready'] is True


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
