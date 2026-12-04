"""Read-only local accounting plus the existing identity-bound quota refresh."""
from __future__ import annotations

import math
import re
import sqlite3
import time
from collections import defaultdict
from contextlib import closing
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from .analyze_usage import configured_service_tier, parent_service_tier, service_tier_history
from .account import WINDOWS
from .quota_model import KNOWN_SERVICE_TIERS, cost_usage, parse_usage, read_jsonl
from .quota_status import timestamp as parse_timestamp
from .usage_cache import recent_thread_ids, runtime_turn_tiers
from .request_timing import match_requests, projection_key, request_key
from .turn_usage import rollout_path

ID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
ROLLOUT = re.compile(r"rollout-[0-9T:-]+-(" + ID.pattern + r")\.jsonl")
MODEL = re.compile(r"[\w.:/-]{1,120}", re.ASCII)
COUNTS = ("requests", "input", "output", "cached", "tokens")
USAGE_FIELDS = ("input_tokens", "output_tokens", "cached_input_tokens", "cache_write_input_tokens",
                "total_tokens", "reasoning_output_tokens")


def request_record(response_id, timestamp, model, service_tier, raw_usage, *, business=False):
    """One recorded response, with the project's effective-dated price if known."""
    at = parse_timestamp(timestamp)
    if (not isinstance(response_id, str) or not response_id or at is None
            or not math.isfinite(at) or not isinstance(raw_usage, dict)):
        return None
    if (not all(type(raw_usage.get(k, 0)) is int and raw_usage.get(k, 0) >= 0 for k in USAGE_FIELDS)
            or raw_usage.get("total_tokens", 0) <= 0):
        return None
    usage = parse_usage(raw_usage)
    model = model if isinstance(model, str) and MODEL.fullmatch(model) else "未知模型"
    try:
        cost = cost_usage(usage, model, {}, service_tier, timestamp, business=business).total_usd
    except ValueError:
        cost = None
    return {"id": response_id, "at": at, "model": model, "requests": 1,
            "input": usage.input_tokens, "output": usage.output_tokens,
            "cached": usage.cached_input_tokens, "freshInput": usage.uncached_input_tokens,
            "cacheWrite": usage.cache_write_input_tokens, "reasoning": usage.reasoning_output_tokens,
            "tokens": usage.total_tokens, "cost": cost, "tier": service_tier if isinstance(service_tier, str) and service_tier in KNOWN_SERVICE_TIERS else None}


def summarize(records):
    """Counts use all records; cost is a subtotal of only the priced requests."""
    totals = dict.fromkeys(COUNTS, 0)
    costs = []
    for row in records:
        for key in COUNTS:
            totals[key] += row[key]
        if row["cost"] is not None:
            costs.append(row["cost"])
    return {**totals, "cost": math.fsum(costs) if costs else None, "pricedRequests": len(costs)}


def pricing_business(profile):
    return profile["account"].business


def _eligible_files(home, start):
    # On Windows an open writer may not update mtime; the owning index also
    # tracks active threads (same criterion as the established range report).
    recent = recent_thread_ids(home, start)
    for folder in ("sessions", "archived_sessions"):
        base = home / folder
        for candidate in base.rglob("rollout-*.jsonl"):
            match = ROLLOUT.fullmatch(candidate.name)
            if not match:
                continue
            path = candidate.resolve()
            if not path.is_relative_to(base):
                continue
            stat = path.stat()
            if stat.st_mtime >= start or match[1] in recent:
                yield path, match[1], (stat.st_mtime_ns, stat.st_size, stat.st_ino)


@lru_cache(maxsize=160)
def _events(path, owner, signature):
    """Keep only accounting metadata; refuse copied events with another owner."""
    out = []
    for row in read_jsonl(path):
        kind = row.get("type")
        data = row.get("payload")
        if not isinstance(data, dict):
            continue
        stamp = row.get("timestamp")
        stamp = stamp if isinstance(stamp, str) else None
        if not out:
            if kind != "session_meta" or data.get("id") != owner:
                return ()
            source = data.get("thread_source")
            origin = data.get("source")
            subtype = origin.get("subagent") if isinstance(origin, dict) else None
            if source not in ("user", "subagent") or subtype == "guardian":
                return ()
            spawn = subtype.get("thread_spawn", {}) if isinstance(subtype, dict) else {}
            parent = spawn.get("parent_thread_id") if isinstance(spawn, dict) else None
            body = {"id": owner, "thread_source": source, "parent_thread_id": parent,
                    "session_source": origin if isinstance(origin, str) else None}
        elif kind == "turn_context":
            body = {k: data.get(k) for k in ("turn_id", "model", "service_tier")}
        elif kind == "token_usage_record":
            if data.get("thread_id") != owner:
                continue
            body = {k: data.get(k) for k in ("turn_id", "response_id", "usage")}
        elif kind == "event_msg" and data.get("type") == "thread_settings_applied":
            kind = "thread_settings_applied"
            settings = data.get("thread_settings") or {}
            body = {"service_tier": settings.get("service_tier")}
        else:
            continue
        if "turn_id" in body and not isinstance(body["turn_id"], str):
            continue
        out.append({"type": kind, "timestamp": stamp, "payload": body})
    return tuple(out)


