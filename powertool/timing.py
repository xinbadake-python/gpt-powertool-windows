"""Timing evidence available from the native local Codex turn store."""
import json
from functools import lru_cache
from pathlib import Path

from .turn_usage import ID, _allowed_file, _read_db, _segments


# Native tool items, not reasoning, assistant text, or child-agent notices.
# Successful, failed and declined tools all count if the native item completed.
TOOL_ITEMS = frozenset((
    "CommandExecution", "FileChange", "McpToolCall", "DynamicToolCall",
    "WebSearch", "ToolSearch", "ImageGeneration", "ImageView",
    "ExecCommand", "ApplyPatch",
))


def _span(event):
    start, finish = event.get("started_at_ms"), event.get("completed_at_ms")
    if type(start) is int and type(finish) is int and 0 < start <= finish:
        return start, finish
    return None


def _union_ms(ranges):
    """Wall-clock union: an overlapping second contributes only once."""
    total = 0
    end = 0
    for start, finish in sorted(ranges):
        total += max(0, finish - max(start, end))
        end = max(end, finish)
    return total


@lru_cache(maxsize=512)
def _turn_events(path, inode, turn, allowed_owners, final_id, first, last, start, end):
    """Project only timing and item identity from a native sealed byte range.

    Sealed ranges are keyed by inode, turn id, ordinal/byte bounds and final
    message id. Appending to the thread does not invalidate earlier ranges.
    Nothing from prompts, replies, tool arguments or outputs escapes this scan.
    """
    tools = {}
    text = ttft = None
    with path.open("rb") as source:
        source.seek(start)
        for ordinal in range(first, last + 1):
            raw = source.readline(end - source.tell())
            if not raw.endswith(b"\n"):
                return None
            try:
                line = json.loads(raw)
            except (ValueError, UnicodeError):
                return None
            if line.get("ordinal") != ordinal:
                return None
            if line.get("type") != "event_msg":
                continue
            data = line.get("payload") or {}
            if data.get("turn_id") != turn:
                continue
            kind = data.get("type")
            if kind == "task_complete" and ordinal == last:
                delay, duration = data.get("time_to_first_token_ms"), data.get("duration_ms")
                if (type(delay) is int and delay >= 0
                        and (type(duration) is not int or delay <= duration)):
                    ttft = delay
            if kind != "item_completed" or data.get("thread_id") not in allowed_owners:
                continue
            item = data.get("item") or {}
            item_id = item.get("id")
            if not isinstance(item_id, str) or not item_id:
                continue
            timing = _span(data)
            if item.get("type") in TOOL_ITEMS:
                if item_id not in tools or timing is not None:
                    tools[item_id] = timing
            elif (item_id == final_id and item.get("type") == "AgentMessage"
                  and item.get("phase") == "final_answer"):
                tokens = data.get("content_token_count")
                # Sub-second completions may be buffer release rather than
                # observable streaming; exclude those instead of spiking rate.
                if type(tokens) is int and tokens > 0 and timing and timing[1] - timing[0] >= 1000:
                    text = (tokens, *timing)
        if source.tell() != end:
            return None
    return tools, text, ttft


def _empty():
    return dict(
        toolSeconds=None, toolCalls=None, ttftSeconds=None,
        textAvgRate=None, textFastestRate=None, textLatestRate=None, textSamples=0,
        textSeconds=None, textEvidence=None,
        timingNote=(
            "答复流速 = 原生最终答复文本 Token ÷ 消息项起止时间，不含推理；"
            "少于 1 秒的样本不测速。"
            "首 Token 延迟取最近有记录的一轮，自该轮开始计。"
            "工具用时只包含有时间记录的原生工具项，重叠区间只计一次。"
        ),
    )


def read_timing(home: Path, thread_id: str) -> dict:
    """Current thread timing summary; null means there is no matching evidence."""
    result = _empty()
    if not isinstance(thread_id, str) or not ID.fullmatch(thread_id):
        return result
    home = Path(home).resolve()
    with _read_db(home / "state_5.sqlite") as db:
        row = db.execute("SELECT rollout_path FROM threads WHERE id=?", (thread_id,)).fetchone()
    if not row or not row[0]:
        return result

    seen, ranges, text_samples, delays = set(), [], [], []
    tool_calls = 0
    segments = _segments(home, _allowed_file(home, Path(row[0])), thread_id)
    with _read_db(home / "thread_history_1.sqlite") as db:
        for path, owner, fork, cutoff, low, high, limit, signature in segments:
            entries = db.execute("""
                SELECT turn_id, final_agent_item_id, rollout_ordinal, rollout_end_ordinal,
                       rollout_byte_offset, rollout_end_byte_offset
                FROM thread_turns WHERE thread_id=? AND rollout_ordinal >= ?
                AND (? IS NULL OR rollout_end_ordinal < ?) AND rollout_end_byte_offset <= ?
                ORDER BY rollout_ordinal DESC
            """, (owner, low, high, high, limit))
            for turn, final_id, first, last, start, end in entries:
                if turn in seen:
                    continue
                seen.add(turn)
                if (any(type(n) is not int for n in (first, last, start, end))
                        or not (first <= last and 0 <= start < end)):
                    continue
                allowed = (owner, fork) if type(cutoff) is int and last < cutoff else (owner,)
                measured = _turn_events(path, signature[0], turn, allowed, final_id, first, last, start, end)
                if measured is None:
                    continue
                tools, sample, delay = measured
                tool_calls += len(tools)
                ranges.extend(span for span in tools.values() if span is not None)
                if sample:
                    text_samples.append(sample)
                if delay is not None:
                    delays.append(delay)
    if tool_calls:
        result["toolCalls"] = tool_calls
    if ranges:
        result["toolSeconds"] = _union_ms(ranges) / 1000
    if delays:
        result["ttftSeconds"] = delays[0] / 1000
    if text_samples:
        tokens, start, finish = max(text_samples, key=lambda sample: sample[2])
        elapsed = sum(end - begin for _, begin, end in text_samples) / 1000
        latest_rate = tokens * 1000 / (finish - start)
        result.update(
            textAvgRate=sum(s[0] for s in text_samples) / elapsed,
            textFastestRate=max(n * 1000 / (b - a) for n, a, b in text_samples),
            textLatestRate=latest_rate,
            textSamples=len(text_samples), textSeconds=elapsed,
            textEvidence=dict(outputTokens=tokens, startedAtMs=start, completedAtMs=finish, rate=latest_rate),
        )
    return result

