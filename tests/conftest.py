from collections.abc import AsyncIterator

import pytest
from anthropic.types import Message, RawMessageStreamEvent
from fastapi.testclient import TestClient
from pydantic import TypeAdapter

from gateway.auth import create_api_key
from gateway.config import Settings
from gateway.main import create_app

_event_adapter = TypeAdapter(RawMessageStreamEvent)


def make_message(
    model="claude-opus-5-5", input_tokens=100, output_tokens=50, text="Hello!"
) -> Message:
    return Message.model_validate(
        {
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": [{"type": "text", "text": text}],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens},
        }
    )


def make_stream_events(model="claude-opus-5-5", input_tokens=100, output_tokens=50):
    raw = [
        {
            "type": "message_start",
            "message": {
                "id": "msg_test",
                "type": "message",
                "role": "assistant",
                "model": model,
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": input_tokens, "output_tokens": 1},
            },
        },
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Hel"}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "lo!"}},
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn", "stop_sequence": None},
            "usage": {"output_tokens": output_tokens},
        },
        {"type": "message_stop"},
    ]
    return [_event_adapter.validate_python(e) for e in raw]


class FakeStream:
    def __init__(self, events, error: Exception | None = None):
        self._events = events
        self._error = error
        self.closed = False

    def __aiter__(self) -> AsyncIterator:
        return self._gen()

    async def _gen(self):
        for event in self._events:
            yield event
        if self._error:
            raise self._error

    async def close(self):
        self.closed = True


class FakeMessages:
    def __init__(self):
        self.calls: list[dict] = []
        self.response = make_message()
        self.stream_events = make_stream_events()
        self.stream_error: Exception | None = None
        self.raise_on_create: Exception | None = None
        self.last_stream: FakeStream | None = None

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.raise_on_create:
            raise self.raise_on_create
        if kwargs.get("stream"):
            self.last_stream = FakeStream(self.stream_events, self.stream_error)
            return self.last_stream
        return self.response


class FakeBeta:
    def __init__(self):
        self.messages = FakeMessages()


class FakeUpstream:
    def __init__(self):
        self.messages = FakeMessages()
        self.beta = FakeBeta()

    async def close(self):
        pass


@pytest.fixture
def app(tmp_path):
    settings = Settings(
        database_url=f"sqlite+aiosqlite:///{tmp_path}/test.db", anthropic_api_key="test"
    )
    return create_app(settings)


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        app.state.upstream = FakeUpstream()
        yield c


@pytest.fixture
def upstream(app, client) -> FakeUpstream:
    return app.state.upstream


@pytest.fixture
def api_key(app, client) -> str:
    return client.portal.call(create_api_key, app.state.sessionmaker, "test-app")


@pytest.fixture
def auth(api_key) -> dict:
    return {"x-api-key": api_key}
