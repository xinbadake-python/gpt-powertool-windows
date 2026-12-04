#!/usr/bin/env python3
"""Attribute future Codex usage to accounts using a local switch timeline."""

from __future__ import annotations

import bisect
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

WORKSPACE_CREDITS_PER_USD = 25.0

from .usage_cache import CACHE_VERSION, accounting_items, apply_runtime_tiers, recent_thread_ids, runtime_turn_tiers
import hashlib

def response_hash(response_id):
    return hashlib.sha256(response_id.encode("utf-8")).hexdigest()


from .quota_model import (
    Cost,
    Usage,
    cost_usage,
    normalize_rate_windows,
    parse_usage,
    read_jsonl,
    Snapshot,
    WINDOW_MATCH_TOLERANCE_SECONDS,
    WINDOW_OVERLAP_RATIO_FOR_DRIFT,
    PRICE_VERSIONS,
    estimate_window,
    MIN_CALIBRATION_SPAN_PERCENT,
    price_version_at,
    reset_times_same_window,
    KNOWN_SERVICE_TIERS,
    service_tier_multiplier,
)

CALCULATION_VERSION = "turn-v6"
# A quota rise this large with almost no local cost was consumed somewhere this
# computer cannot see (another device, cloud task or tool on the same login).
# Normal usage costs roughly $0.08-$0.15 per percentage point; a rise must be
# below both this absolute rate and a quarter of the window's own average rate.
UNSEEN_USAGE_MIN_PERCENT = 5.0
UNSEEN_USAGE_MAX_USD_PER_PERCENT = 0.02
UNSEEN_USAGE_MAX_SHARE_OF_WINDOW_RATE = 0.25


class QuotaWindowError(ValueError):
    """A bounded scan cannot reliably identify the current quota window."""


@dataclass(frozen=True)
class SwitchEvent:
    timestamp: float
    switched_at_utc: str
    account_alias: str
    event: str
    account_identity: str | None = None


@dataclass
class AccountStats:
    usage: Usage = field(default_factory=Usage)
    cost: Cost = field(default_factory=Cost)
    models: set[str] = field(default_factory=set)
    threads: set[str] = field(default_factory=set)
    records: int = 0
    first_usage_at: str | None = None
    last_usage_at: str | None = None
    latest_five_hour: dict[str, Any] | None = None
    latest_seven_day: dict[str, Any] | None = None
    unpriced_models: set[str] = field(default_factory=set)
    unknown_service_tier_records: int = 0
    thread_details: dict[str, "ThreadStats"] = field(default_factory=dict)


@dataclass
class ThreadStats:
    thread_source: str
    parent_thread_id: str | None = None
    agent_nickname: str | None = None
    agent_path: str | None = None
    usage: Usage = field(default_factory=Usage)
    cost: Cost = field(default_factory=Cost)
    models: set[str] = field(default_factory=set)
    records: int = 0
    first_usage_at: str | None = None
    last_usage_at: str | None = None
    unpriced_models: set[str] = field(default_factory=set)
    unknown_service_tier_records: int = 0


def record_cost(stats, usage, model, overrides, service_tier="default", timestamp=None, *, business=False):
    if service_tier_multiplier(model, service_tier) is None:
        stats.unknown_service_tier_records += 1
        return Cost()
    try:
        return cost_usage(usage, model, overrides, service_tier, timestamp, business=business)
    except ValueError:
        stats.unpriced_models.add(model)
        return Cost()


def record_thread_usage(
    stats: AccountStats,
    thread_id: str,
    thread_source: str,
    session_meta: dict[str, Any],
    usage: Usage,
    item_cost: Cost,
    model: str,
    timestamp_text: str,
    service_tier: str = "default",
) -> None:
    detail = stats.thread_details.get(thread_id)
    if detail is None:
        detail = ThreadStats(
            thread_source=thread_source,
            parent_thread_id=str(session_meta.get("parent_thread_id") or "") or None,
            agent_nickname=str(session_meta.get("agent_nickname") or "") or None,
            agent_path=str(session_meta.get("agent_path") or "") or None,
        )
        stats.thread_details[thread_id] = detail
    detail.usage.add(usage)
    detail.cost.add(item_cost)
    detail.models.add(model)
    detail.records += 1
    detail.first_usage_at = min(detail.first_usage_at or timestamp_text, timestamp_text)
    detail.last_usage_at = max(detail.last_usage_at or timestamp_text, timestamp_text)
    if model in stats.unpriced_models:
        detail.unpriced_models.add(model)
    if service_tier_multiplier(model, service_tier) is None:
        detail.unknown_service_tier_records += 1


def usage_summary(stats: AccountStats | ThreadStats) -> dict[str, Any]:
    result = {
        "models": sorted(stats.models), "usage_record_count": stats.records,
        "first_usage_at": stats.first_usage_at, "last_usage_at": stats.last_usage_at,
        "usage": {**asdict(stats.usage), "uncached_input_tokens": stats.usage.uncached_input_tokens},
        "api_equivalent_cost": {**asdict(stats.cost),
            "total_usd": None if stats.unpriced_models or stats.unknown_service_tier_records else stats.cost.total_usd},
        "unknown_service_tier_records": stats.unknown_service_tier_records,
        "unpriced_models": sorted(stats.unpriced_models),
    }
    if isinstance(stats, AccountStats):
        result["thread_count"] = len(stats.threads)
        result["threads"] = {thread_id: usage_summary(detail)
                             for thread_id, detail in sorted(stats.thread_details.items())}
    else:
        result.update({name: getattr(stats, name) for name in
                       ("thread_source", "parent_thread_id", "agent_nickname", "agent_path")})
    return result


def price_label(timestamp: str, overrides: dict[str, float | None], *, business: bool = False) -> str:
    version = price_version_at(timestamp, business=business)["version"]
    return f"{version}+manual" if any(value is not None for value in overrides.values()) else version


