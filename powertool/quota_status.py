"""Credential-free quota contract. All status semantics originate here."""
from __future__ import annotations

from datetime import datetime, timezone
import math

CACHE_SECONDS = 60
ERROR_MESSAGES = {
    "identity": "账号身份校验失败，查询已停止；未修改实例登录",
    "prepare query home": "查询环境准备失败",
    "start app-server": "额度查询进程启动失败",
    "initialize": "额度查询初始化失败或超时",
    "account/rateLimits/read": "额度查询失败或超时",
    "auth sync": "凭据同步失败，未修改实例登录",
    "cleanup": "查询环境清理失败，请检查工具输出",
    "query": "额度查询失败，请检查工具输出",
}


def timestamp(value):
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError, AttributeError):
        return None


def percentage(value):
    if value is None or isinstance(value, bool) or isinstance(value, str) and not value.strip():
        return None
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return number if math.isfinite(number) and 0 <= number <= 100 else None


def window(value):
    if not isinstance(value, dict) or percentage(value.get("remaining_percent")) is None:
        return None
    result = {k: value.get(k) for k in ("used_percent", "remaining_percent", "resets_at", "reset_local")}
    result["remaining_percent"] = percentage(value["remaining_percent"])
    for key in ("observed_at", "cached"):
        if key in value:
            result[key] = value[key]
    return result


def public_account(row: dict, *, now: float | None = None, cached: bool = True,
                   network_queried: bool = False) -> dict:
    now = datetime.now(timezone.utc).timestamp() if now is None else now
    success_at = row.get("last_success_at") or row.get("queried_at")
    observed = timestamp(success_at)
    expires = observed + CACHE_SECONDS if observed is not None else None
    code = row.get("error_code") or ("query" if row.get("error") else None)
    identity = row.get("identity_matches")
    stale = bool(code or observed is None or now < observed or now > expires)
    credits = row.get("reset_credits")
    if isinstance(credits, dict):
        credits = {"available_count": credits.get("available_count"), "credits": [
            {k: c.get(k) for k in ("expires_at", "expires_local")}
            for c in (credits.get("credits") or []) if isinstance(c, dict)],
            **{k: credits[k] for k in ("count_cached", "details_cached", "queried_at", "details_queried_at") if k in credits}}
    else:
        credits = None
    maintenance = row.get("maintenance_warning", bool(row.get("warning"))
                          and not row.get("reset_credits_warning") and not row.get("partial_fields"))
    partial = [name for name in ("5h", "7d", "重置卡") if name in (row.get("partial_fields") or [])]
    warning = "；".join(filter(None, (
        "账号同步、观测保存或清理需要检查" if maintenance else None,
        "重置卡到期明细未完整取得；额度已更新" if row.get("reset_credits_warning") else None,
        "部分字段未取得：" + "、".join(partial) + "；保留已有数据并标注缓存" if partial else None,
    ))) or None
    return {"alias": row.get("alias"), "last_success_at": success_at, "queried_at": success_at,
        "last_attempt_at": row.get("last_attempt_at"), "identity_checked_at": row.get("identity_checked_at"),
        "network_queried": network_queried, "cached": cached,
        "success": bool(success_at and not code), "stale": stale, "stale_after": expires,
        "identity_matches": identity,
        "status": "identity_mismatch" if identity is False else "failed" if code else "missing" if observed is None else "stale" if stale else "cached" if cached else "live",
        "five_hour": window(row.get("five_hour")), "seven_day": window(row.get("seven_day")),
        "reset_credits": credits, "error_code": code, "error": ERROR_MESSAGES.get(code) if code else None,
        "warning": warning}



def result_row(row: dict, **kwargs) -> dict:
    """Retain legacy JSON quota names while adding the explicit status contract."""
    result = public_account(row, **kwargs)
    result.update(name="auth-" + str(result["alias"]), **{"5h": result["five_hour"], "7d": result["seven_day"]})
    return result
