"""Shared token pricing and quota-window estimation primitives."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable


MODEL_PRICES: dict[str, dict[str, float]] = {
    "gpt-6-astra": {
        "input": 10.0, "cached_input": 1.0, "cache_write": 12.5, "output": 50.0,
        "long_context_threshold": 500_000.0, "long_input_multiplier": 2.0, "long_output_multiplier": 1.5,
    },
    "gpt-6-sol": {
        "input": 2.0, "cached_input": 0.2, "cache_write": 2.5, "output": 10.0,
        "long_context_threshold": 500_000.0, "long_input_multiplier": 2.0, "long_output_multiplier": 1.5,
    },
    "gpt-6-luna": {
        "input": 0.1, "cached_input": 0.01, "cache_write": 0.125, "output": 0.5,
        "long_context_threshold": 500_000.0, "long_input_multiplier": 2.0, "long_output_multiplier": 1.5,
    },
    "gpt-5.6-sol": {
        "input": 4.0, "cached_input": 0.4, "cache_write": 5.0, "output": 20.0,
        "long_context_threshold": 500_000.0, "long_input_multiplier": 2.0, "long_output_multiplier": 1.5,
    },
    "gpt-5.6": {
        "input": 4.0, "cached_input": 0.4, "cache_write": 5.0, "output": 20.0,
        "long_context_threshold": 500_000.0, "long_input_multiplier": 2.0, "long_output_multiplier": 1.5,
    },
    "gpt-5.6-terra": {
        "input": 2.0, "cached_input": 0.2, "cache_write": 2.5, "output": 12.0,
        "long_context_threshold": 500_000.0, "long_input_multiplier": 2.0, "long_output_multiplier": 1.5,
    },
    "gpt-5.6-luna": {
        "input": 0.2, "cached_input": 0.02, "cache_write": 0.25, "output": 1.2,
        "long_context_threshold": 500_000.0, "long_input_multiplier": 2.0, "long_output_multiplier": 1.5,
    },
}

MODEL_PRICES_2026_09_29 = {name: dict(prices) for name, prices in MODEL_PRICES.items()}
MODEL_PRICES_2026_09_29["gpt-6.1-sol"] = {
    "input": 2.0, "cached_input": 0.1, "cache_write": 2.5, "output": 10.0,
    "long_context_threshold": 500_000.0, "long_input_multiplier": 2.0, "long_output_multiplier": 1.5,
}

MODEL_PRICES_2026_10_26 = {name: dict(prices) for name, prices in MODEL_PRICES_2026_09_29.items()}
MODEL_PRICES_2026_10_26["gpt-6.1-terra"] = {
    "input": 1.0, "cached_input": 0.05, "cache_write": 1.25, "output": 5.0,
    "long_context_threshold": 500_000.0, "long_input_multiplier": 2.0, "long_output_multiplier": 1.5,
}

MODEL_PRICES_2026_11_17 = {name: dict(prices) for name, prices in MODEL_PRICES_2026_10_26.items()}
MODEL_PRICES_2026_11_17["gpt-6.2-sol"] = {
    "input": 2.0, "cached_input": 0.1, "cache_write": 2.5, "output": 10.0,
    "long_context_threshold": 500_000.0, "long_input_multiplier": 2.0, "long_output_multiplier": 1.5,
}
MODEL_PRICES_2026_11_17["gpt-6.2-astra"] = {
    "input": 8.0, "cached_input": 0.4, "cache_write": 10.0, "output": 40.0,
    "long_context_threshold": 500_000.0, "long_input_multiplier": 2.0, "long_output_multiplier": 1.5,
}

# Add a new dated entry instead of changing an old table. Historical usage is
# priced with the table that applied at the time of the token record.
PRICE_VERSIONS: tuple[dict[str, Any], ...] = (
    {"version": "2026-09-25-v1", "effective_from": None, "prices": MODEL_PRICES},
    {"version": "2026-09-29-v2", "effective_from": "2026-09-29T00:00:00Z", "prices": MODEL_PRICES_2026_09_29},
    {"version": "2026-10-26-v3", "effective_from": "2026-10-26T00:00:00Z", "prices": MODEL_PRICES_2026_10_26},
    {"version": "2026-11-17-v4", "effective_from": "2026-11-17T18:00:00Z", "prices": MODEL_PRICES_2026_11_17},
    # Business only. Start at the announcement; interpret Dec 31 in US Pacific time.
    {"version": "2026-11-24-business-fast", "effective_from": "2026-11-24T18:43:21.717Z",
     "effective_until": "2027-01-01T08:00:00Z", "business_fast_multiplier": 1.0,
     "prices": MODEL_PRICES_2026_11_17},
)
MIN_CALIBRATION_SPAN_PERCENT = 10.0
# These multipliers track included Codex usage. Purchased credits are accounted
# for separately from observed workspace-credit deltas.
SERVICE_TIER_MULTIPLIERS = {"default": 1.0, "standard": 1.0, "fast": 2.5, "priority": 2.5}
GPT_6_2_SERVICE_TIER_MULTIPLIERS = {
    **SERVICE_TIER_MULTIPLIERS, "fast": 2.0, "priority": 2.0, "ultrafast": 6.0,
}
KNOWN_SERVICE_TIERS = SERVICE_TIER_MULTIPLIERS.keys() | GPT_6_2_SERVICE_TIER_MULTIPLIERS.keys()


def service_tier_multiplier(model: str, service_tier: str) -> float | None:
    if model in ("gpt-6.2-sol", "gpt-6.2-astra"):
        return GPT_6_2_SERVICE_TIER_MULTIPLIERS.get(service_tier)
    return SERVICE_TIER_MULTIPLIERS.get(service_tier)


def price_version_at(timestamp: str | None, *, business: bool = False) -> dict[str, Any]:
    when = _timestamp_seconds(timestamp) if timestamp else None
    selected = PRICE_VERSIONS[0]
    for version in PRICE_VERSIONS[1:]:
        effective = _timestamp_seconds(version["effective_from"])
        if effective is None:
            raise ValueError(f"Invalid price effective_from: {version['version']}")
        if "business_fast_multiplier" in version:
            end = _timestamp_seconds(version["effective_until"])
            if not business or when is None or end is None or when >= end:
                continue
        if when is None or when >= effective:
            selected = version
    return selected

# Reset timestamps can drift slightly between consecutive telemetry samples.
# Three minutes is still far below the five-hour window length, while covering
# the observed 121-second boundary case.
WINDOW_MATCH_TOLERANCE_SECONDS = 180
WINDOW_OVERLAP_RATIO_FOR_DRIFT = 0.95


def reset_times_same_window(
    previous_reset: int | None,
    current_reset: int | None,
    previous_percent: float | None,
    current_percent: float | None,
    window_minutes: int | None,
) -> bool:
    """Treat highly-overlapping reset telemetry as one quota window.

    Small reset jitter is accepted directly. Larger drift is accepted when the
    candidate 5h windows still overlap by at least 95%. Concurrent sessions can
    report slightly stale used_percent values out of order, so a small apparent
    percentage drop is not by itself a new window; a real reset also moves the
    reset timestamp by roughly the full window length.
    """
    if previous_reset is None or current_reset is None:
        return previous_reset == current_reset
    difference = abs(int(current_reset) - int(previous_reset))
    if difference <= WINDOW_MATCH_TOLERANCE_SECONDS:
        return True
    if not window_minutes or previous_percent is None or current_percent is None:
        return False
    duration = int(window_minutes) * 60
    if duration <= 0 or difference >= duration:
        return False
    overlap = duration - difference
    return overlap / duration >= WINDOW_OVERLAP_RATIO_FOR_DRIFT


@dataclass
class Usage:
    input_tokens: int = 0
    cached_input_tokens: int = 0
    cache_write_input_tokens: int = 0
    output_tokens: int = 0
    reasoning_output_tokens: int = 0
    total_tokens: int = 0

    @property
    def uncached_input_tokens(self) -> int:
        return max(0, self.input_tokens - self.cached_input_tokens - self.cache_write_input_tokens)

    def add(self, other: "Usage") -> None:
        for field in self.__dataclass_fields__:
            setattr(self, field, getattr(self, field) + getattr(other, field))

    def minus(self, other: "Usage") -> "Usage":
        return Usage(**{
            field: max(0, getattr(self, field) - getattr(other, field))
            for field in self.__dataclass_fields__
        })


@dataclass
class Cost:
    uncached_input_usd: float = 0.0
    cached_input_usd: float = 0.0
    cache_write_usd: float = 0.0
    output_usd: float = 0.0

    @property
    def total_usd(self) -> float:
        return self.uncached_input_usd + self.cached_input_usd + self.cache_write_usd + self.output_usd

    def add(self, other: "Cost") -> None:
        self.uncached_input_usd += other.uncached_input_usd
        self.cached_input_usd += other.cached_input_usd
        self.cache_write_usd += other.cache_write_usd
        self.output_usd += other.output_usd


@dataclass
class Snapshot:
    timestamp: str
    model: str
    usage: Usage
    cumulative_usage: Usage
    cumulative_cost_usd: float
    used_percent_5h: float | None
    reset_at_5h: int | None
    window_minutes_5h: int | None
    used_percent_7d: float | None
    reset_at_7d: int | None
    window_minutes_7d: int | None


def parse_usage(raw: Any) -> Usage:
    raw = raw if isinstance(raw, dict) else {}
    return Usage(
        input_tokens=int(raw.get("input_tokens") or 0),
        cached_input_tokens=int(raw.get("cached_input_tokens") or 0),
        cache_write_input_tokens=int(raw.get("cache_write_input_tokens") or 0),
        output_tokens=int(raw.get("output_tokens") or 0),
        reasoning_output_tokens=int(raw.get("reasoning_output_tokens") or 0),
        total_tokens=int(raw.get("total_tokens") or 0),
    )


def _window_values(window: dict[str, Any] | None) -> tuple[float | None, int | None, int | None]:
    if not window:
        return None, None, None
    used = window.get("used_percent")
    reset = window.get("resets_at")
    minutes = window.get("window_minutes")
    return (
        float(used) if used is not None else None,
        int(reset) if reset is not None else None,
        int(minutes) if minutes is not None else None,
    )


def normalize_rate_windows(rate_limits: Any) -> tuple[
    tuple[float | None, int | None, int | None],
    tuple[float | None, int | None, int | None],
]:
    if not isinstance(rate_limits, dict):
        return (None, None, None), (None, None, None)
    windows = [
        value for key in ("primary", "secondary")
        if isinstance((value := rate_limits.get(key)), dict) and value.get("window_minutes") is not None
    ]
    five = next((value for value in windows if int(value["window_minutes"]) == 5 * 60), None)
    seven = next((value for value in windows if int(value["window_minutes"]) == 7 * 24 * 60), None)
    return _window_values(five), _window_values(seven)


def cost_usage(
    usage: Usage,
    model: str,
    overrides: dict[str, float | None],
    service_tier: str = "default",
    timestamp: str | None = None,
    *,
    business: bool = False,
) -> Cost:
    required = ("input", "cached_input", "cache_write", "output")
    version = price_version_at(timestamp, business=business)
    price_book = version["prices"]
    if model not in price_book and not all(overrides.get(key) is not None for key in required):
        raise ValueError(f"Model {model} has no built-in price")
    prices = dict(price_book.get(model, price_book["gpt-5.6-sol"]))
    for key, value in overrides.items():
        if value is not None:
            prices[key] = float(value)
    long_context = usage.input_tokens > int(prices["long_context_threshold"])
    tier = str(service_tier).lower()
    tier_multiplier = service_tier_multiplier(model, tier)
    if tier in ("fast", "priority") and "business_fast_multiplier" in version:
        tier_multiplier = version["business_fast_multiplier"]
    if tier_multiplier is None:
        raise ValueError(f"Unknown service tier: {service_tier}")
    input_multiplier = (prices["long_input_multiplier"] if long_context else 1.0) * tier_multiplier
    output_multiplier = (prices["long_output_multiplier"] if long_context else 1.0) * tier_multiplier
    million = 1_000_000.0
    return Cost(
        uncached_input_usd=usage.uncached_input_tokens * prices["input"] * input_multiplier / million,
        cached_input_usd=usage.cached_input_tokens * prices["cached_input"] * input_multiplier / million,
        cache_write_usd=usage.cache_write_input_tokens * prices["cache_write"] * input_multiplier / million,
        output_usd=usage.output_tokens * prices["output"] * output_multiplier / million,
    )


def read_jsonl(path: Path) -> Iterable[dict[str, Any]]:
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                yield value


def _timestamp_seconds(value: str) -> float | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def _segments(
    snapshots: list[Snapshot], percent_field: str, reset_field: str, minutes_field: str,
) -> list[list[Snapshot]]:
    segments: list[list[Snapshot]] = []
    current: list[Snapshot] = []
    previous_percent: float | None = None
    previous_time: float | None = None
    previous_reset: int | None = None
    previous_minutes: int | None = None
    for snapshot in snapshots:
        percent = getattr(snapshot, percent_field)
        if percent is None:
            continue
        now = _timestamp_seconds(snapshot.timestamp)
        minutes = getattr(snapshot, minutes_field)
        reset = getattr(snapshot, reset_field)
        gap_break = bool(
            current and now is not None and previous_time is not None and minutes
            and now - previous_time >= float(minutes) * 60.0
        )
        percent_drop = bool(current and previous_percent is not None and float(percent) < previous_percent)
        reset_break = bool(
            current and not reset_times_same_window(
                previous_reset,
                int(reset) if reset is not None else None,
                previous_percent,
                float(percent),
                int(minutes) if minutes is not None else None,
            )
        )
        duration_break = bool(
            current and minutes is not None and previous_minutes is not None
            and int(minutes) != int(previous_minutes)
        )
        if gap_break or percent_drop or reset_break or duration_break:
            segments.append(current)
            current = []
        current.append(snapshot)
        previous_percent = float(percent)
        previous_time = now
        previous_reset = int(reset) if reset is not None else None
        previous_minutes = int(minutes) if minutes is not None else None
    if current:
        segments.append(current)
    return segments


def estimate_window(
    snapshots: list[Snapshot], percent_field: str, reset_field: str, minutes_field: str,
    known_zero_origin: bool = False,
) -> dict[str, Any]:
    # build_window_rows already groups snapshots into one logical quota window.
    # When that window was observed from a real 0% origin, keep the full tracked
    # span even if reset telemetry jitters enough to split the generic segmenter.
    segments = [snapshots] if known_zero_origin and snapshots else _segments(
        snapshots, percent_field, reset_field, minutes_field
    )
    segment = segments[-1] if segments else []
    latest = segment[-1] if segment else None
    if latest is None:
        return {
            "latest_used_percent": None, "latest_reset_at": None, "window_minutes": None,
            "observed_percent_span": 0.0, "calibration_points": 0,
            "observed_delta_api_equivalent_usd": None, "usd_per_percent": None,
            "estimated_full_window_api_equivalent_usd": None,
            "estimated_remaining_api_equivalent_usd": None,
            "confidence": "unavailable",
        }

    points: list[Snapshot] = []
    previous_percent = None
    for snapshot in segment:
        percent = getattr(snapshot, percent_field)
        if percent is None:
            continue
        if percent != previous_percent:
            points.append(snapshot)
            previous_percent = percent
        elif float(percent) >= 100.0 and points:
            # Once the quota first reaches 100%, later saturated snapshots no
            # longer tell us how much of the additional work belongs to the
            # normal 5h quota. Keep the first reliable 100% observation as the
            # endpoint. Any workspace-credit consumption present on that
            # crossing snapshot has already been removed upstream.
            continue
    first = points[0] if points else None
    last = points[-1] if points else None
    span = float(getattr(last, percent_field)) - float(getattr(first, percent_field)) if first and last else 0.0
    delta_usage = Usage()
    delta_cost = 0.0
    usd_per_percent = None
    full_usd = None
    if first and last and span > 0:
        delta_usage = last.cumulative_usage.minus(first.cumulative_usage)
        delta_cost = last.cumulative_cost_usd - first.cumulative_cost_usd
        if delta_cost > 0 and span >= MIN_CALIBRATION_SPAN_PERCENT:
            usd_per_percent = delta_cost / span
            full_usd = usd_per_percent * 100.0
    remaining_usd = None if full_usd is None else full_usd * max(
        0.0, 100.0 - float(getattr(latest, percent_field))
    ) / 100.0
    confidence = "high" if span >= 70 else "medium" if span >= 30 else "low-medium" if span >= MIN_CALIBRATION_SPAN_PERCENT else "insufficient_span"
    return {
        "latest_used_percent": getattr(latest, percent_field),
        "latest_reset_at": getattr(latest, reset_field),
        "window_minutes": getattr(latest, minutes_field),
        "observed_percent_span": span,
        "calibration_points": len(points),
        "observed_delta_api_equivalent_usd": delta_cost if span > 0 else None,
        "usd_per_percent": usd_per_percent,
        "estimated_full_window_api_equivalent_usd": full_usd,
        "estimated_remaining_api_equivalent_usd": remaining_usd,
        "confidence": confidence,
    }
