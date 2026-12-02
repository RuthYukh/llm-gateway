import json

import anthropic
import httpx2
from sqlalchemy import select

from gateway.models import RequestLog
from gateway.proxy import _relay_stream
from gateway.recorder import UsageRecorder

BODY = {
    "model": "claude-opus-5-5",
    "max_tokens": 1024,
    "messages": [{"role": "user", "content": "Hi"}],
}


def _logs(client, app) -> list[RequestLog]:
    async def fetch():
        async with app.state.sessionmaker() as s:
            return (await s.scalars(select(RequestLog))).all()

    return client.portal.call(fetch)


def _parse_sse(text: str) -> list[tuple[str, dict]]:
    events = []
    for chunk in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in chunk.splitlines())
        events.append((lines["event"], json.loads(lines["data"])))
    return events


def _status_error(cls, status: int, body: dict, headers=None):
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx2.Response(status, request=request, headers=headers or {}, json=body)
    return cls(body["error"]["message"], response=response, body=body)


# --- auth -------------------------------------------------------------------


def test_rejects_missing_key(client):
    r = client.post("/v1/messages", json=BODY)
    assert r.status_code == 401
    assert r.json()["error"]["type"] == "authentication_error"


def test_rejects_wrong_key(client, api_key):
    r = client.post("/v1/messages", json=BODY, headers={"x-api-key": "gw-nope"})
    assert r.status_code == 401


def test_accepts_bearer_token(client, api_key):
    r = client.post("/v1/messages", json=BODY, headers={"authorization": f"Bearer {api_key}"})
    assert r.status_code == 200


# --- non-streaming ------------------------------------------------------------


def test_proxies_message_and_logs_cost(client, app, auth, upstream):
    r = client.post("/v1/messages", json=BODY, headers=auth)

    assert r.status_code == 200
    assert r.json()["content"][0]["text"] == "Hello!"
    assert upstream.messages.calls[0]["model"] == "claude-opus-5-5"
    assert upstream.messages.calls[0]["stream"] is False

    [log] = _logs(client, app)
    assert (log.input_tokens, log.output_tokens) == (100, 50)
    # 100 * $4/M + 50 * $20/M
    assert float(log.cost_usd) == 0.0014
    assert log.status_code == 200 and log.streamed is False


def test_beta_requests_use_beta_endpoint(client, auth, upstream):
    body = {**BODY, "fallbacks": "default"}
    headers = {**auth, "anthropic-beta": "beta-one, beta-two"}

    r = client.post("/v1/messages", json=body, headers=headers)

    assert r.status_code == 200
    assert upstream.messages.calls == []
    call = upstream.beta.messages.calls[0]
    assert call["betas"] == ["beta-one", "beta-two"]
    assert call["fallbacks"] == "default"


def test_passes_upstream_errors_through(client, app, auth, upstream):
    body = {"type": "error", "error": {"type": "rate_limit_error", "message": "Slow down"}}
    upstream.messages.raise_on_create = _status_error(
        anthropic.RateLimitError, 429, body, headers={"retry-after": "7"}
    )

    r = client.post("/v1/messages", json=BODY, headers=auth)

    assert r.status_code == 429
    assert r.json() == body
    assert r.headers["retry-after"] == "7"
    [log] = _logs(client, app)
    assert log.status_code == 429 and log.error_type == "rate_limit_error"


def test_requires_model(client, auth):
    r = client.post("/v1/messages", json={"messages": []}, headers=auth)
    assert r.status_code == 400


# --- streaming ----------------------------------------------------------------


def test_streams_events_and_logs_usage(client, app, auth, upstream):
    r = client.post("/v1/messages", json={**BODY, "stream": True}, headers=auth)

    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    events = _parse_sse(r.text)
    assert [e for e, _ in events] == [
        "message_start",
        "content_block_start",
        "content_block_delta",
        "content_block_delta",
        "content_block_stop",
        "message_delta",
        "message_stop",
    ]
    text = "".join(d["delta"]["text"] for e, d in events if e == "content_block_delta")
    assert text == "Hello!"
    assert upstream.messages.last_stream.closed

    [log] = _logs(client, app)
    assert log.streamed is True
    assert (log.input_tokens, log.output_tokens) == (100, 50)
    assert log.stop_reason == "end_turn"
    assert log.ttft_ms is not None


def test_mid_stream_error_becomes_sse_error_event(client, app, auth, upstream):
    body = {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}
    upstream.messages.stream_events = upstream.messages.stream_events[:3]
    upstream.messages.stream_error = _status_error(anthropic.InternalServerError, 529, body)

    r = client.post("/v1/messages", json={**BODY, "stream": True}, headers=auth)

    event, data = _parse_sse(r.text)[-1]
    assert event == "error" and data == body
    [log] = _logs(client, app)
    assert log.status_code == 529 and log.error_type == "overloaded_error"
    # Input tokens from message_start are still recorded: they were billed.
    assert log.input_tokens == 100


# --- usage endpoint -------------------------------------------------------------


def test_usage_endpoint_summarises_calling_key(client, auth):
    for _ in range(3):
        client.post("/v1/messages", json=BODY, headers=auth)

    r = client.get("/v1/usage", headers=auth)

    data = r.json()
    assert data["total_requests"] == 3
    assert round(data["total_cost_usd"], 6) == 0.0042
    assert data["latency_ms"]["p50"] is not None
    assert data["by_model"][0]["model"] == "claude-opus-5-5"


def test_client_disconnect_still_records_billed_tokens(client, app, api_key, upstream):
    """A client that hangs up mid-stream still costs money, so it must be logged."""
    from conftest import FakeStream, make_stream_events

    stream = FakeStream(make_stream_events())

    async def consume_one_event_then_hang_up():
        recorder = UsageRecorder(app.state.sessionmaker, 1, "claude-opus-5-5", streamed=True)
        gen = _relay_stream(stream, recorder)
        await gen.__anext__()  # message_start
        await gen.aclose()

    client.portal.call(consume_one_event_then_hang_up)

    [log] = _logs(client, app)
    assert log.status_code == 499 and log.error_type == "client_disconnected"
    assert log.input_tokens == 100
    assert stream.closed
