"""Join instance-local projected diagnostics to native request rows without exporting text."""
import json
import math
import re
from collections import Counter, defaultdict
from datetime import datetime
from functools import lru_cache

UUID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
RESPONSE = re.compile(r"resp_[A-Za-z0-9_-]{1,123}")
NATIVE_TOKENS = ("input", "output", "cached", "cacheWrite", "reasoning", "tokens")
DIAGNOSTIC_TOKENS = ("input_token_count", "output_token_count", "cached_token_count",
                     "cache_write_token_count", "reasoning_token_count", "tool_token_count")
COMPLETION_SLOP_S = .250


def request_key(row):
    return (row.get("owner", row["thread"]), row["turn"], row["id"])


def capture_signature(directory):
    """Only stamped capture files in the selected instance’s diagnostics directory."""
    try:
        signatures = []
        for path in sorted(directory.glob("capture-*.jsonl")):
            if path.is_symlink():
                continue
            st = path.stat()
            signatures.append((path, st.st_mtime_ns, st.st_size))
        return tuple(signatures)
    except OSError:
        return ()


def finite_number(value, *, positive=False):
    return (type(value) in (int, float) and 0 <= value <= 1e15 and math.isfinite(value)
            and (value > 0 or not positive))


def projection_key(value, keys):
    if not isinstance(value, dict):
        return None
    fields = tuple(value.get(key) for key in keys)
    return fields if all(finite_number(v) and v == int(v) for v in fields) else None


def parse_time(value):
    try:
        ts = datetime.fromisoformat(value)
        return ts.timestamp() if ts.tzinfo is not None else None
    except (TypeError, ValueError):
        return None


@lru_cache(maxsize=128)
def read_capture(path, mtime_ns, size):
    """Closed capture parts are parsed once; keep projected metadata only."""
    provider = defaultdict(set)
    exact_completion = defaultdict(set)
    count_completion = defaultdict(set)
    starts = defaultdict(set)
    try:
        with path.open("r", encoding="utf-8-sig", errors="replace") as lines:
            for line in lines:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                thread, turn, rid = (row.get(k) for k in ("thread_id", "turn_id", "response_id"))
                if any(value is not None and (not isinstance(value, str) or not rule.fullmatch(value))
                       for value, rule in ((thread, UUID), (turn, UUID), (rid, RESPONSE))):
                    continue
                if (thread and turn and rid
                        and ("response_path_timing" in row or "provider_timing" in row)):
                    timing = row.get("response_path_timing")
                    ms = timing.get("sampling_and_stream_total_ms") if isinstance(timing, dict) else None
                    key = (thread, turn, rid)
                    provider[key]  # The ID can anchor TTFT even when sampling timing is absent.
                    if finite_number(ms, positive=True):
                        provider[key].add(ms)
                    ws = row.get("provider_timing")
                    start_ms = ws.get("request_start_ms") if isinstance(ws, dict) else None
                    # This is the client's Unix timestamp stamped before sending
                    # the WebSocket request, not a server-side duration.
                    if finite_number(start_ms) and 1e12 <= start_ms < 1e13 and start_ms == int(start_ms):
                        starts[key].add(start_ms)
                timing = row.get("completion_timing")
                delay = timing.get("ttft_ms") if isinstance(timing, dict) else None
                token_key = projection_key(row.get("tokens"), DIAGNOSTIC_TOKENS)
                seen_at = parse_time(row.get("observed_at"))
                if isinstance(timing, dict) and (seen_at is not None or finite_number(delay)):
                    sample = (thread, turn, seen_at, delay if finite_number(delay) else None)
                    if rid:
                        exact_completion[rid].add(sample)
                    elif thread and token_key is not None and seen_at is not None:
                        count_completion[thread, token_key].add(sample)
    except OSError:
        return {}, {}, {}, {}
    return provider, exact_completion, count_completion, starts


@lru_cache(maxsize=1)
def load_index(signature):
    provider = defaultdict(set)
    exact_completion = defaultdict(set)
    count_completion = defaultdict(set)
    starts = defaultdict(set)
    for item in signature:
        for index, captured in zip((provider, exact_completion, count_completion, starts),
                                   read_capture(*item)):
            for key, values in captured.items():
                index[key].update(values)
    occurrences = Counter((thread, turn, stamp)
                          for (thread, turn, _), values in starts.items() for stamp in values)
    exact_starts = {}
    for (thread, turn, rid), values in starts.items():
        if len(values) == 1:
            stamp, = values
            if occurrences[thread, turn, stamp] == 1:
                exact_starts[thread, turn, rid] = stamp
    return dict(provider), dict(exact_completion), dict(count_completion), exact_starts


def match_requests(rows, signature, original_requests):
    """Match each request against its original owner's unfiltered native history.

    original_requests(owner, fingerprint) maps matching native request keys
    to their first recorded time, independent of the selected view.
    """
    provider, exact, by_count, starts = load_index(signature)
    result = {}
    for row in rows:
        key = request_key(row)
        owner, turn, rid = key
        timing = provider.get(key)
        metrics = {}
        if timing and len(timing) == 1 and finite_number(row["output"], positive=True):
            sample_ms, = timing
            metrics.update(sampleMs=sample_ms, tokPerSec=1000 * row["output"] / sample_ms)

        # An ID-bearing completion never enters the count fallback. Keep its
        # thread and turn constraints even when the response itself matches.
        if rid in exact:
            candidates = [item for item in exact[rid]
                          if item[0] in (None, owner) and item[1] in (None, turn)]
            basis = "responseId"
        else:
            fingerprint = projection_key(row, NATIVE_TOKENS)
            candidates = [item for item in by_count.get((owner, fingerprint), ())
                          if item[1] in (None, turn)]
            basis = "uniqueCountsAndTime"
            if timing is not None and len(candidates) == 1:
                native = original_requests(owner, fingerprint)
                native_at = native.get(key) if native and len(native) == 1 else None
                if native_at is None or abs(native_at - candidates[0][2]) > COMPLETION_SLOP_S:
                    candidates = []
            else:
                candidates = []
        if len(candidates) == 1:
            _, _, seen_at, delay = candidates[0]
            if delay is not None:
                metrics["ttftMs"] = delay
            start_ms = starts.get(key)
            if start_ms is not None and seen_at is not None:
                # End at the client's response.completed event, never at
                # the provider timing event, and never reconstruct a sum.
                total_ms = round(seen_at * 1000 - start_ms, 3)
                if total_ms > 0 and total_ms >= max(delay or 0, metrics.get("sampleMs", 0)):
                    metrics["requestTotalMs"] = total_ms
                    if finite_number(row["output"], positive=True):
                        metrics["endToEndTokPerSec"] = 1000 * row["output"] / total_ms
            if "ttftMs" in metrics or "requestTotalMs" in metrics:
                metrics["completionMatch"] = basis
        if metrics:
            result[key] = metrics
    return result


def summarize_requests(rows):
    samples = [row for row in rows if "tokPerSec" in row]
    if not samples:
        return dict(samples=0, latestRate=None, avgRate=None, fastestRate=None, sampledSeconds=None)
    latest = max(samples, key=lambda row: (row["at"], row["id"]))
    elapsed = math.fsum(row["sampleMs"] for row in samples) / 1000
    return dict(samples=len(samples), latestRate=latest["tokPerSec"],
                avgRate=sum(row["output"] for row in samples) / elapsed,
                fastestRate=max(row["tokPerSec"] for row in samples),
                sampledSeconds=elapsed)