def parse_timestamp(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def read_switch_events(path: Path) -> list[SwitchEvent]:
    if not path.is_file():
        raise FileNotFoundError(f"Switch history does not exist: {path}")
    events: list[SwitchEvent] = []
    identities: dict[str, str] = {}
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for line_number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                raw = json.loads(line)
                text_time = str(raw["switched_at_utc"])
                timestamp = parse_timestamp(text_time)
                alias = str(raw["account_alias"]).strip().upper()
                if timestamp is None or not alias:
                    raise ValueError("missing timestamp or account alias")
                fingerprint = raw.get("account_identity")
                if fingerprint:
                    if alias in identities and identities[alias] != fingerprint:
                        raise ValueError(f"account alias {alias} belongs to multiple identities")
                    identities[alias] = fingerprint
                events.append(
                    SwitchEvent(
                        timestamp=timestamp,
                        switched_at_utc=text_time,
                        account_alias=alias,
                        event=str(raw.get("event") or "switch"),
                        account_identity=fingerprint,
                    )
                )
            except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
                raise ValueError(f"Invalid switch-history line {line_number}: {exc}") from exc
    if not events:
        raise ValueError("Switch history is empty; create a baseline from the launcher first")
    events.sort(key=lambda item: item.timestamp)
    return events


def account_for_time(events: list[SwitchEvent], timestamps: list[float], value: float) -> str | None:
    index = bisect.bisect_right(timestamps, value) - 1
    return events[index].account_alias if index >= 0 else None


def effective_account_events(events: list[SwitchEvent]) -> list[SwitchEvent]:
    """Collapse checkpoints and legacy same-account switches into login runs."""
    effective: list[SwitchEvent] = []
    for event in events:
        if not effective or effective[-1].account_alias != event.account_alias:
            effective.append(event)
    return effective


def workspace_credit_balance(payload: dict[str, Any]) -> float | None:
    """Return the workspace-credit balance embedded in Codex token_count telemetry."""
    rate_limits = payload.get("rate_limits")
    if not isinstance(rate_limits, dict):
        return None
    credits = rate_limits.get("credits")
    if not isinstance(credits, dict) or credits.get("balance") is None:
        return None
    try:
        return float(credits["balance"])
    except (TypeError, ValueError):
        return None


def annotate_workspace_credit_deltas(timeline, events: list[SwitchEvent]) -> None:
    """Annotate quota snapshots with account-level workspace-credit consumption.

    Credit balances are account-wide. Deltas are therefore computed only across
    consecutive observations in the same continuous login run and the same 5h
    quota window. Balance increases establish a new baseline and never create a
    negative consumption adjustment.
    """
    login_events = effective_account_events(events)
    login_times = [event.timestamp for event in login_events]
    previous: dict[tuple[str, int], tuple[float, int | None, float | None, int | None]] = {}
    for timestamp, kind, alias, _timestamp_text, payload in sorted(timeline, key=lambda x: (x[0], x[1])):
        if kind != 1 or not isinstance(payload, dict):
            continue
        balance = workspace_credit_balance(payload)
        if balance is None:
            continue
        five, _ = normalize_rate_windows(payload.get("rate_limits"))
        run_index = bisect.bisect_right(login_times, timestamp) - 1
        key = (alias, run_index)
        delta = 0.0
        old = previous.get(key)
        if old is not None:
            old_balance, old_reset, old_percent, old_minutes = old
            same_window = reset_times_same_window(old_reset, five[1], old_percent, five[0], five[2])
            if same_window and old_minutes == five[2]:
                delta = max(0.0, old_balance - balance)
        payload["_workspace_credit_balance"] = balance
        payload["_workspace_credit_delta"] = delta
        payload["_workspace_credit_usd"] = delta / WORKSPACE_CREDITS_PER_USD
        previous[key] = (balance, five[1], five[0], five[2])


def service_tier_history(loaded, as_of: float | None = None) -> dict[str, list[tuple[float, str]]]:
    """Known speed evidence per thread, in time order."""
    history: dict[str, list[tuple[float, str]]] = {}
    for _path, items in loaded:
        meta = next((item.get("payload") or {} for item in items if item.get("type") == "session_meta"), {})
        thread_id = str(meta.get("id") or "")
        if not thread_id:
            continue
        for item in items:
            payload = item.get("payload") or {}
            timestamp = parse_timestamp(item.get("timestamp"))
            if timestamp is None or (as_of is not None and timestamp > as_of):
                continue
            tier = payload.get("_runtime_service_tier")
            if not tier and (item.get("type") == "turn_context" or payload.get("type") == "thread_settings_applied"):
                tier = payload.get("service_tier")
            tier = str(tier or "").strip().lower()
            if tier in KNOWN_SERVICE_TIERS:
                history.setdefault(thread_id, []).append((timestamp, tier))
    for events in history.values():
        events.sort()
    return history


def configured_service_tier(codex_home: Path) -> str:
    """Top-level `service_tier` in the instance config; `codex exec` runs in it."""
    try:
        text = (codex_home / "config.toml").read_text(encoding="utf-8")
    except OSError:
        return "default"
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            break
        match = re.match(r'service_tier\s*=\s*["\']([^"\']+)["\']', line)
        if match:
            tier = match.group(1).strip().lower()
            return tier if tier in KNOWN_SERVICE_TIERS else "unknown"
    return "default"


def parent_service_tier(session_meta: dict[str, Any], items, history) -> str:
    """A subagent without its own mode evidence runs in its parent's mode.

    Local rollouts where both are recorded always agree, so use the parent's
    last known mode at the moment the subagent started. Otherwise stay unknown.
    """
    if session_meta.get("thread_source") != "subagent":
        return "unknown"
    started = next((parse_timestamp(item.get("timestamp")) for item in items if item.get("timestamp")), None)
    parent_events = history.get(str(session_meta.get("parent_thread_id") or ""), [])
    known = [tier for timestamp, tier in parent_events if started is not None and timestamp <= started]
    return known[-1] if known else "unknown"


def read_quota_observations(path: Path | None, cache_path: Path | None = None) -> list[dict[str, Any]]:
    """Read the live-query ledger and the latest shared-cache observation."""
    rows: list[dict[str, Any]] = []
    if path is not None and path.is_file():
        rows.extend(read_jsonl(path))
    if cache_path is not None and cache_path.is_file():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cache = {}
        cached_accounts = cache.get("accounts") if isinstance(cache, dict) else None
        for row in cached_accounts if isinstance(cached_accounts, list) else []:
            if isinstance(row, dict) and row.get("queried_at"):
                rows.append({
                    "observed_at_utc": row["queried_at"],
                    "account_alias": str(row.get("alias") or "").upper(),
                    "account_identity": row.get("account_identity"),
                    "five_hour": row.get("five_hour"),
                    "seven_day": row.get("seven_day"),
                })
    unique = {}
    for row in rows:
        key = (row.get("account_alias"), row.get("observed_at_utc"))
        unique[key] = row
    return sorted(unique.values(), key=lambda row: str(row.get("observed_at_utc") or ""))


def observation_rate_limits(row: dict[str, Any]) -> dict[str, Any] | None:
    five = row.get("five_hour")
    if not isinstance(five, dict) or five.get("used_percent") is None or five.get("resets_at") is None:
        return None
    if five.get('window_minutes', 300) != 300:
        return None
    seven = row.get("seven_day") if isinstance(row.get("seven_day"), dict) else {}
    return {
        "primary": {"used_percent": five["used_percent"], "resets_at": five["resets_at"], "window_minutes": 300},
        "secondary": {"used_percent": seven.get("used_percent"), "resets_at": seven.get("resets_at"), "window_minutes": 10080},
    }


def quota_observation_timeline(events, path, cache_path, as_of=None):
    identities = {event.account_alias: event.account_identity for event in events}
    timeline = []
    for row in read_quota_observations(path, cache_path):
        alias = str(row.get("account_alias") or "").upper()
        stamp = str(row.get("observed_at_utc") or "")
        timestamp = parse_timestamp(stamp)
        if alias not in identities or timestamp is None or timestamp < events[0].timestamp:
            continue
        if as_of is not None and timestamp > as_of:
            continue
        if identities[alias] and row.get("account_identity") != identities[alias]:
            continue
        limits = observation_rate_limits(row)
        if limits is not None:
            timeline.append((timestamp, 1, alias, stamp,
                             {"rate_limits": limits, "_model": "mixed", "_source": "app_server"}))
    return sorted(timeline, key=lambda item: item[0])


def quota_matches_window(payload, window):
    five, _ = normalize_rate_windows(payload.get("rate_limits"))
    return five[2] == 300 and five[0] is not None and five[1] is not None and reset_times_same_window(
        window["window_end"], five[1], window.get("used_percent_5h", 0), five[0], 300,
    )


def update_quota_snapshot(
    stats: AccountStats,
    timestamp: str,
    payload: dict[str, Any],
) -> None:
    five, seven = normalize_rate_windows(payload.get("rate_limits"))
    if five[0] is not None and (not stats.latest_five_hour or parse_timestamp(timestamp) >= parse_timestamp(stats.latest_five_hour['timestamp'])):
        stats.latest_five_hour = {
            "timestamp": timestamp,
            "used_percent": five[0],
            "reset_at": five[1],
            "window_minutes": five[2],
        }
    if seven[0] is not None and (not stats.latest_seven_day or parse_timestamp(timestamp) >= parse_timestamp(stats.latest_seven_day['timestamp'])):
        stats.latest_seven_day = {
            "timestamp": timestamp,
            "used_percent": seven[0],
            "reset_at": seven[1],
            "window_minutes": seven[2],
        }


def _five_hour_percent(item) -> float | None:
    return normalize_rate_windows(item[4].get('rate_limits'))[0][0]


def calibrate_window(w, quotas, tokens, alias, login_events, switch_times, unpriced, *, window_minutes=300):
    """Estimate 5h capacity from the clean steps between quota readings.

    Readings are walked in time order. Used percent cannot fall inside one
    window, so a lower reading is stale telemetry from a concurrent thread and
    is skipped (its tokens stay in the next step). Each step between two usable
    readings is clean unless local cost cannot explain its quota change:
    unknown-tier or unpriced usage, an account switch, a passive query while
    inactive, a large rise with almost no local cost, or anything after the
    first 100%. Pending cost belongs to the next rise, including its anomaly
    check. A query can arrive before its matching local usage record; defer
    that query when the next local reading confirms the same percentage.
    Capacity = clean cost / clean percentage points * 100.

    Returns (estimate, highest observed percent, number of unseen-usage rises).
    """
    def percent_of(item):
        return normalize_rate_windows(item[4].get("rate_limits"))[0 if window_minutes == 300 else 1][0]

    def switched(after: float, until: float) -> bool:
        return any(after < t <= until for t in switch_times)

    # A known zero-cost origin: either a 0% reading taken before the first local
    # token while this login was active (rolling reset_at before activation), or
    # a tracked window that starts at 0% without an account switch.
    origin = None
    first_token_time = tokens[0][0]
    active_index = bisect.bisect_right(switch_times, first_token_time) - 1
    if active_index >= 0 and login_events[active_index].account_alias == alias and any(
        quota[0] <= first_token_time and percent_of(quota) == 0 for quota in quotas
    ):
        origin = max(w['start'], login_events[active_index].timestamp)
    elif (
        percent_of(quotas[0]) == 0
        and login_events[0].timestamp <= w['start']
        and account_for_time(login_events, switch_times, w['start']) == alias
        and not switched(w['start'], quotas[0][0])
    ):
        origin = w['start']

    window_peak = max((percent_of(quota) or 0.0 for quota in quotas), default=0.0)
    window_rate = sum(t[4][1] or 0.0 for t in tokens) / window_peak if window_peak > 0 else 0.0
    unseen_rate_limit = min(UNSEEN_USAGE_MAX_USD_PER_PERCENT, UNSEEN_USAGE_MAX_SHARE_OF_WINDOW_RATE * window_rate)

    previous = None if origin is None else {'time': origin, 'percent': 0.0, 'cost': 0.0, 'tokens': 0}
    cost = credits = 0.0
    token_total = clean_tokens = pending_tokens = 0
    token_index = 0
    step_tokens = []
    highest = None
    clean_points = clean_cost = excluded_points = 0.0
    # Cost of clean steps that have not moved the percentage yet. It is
    # counted only when a later clean rise shows which point it bought.
    pending_cost = 0.0
    clean_steps = unseen = delayed_queries = 0
    excluded_steps: dict[str, int] = {}
    calibrated_at = None
    for quota_index, quota in enumerate(quotas):
        while token_index < len(tokens) and tokens[token_index][0] <= quota[0]:
            step_tokens.append(tokens[token_index])
            cost += tokens[token_index][4][1] or 0.0
            usage = tokens[token_index][4][0]
            token_total += usage.input_tokens + usage.output_tokens
            token_index += 1
        credits += float(quota[4].get('_workspace_credit_usd') or 0.0)
        percent = percent_of(quota)
        if highest is not None and percent < highest:
            continue
        highest = percent
        if origin is not None and quota[0] < origin:
            continue
        point = {'time': quota[0], 'percent': percent, 'cost': max(0.0, cost - credits), 'tokens': token_total}
        if previous is not None and previous['percent'] < 100:
            rise = percent - previous['percent']
            step_cost = point['cost'] - previous['cost']
            step_token_count = point['tokens'] - previous['tokens']
            if any(t[4][1] is None for t in step_tokens):
                reason = 'unknown_service_tier'
            elif any(t[4][2] in unpriced for t in step_tokens):
                reason = 'unpriced_model'
            elif switched(previous['time'], quota[0]):
                reason = 'account_switch'
            elif (quota[4].get('_source') == 'app_server' and not step_tokens
                  and account_for_time(login_events, switch_times, quota[0]) != alias):
                reason = 'inactive_query'
            elif rise >= UNSEEN_USAGE_MIN_PERCENT and pending_cost + step_cost < unseen_rate_limit * rise:
                reason = 'unseen_usage'
            else:
                reason = None
            if reason == 'unseen_usage':
                if quota[4].get('_source') == 'app_server':
                    following = next((item for item in quotas[quota_index + 1:]
                                      if item[4].get('_source') != 'app_server'
                                      and percent_of(item) >= percent), None)
                    if (following is not None and percent_of(following) == percent
                            and token_index < len(tokens) and tokens[token_index][0] <= following[0]):
                        # The server saw a completed charge before the client
                        # recorded its response. Evaluate both at the local
                        # endpoint instead of discarding the charge's points.
                        delayed_queries += 1
                        continue
                unseen += 1
            if reason is None and rise <= 0:
                pending_cost += step_cost
                pending_tokens += step_token_count
            elif reason is None:
                clean_points += rise
                clean_cost += pending_cost + step_cost
                clean_tokens += pending_tokens + step_token_count
                pending_cost = 0.0
                pending_tokens = 0
                clean_steps += 1
                calibrated_at = quota[3]
            else:
                pending_cost = 0.0
                pending_tokens = 0
            if reason is not None and rise > 0:
                excluded_points += rise
                excluded_steps[reason] = excluded_steps.get(reason, 0) + 1
        if previous is None or previous['percent'] < 100:
            previous = point
        step_tokens = []

    usable = clean_points >= MIN_CALIBRATION_SPAN_PERCENT and clean_cost > 0
    capacity = clean_cost / clean_points * 100.0 if usable else None
    estimate = {
        'latest_used_percent': highest,
        'latest_reset_at': None,
        'window_minutes': window_minutes,
        'observed_percent_span': clean_points,
        'calibration_points': clean_steps,
        'observed_delta_api_equivalent_usd': clean_cost if clean_points > 0 else None,
        'observed_delta_tokens': clean_tokens if clean_points > 0 else None,
        'estimated_full_window_tokens': clean_tokens / clean_points * 100.0 if usable and credits == 0 and clean_tokens > 0 else None,
        'token_unavailable_reason': 'workspace_credits' if credits > 0 else (None if usable and clean_tokens > 0 else 'insufficient_span'),
        'usd_per_percent': clean_cost / clean_points if usable else None,
        'estimated_full_window_api_equivalent_usd': capacity,
        'estimated_remaining_api_equivalent_usd': None,
        'excluded_percent_points': excluded_points,
        'excluded_steps': excluded_steps,
        'delayed_accounting_queries': delayed_queries,
        'confidence': 'high' if clean_points >= 70 else 'medium' if clean_points >= 30
        else 'low-medium' if usable else 'insufficient_span',
        'cost_baseline_method': 'tracked_window_start' if origin is not None else 'observed_endpoints',
        'calibration_observed_at': calibrated_at,
    }
    if capacity is None:
        estimate['unavailable_reason'] = (
            max(excluded_steps, key=excluded_steps.get) if excluded_steps else 'insufficient_span'
        )
    return estimate, highest, unseen


def group_quota_windows(ordered, anchors=(), *, window_minutes=300):
    """Use the same reset grouping for scan selection and cost calibration."""
    windows = [{"start": row["window_start"], "end": row["window_end"],
                "percent": row.get("used_percent_5h", 0), "quotas": []} for row in anchors]
    for item in ordered:
        if item[1] != 1:
            continue
        five = normalize_rate_windows(item[4].get('rate_limits'))[0 if window_minutes == 300 else 1]
        end, minutes = five[1], five[2]
        if end is None or minutes != window_minutes or five[0] is None:
            continue
        start = end - minutes * 60
        if not (start <= item[0] < end):
            continue
        window = next(
            (
                w for w in reversed(windows)
                if reset_times_same_window(
                    int(w['end']),
                    int(end),
                    normalize_rate_windows(w['quotas'][-1][4].get('rate_limits'))[0 if window_minutes == 300 else 1][0] if w['quotas'] else w['percent'],
                    five[0],
                    minutes,
                )
            ),
            None,
        )
        if window is None:
            window = {'start': start, 'end': end, 'quotas': []}
            windows.append(window)
        window['quotas'].append(item)
    return sorted((w for w in windows if w['quotas']), key=lambda w: (w['start'], w['end']))


def build_window_rows(timeline, alias, events, unpriced, anchors=(), *, manual_estimate_exclusions=None):
    """One total per account/window, retaining separate model usage."""
    ordered = sorted((x for x in timeline if x[2] == alias), key=lambda x: (x[0], x[1]))
    windows = group_quota_windows(ordered, anchors)
    # A reset card can start a new 5h window before the old reset timestamp.
    # Give the overlapping time to the newer window so each token record is
    # counted in exactly one window.
    windows.sort(key=lambda window: (window['start'], window['end']))
    rows = []
    login_events = effective_account_events(events)
    switch_times = [e.timestamp for e in login_events]
    for window_index, w in enumerate(windows):
        next_start = windows[window_index + 1]['start'] if window_index + 1 < len(windows) else None
        effective_end = min(w['end'], next_start) if next_start is not None else w['end']
        quotas = [x for x in w['quotas'] if x[0] < effective_end]
        tokens = [x for x in ordered if x[1] == 0 and w['start'] <= x[0] < effective_end]
        models = sorted({x[4][2] for x in tokens})
        if not models or not quotas:
            continue
        five_estimate, highest_percent, unseen_count = calibrate_window(
            w, quotas, tokens, alias, login_events, switch_times, unpriced,
        )
        latest = quotas[-1]
        five, seven = normalize_rate_windows(latest[4].get('rate_limits'))
        # Report the window's highest observation; the latest one may be stale.
        five = (highest_percent if highest_percent is not None else five[0], *five[1:])
        if five_estimate is not None:
            five_estimate = dict(five_estimate)
            five_estimate['latest_used_percent'] = five[0]
            five_estimate['latest_reset_at'] = five[1]
            capacity = five_estimate.get('estimated_full_window_api_equivalent_usd')
            five_estimate['estimated_remaining_api_equivalent_usd'] = (
                capacity * max(0.0, 100.0 - five[0]) / 100.0 if capacity is not None else None
            )
            requested = (manual_estimate_exclusions or {}).get(w['end'])
            if requested:
                selected = [token for token in tokens if len(token[4]) > 5 and token[4][5] in requested]
                found = {token[4][5] for token in selected}
                adjustment = {'status': 'incomplete', 'requested_count': len(requested),
                              'matched_count': len(found)}
                if found == requested and len(selected) == len(requested):
                    remaining_tokens = [token for token in tokens
                                        if len(token[4]) <= 5 or token[4][5] not in requested]
                    adjustment.update(
                        excluded_total_tokens=sum(token[4][0].input_tokens + token[4][0].output_tokens
                                                  for token in selected),
                        excluded_api_equivalent_usd=sum(token[4][1] or 0.0 for token in selected),
                    )
                    if remaining_tokens:
                        alternative, _, _ = calibrate_window(
                            w, quotas, remaining_tokens, alias, login_events, switch_times, unpriced,
                        )
                        adjusted = alternative.get('estimated_full_window_api_equivalent_usd')
                        adjustment.update(
                            status='applied' if adjusted is not None else 'insufficient',
                            estimated_full_window_api_equivalent_usd=adjusted,
                            observed_percent_span=alternative.get('observed_percent_span'),
                            excluded_percent_points=alternative.get('excluded_percent_points'),
                            excluded_steps=alternative.get('excluded_steps'),
                        )
                    else:
                        adjustment['status'] = 'insufficient'
                five_estimate['manual_adjustment'] = adjustment
        model_usage = {}
        total_usage = Usage()
        for model in models:
            usage = Usage()
            model_cost = 0.0
            service_tiers = set()
            price_versions = set()
            for token in tokens:
                if token[4][2] == model:
                    usage.add(token[4][0])
                    model_cost += token[4][1] or 0.0
                    service_tiers.add(token[4][3] if len(token[4]) > 3 else "default")
                    price_versions.add(token[4][4] if len(token[4]) > 4 else PRICE_VERSIONS[-1]["version"])
            total_usage.add(usage)
            model_usage[model] = {
                **asdict(usage),
                'api_equivalent_usd': None if model in unpriced or any(
                    token[4][2] == model and token[4][1] is None for token in tokens
                ) else model_cost,
                'unknown_service_tier_records': sum(token[4][2] == model and token[4][1] is None for token in tokens),
                'service_tiers': sorted(service_tiers),
                'price_versions': sorted(price_versions),
            }
        seven_window_end = seven[1]
        seven_window_start = (
            seven_window_end - seven[2] * 60
            if seven_window_end is not None and seven[2]
            else None
        )
        raw_api_cost = None if any(x['api_equivalent_usd'] is None for x in model_usage.values()) else sum(
            x['api_equivalent_usd'] for x in model_usage.values()
        )
        workspace_credit_delta = sum(float(quota[4].get('_workspace_credit_delta') or 0.0) for quota in quotas)
        workspace_credit_usd = workspace_credit_delta / WORKSPACE_CREDITS_PER_USD
        quota_adjusted_api_cost = None if raw_api_cost is None else max(0.0, raw_api_cost - workspace_credit_usd)
        five_hour_value = (five_estimate or {}).get('estimated_full_window_api_equivalent_usd')
        rows.append({'window_start': w['start'], 'window_end': w['end'],
                     'seven_day_window_start': seven_window_start,
                     'seven_day_window_end': seven_window_end,
                     'model': ', '.join(models), 'models': models, 'model_usage': model_usage,
                      'usage': asdict(total_usage), 'five_hour': five_hour_value,
                      'five_hour_estimate': five_estimate,
                     'price_versions': sorted({v for usage in model_usage.values() for v in usage['price_versions']}),
                     'calculation_version': CALCULATION_VERSION,
                     'api_equivalent_usd': raw_api_cost,
                     'workspace_credit_delta': workspace_credit_delta,
                     'workspace_credit_usd': workspace_credit_usd,
                     'quota_adjusted_api_equivalent_usd': quota_adjusted_api_cost,
                     'used_percent_5h': five[0], 'used_percent_7d': seven[0],
                     'unseen_usage_jumps': unseen_count,
                     'quota_observed_at': latest[3]})

    # Reset timestamps can jitter slightly across telemetry samples. Keep one
    # stable end timestamp for the same logical 7d quota window, but start a new
    # anchor when the reset moves far enough that the 7d windows no longer
    # substantially overlap (for example after a real quota reset).
    canonical_seven_end = None
    previous_used = None
    for row in rows:
        raw_end = row.get('seven_day_window_end')
        current_used = row.get('used_percent_7d')
        if raw_end is None:
            previous_used = current_used
            continue
        if canonical_seven_end is None or not reset_times_same_window(
            int(canonical_seven_end), int(raw_end), previous_used, current_used, 10080
        ):
            canonical_seven_end = int(raw_end)
        row['seven_day_window_end'] = canonical_seven_end
        row['seven_day_window_start'] = canonical_seven_end - 10080 * 60
        previous_used = current_used
    return rows


def analyze(
    codex_home: Path,
    events: list[SwitchEvent],
    overrides: dict[str, float | None],
    cache_dir: Path | None = None,
    as_of: float | None = None,
    quota_observations_path: Path | None = None,
    quota_cache_path: Path | None = None,
    *,
    window: dict[str, Any] | None = None,
    usage_end: float | None = None,
    summary_after: float | None = None,
    observations: list | None = None,
    window_anchors: list | None = None,
    use_activity_index: bool = False,
    data_since: float | None = None,
    retained_thread_ids: set[str] | None = None,
    rolling=None,
    manual_estimate_exclusions=None,
    business: bool = False,
) -> dict[str, Any]:
    event_timestamps = [event.timestamp for event in events]
    login_events = effective_account_events(events)
    stats_by_account: dict[str, AccountStats] = {
        event.account_alias: AccountStats() for event in events
    }
    if rolling is not None:
        if window is not None or summary_after is not None or len(events) != 1:
            raise ValueError('Rolling accounting requires one verified instance')
        stats_by_account[rolling.alias] = rolling.stats
    added_stats = {alias: AccountStats() for alias in stats_by_account}
    read_since = rolling.read_since if rolling is not None else data_since

    def includes_usage(timestamp):
        return timestamp is not None and (read_since is None or timestamp >= read_since) and (window is None or (
            window['window_start'] <= timestamp < min(window['window_end'], usage_end or window['window_end'])
        ))

    def add_record(alias, thread_id, thread_source, meta, usage, model, tier, stamp, timestamp, response_id):
        target = stats_by_account[alias]
        item_cost = record_cost(target, usage, model, overrides, tier, stamp, business=business)
        known_tier = service_tier_multiplier(model, tier) is not None
        collectors = [target]
        if rolling is not None and timestamp < rolling.cutoff:
            frozen = rolling.prefix_stats
            if model in target.unpriced_models:
                frozen.unpriced_models.add(model)
            if not known_tier:
                frozen.unknown_service_tier_records += 1
            collectors.append(frozen)
        if summary_after is not None and timestamp > summary_after:
            added = added_stats[alias]
            if model in target.unpriced_models:
                added.unpriced_models.add(model)
            if not known_tier:
                added.unknown_service_tier_records += 1
            collectors.append(added)
        for collector in collectors:
            collector.usage.add(usage)
            collector.cost.add(item_cost)
            collector.models.add(model)
            collector.threads.add(thread_id)
            collector.records += 1
            collector.first_usage_at = min(collector.first_usage_at or stamp, stamp)
            collector.last_usage_at = max(collector.last_usage_at or stamp, stamp)
            record_thread_usage(collector, thread_id, thread_source, meta, usage, item_cost, model, stamp, tier)
        entry = (usage, item_cost.total_usd if known_tier else None,
                 model, tier, price_label(stamp, overrides, business=business))
        if manual_estimate_exclusions:
            digest = response_hash(response_id)
            if any(digest in selected for selected in manual_estimate_exclusions.values()):
                entry += (digest,)
        timeline.append((timestamp, 0, alias, stamp, entry))

    seen_responses: set[str] = set(rolling.frozen_ids) if rolling is not None else set()
    timeline = list(rolling.seed_timeline) if rolling is not None else []
    files: list[Path] = []
    paths_by_thread = {}
    # A newly observed window can drift from its first local observation by up
    # to the existing overlap tolerance. Read that small margin as context only.
    drift = max(WINDOW_MATCH_TOLERANCE_SECONDS, round(18000 * (1 - WINDOW_OVERLAP_RATIO_FOR_DRIFT)))
    file_since = max(events[0].timestamp, window['window_start'] - drift) if window else events[0].timestamp
    if read_since is not None:
        file_since = max(file_since, read_since)
    recent_threads = recent_thread_ids(codex_home, file_since) if window or use_activity_index else set()
    for base_name in ("sessions", "archived_sessions"):
        base = codex_home / base_name
        if base.exists():
            for path in base.rglob("*.jsonl"):
                paths_by_thread.setdefault(path.stem[-36:], []).append(path)
                # An open Windows writer can append while mtime stays unchanged.
                if path.stat().st_mtime >= file_since or path.stem[-36:] in recent_threads:
                    files.append(path)

    scanned_user_threads = 0
    scanned_subagent_threads = 0
    skipped_internal_threads = 0
    loaded = [(path, accounting_items(path, cache_dir)) for path in files]
    # A user may delete an already-accounted rollout. Recover only previously
    # published thread IDs from this verified instance's compact cache. Never
    # silently erase their history or import arbitrary orphan cache entries.
    retained_paths = set()
    present = {str(item['payload'].get('id')) for _, items in loaded for item in items
               if item['type'] == 'session_meta'}
    missing = (retained_thread_ids or set()) - present
    recovered = set()
    if missing and cache_dir is not None:
        for path in sorted(cache_dir.glob('*.json')):
            cached = json.loads(path.read_text(encoding='utf-8'))
            if cached.get('schema_version') != CACHE_VERSION:
                continue
            items = cached.get('items', [])
            meta = next((item['payload'] for item in items if item['type'] == 'session_meta'), {})
            thread = str(meta.get('id'))
            if thread in missing and any(item['type'] in ('token_usage_record', 'event_msg') for item in items):
                loaded.append((path, items))
                retained_paths.add(path)
                recovered.add(thread)
    if missing - recovered:
        raise ValueError('Previously accounted sessions and their accounting caches are missing; preserve saved report')
    metadata = [next((i['payload'] for i in items if i['type'] == 'session_meta'), {}) for _, items in loaded]
    thread_ids = {str(meta['id']) for meta in metadata if meta.get('id')}
    parents = {str(meta['parent_thread_id']) for meta in metadata if meta.get('parent_thread_id')} - thread_ids
    context = [(path, accounting_items(path, cache_dir)) for parent in parents
               for path in paths_by_thread.get(parent, []) if path not in files]
    turn_tiers = runtime_turn_tiers(codex_home, thread_ids | parents)
    for path, items in loaded + context:
        if apply_runtime_tiers(items, turn_tiers) and cache_dir is not None and path not in retained_paths:
            # Keep the normalized mode after the runtime log rotates away.
            # The existing cache writer never saves runtime log bodies.
            items[:] = accounting_items(path, cache_dir, turn_tiers)
    tier_history = service_tier_history(loaded + context, as_of)
    exec_tier = configured_service_tier(codex_home)

    observations = observations if observations is not None else quota_observation_timeline(
        events, quota_observations_path, quota_cache_path, as_of,
    )
    if window is not None:
        # First observation anchors a new window. Existing reports supply the
        # anchor explicitly, so later reset drift never moves saved history.
        local_quotas = []
        alias = events[0].account_alias
        for _, items in loaded:
            for item in items:
                payload = item['payload']
                timestamp = parse_timestamp(item.get('timestamp'))
                if (item['type'] == 'event_msg' and payload.get('type') == 'token_count'
                        and timestamp is not None and events[0].timestamp <= timestamp
                        and (as_of is None or timestamp <= as_of)
                        and timestamp >= window['window_start'] - drift):
                    local_quotas.append((timestamp, 1, alias, item['timestamp'], payload))
        grouped = group_quota_windows(sorted(local_quotas + observations, key=lambda x: (x[0], x[1])),
                                      [window] if window.get('anchored') else [])
        match = next((w for w in grouped if reset_times_same_window(
            w['end'], window['window_end'], _five_hour_percent(w['quotas'][-1]),
            window.get('used_percent_5h', 0), 300)), None)
        if match is None:
            raise QuotaWindowError('No valid observation for the requested 5h window')
        following = [w['start'] for w in grouped if w['start'] > match['start']]
        if following and usage_end is None:
            raise QuotaWindowError('Session telemetry identifies a newer window; refresh quota first')
        if following:
            usage_end = min(usage_end, min(following))
        window = {**window, 'window_start': match['start'], 'window_end': match['end']}
    for path, items in loaded:
        session_meta = next(
            (item.get("payload") or {} for item in items if item.get("type") == "session_meta"),
            {},
        )
        thread_source = str(session_meta.get("thread_source") or "")
        if thread_source not in ("user", "subagent"):
            skipped_internal_threads += 1
            continue
        if thread_source == "user":
            scanned_user_threads += 1
        else:
            scanned_subagent_threads += 1
        thread_id = str(session_meta.get("id") or path.stem.rsplit("-", 1)[-1])
        inherited_tier = parent_service_tier(session_meta, items, tier_history)
        if inherited_tier == "unknown" and session_meta.get("session_source") == "exec":
            # Unattended `codex exec` never records a mode; it uses the instance config.
            inherited_tier = exec_tier
        current_model = "unknown"
        current_service_tier = "unknown"
        active_turn_id: str | None = None
        turn_settings: dict[str, tuple[str, str]] = {}
        last_token_turn_id: str | None = None
        has_token_records = any(item.get('type') == 'token_usage_record' for item in items)
        fallback_records: list[tuple[str, str, str, Usage]] = []

        # Compaction usage can be logged before its turn_context. Resolve the
        # first model for that exact turn before pricing any of its records.
        context_models: dict[str, str] = {}
        for item in items:
            if item.get("type") != "turn_context":
                continue
            timestamp = parse_timestamp(item.get("timestamp"))
            if as_of is not None and timestamp is not None and timestamp > as_of:
                continue
            payload = item.get("payload") or {}
            turn_id, model = payload.get("turn_id"), payload.get("model")
            if turn_id and model:
                context_models.setdefault(str(turn_id), str(model).strip())

        for index, item in enumerate(items):
            item_type = item.get("type")
            payload = item.get("payload") or {}
            timestamp_text = str(item.get("timestamp") or "")
            timestamp = parse_timestamp(timestamp_text)
            if as_of is not None and timestamp is not None and timestamp > as_of:
                continue

            if item_type == "turn_context":
                model = str(payload.get("model") or "").strip()
                if model:
                    current_model = model
                active_turn_id = str(payload.get("turn_id") or active_turn_id or "") or None
                explicit_tier = str(payload.get("service_tier") or "").strip().lower()
                if explicit_tier:
                    current_service_tier = explicit_tier
                if active_turn_id:
                    frozen_model, frozen_tier = turn_settings.get(active_turn_id, (current_model, current_service_tier))
                    turn_settings[active_turn_id] = (
                        current_model if frozen_model == "unknown" else frozen_model,
                        payload.get("_runtime_service_tier") or ((explicit_tier or frozen_tier) if frozen_tier == "unknown" else frozen_tier),
                    )
                continue

            if item_type == "event_msg" and payload.get("type") == "task_started":
                active_turn_id = str(payload.get("turn_id") or "") or None
                if active_turn_id:
                    turn_settings.setdefault(active_turn_id, (
                        context_models.get(active_turn_id, current_model),
                        payload.get("_runtime_service_tier") or current_service_tier,
                    ))
                continue

            if item_type == "event_msg" and payload.get("type") == "thread_settings_applied":
                model = str(payload.get("model") or "").strip()
                if model:
                    current_model = model
                service_tier = str(payload.get("service_tier") or "").strip().lower()
                if service_tier:
                    current_service_tier = service_tier
                continue

            if item_type == "event_msg" and payload.get("type") == "token_count":
                if (timestamp is not None and (read_since is None or timestamp >= read_since)
                        and (window is None or quota_matches_window(payload, window))):
                    alias = account_for_time(events, event_timestamps, timestamp)
                    if alias:
                        update_quota_snapshot(stats_by_account[alias], timestamp_text, payload)
                        if rolling is not None:
                            rolling.remember_quota(timestamp, timestamp_text, payload)
                        timeline.append((timestamp, 1, alias, timestamp_text, {
                            **payload,
                            '_model': current_model,
                            '_thread_id': thread_id,
                            '_turn_id': last_token_turn_id,
                        }))
                info = payload.get("info") or {}
                if includes_usage(timestamp):
                    fallback_records.append(
                        (timestamp_text, *turn_settings.get(active_turn_id, (current_model, current_service_tier)),
                         parse_usage(info.get("last_token_usage")))
                    )
                continue

            if item_type != "token_usage_record" or timestamp is None:
                continue
            last_token_turn_id = str(payload.get("turn_id") or "") or None
            if not includes_usage(timestamp):
                continue
            model, service_tier = turn_settings.get(last_token_turn_id or active_turn_id,
                                                    (current_model, current_service_tier))
            service_tier = payload.get("_runtime_service_tier") or service_tier
            if service_tier == "unknown":
                service_tier = inherited_tier
            alias = account_for_time(events, event_timestamps, timestamp)
            if alias is None:
                continue
            response_id = str(payload.get("response_id") or f"{path}:{item.get('_source_index', index)}")
            if response_id in seen_responses:
                continue
            seen_responses.add(response_id)
            usage = parse_usage(payload.get("usage"))
            if usage.total_tokens <= 0 and usage.input_tokens <= 0 and usage.output_tokens <= 0:
                continue
            add_record(alias, thread_id, thread_source, session_meta, usage, model, service_tier, timestamp_text, timestamp, response_id)
            if rolling is not None:
                rolling.remember_response(response_id, timestamp)

        if not has_token_records:
            for index, (timestamp_text, model, service_tier, usage) in enumerate(fallback_records):
                if service_tier == "unknown":
                    service_tier = inherited_tier
                timestamp = parse_timestamp(timestamp_text)
                if timestamp is None:
                    continue
                alias = account_for_time(events, event_timestamps, timestamp)
                if alias is None or (
                    usage.total_tokens <= 0 and usage.input_tokens <= 0 and usage.output_tokens <= 0
                ):
                    continue
                response_id = f"fallback:{thread_id}:{timestamp_text}:{asdict(usage)}"
                if response_id in seen_responses:
                    continue
                seen_responses.add(response_id)
                add_record(alias, thread_id, thread_source, session_meta, usage, model, service_tier, timestamp_text, timestamp, response_id)
                if rolling is not None:
                    rolling.remember_response(response_id, timestamp)

    for timestamp, _, alias, timestamp_text, payload in observations:
        if read_since is not None and timestamp < read_since:
            continue
        if window is not None and not quota_matches_window(payload, window):
            continue
        update_quota_snapshot(stats_by_account[alias], timestamp_text, payload)
        if rolling is not None:
            rolling.remember_quota(timestamp, timestamp_text, payload)
        timeline.append((timestamp, 1, alias, timestamp_text, payload))

    if window is not None and usage_end is not None:
        timeline = [item for item in timeline if item[0] < usage_end]
    annotate_workspace_credit_deltas(timeline, events)

    # Reuse the original endpoint estimator on chronological, account-wide data.
    # Only calibrate inside the latest continuous login interval for each account.
    latest_start = {e.account_alias: e.timestamp for e in login_events}
    cumulative = {alias: Usage() for alias in stats_by_account}
    costs = {alias: 0.0 for alias in stats_by_account}
    workspace_credit_usd = {alias: 0.0 for alias in stats_by_account}
    snapshots = {alias: [] for alias in stats_by_account}
    for timestamp, kind, alias, timestamp_text, value in sorted(timeline, key=lambda x: (x[0], x[1])):
        if timestamp < latest_start[alias]:
            continue
        if kind == 0:
            cumulative[alias].add(value[0])
            costs[alias] += value[1] or 0.0
        else:
            workspace_credit_usd[alias] += float(value.get('_workspace_credit_usd') or 0.0)
            five, seven = normalize_rate_windows(value.get('rate_limits'))
            snapshots[alias].append(Snapshot(
                timestamp_text, 'mixed', Usage(), Usage(**asdict(cumulative[alias])),
                max(0.0, costs[alias] - workspace_credit_usd[alias]),
                five[0], five[1], five[2], seven[0], seven[1], seven[2],
            ))
    accounts: dict[str, Any] = {}
    for alias, stats in sorted(stats_by_account.items()):
        credit_events = []
        for timestamp, kind, event_alias, timestamp_text, payload in sorted(timeline, key=lambda x: (x[0], x[1])):
            if kind != 1 or event_alias != alias or float(payload.get('_workspace_credit_delta') or 0.0) <= 0:
                continue
            five, _ = normalize_rate_windows(payload.get('rate_limits'))
            credit_events.append({
                "timestamp": timestamp_text,
                "thread_id": payload.get('_thread_id'),
                "turn_id": payload.get('_turn_id'),
                "five_hour_used_percent": five[0],
                "balance_after": payload.get('_workspace_credit_balance'),
                "credit_delta": payload.get('_workspace_credit_delta'),
                "usd": payload.get('_workspace_credit_usd'),
            })
        if rolling is not None:
            credit_events = rolling.credit_events(credit_events)
        credit_total = sum(float(event['credit_delta']) for event in credit_events)
        accounts[alias] = {
            **usage_summary(stats),
            "workspace_credit_usage": {
                "credits_per_usd": WORKSPACE_CREDITS_PER_USD,
                "credit_delta": credit_total,
                "usd": credit_total / WORKSPACE_CREDITS_PER_USD,
                "events": credit_events,
            },
            "latest_five_hour": stats.latest_five_hour,
            "latest_seven_day": stats.latest_seven_day,
            "five_hour": estimate_window(snapshots[alias], 'used_percent_5h', 'reset_at_5h', 'window_minutes_5h'),
            "window_rows": build_window_rows(timeline, alias, events, stats.unpriced_models, [window] if window else (window_anchors or []),
                                             manual_estimate_exclusions=manual_estimate_exclusions),
        }
        if rolling is not None:
            accounts[alias]['window_rows'] = rolling.preserve_windows(accounts[alias]['window_rows'])
        if window is not None:
            accounts[alias]['scan_window'] = {**window, 'anchored': True}
        if summary_after is not None:
            new_credits = [event for event in credit_events if
                           parse_timestamp(event['timestamp']) > summary_after and
                           includes_usage(parse_timestamp(event['timestamp']))]
            credit_delta = sum(float(event['credit_delta']) for event in new_credits)
            accounts[alias]['added_summary'] = {
                **usage_summary(added_stats[alias]),
                'workspace_credit_usage': {'credits_per_usd': WORKSPACE_CREDITS_PER_USD,
                    'credit_delta': credit_delta, 'usd': credit_delta / WORKSPACE_CREDITS_PER_USD,
                    'events': new_credits},
            }
        if stats.unpriced_models or stats.unknown_service_tier_records:
            for field_name in ('estimated_full_window_api_equivalent_usd', 'estimated_remaining_api_equivalent_usd', 'usd_per_percent'):
                accounts[alias]['five_hour'][field_name] = None

    # Keep account summaries and workbook rows on the same window calculation.
    for account in accounts.values():
        rows = account['window_rows']
        if rows or window is not None:
            account['five_hour'] = (rows[-1]['five_hour_estimate'] if rows else None) or estimate_window(
                [], 'used_percent_5h', 'reset_at_5h', 'window_minutes_5h'
            )

    from .cycle_usage import build_cycle_rows
    for alias, account in accounts.items():
        account['cycle_rows'] = build_cycle_rows(timeline, alias, events, account['window_rows'],
                                                stats_by_account[alias].unpriced_models, overrides)
        account['cycle_calculation_version'] = 'cycle-v2'
        if rolling is not None:
            account['cycle_rows'] = rolling.preserve_cycles(account['cycle_rows'])
            rolling.finish(account, timeline)

    return {
        "schema_version": 2,
        "calculation_version": CALCULATION_VERSION,
        "price_versions": [{"version": item["version"], "effective_from": item["effective_from"]} for item in PRICE_VERSIONS],
        "price_overrides": {key: value for key, value in overrides.items() if value is not None},
        "generated_at": datetime.fromtimestamp(as_of, timezone.utc).isoformat().replace("+00:00", "Z") if as_of is not None else datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "tracking_started_at": events[0].switched_at_utc,
        "current_account_alias": events[-1].account_alias,
        "switch_events": [
            {
                "switched_at_utc": event.switched_at_utc,
                "account_alias": event.account_alias,
                "event": event.event,
            }
            for event in events
        ],
        "accounts": accounts,
        "scanned_user_threads": scanned_user_threads,
        "scanned_subagent_threads": scanned_subagent_threads,
        "skipped_internal_threads": skipped_internal_threads,
        "method": {
            "file_prefilter": f"rollout JSONL mtime or state_5.sqlite thread updated_at >= {file_since}; older parent rollouts supply context only",
            "attribution": "usage timestamp falls within consecutive account switch intervals",
            "login_boundaries": "consecutive same-account events are checkpoints; only account changes break calibration",
            "internal_threads": "user and subagent rollouts are counted; guardian_review and other internal rollouts are excluded",
            "before_first_switch_event": "ignored",
            "important_limit": "account changes made outside the tracker are unknown until detected",
            "service_tier": "per-turn execution metadata or settings at turn start; absent evidence is unknown",
        },
    }

