"""Windows local Codex usage panel for a verified desktop instance."""
import json
import re
import sqlite3
import sys
from pathlib import Path
from time import monotonic, time

from .turn_usage import ID, completed_desktop_turns, session_usage

from .overview import account_snapshot, events_page, pricing_business, request_timings
from .timing import read_timing
from .request_timing import capture_signature, request_key, summarize_requests
from . import capture

BADGES = "window.__codexLocalReplyUsageV1"
PANEL = "window.__codexUsagePanelV1"
EXPECTED = (OSError, ValueError, sqlite3.Error)
ACCOUNT_ERRORS = (RuntimeError,) + EXPECTED
TURN_POLL_SECONDS = 3
AUTO_REFRESH_SECONDS = 30


def js_data(value):
    return json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":"))


def instance_capture_signature(profile):
    try:
        return capture_signature(capture.capture_directory(profile["data"]))
    except OSError:
        return ()


def session_snapshot(profile, thread):
    home = Path(profile["home"])
    badges, totals = session_usage(home, thread, business=pricing_business(profile), include_events=True)
    try:
        timings = read_timing(home, thread)
    except EXPECTED:
        timings = {"timingNote": "暂时无法读取本机测速记录。"}
    events = totals["_events"]
    signature = instance_capture_signature(profile)
    metrics = request_timings(home, events, signature)
    totals["_events"] = [{**row, **metrics.get(request_key(row), {})} for row in events]
    timings.update(summarize_requests(totals["_events"]))
    # Missing/legacy native projection is not a measured zero-use session.
    if not totals["measuredTurns"]:
        for field in ("requests", "input", "output", "cached", "tokens", "pricedRequests"):
            totals[field] = None
        if not totals["turns"]:
            totals["turns"] = None
    return badges, {**totals, **timings}


