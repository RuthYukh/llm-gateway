import asyncio
import statistics
from collections.abc import AsyncIterator
from typing import Annotated

import anthropic
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import func, select

from .auth import authenticate
from .errors import GatewayError, error_body
from .models import ApiKey, RequestLog
from .pricing import TokenUsage
from .recorder import UsageRecorder

router = APIRouter()

AuthedKey = Annotated[ApiKey, Depends(authenticate)]


def _sse(event_type: str, data: str) -> str:
    return f"event: {event_type}\ndata: {data}\n\n"


def _upstream_error_response(exc: anthropic.APIStatusError) -> JSONResponse:
    """Return the provider's error unchanged so clients see exactly what they'd see direct."""
    body = exc.body if isinstance(exc.body, dict) else error_body("api_error", exc.message)
    headers = {}
    if retry_after := exc.response.headers.get("retry-after"):
        headers["retry-after"] = retry_after
    return JSONResponse(body, status_code=exc.status_code, headers=headers)


def _error_type(exc: anthropic.APIStatusError) -> str:
    if isinstance(exc.body, dict):
        err = exc.body.get("error")
        if isinstance(err, dict) and isinstance(err.get("type"), str):
            return err["type"]
    return type(exc).__name__


@router.post("/v1/messages")
async def create_message(request: Request, api_key: AuthedKey):
    try:
        body = await request.json()
    except ValueError as exc:
        raise GatewayError(400, "invalid_request_error", "Request body must be JSON") from exc
    if not isinstance(body, dict) or not isinstance(body.get("model"), str):
        raise GatewayError(400, "invalid_request_error", "`model` is required")

    stream = bool(body.pop("stream", False))
    upstream: anthropic.AsyncAnthropic = request.app.state.upstream
    recorder = UsageRecorder(request.app.state.sessionmaker, api_key.id, body["model"], stream)

    # Beta features have parameters that only the SDK's beta endpoint accepts,
    # so requests that opt into a beta go through it.
    betas = [b.strip() for b in request.headers.get("anthropic-beta", "").split(",") if b.strip()]

    try:
        if betas:
            result = await upstream.beta.messages.create(**body, stream=stream, betas=betas)
        else:
            result = await upstream.messages.create(**body, stream=stream)
    except TypeError as exc:
        # The SDK rejects parameters it doesn't know about.
        await recorder.record(status_code=400, error_type="invalid_request_error")
        raise GatewayError(400, "invalid_request_error", str(exc)) from exc
    except anthropic.APIStatusError as exc:
        await recorder.record(status_code=exc.status_code, error_type=_error_type(exc))
        return _upstream_error_response(exc)
    except anthropic.APIConnectionError as exc:
        await recorder.record(status_code=502, error_type="upstream_unreachable")
        raise GatewayError(502, "api_error", "Could not reach the upstream provider") from exc

    if not stream:
        usage = TokenUsage()
        usage.update_from(result.usage)
        await recorder.record(
            status_code=200, usage=usage, model=result.model, stop_reason=result.stop_reason
        )
        return JSONResponse(result.to_dict(mode="json"))

    return StreamingResponse(
        _relay_stream(result, recorder),
        media_type="text/event-stream",
        headers={"cache-control": "no-cache", "x-accel-buffering": "no"},
    )


async def _relay_stream(upstream_stream, recorder: UsageRecorder) -> AsyncIterator[str]:
    """Forward each upstream SSE event as soon as it arrives, tracking usage on the way."""
    usage = TokenUsage()
    model = recorder.model
    stop_reason = None
    ttft_ms = None
    status_code = 200
    error_type = None
    try:
        async for event in upstream_stream:
            if ttft_ms is None:
                ttft_ms = recorder.elapsed_ms()
            if event.type == "message_start":
                model = event.message.model
                usage.update_from(event.message.usage)
            elif event.type == "message_delta":
                usage.update_from(event.usage)
                stop_reason = event.delta.stop_reason
            yield _sse(event.type, event.to_json(indent=None))
    except anthropic.APIStatusError as exc:
        # The stream already started with a 200, so report the error as an SSE event.
        status_code, error_type = exc.status_code, _error_type(exc)
        body = exc.body if isinstance(exc.body, dict) else error_body(error_type, exc.message)
        yield _sse("error", JSONResponse(body).body.decode())
    except anthropic.APIError as exc:
        status_code, error_type = 502, "upstream_stream_error"
        yield _sse("error", JSONResponse(error_body("api_error", str(exc))).body.decode())
    except (asyncio.CancelledError, GeneratorExit):
        # The client hung up. Still record what was generated (and billed) so far.
        status_code, error_type = 499, "client_disconnected"
        raise
    finally:
        # Record first: if closing the upstream connection fails, the row must still be written.
        await asyncio.shield(
            recorder.record(
                status_code=status_code,
                usage=usage,
                model=model,
                stop_reason=stop_reason,
                error_type=error_type,
                ttft_ms=ttft_ms,
            )
        )
        await upstream_stream.close()


@router.get("/v1/usage")
async def get_usage(request: Request, api_key: AuthedKey):
    """Spend, tokens and latency for the calling key."""
    async with request.app.state.sessionmaker() as session:
        per_model = (
            await session.execute(
                select(
                    RequestLog.model,
                    func.count(),
                    func.sum(RequestLog.input_tokens),
                    func.sum(RequestLog.output_tokens),
                    func.sum(RequestLog.cost_usd),
                )
                .where(RequestLog.api_key_id == api_key.id)
                .group_by(RequestLog.model)
            )
        ).all()
        # Latency percentiles over the most recent successful requests.
        latencies = (
            await session.scalars(
                select(RequestLog.latency_ms)
                .where(RequestLog.api_key_id == api_key.id, RequestLog.status_code == 200)
                .order_by(RequestLog.id.desc())
                .limit(10_000)
            )
        ).all()

    def pct(q: int) -> int | None:
        if len(latencies) < 2:
            return latencies[0] if latencies else None
        return round(statistics.quantiles(latencies, n=100)[q - 1])

    models = [
        {
            "model": model,
            "requests": count,
            "input_tokens": int(inp or 0),
            "output_tokens": int(out or 0),
            "cost_usd": float(cost) if cost is not None else None,
        }
        for model, count, inp, out, cost in per_model
    ]
    return {
        "key": api_key.name,
        "total_requests": sum(m["requests"] for m in models),
        "total_cost_usd": sum(m["cost_usd"] or 0 for m in models),
        "latency_ms": {"p50": pct(50), "p95": pct(95)},
        "by_model": models,
    }
