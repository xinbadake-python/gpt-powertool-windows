"""Read accounting for final replies from a local paginated Codex history.

The native turn projection, not file order or chat text, selects the surviving
turn and its final item. Its byte and ordinal ranges bound every log read.
"""
import json
import re
import sqlite3
from contextlib import closing
from functools import lru_cache
from pathlib import Path


ID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
ROLLOUT = re.compile(r"rollout-[0-9T:-]+-(" + ID.pattern + r")\.jsonl")


def _read_db(path):
    return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1))


def _allowed_file(home, path):
    path = path.resolve()
    # The Windows app-server can index a resolved local drive with the
    # extended-length prefix after reopening. Compare the same resolved path
    # spelling while preserving the existing containment/type checks.
    prefix = chr(92) * 2 + "?" + chr(92)
    spelling = str(path)
    if spelling.startswith(prefix) and re.match(r"[a-zA-Z]:", spelling[4:]):
        path = Path(spelling[4:])
    if (not ROLLOUT.fullmatch(path.name) or not any(
        path.is_relative_to(home / root) for root in ("sessions", "archived_sessions")
    )):
        raise ValueError("unrecognized Codex rollout location")
    return path


def completed_desktop_turns(home, since):
    """Read completed user turns from this instance, including chats in the background."""
    # The native Desktop stores its interactive threads with source='vscode'.
    with _read_db(home / "thread_history_1.sqlite") as db:
        db.execute("ATTACH DATABASE ? AS activity", ((home / "state_5.sqlite").as_uri() + "?mode=ro",))
        return db.execute("""
            SELECT turn.completed_at, turn.thread_id, turn.turn_id
            FROM thread_turns AS turn
            JOIN activity.threads AS thread ON turn.thread_id = thread.id
            WHERE turn.completed_at >= ? AND turn.status = 'completed'
            AND turn.first_user_item_id IS NOT NULL AND turn.final_agent_item_id IS NOT NULL
            AND turn.root_turn_id = turn.turn_id
            AND thread.thread_source = 'user' AND thread.source = 'vscode'
            ORDER BY turn.completed_at
            """, (since,)).fetchall()


def rollout_path(home, thread):
    with _read_db(home / "state_5.sqlite") as db:
        row = db.execute("SELECT rollout_path FROM threads WHERE id=?", (thread,)).fetchone()
    return _allowed_file(home, Path(row[0])) if row and row[0] else None


def _segments(home, path, thread):
    """Newest first; bound each parent by the exact native fork boundary."""
    seen = set()
    stop = limit = None
    result = []
    while path not in seen:
        seen.add(path)
        stat = path.stat()
        with path.open("rb") as source:
            header = json.loads(source.readline())
        meta = header.get("payload", {})
        if (header.get("type") != "session_meta" or meta.get("history_mode") != "paginated"
                or (not result and meta.get("id") != thread)):
            break
        first = header.get("ordinal")
        if type(first) is not int or (limit is not None and limit > stat.st_size):
            break
        fork, cutoff = meta.get("forked_from_id"), meta.get("forked_from_ordinal_exclusive")
        result.append((path, meta.get("id"), fork, cutoff, first, stop, stat.st_size if limit is None else limit,
                       (stat.st_ino, stat.st_mtime_ns, stat.st_size)))
        base = meta.get("history_base")
        if not isinstance(base, dict):
            break
        physical = base.get("thread_id")
        stop, limit = base.get("end_ordinal_exclusive"), base.get("end_byte_offset")
        if (not isinstance(physical, str) or not ID.fullmatch(physical) or stop != first
                or type(limit) is not int or limit <= 0):
            break
        parent_name = "rollout-*-" + physical + ".jsonl"
        paths = list((home / "sessions").glob("*/*/*/" + parent_name))
        paths.extend((home / "archived_sessions").glob(parent_name))
        if len(paths) != 1:
            break
        path = _allowed_file(home, paths[0])
    return result