class PanelHost:
    def __init__(self, profile, workers):
        self.profile = profile
        self.workers = workers
        self.sessions = {}
        self.session_jobs = {}
        self.account_job = None
        self.account_data = None
        self.account_error = None
        self.next_account_read = 0
        self.live_read_at = None
        self.refresh_kind = None
        self.pending_refresh = False
        self.pending_auto_refresh = False
        self.next_auto_refresh = 0
        self.live_started_at = 0
        self.turn_check = None
        self.next_turn_check = 0
        self.turn_watermark = int(time()) + 1  # Do not treat startup history as a completed turn.
        self.seen_at_watermark = set()
        self.auto_refresh_error = None
        self.event_page = None

    def observe_turns(self):
        if self.turn_check and self.turn_check.done():
            try:
                rows = self.turn_check.result()
                self.auto_refresh_error = None
            except EXPECTED:
                rows = []
                self.auto_refresh_error = "暂时无法检测聊天是否结束，仍可手动刷新额度。"
            self.turn_check = None
            if rows:
                self.pending_auto_refresh |= any(
                    at >= self.live_started_at and
                    (at > self.turn_watermark or (thread, turn) not in self.seen_at_watermark)
                    for at, thread, turn in rows
                )
                latest = rows[-1][0]
                if latest > self.turn_watermark:
                    self.turn_watermark = latest
                    self.seen_at_watermark.clear()
                self.seen_at_watermark.update((thread, turn) for at, thread, turn in rows if at == latest)
        now = monotonic()
        if not self.turn_check and now >= self.next_turn_check:
            self.turn_check = self.workers.submit(completed_desktop_turns, Path(self.profile["home"]),
                                                  self.turn_watermark)
            self.next_turn_check = now + TURN_POLL_SECONDS

    def finish_jobs(self):
        self.observe_turns()
        for thread, job in list(self.session_jobs.items()):
            if not job.done():
                continue
            try:
                badges, session = job.result()
                self.sessions[thread] = (monotonic(), badges, session, None)
            except EXPECTED as error:
                self.sessions[thread] = (monotonic(), [], None, "暂时无法读取本机会话用量。")
                print(f"会话用量暂不可用：{type(error).__name__}", file=sys.stderr, flush=True)
            del self.session_jobs[thread]
        if self.account_job and self.account_job[2].done():
            selection, refresh_kind, job = self.account_job
            try:
                result = job.result()
                if refresh_kind:
                    self.live_read_at = result.get("refreshedAt") if not result.get("cached") else None
                    self.refresh_kind = refresh_kind if self.live_read_at is not None else None
                if (self.live_read_at is not None and self.live_read_at == result.get("refreshedAt")
                        and not result.get("error")):
                    result = {**result, "cached": False, "refreshKind": self.refresh_kind}
                self.account_data = (selection, result)
                self.account_error = None
            except ACCOUNT_ERRORS as error:
                self.account_error = "暂时无法读取当前账号额度或本机用量。"
                print(f"额度或本机用量暂不可用：{type(error).__name__}", file=sys.stderr, flush=True)
            self.next_account_read = monotonic() + 12
            self.account_job = None

    def schedule_account(self, now, selection=None, show_account=False, refresh=False, initial=False):
        self.pending_refresh |= refresh and show_account
        refresh_kind = "manual" if self.pending_refresh else (
            "auto" if self.pending_auto_refresh and now >= self.next_auto_refresh else "initial" if initial else None
        )
        wrong_window = self.account_data and selection not in (
            None, self.account_data[0], self.account_data[1].get("selected"))
        if not self.account_job and (refresh_kind or (show_account and (wrong_window or now >= self.next_account_read))):
            if refresh_kind:
                self.pending_refresh = self.pending_auto_refresh = False
                self.next_auto_refresh = now + AUTO_REFRESH_SECONDS
                self.live_started_at = int(time())
            job = self.workers.submit(account_snapshot, self.profile, selection, refresh=bool(refresh_kind),
                                      include_events=True)
            self.account_job = (selection, refresh_kind, job)

    def render(self, client, state, refresh, capture_receipt):
        now = monotonic()
        thread = state.get("thread")
        if not isinstance(thread, str) or not ID.fullmatch(thread):
            thread = None
        seen, badges, session, error = self.sessions.get(thread, (0, [], None, None))
        if (thread is not None and now - seen >= 3 and thread not in self.session_jobs
                and len(self.session_jobs) < 2):
            self.session_jobs[thread] = self.workers.submit(session_snapshot, self.profile, thread)
        for stale in [key for key, entry in self.sessions.items() if now - entry[0] > 90]:
            del self.sessions[stale]

        selection = state.get("window")
        if not isinstance(selection, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", selection):
            selection = None
        mode = state.get("mode")
        scope = "window" if state.get("eventScope") == "window" else "session"
        show_account = mode == "overview" or (mode == "events" and scope == "window")
        self.schedule_account(now, selection, show_account, refresh)
        raw_account = self.account_data[1] if self.account_data else None
        account = None if raw_account is None else {k: v for k, v in raw_account.items() if k != "_events"}
        if account and self.account_job and selection not in (None, account.get("selected")):
            account = {**account, "selected": selection, "usage": None}
        events = None
        capture_state = None
        if mode == "events":
            try:
                capture_state = capture.status(self.profile["data"])
            except OSError:
                capture_state = {"enabled": False, "active": False, "error": "暂时无法读取持续计时状态。"}
            if capture_receipt:
                capture_state = {**capture_state, **capture_receipt}
            source = session if scope == "session" else raw_account
            if scope == "window" and account and account.get("usage") is None:
                source = None
            events = self.event_projection(source, state, scope, thread, selection)
        native_session = None if session is None else {k: v for k, v in session.items() if k != "_events"}
        client.evaluate(BADGES + ".update(" + js_data(badges) + ")")
        payload = dict(alias=None, thread=thread, session=native_session, account=account, events=events, capture=capture_state, busy=self.account_job is not None,
                       autoRefreshError=self.auto_refresh_error, error=self.account_error if show_account else error)
        client.evaluate(PANEL + ".update(" + js_data(payload) + ")")

    def event_projection(self, source, state, scope, thread, window):
        search = state.get("eventSearch")
        model = state.get("eventModel")
        owner = state.get("eventThread")
        page = state.get("eventPage")
        criteria = (scope, thread, window, search[:120] if isinstance(search, str) else "",
                    model[:120] if isinstance(model, str) else "",
                    owner if isinstance(owner, str) and ID.fullmatch(owner) and scope == "window" else "",
                    page if type(page) is int and page > 0 else 1)
        if source is None or "_events" not in source:
            self.event_page = None
            return None
        timing = instance_capture_signature(self.profile) if scope == "window" else ()
        if (self.event_page is None or self.event_page[0] is not source
                or self.event_page[1:3] != (criteria, timing)):
            result = events_page(self.profile["home"], source["_events"], *criteria[3:],
                                 timing_signature=timing)
            self.event_page = (source, criteria, timing, dict(query=list(criteria), **result))
        return self.event_page[3]

