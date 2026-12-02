"""External provider pricing (USD); compatible-model rates checked 2026-09-18."""

from loguru import logger

_WARNED_UNKNOWN: set[str] = set()

PRICING = {
    "fishaudio_tts": {"unit": "utf8_byte", "price_per_million": 15.00},
    "fishaudio_asr": {"unit": "audio_second", "price_per_hour": 0.36},
    "claude_haiku_4_5_input": {"unit": "token", "price_per_million": 1.00},
    "claude_haiku_4_5_output": {"unit": "token", "price_per_million": 5.00},
    "claude_haiku_4_5_cache_write": {"unit": "token", "price_per_million": 1.25},
    "claude_haiku_4_5_cache_read": {"unit": "token", "price_per_million": 0.10},
    # Groq qwen3-32b (organic gray-zone arbiter), pricing as of 2026-06-11
    "groq_qwen3_32b_input": {"unit": "token", "price_per_million": 0.29},
    "groq_qwen3_32b_output": {"unit": "token", "price_per_million": 0.59},
    # https://inference-docs.cerebras.ai/models/openai-oss
    "cerebras_gpt_oss_120b_input": {"unit": "token", "price_per_million": 0.35},
    "cerebras_gpt_oss_120b_output": {"unit": "token", "price_per_million": 0.75},
    # https://inference-docs.cerebras.ai/models/qwen-3.8-27b
    "cerebras_qwen_3_8_27b_input": {"unit": "token", "price_per_million": 0.99},
    "cerebras_qwen_3_8_27b_output": {"unit": "token", "price_per_million": 1.49},
    # https://console.groq.com/docs/models
    "groq_gpt_oss_20b_input": {"unit": "token", "price_per_million": 0.075},
    "groq_gpt_oss_20b_output": {"unit": "token", "price_per_million": 0.30},
    "groq_gpt_oss_120b_input": {"unit": "token", "price_per_million": 0.15},
    "groq_gpt_oss_120b_output": {"unit": "token", "price_per_million": 0.60},
}


def calc_cost(kind: str, amount: float) -> float:
    """Compute USD cost for `amount` units of resource `kind`."""
    if kind not in PRICING:
        if kind not in _WARNED_UNKNOWN:
            _WARNED_UNKNOWN.add(kind)
            logger.warning(f"No price configured for {kind!r}; reported spend excludes this resource")
        return 0.0
    price = PRICING[kind]
    unit = price["unit"]
    if unit == "utf8_byte":
        return amount * price["price_per_million"] / 1_000_000
    if unit == "audio_second":
        return amount / 3600.0 * price["price_per_hour"]
    if unit == "audio_minute":
        return amount / 60.0 * price["price_per_minute"]
    if unit == "token":
        return amount * price["price_per_million"] / 1_000_000
    return 0.0
