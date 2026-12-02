"""Token prices and cost calculation.

Prices are USD per 1M tokens, Anthropic first-party API rates as of 2026-11.
Verify against https://platform.claude.com/docs/en/about-claude/pricing before relying on them.
"""

from dataclasses import dataclass
from decimal import Decimal

MILLION = Decimal(1_000_000)

# 5-minute prompt-cache writes cost 1.25x the base input price.
CACHE_WRITE_MULTIPLIER = Decimal("1.25")
# Cache reads default to 0.1x input unless a model lists its own price.
DEFAULT_CACHE_READ_MULTIPLIER = Decimal("0.1")


@dataclass(frozen=True)
class Price:
    input: Decimal
    output: Decimal
    cache_read: Decimal | None = None
    # Some models charge more once the prompt passes a size threshold.
    long_context_threshold: int | None = None
    long_input: Decimal | None = None
    long_output: Decimal | None = None


def _p(inp: str, out: str, **kw) -> Price:
    return Price(
        Decimal(inp),
        Decimal(out),
        **{k: Decimal(v) if isinstance(v, str) else v for k, v in kw.items()},
    )


PRICES: dict[str, Price] = {
    "claude-fable-5-2": _p("8", "40", cache_read="0.20"),
    "claude-fable-5-1": _p("10", "50"),
    "claude-fable-5": _p("10", "50"),
    "claude-opus-5-5": _p("4", "20", cache_read="0.20"),
    "claude-opus-5": _p("5", "25"),
    "claude-opus-4-8": _p("5", "25"),
    "claude-opus-4-7": _p("5", "25"),
    "claude-opus-4-6": _p("5", "25"),
    "claude-sonnet-5-5": _p("2", "10", cache_read="0.10"),
    "claude-sonnet-5": _p("2", "10"),
    "claude-sonnet-4-6": _p("3", "15"),
    "claude-haiku-5-5": _p(
        "0.10", "0.50", long_context_threshold=100_000, long_input="0.50", long_output="2.50"
    ),
    "claude-haiku-4-5": _p("1", "5"),
}


@dataclass
class TokenUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0

    def update_from(self, usage: object) -> None:
        """Merge an SDK usage object. Streaming deltas carry cumulative counts,
        so a present value replaces the old one and a missing (None) value is ignored."""
        for field in (
            "input_tokens",
            "output_tokens",
            "cache_creation_input_tokens",
            "cache_read_input_tokens",
        ):
            value = getattr(usage, field, None)
            if value is not None:
                setattr(self, field, value)

    @property
    def prompt_tokens(self) -> int:
        return self.input_tokens + self.cache_creation_input_tokens + self.cache_read_input_tokens


def cost_usd(model: str, usage: TokenUsage) -> Decimal | None:
    """Cost of one request in USD, or None if the model isn't in the price table."""
    price = PRICES.get(model)
    if price is None:
        return None

    input_price, output_price = price.input, price.output
    if price.long_context_threshold and usage.prompt_tokens > price.long_context_threshold:
        input_price = price.long_input or input_price
        output_price = price.long_output or output_price

    cache_read_price = price.cache_read or input_price * DEFAULT_CACHE_READ_MULTIPLIER
    total = (
        usage.input_tokens * input_price
        + usage.output_tokens * output_price
        + usage.cache_creation_input_tokens * input_price * CACHE_WRITE_MULTIPLIER
        + usage.cache_read_input_tokens * cache_read_price
    )
    return total / MILLION
