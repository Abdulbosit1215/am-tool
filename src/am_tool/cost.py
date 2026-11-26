"""Estimated USD spend calculator across token types and live agy telemetry."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from am_tool.usage import TokenUsageReport


@dataclass
class ModelCost:
    model: str
    pricing_profile: str
    requests: int
    input_usd: float
    cached_usd: float
    output_usd: float
    reasoning_usd: float
    total_usd: float


@dataclass
class CostReport:
    window: str
    currency: str
    estimated: bool
    input_usd: float
    cached_usd: float
    output_usd: float
    reasoning_usd: float
    total_usd: float
    max_session_usd: float
    by_model: list[ModelCost] = field(default_factory=list)
    live_agy_cost_usd: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def resolve_pricing_profile(model_name: str, pricing_table: dict[str, dict[str, float]]) -> tuple[str, dict[str, float]]:
    low = (model_name or "").lower().strip()
    if low in pricing_table:
        return low, pricing_table[low]
    for key in sorted(pricing_table.keys(), key=len, reverse=True):
        if key == "default":
            continue
        if key.lower() in low:
            return key, pricing_table[key]
    return "default", pricing_table.get("default", {"input": 1.0, "cached_input": 0.25, "output": 5.0, "reasoning": 5.0})


def estimate_token_cost(
    input_tokens: int,
    cached_tokens: int,
    output_tokens: int,
    reasoning_tokens: int,
    rates: dict[str, float],
) -> tuple[float, float, float, float, float]:
    m = 1_000_000.0
    in_usd = (input_tokens / m) * float(rates.get("input", 1.0))
    cache_usd = (cached_tokens / m) * float(rates.get("cached_input", 0.25))
    out_usd = (output_tokens / m) * float(rates.get("output", 5.0))
    reason_usd = (reasoning_tokens / m) * float(rates.get("reasoning", 5.0))
    return (round(in_usd, 6), round(cache_usd, 6), round(out_usd, 6), round(reason_usd, 6), round(in_usd + cache_usd + out_usd + reason_usd, 6))


def calculate_cost_report(usage: TokenUsageReport, pricing_table: dict[str, dict[str, float]]) -> CostReport:
    by_model: list[ModelCost] = []
    sum_in = sum_cache = sum_out = sum_reason = 0.0

    for item in usage.by_model:
        profile, rates = resolve_pricing_profile(item.model, pricing_table)
        c_in, c_cache, c_out, c_reason, c_tot = estimate_token_cost(
            item.input_tokens,
            item.cached_tokens,
            item.output_tokens,
            item.reasoning_tokens,
            rates,
        )
        sum_in += c_in
        sum_cache += c_cache
        sum_out += c_out
        sum_reason += c_reason
        by_model.append(
            ModelCost(
                model=item.model,
                pricing_profile=profile,
                requests=item.requests,
                input_usd=round(c_in, 4),
                cached_usd=round(c_cache, 4),
                output_usd=round(c_out, 4),
                reasoning_usd=round(c_reason, 4),
                total_usd=round(c_tot, 4),
            )
        )
    by_model.sort(key=lambda x: (-x.total_usd, x.model))

    max_session_usd = 0.0
    for sess in usage.sessions:
        _, rates = resolve_pricing_profile(sess.model, pricing_table)
        _, _, _, _, s_tot = estimate_token_cost(
            sess.input_tokens,
            sess.cached_tokens,
            sess.output_tokens,
            sess.reasoning_tokens,
            rates,
        )
        max_session_usd = max(max_session_usd, s_tot)

    live_cost = None
    if usage.live_agy and not usage.live_agy.get("stale"):
        cost_obj = usage.live_agy.get("cost")
        if isinstance(cost_obj, dict) and isinstance(cost_obj.get("total_usd"), (int, float)):
            live_cost = round(float(cost_obj["total_usd"]), 4)

    return CostReport(
        window=usage.window,
        currency="USD",
        estimated=True,
        input_usd=round(sum_in, 4),
        cached_usd=round(sum_cache, 4),
        output_usd=round(sum_out, 4),
        reasoning_usd=round(sum_reason, 4),
        total_usd=round(sum_in + sum_cache + sum_out + sum_reason, 4),
        max_session_usd=round(max_session_usd, 4),
        by_model=by_model,
        live_agy_cost_usd=live_cost,
    )
