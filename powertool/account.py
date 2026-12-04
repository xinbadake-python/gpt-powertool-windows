"""Bind observations to one native Codex login and run the existing estimators."""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import time
from datetime import datetime, timezone

from . import native
from .analyze_usage import SwitchEvent, analyze
from .quota_model import MIN_CALIBRATION_SPAN_PERCENT, WINDOW_MATCH_TOLERANCE_SECONDS, WINDOW_OVERLAP_RATIO_FOR_DRIFT
from .storage import atomic_write, read_json, write_json

WINDOWS = {"5h": ("5 小时", 300, 900, "window_rows", "five_hour_estimate"),
           "7d": ("每周", 10080, 3600, "cycle_rows", "seven_day_estimate")}


def stamp(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def rate_limits(windows):
    def item(key):
        if key not in windows:
            return {}
        w = windows[key]
        return {"used_percent": w["used"], "resets_at": w["reset"], "window_minutes": WINDOWS[key][1]}
    return {"primary": item("5h"), "secondary": item("7d")}


class Account:
    def __init__(self, home, data, executable=None):
        self.home, self.data, self.executable = home, data, executable
        self.state_path = data / "quota.json"
        self.state = read_json(self.state_path, {})
        if self.state and self.state.get("home") != str(home):
            self.state = {}
        self.estimates = None
        self.error = None
        self.business = self.state.get("quota", {}).get("plan") in {"team", "business"}

    def _scope(self, identity, plan):
        key_path = self.data / "privacy-key.bin"
        try:
            key = key_path.read_bytes()
        except FileNotFoundError:
            key = secrets.token_bytes(32)
            atomic_write(key_path, key)
        text = json.dumps([str(self.home), identity.casefold().strip(), plan], ensure_ascii=False)
        return hmac.new(key, text.encode("utf-8"), hashlib.sha256).hexdigest()

    def refresh(self):
        try:
            quota, identity = native.query(self.home, self.data / "app-server", self.executable)
        except (OSError, RuntimeError, ValueError) as exc:
            self.error = str(exc)
            return False
        self.error = None
        self.estimates = None
        self.business = quota["plan"] in {"team", "business"}
        at = quota["observed"]
        # Account RPC identifies a ChatGPT login by email, not the underlying
        # workspace ID. This release keeps one verified login per Codex home.
        if not identity:
            self.state = {"quota": quota}
            return True
        scope = self._scope(identity, quota["plan"])
        state = self.state if self.state.get("scope") == scope else {}
        floor = at - 8 * 86400
        observations = [item for item in state.get("observations", []) if item[0] >= floor]
        observations.append([at, rate_limits(quota["windows"])])
        self.state = {"scope": scope, "home": str(self.home), "from": state.get("from", at),
                      "quota": quota, "observations": observations}
        write_json(self.state_path, self.state)
        return True

    def estimate_windows(self, now):
        if self.estimates is not None:
            return self.estimates
        estimate = {}
        state = self.state
        if not state.get("scope"):
            return estimate
        active = {key: w for key, w in state["quota"]["windows"].items() if w["reset"] and w["reset"] > now}
        if not active:
            return estimate
        start = state["from"]
        floor = max(start, min(
            w["reset"] - WINDOWS[key][1]*60 - max(WINDOW_MATCH_TOLERANCE_SECONDS,
                   round(WINDOWS[key][1]*60 * (1-WINDOW_OVERLAP_RATIO_FOR_DRIFT)))
            for key,w in active.items()))
        events = [(at, 1, "CURRENT", stamp(at), {"rate_limits": sample, "_source": "app_server", "_model": "mixed"})
                  for at, sample in state["observations"] if floor <= at <= now]
        baseline = SwitchEvent(start, stamp(start), "CURRENT", "instance_baseline", state["scope"])
        result = analyze(self.home, [baseline], {}, as_of=now, observations=events, use_activity_index=True,
                         data_since=floor, business=self.business)["accounts"]["CURRENT"]
        for key, w in active.items():
            _, _, _, rows, field = WINDOWS[key]
            reset = w["reset"]
            matches = []
            for row in result[rows]:
                end = row["window_end"]
                entry = row.get(field) or {}
                if (row.get("effective_end", end) > now and abs(end-reset) <= WINDOW_MATCH_TOLERANCE_SECONDS
                        and abs((entry.get("latest_reset_at") or end)-reset) <= WINDOW_MATCH_TOLERANCE_SECONDS):
                    matches.append(entry)
            if len(matches) != 1:
                estimate[key] = {"status": "insufficient", "span": 0}
                continue
            entry, = matches
            span = entry.get("observed_percent_span") or 0
            full_tokens = entry.get("estimated_full_window_tokens")
            full_usd = entry.get("estimated_full_window_api_equivalent_usd")
            if span < MIN_CALIBRATION_SPAN_PERCENT or not (full_tokens or full_usd):
                estimate[key] = {"status": "insufficient", "span": span}
                continue
            fraction = w["remaining"] / 100
            estimate[key] = {"status": "estimated", "span": span, "fullTokens": full_tokens, "fullUsd": full_usd,
                "remainingTokens": full_tokens * fraction if full_tokens else None,
                "remainingUsd": full_usd * fraction if full_usd else None,
                "observedAt": datetime.fromisoformat(entry["calibration_observed_at"]).timestamp(),
                "tokenUnavailable": entry.get("token_unavailable_reason")}
        self.estimates = estimate
        return estimate

    def snapshot(self, refresh=False):
        fresh = self.refresh() if refresh else False
        now = time.time()
        quota = self.state.get("quota", {})
        at = quota.get("observed")
        windows = []
        warning = None
        try:
            estimated = self.estimate_windows(now)
        except (OSError, ValueError, RuntimeError):
            estimated = {}
            warning = "无法读取统计样本；官方额度仍可查看。"
        except sqlite3.Error:
            estimated = {}
            warning = "本机统计索引暂不可读；官方额度仍可查看。"
        for key, w in quota.get("windows", {}).items():
            label, duration, *_ = WINDOWS[key]
            reset = w["reset"]
            row = {"id": key, "label": label, "remaining": w["remaining"], "resetAt": reset,
                   "startAt": reset - duration*60 if reset else None, "minutes": duration, "refreshedAt": at,
                   "cached": not fresh, "expired": bool(reset and reset <= now)}
            if key in estimated:
                row["capacity"] = estimated[key]
            windows.append(row)
        return {"windows": windows, "refreshedAt": at, "cached": not fresh, "error": self.error,
                "warning": warning, "usage": None}
