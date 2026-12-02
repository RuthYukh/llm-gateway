import logging
import time

from sqlalchemy.ext.asyncio import async_sessionmaker

from .models import RequestLog
from .pricing import TokenUsage, cost_usd

logger = logging.getLogger(__name__)


class UsageRecorder:
    """Times one proxied request and writes its RequestLog row when it finishes."""

    def __init__(
        self, sessionmaker: async_sessionmaker, api_key_id: int, model: str, streamed: bool
    ):
        self._sessionmaker = sessionmaker
        self.api_key_id = api_key_id
        self.model = model
        self.streamed = streamed
        self._started = time.perf_counter()

    def elapsed_ms(self) -> int:
        return int((time.perf_counter() - self._started) * 1000)

    async def record(
        self,
        *,
        status_code: int,
        usage: TokenUsage | None = None,
        model: str | None = None,
        stop_reason: str | None = None,
        error_type: str | None = None,
        ttft_ms: int | None = None,
    ) -> None:
        model = model or self.model
        usage = usage or TokenUsage()
        row = RequestLog(
            api_key_id=self.api_key_id,
            model=model,
            streamed=self.streamed,
            status_code=status_code,
            stop_reason=stop_reason,
            error_type=error_type,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_creation_input_tokens=usage.cache_creation_input_tokens,
            cache_read_input_tokens=usage.cache_read_input_tokens,
            cost_usd=cost_usd(model, usage),
            latency_ms=self.elapsed_ms(),
            ttft_ms=ttft_ms,
        )
        # Logging must never break the request it describes.
        try:
            async with self._sessionmaker() as session:
                session.add(row)
                await session.commit()
        except Exception:
            logger.exception("Failed to write request log")
