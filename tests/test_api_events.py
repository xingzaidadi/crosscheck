"""P0-2:统一网络证据模型——一条 XHR/fetch = step_id + 请求体 + 响应体。

要求:
- ui_test 与 agent_test 共用同一个采集器(此处测采集器本身);
- 原始 body 落盘,列表只带摘要与 body_path;
- 不因响应体过大/非 JSON/取 body 失败而丢事件。
"""
import json

from core.api_events import ApiEventCollector


class FakeRequest:
    def __init__(self, *, method="POST", url="https://x.test/api/x",
                 resource_type="xhr", post_data=None):
        self.method = method
        self.url = url
        self.resource_type = resource_type
        self.post_data = post_data


class FakeResponse:
    def __init__(self, *, request=None, status=200, headers=None, body=b"", body_error=None):
        self.request = request or FakeRequest()
        self.url = self.request.url
        self.status = status
        self.headers = headers or {"content-type": "application/json; charset=utf-8"}
        self._body = body
        self._body_error = body_error

    def body(self):
        if self._body_error:
            raise self._body_error
        return self._body

    def json(self):
        return json.loads(self._body.decode("utf-8"))


def test_event_carries_step_request_and_response(tmp_path):
    collector = ApiEventCollector()
    collector.begin_step("step-3", {"action": "click", "text": "提交"})
    payload = {"data": {"status": "PENDING_APPROVAL", "note": "x" * 2000}}
    collector.record(FakeResponse(
        request=FakeRequest(post_data='{"id": 42}'),
        body=json.dumps(payload, ensure_ascii=False).encode("utf-8")))

    event = collector.events[0]
    assert event["step_id"] == "step-3"
    assert event["step"] == {"action": "click", "text": "提交"}
    assert event["method"] == "POST"
    assert event["request_body_text"] == '{"id": 42}'
    assert event["request_body_json"] == {"id": 42}
    assert event["body"] == payload  # 内存中保留完整响应体,供断言使用

    written = collector.flush(tmp_path)
    assert written["count"] == 1
    rows = json.loads((tmp_path / "api-events.json").read_text(encoding="utf-8"))
    row = rows["events"][0]
    assert row["step_id"] == "step-3"
    assert row["status"] == 200
    assert row["body_path"].endswith("-response.json")
    raw = json.loads((tmp_path / row["body_path"]).read_text(encoding="utf-8"))
    assert raw == payload  # 落盘原文,未被 500 字摘要截断
    assert row["request_body_path"]


def test_non_xhr_and_body_failures_do_not_drop_events(tmp_path):
    collector = ApiEventCollector()
    collector.begin_step("page-load")
    collector.record(FakeResponse(request=FakeRequest(resource_type="document")))
    assert collector.events == []

    collector.record(FakeResponse(body=b"<html>", headers={"content-type": "text/html"},
                                  body_error=RuntimeError("target closed")))
    assert len(collector.events) == 1
    event = collector.events[0]
    assert event["body_text"] == "" and event["body"] is None
    assert event["body_error"]

    collector.flush(tmp_path)
    rows = json.loads((tmp_path / "api-events.json").read_text(encoding="utf-8"))
    assert rows["count"] == 1
    assert rows["events"][0]["body_path"] == ""  # 没有 body 就不写空文件


def test_summary_redacts_secrets_but_raw_body_keeps_evidence(tmp_path):
    collector = ApiEventCollector()
    collector.begin_step("step-1")
    collector.record(FakeResponse(body=json.dumps(
        {"token": "secret-value", "value": "ok"}).encode("utf-8")))
    collector.flush(tmp_path)

    rows = json.loads((tmp_path / "api-events.json").read_text(encoding="utf-8"))
    assert rows["events"][0]["body_summary"]["token"] == "[redacted]"
    assert rows["events"][0]["body_summary"]["value"] == "ok"
    raw = json.loads((tmp_path / rows["events"][0]["body_path"]).read_text(encoding="utf-8"))
    assert raw["token"] == "secret-value"


def test_next_step_can_be_set_and_former_events_keep_their_step():
    collector = ApiEventCollector()
    collector.begin_step("step-1")
    collector.record(FakeResponse())
    collector.begin_step("step-2")
    collector.record(FakeResponse())
    assert [item["step_id"] for item in collector.events] == ["step-1", "step-2"]
