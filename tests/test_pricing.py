from decimal import Decimal

from gateway.pricing import TokenUsage, cost_usd


def test_basic_input_and_output_cost():
    # Opus 5.5: $4 in / $20 out per 1M tokens.
    usage = TokenUsage(input_tokens=1_000_000, output_tokens=500_000)
    assert cost_usd("claude-opus-5-5", usage) == Decimal("14")


def test_cache_reads_use_model_specific_price():
    usage = TokenUsage(cache_read_input_tokens=1_000_000)
    assert cost_usd("claude-opus-5-5", usage) == Decimal("0.20")


def test_cache_reads_default_to_tenth_of_input():
    usage = TokenUsage(cache_read_input_tokens=1_000_000)
    assert cost_usd("claude-opus-4-8", usage) == Decimal("0.5")


def test_cache_writes_cost_more_than_input():
    usage = TokenUsage(cache_creation_input_tokens=1_000_000)
    assert cost_usd("claude-sonnet-5-5", usage) == Decimal("2.5")


def test_long_prompt_tier():
    short = TokenUsage(input_tokens=100_000, output_tokens=1_000_000)
    long = TokenUsage(input_tokens=100_001, output_tokens=1_000_000)
    assert cost_usd("claude-haiku-5-5", short) == Decimal("0.51")
    assert cost_usd("claude-haiku-5-5", long) > Decimal("2.5")


def test_unknown_model_has_no_cost():
    assert cost_usd("some-future-model", TokenUsage(input_tokens=10)) is None


def test_streaming_usage_merge_keeps_input_from_start():
    class Start:
        input_tokens, output_tokens = 120, 1
        cache_creation_input_tokens = cache_read_input_tokens = None

    class Delta:
        input_tokens = None
        output_tokens = 300
        cache_creation_input_tokens = cache_read_input_tokens = None

    usage = TokenUsage()
    usage.update_from(Start())
    usage.update_from(Delta())
    assert (usage.input_tokens, usage.output_tokens) == (120, 300)
