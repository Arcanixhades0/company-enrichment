"""Per-domain estimates based on operator-supplied rates in USD."""

import os
from decimal import Decimal, InvalidOperation


def rate(key: str, default: str = "0") -> Decimal:
    try:
        value = Decimal(os.getenv(key) or default)
        if value.is_finite() and 0 <= value <= 1_000_000:
            return value
    except InvalidOperation:
        pass
    raise ValueError(f"Invalid USD rate for {key}")


def account(tokens: dict, searches: list[dict]) -> dict:
    prompt = tokens.get("input_tokens", 0)
    completion = tokens.get("output_tokens", 0)
    llm = (
        prompt * rate("INPUT_USD_PER_MILLION")
        + completion * rate("OUTPUT_USD_PER_MILLION")
    ) / 1_000_000
    paid = sum(entry["provider"] == "tavily" for entry in searches)
    known = not paid or bool(os.getenv("TAVILY_USD_PER_SEARCH"))
    search = paid * rate("TAVILY_USD_PER_SEARCH")
    return {
        **tokens,
        "input_tokens": prompt,
        "output_tokens": completion,
        "total_tokens": prompt + completion,
        "api_cost_usd": float(llm),
        "search_requests": len(searches),
        "search_cost_usd": float(search) if known else None,
        "total_cost_usd": float(llm + search) if known else None,
    }