@lru_cache(maxsize=128)
def _summary(path, signature, start, end, first, last, turn, final_id, allowed_owners):
    # Only the compact result is cached. The signature invalidates rewritten
    # segments. A fresh native projection is consulted on every load.
    model = owner = None
    sealed_reply = final_id is not None
    tier = "unknown"
    requests = {}
    total = 0
    got_final = False
    with path.open("rb") as source:
        source.seek(start)
        ordinal = first - 1
        while source.tell() < end:
            ordinal += 1
            raw = source.readline(end - source.tell())
            if not raw.endswith(b"\n"):
                if last is None:
                    break  # The current writer may be mid-line.
                return None
            event = json.loads(raw)
            data = event.get("payload") or {}
            if event.get("ordinal") != ordinal or not isinstance(data, dict):
                return None
            kind, subtype = event.get("type"), data.get("type")
            if ordinal == first and not (kind == "event_msg" and subtype == "task_started"
                                         and data.get("turn_id") == turn):
                return None
            if sealed_reply and ordinal == last and not (kind == "event_msg" and subtype == "task_complete"
                                        and data.get("turn_id") == turn):
                return None
            if kind == "event_msg" and subtype == "task_started":
                settings = data.get("thread_settings") or data.get("settings") or {}
                tier = data.get("service_tier") or settings.get("service_tier") or tier
            if kind == "turn_context" and data.get("turn_id") == turn:
                name = data.get("model")
                if not isinstance(name, str) or not name or (model and name != model):
                    return None
                model = name
                tier = data.get("service_tier") or tier
            if not sealed_reply and kind == "event_msg" and subtype == "task_started" and ordinal != first:
                break  # Never walk into another turn past an open projection.
            if sealed_reply and kind == "event_msg" and subtype == "item_completed":
                item = data.get("item") or {}
                if (data.get("turn_id") == turn and item.get("type") == "AgentMessage"
                        and item.get("phase") == "final_answer"):
                    if item.get("id") != final_id or not data.get("thread_id"):
                        return None
                    if owner and owner != data["thread_id"]:
                        return None
                    owner = data["thread_id"]
                    got_final = True
            if kind != "token_usage_record" or data.get("turn_id") != turn:
                continue
            response = data.get("response_id")
            thread_id = data.get("thread_id")
            usage = data.get("usage") or {}
            count = usage.get("total_tokens")
            breakdown = tuple((key, usage.get(key, 0)) for key in (
                "total_tokens", "input_tokens", "output_tokens", "cached_input_tokens",
                "cache_write_input_tokens", "reasoning_output_tokens"))
            checkpoint = (data.get("turn_token_usage") or {}).get("total_tokens") if sealed_reply else None
            part = (count, checkpoint, breakdown)
            if (not isinstance(response, str) or not response
                    or not isinstance(thread_id, str) or not ID.fullmatch(thread_id)
                    or (owner and owner != thread_id) or type(count) is not int or count < 0
                    or (sealed_reply and type(checkpoint) is not int)):
                return None
            owner = thread_id
            if response in requests:
                if requests[response][0] != part:
                    return None
            else:
                total += count
                if sealed_reply and total != checkpoint:
                    return None
                requests[response] = part, event.get("timestamp")
        if last is not None and (source.tell() != end or ordinal != last):
            return None
    if (got_final and model or not sealed_reply) and requests and owner in allowed_owners:
        return model, len(requests), total, tuple(
            (owner, response, ts, model, tier, data[-1]) for response, (data, ts) in requests.items()
        )
    return None


def _measure(codex_home: Path, thread_id: str, *, turn_ids=None, limit=None) -> tuple[dict, int]:
    """Completed turns indexed by turn ID; fields: message_id, model, requests, tokens.

    Missing/ambiguous identities and non-paginated sessions yield no badges.
    limit selects the newest completed native turns across the branch before
    turn_ids restricts reads to the mounted replies. Incomplete measurements
    are not replaced with data for a different older turn.
    Unavailable local files/SQLite errors propagate to the host.
    """
    if not isinstance(thread_id, str) or not ID.fullmatch(thread_id):
        return {}, 0
    if limit is not None and (type(limit) is not int or limit < 0):
        raise ValueError("limit must be a nonnegative integer")
    home = Path(codex_home).resolve()
    path = rollout_path(home, thread_id)
    if path is None:
        return {}, 0
    segments = _segments(home, path, thread_id)
    result, selected = {}, set()
    with _read_db(home / "thread_history_1.sqlite") as db:
        for segpath, owner, fork, cutoff, low, high, byte_limit, signature in segments:
            if limit is not None and len(selected) >= limit:
                break
            # Referenced forks project inherited turns under the original
            # owner, not under the child. Only accept complete parent slices
            # inside its native byte/ordinal prefix and match their final
            # item ID again in the renderer before attaching a badge.
            turns = db.execute("""
            SELECT turn_id, final_agent_item_id, rollout_ordinal, rollout_end_ordinal,
                   rollout_byte_offset, rollout_end_byte_offset
            FROM thread_turns WHERE thread_id=? AND status='completed'
            AND final_agent_item_id IS NOT NULL AND rollout_ordinal >= ?
            AND (? IS NULL OR rollout_end_ordinal < ?) AND rollout_end_byte_offset <= ?
            ORDER BY rollout_ordinal DESC LIMIT ?
            """, (owner, low, high, high, byte_limit, -1 if limit is None else limit))
            for turn, final_id, first, last, start, end in turns:
                if limit is not None and len(selected) >= limit:
                    break
                if turn in selected:
                    continue
                selected.add(turn)
                if turn_ids is not None and turn not in turn_ids:
                    continue
                if (not isinstance(final_id, str) or not final_id
                        or any(type(n) is not int for n in (first, last, start, end))
                        or not (first <= last and 0 <= start < end)):
                    continue
                # In a paginated copy, cross-thread usage is eligible only if
                # that original owner and fork boundary are explicitly saved.
                owners = (owner, fork) if type(cutoff) is int and last < cutoff else (owner,)
                summary = _summary(segpath, signature, start, end, first, last, turn, final_id, owners)
                if summary:
                    model, requests, tokens, records = summary
                    result[turn] = (dict(message_id=final_id, model=model, requests=requests, tokens=tokens), records)
    return result, len(selected)