def _account_records(home, start, end, *, business):
    sources = [(path, _events(path, owner, sig)) for path, owner, sig in _eligible_files(home, start)]
    sources = [(path, events) for path, events in sources if events]
    runtime = runtime_turn_tiers(home, {items[0]["payload"]["id"] for _, items in sources})
    # Project runtime tags into the analysis view without mutating cached rows.
    loaded = [(path, [
        {**event, "payload": {**event["payload"],
                             "_runtime_service_tier": runtime.get((meta["id"], event["payload"].get("turn_id")))}}
        for event in items]) for path, items in sources for meta in [items[0]["payload"]]]
    history = service_tier_history(loaded, end)
    records, conflicts, touched = {}, set(), set()
    for _, items in loaded:
        meta = items[0]["payload"]
        model_tier = {}
        config_tier = "unknown"
        inherited = parent_service_tier(meta, items, history)
        if inherited == "unknown" and meta.get("session_source") == "exec":
            inherited = configured_service_tier(home)
        for event in items:
            stamp = event["timestamp"]
            ts = parse_timestamp(stamp)
            if ts is None or ts > end:
                continue
            data = event["payload"]
            kind = event["type"]
            turn = data.get("turn_id")
            if kind == "thread_settings_applied":
                tier = data.get("service_tier")
                config_tier = tier if tier in KNOWN_SERVICE_TIERS else "unknown"
            elif kind == "turn_context" and isinstance(turn, str):
                model_tier.setdefault(turn, (data.get("model"), data.get("service_tier") or config_tier))
        for event in items:
            if event["type"] != "token_usage_record":
                continue
            stamp = event["timestamp"]
            ts = parse_timestamp(stamp)
            if ts is None or ts >= end:
                continue
            data = event["payload"]
            model, tier = model_tier.get(data.get("turn_id"), (None, "unknown"))
            tier = data.get("_runtime_service_tier") or tier
            if tier == "unknown":
                tier = inherited
            raw_usage = data.get("usage")
            row = request_record(data.get("response_id"), stamp, model, tier, raw_usage, business=business)
            if not row:
                continue
            row.update(owner=meta["id"], thread=meta["id"], turn=data["turn_id"])
            key = row["id"]
            identity = (row["thread"], row["turn"], row["model"], tier, tuple(raw_usage.get(k, 0) for k in USAGE_FIELDS))
            prior_identity, prior_row = records.setdefault(key, (identity, row))
            if start <= ts:
                touched.add(key)
            if identity != prior_identity:
                conflicts.add(key)
            elif ts < prior_row["at"]:
                records[key] = (identity, row)
    return [row for key, (_, row) in records.items() if key not in conflicts and start <= row["at"]], len(conflicts & touched)


