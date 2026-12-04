"""Cache only accounting events, never conversation text or tool output."""

import hashlib
import json
import re
import sqlite3
from pathlib import Path

from .storage import write_json
from .quota_model import read_jsonl

CACHE_VERSION = 5


def recent_thread_ids(codex_home: Path, since: float) -> set[str]:
    """Supplement stale Windows file times with Codex's activity index."""
    database = codex_home / "state_5.sqlite"
    connection = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=1)
    try:
        return {str(row[0]) for row in connection.execute(
            "SELECT id FROM threads WHERE updated_at >= ?", (int(since),)
        )}
    finally:
        connection.close()


def runtime_turn_tiers(codex_home: Path, thread_ids: set[str] | None = None) -> dict[tuple[str, str], str]:
    """Read per-turn execution metadata; never retain runtime log bodies."""
    database = codex_home / "logs_2.sqlite"
    if not database.is_file() or thread_ids == set():
        return {}
    tiers: dict[tuple[str, str], set[str]] = {}
    turn_pattern = re.compile(r"\bturn_id=([0-9a-f-]{36})\b")
    tier_pattern = re.compile(r'"service_tier"\s*:\s*"([a-z]+)"')
    try:
        connection = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=1)
        try:
            ids = sorted(thread_ids) if thread_ids is not None else None
            batches = [ids[i:i + 500] for i in range(0, len(ids), 500)] if ids is not None else [None]
            for batch in batches:
                query = "SELECT thread_id, feedback_log_body FROM logs WHERE target = 'feedback_tags'"
                if batch is not None:
                    query += " AND thread_id IN (" + ",".join("?" for _ in batch) + ")"
                for thread_id, body in connection.execute(query, batch or []):
                    turn = turn_pattern.search(body or "")
                    values = tier_pattern.findall(body or "")
                    if thread_id and turn and values:
                        tiers.setdefault((thread_id, turn[1]), set()).update(values)
        finally:
            connection.close()
    except sqlite3.Error:
        return {}  # Rollout evidence still works when runtime logs are unavailable.
    return {key: next(iter(values)) if len(values) == 1 else "unknown" for key, values in tiers.items()}


def apply_runtime_tiers(items: list[dict], tiers: dict[tuple[str, str], str]) -> bool:
    meta = next((item["payload"] for item in items if item["type"] == "session_meta"), {})
    thread_id = str(meta.get("id") or "")
    changed = False
    for item in items:
        payload = item["payload"]
        key = (thread_id, str(payload.get("turn_id") or ""))
        if key in tiers and payload.get("_runtime_service_tier") != tiers[key]:
            payload["_runtime_service_tier"] = tiers[key]
            changed = True
    return changed


def accounting_items(path: Path, cache_dir: Path | None = None,
                     turn_tiers: dict[tuple[str, str], str] | None = None) -> list[dict]:
    before = path.stat()
    signature = [before.st_size, before.st_mtime_ns, before.st_ino]
    cache_path = None
    if cache_dir is not None:
        cache_path = cache_dir / (hashlib.sha256(str(path.resolve()).encode()).hexdigest() + ".json")
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            cached_items = cached.get("items")
            if (cached.get("schema_version") == CACHE_VERSION and cached.get("signature") == signature
                    and isinstance(cached_items, list)
                    and all(isinstance(item, dict) and isinstance(item.get("payload"), dict) for item in cached_items)
                    # Older entries lack session_source; reparse while the rollout still exists.
                    and all("session_source" in item["payload"] for item in cached_items
                            if item.get("type") == "session_meta")):
                if apply_runtime_tiers(cached_items, turn_tiers or {}):
                    try:
                        write_json(cache_path, {"schema_version": CACHE_VERSION, "signature": signature, "items": cached_items})
                    except OSError:
                        pass
                return cached_items
        except (OSError, ValueError, KeyError, AttributeError):
            pass
    items = []
    for index, item in enumerate(read_jsonl(path)):
        kind = item.get("type")
        payload = item.get("payload") or {}
        if not isinstance(payload, dict):
            continue
        if kind == "session_meta":
            source = payload.get("source") or {}
            subagent_source = source.get("subagent") if isinstance(source, dict) else None
            subagent_kind = None
            if isinstance(subagent_source, dict):
                if isinstance(subagent_source.get("thread_spawn"), dict):
                    subagent_kind = "thread_spawn"
                elif subagent_source.get("other"):
                    subagent_kind = str(subagent_source.get("other"))
            payload = {key: payload.get(key) for key in (
                "id", "thread_source", "parent_thread_id", "agent_nickname", "agent_path"
            )}
            payload["subagent_kind"] = subagent_kind
            payload["session_source"] = source.strip().lower() if isinstance(source, str) else None
        elif kind == "turn_context":
            payload = {key: payload.get(key) for key in ("turn_id", "model", "service_tier")}
        elif kind == "token_usage_record":
            payload = {key: payload.get(key) for key in ("response_id", "turn_id", "usage")}
        elif kind == "event_msg" and payload.get("type") == "thread_settings_applied":
            settings = payload.get("thread_settings") or {}
            payload = {"type": "thread_settings_applied", "model": settings.get("model"),
                       "service_tier": settings.get("service_tier")}
        elif kind == "event_msg" and payload.get("type") == "task_started":
            payload = {"type": "task_started", "turn_id": payload.get("turn_id")}
        elif kind == "event_msg" and payload.get("type") == "token_count":
            payload = {"type": "token_count", "rate_limits": payload.get("rate_limits"),
                       "info": {"last_token_usage": (payload.get("info") or {}).get("last_token_usage")}}
        else:
            continue
        items.append({"type": kind, "timestamp": item.get("timestamp"), "payload": payload, "_source_index": index})
        if kind == "session_meta":
            thread_source = payload.get("thread_source")
            if thread_source not in ("user", "subagent") or (
                thread_source == "subagent" and payload.get("subagent_kind") == "guardian"
            ):
                break
    apply_runtime_tiers(items, turn_tiers or {})
    after = path.stat()
    if cache_path is not None and signature == [after.st_size, after.st_mtime_ns, after.st_ino]:
        try:
            write_json(cache_path, {"schema_version": CACHE_VERSION, "signature": signature, "items": items})
        except OSError:
            pass  # A cache failure must not prevent an uncached report.
    return items