def load_usage(codex_home: Path, thread_id: str, *, turn_ids=None, limit=None) -> dict:
    measured, _ = _measure(codex_home, thread_id, turn_ids=turn_ids, limit=limit)
    return {turn: item for turn, (item, _) in measured.items()}


def _unbadged_requests(home, thread, measured):
    """Read the remaining native request history independently of reply confirmation."""
    path = rollout_path(home, thread)
    if path is None:
        return
    with _read_db(home / "thread_history_1.sqlite") as db:
        for segpath, owner, fork, cutoff, low, high, byte_limit, signature in _segments(home, path, thread):
            entries = db.execute("""
                SELECT turn_id, status, rollout_ordinal, rollout_end_ordinal,
                       rollout_byte_offset, rollout_end_byte_offset
                FROM thread_turns WHERE thread_id=?
                AND rollout_ordinal >= ? AND (? IS NULL OR rollout_end_ordinal < ?)
                ORDER BY rollout_ordinal
            """, (owner, low, high, high))
            for turn, status, first, last, start, end in entries:
                if turn in measured:
                    continue
                if type(first) is not int or type(start) is not int or not 0 <= start < byte_limit:
                    continue
                if last is None and end is None and high is None and status == "inProgress":
                    end = byte_limit
                elif type(last) is not int or type(end) is not int or not (first <= last and start < end <= byte_limit):
                    continue
                owners = (owner, fork) if type(cutoff) is int and last is not None and last < cutoff else (owner,)
                summary = _summary(segpath, signature, start, end, first, last, turn, None, owners)
                if summary:
                    yield turn, summary[3]


def session_usage(codex_home, thread_id, *, business=False, include_events=False):
    """Separately project finished reply totals and the conversation's request history."""
    from .overview import request_record, summarize
    from .request_timing import request_key
    from .usage_cache import runtime_turn_tiers

    home = Path(codex_home).resolve()
    measured, turns = _measure(home, thread_id)
    if not isinstance(thread_id, str) or not ID.fullmatch(thread_id):
        return [], {**summarize([]), "turns": 0, "measuredTurns": 0, **({"_events": []} if include_events else {})}
    finished = [(turn, badge["message_id"], rows) for turn, (badge, rows) in measured.items()]
    pending = [(turn, None, rows) for turn, rows in _unbadged_requests(home, thread_id, measured)] if include_events else []
    tiers = runtime_turn_tiers(home, {r[0] for _, _, rows in finished + pending for r in rows})
    unique, conflicts = {}, set()
    for turn, message, rows in finished + pending:
        for owner, response, timestamp, model, tier, usage in rows:
            tier = tiers.get((owner, turn), tier)
            row = request_record(response, timestamp, model, tier, dict(usage), business=business)
            if row is None:
                continue
            row.update(owner=owner, thread=thread_id, turn=turn, message=message)
            key = request_key(row)
            # Repeated observations of one native response are one request;
            # the same response ID under a different original turn is a conflict.
            previous = unique.setdefault(response, (key, row))
            if previous != (key, row):
                conflicts.add(response)
    records = [row for response, (_, row) in unique.items() if response not in conflicts]
    totals = summarize(row for row in records if row["message"] is not None)
    totals.update(turns=turns, measuredTurns=len(measured))
    if include_events:
        totals["_events"] = records
    badges = [dict(thread=thread_id, turn=turn, **badge) for turn, (badge, _) in measured.items()]
    return badges, totals