def _range_summary(records, start, end, bucket, note):
    groups = {}
    bins = [[] for _ in range(math.ceil(max(0, end - start) / bucket))]
    for row in records:
        bins[int((row["at"] - start) // bucket)].append(row)
        groups.setdefault(row["model"], []).append(row)
    models = [{"model": model, **summarize(rows)} for model, rows in groups.items()]
    models.sort(key=lambda row: (-row["tokens"], row["model"]))
    return {**summarize(records), "startAt": start, "endAt": end, "bucketSeconds": bucket,
            "buckets": [{"at": start + i * bucket, **summarize(rows)} for i, rows in enumerate(bins)],
            "byModel": models, "note": note}


def account_snapshot(profile, window=None, *, refresh=False, include_events=False):
    account = profile["account"]
    result = account.snapshot(refresh)
    windows = result["windows"]
    selected = next((w for w in windows if w["id"] == window), None)
    if selected is None:
        selected = next((w for w in reversed(windows) if not w["expired"] and w["startAt"]), None)
    result["selected"] = selected["id"] if selected else None
    if not selected or not selected["startAt"]:
        return result
    start, end = selected["startAt"], min(time.time(), selected["resetAt"])
    boundary = account.state.get("from")
    if boundary is None:
        return result
    try:
        records, conflicts = _account_records(account.home, max(start, boundary), end,
                                               business=account.business) if boundary < end else ([], 0)
    except (OSError, ValueError, sqlite3.Error):
        result["warning"] = "暂时无法核对本机用量；官方额度独立保留。"
        return result
    note = "仅统计首次核验当前登录后的本机记录，不含其他设备。"
    if conflicts:
        note += f" 有 {conflicts} 条冲突请求未纳入。"
    result["usage"] = _range_summary(records, start, end, WINDOWS[selected["id"]][2], note)
    if include_events:
        result["_events"] = records
    return result


def _titles(home, ids):
    titles = {}
    with closing(sqlite3.connect((home / "state_5.sqlite").as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        ids = sorted(ids)
        for offset in range(0, len(ids), 300):
            batch = ids[offset:offset+300]
            values = ",".join("?" for _ in batch)
            for key, title in db.execute(f"SELECT id, title FROM threads WHERE id IN ({values})", batch):
                titles[key] = str(title or "")[:100]
    return titles


def _final_items(home, records):
    pairs = sorted({(row["thread"], row["turn"]) for row in records
                    if ID.fullmatch(row["thread"]) and ID.fullmatch(row["turn"]) and not row.get("message")})
    if not pairs:
        return {}
    params = [value for pair in pairs for value in pair]
    values = ",".join("(?,?)" for _ in pairs)
    with closing(sqlite3.connect((home / "thread_history_1.sqlite").as_uri() + "?mode=ro",
                                uri=True, timeout=1)) as db:
        return {(a,b): c for a,b,c in db.execute(f"""
            WITH wanted(thread,turn) AS (VALUES {values})
            SELECT t.thread_id,t.turn_id,t.final_agent_item_id FROM thread_turns t
              JOIN wanted w ON t.thread_id=w.thread AND t.turn_id=w.turn
              WHERE t.status='completed' AND t.final_agent_item_id IS NOT NULL
        """, params)}


@lru_cache(maxsize=160)
def _fingerprints(path, owner, signature):
    result = defaultdict(dict)
    fields = ("input_tokens", "output_tokens", "cached_input_tokens",
              "cache_write_input_tokens", "reasoning_output_tokens", "total_tokens")
    for event in _events(path, owner, signature):
        if event["type"] != "token_usage_record":
            continue
        data = event["payload"]
        raw = data.get("usage")
        rid = data.get("response_id")
        if not isinstance(raw, dict) or not isinstance(rid, str):
            continue
        fingerprint = projection_key({k: raw.get(k, 0) for k in fields}, fields)
        stamp = parse_timestamp(event["timestamp"])
        if fingerprint is None or stamp is None:
            continue
        group = result[fingerprint]
        key = (owner, data["turn_id"], rid)
        group[key] = min(group.get(key, stamp), stamp)
    return result


def request_timings(home, records, signature):
    """One timing projection for both scopes and the session speed summary."""
    home = Path(home).resolve()
    scopes = {}

    def original_requests(owner, fingerprint):
        if owner not in scopes:
            try:
                path = rollout_path(home, owner)
                if path is not None:
                    st = path.stat()
                    scopes[owner] = _fingerprints(path, owner, (st.st_mtime_ns, st.st_size, st.st_ino))
                else:
                    scopes[owner] = {}
            except (OSError, ValueError, sqlite3.Error):
                scopes[owner] = {}
        return scopes[owner].get(fingerprint)

    return match_requests(records, signature, original_requests)


def events_page(home, records, search, model, thread, page, per_page=36, *, timing_signature=()):
    """Project the same record set as the originating stats, with stable pagination."""
    home = Path(home).resolve()
    owners = {r["thread"] for r in records}
    try:
        titles = _titles(home, owners) if owners else {}
    except sqlite3.Error:
        titles = {}  # IDs still identify records when native titles are unavailable.
    labels = {key: titles.get(key) or key[:8] for key in owners}
    models = sorted({r["model"] for r in records})
    query = search.casefold().split()
    matched = []
    for row in records:
        if (model and row["model"] != model) or (thread and row["thread"] != thread):
            continue
        if query:
            timestamp = datetime.fromtimestamp(row["at"]).strftime("%Y/%m/%d %H:%M:%S")
            haystack = " ".join((row["id"], row["model"], labels[row["thread"]], row["thread"],
                                 row["turn"], timestamp, timestamp.replace("/", "-"))).casefold()
            if not all(part in haystack for part in query):
                continue
        matched.append(row)
    matched.sort(key=lambda r: (r["at"], r["id"]), reverse=True)
    pages = max(1, math.ceil(len(matched) / per_page))
    page = min(max(1, page), pages)
    visible = matched[(page - 1)*per_page:page*per_page]
    timings = request_timings(home, visible, timing_signature) if timing_signature else {}
    try:
        finals = _final_items(home, visible)
    except sqlite3.Error:
        finals = {}  # Older local history can expose usage without a reply anchor.
    return dict(page=page, pages=pages, count=len(matched), sourceCount=len(records), models=models,
                threads=sorted(labels.items(), key=lambda item: (item[1].casefold(), item[0])),
                rows=[{**row, **timings.get(request_key(row), {}),
                       "chat": labels[row["thread"]],
                       "message": row.get("message") or finals.get((row["thread"],row["turn"]))}
                      for row in visible])
