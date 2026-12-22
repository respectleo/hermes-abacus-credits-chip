"""abacus-credits-chip — Abacus.AI credit balance and per-step metrics for the Desktop status bar.

The desktop half (`desktop-plugins/abacus-credits-chip/plugin.js`) renders two chips. Both read
this package's dashboard router (`dashboard/plugin_api.py`):

* ``GET /api/plugins/abacus-credits-chip/balance`` — the live credit balance through the user's
  own provider plugin `plugins/model-providers/abacus/__init__.py` (`credit_balance()` →
  `computePointsLeft`). This plugin never talks to Abacus and never holds a key of its own.
* ``GET /api/plugins/abacus-credits-chip/metrics?session_id=…`` — the user's current step (model
  calls + summed ``credits_used``) and the chat's running sum.

The metrics are LIVE and written on every model call, so they survive restarts and chat switches:

* ``pre_llm_call`` (a user request starts) — zero ``calls``/``credits`` for the session; the chat
  total is kept.
* ``post_api_request`` (each model call) — ``calls`` +1, ``credits`` + ``credits_used``, and the
  same charge is added to the chat total. The file is rewritten and a session event is emitted so
  the Desktop chip updates immediately.
* ``post_llm_call`` (the user request ends) — nothing to freeze: the numbers are already on disk.

``plugin-data/abacus-credits-chip/metrics.json`` is ``{session_id: {calls, credits, chat}}``; both
the hooks and the dashboard route run in the same Hermes process and share one file format.
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
METRICS_FILE = Path("plugin-data") / "abacus-credits-chip" / "metrics.json"
_TOTAL_FILE = Path("plugin-data") / "abacus-credits-chip" / "total.json"
_EVENT_NAME = "metrics"
_CTX: Any = None  # the PluginContext, for ctx.emit_to_session from hooks


def metrics_path() -> Path:
    """The file the hooks write and the dashboard route reads (profile-scoped)."""
    from hermes_constants import get_hermes_home

    return Path(get_hermes_home()) / METRICS_FILE


def total_path() -> Path:
    """The all-chats credit total (profile-scoped); resets on the 23rd at 15:20."""
    from hermes_constants import get_hermes_home

    return Path(get_hermes_home()) / _TOTAL_FILE


def _next_reset(after: datetime) -> datetime:
    """The next 23rd-of-the-month 15:20 strictly after ``after`` (local time)."""
    reset = after.replace(day=23, hour=15, minute=20, second=0, microsecond=0)
    if reset <= after:
        year = after.year + (1 if after.month == 12 else 0)
        month = 1 if after.month == 12 else after.month + 1
        reset = reset.replace(year=year, month=month)
    return reset


def read_total() -> dict[str, Any]:
    """``{total: float, since: iso}``; resets to 0 once the monthly window has rolled over."""
    now = datetime.now()
    try:
        data = json.loads(total_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    total = data.get("total")
    total = float(total) if isinstance(total, (int, float)) and not isinstance(total, bool) else 0.0
    since_raw = data.get("since")
    try:
        since = datetime.fromisoformat(str(since_raw)) if since_raw else None
    except ValueError:
        since = None
    if since is None:
        since = now
    if now >= _next_reset(since):
        total = 0.0
        since = now
        _write_total({"total": total, "since": since.isoformat(timespec="seconds")})
    return {"total": round(total, 6), "since": since.isoformat(timespec="seconds")}


def _write_total(data: dict[str, Any]) -> None:
    path = total_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError:  # health: allow BLE001 -- a failed write must never break a turn
        logger.debug("abacus-credits-chip: total write failed", exc_info=True)


def add_total(credits: float) -> float:
    """Add one call's charge to the all-chats total (and roll it over when due)."""
    with _LOCK:
        state = read_total()
        total = round(float(state["total"]) + float(credits), 6)
        _write_total({"total": total, "since": state["since"]})
        return total


def read_metrics() -> dict[str, Any]:
    """``{session_id: {"calls": int, "credits": float, "chat": float}}``; empty when never written."""
    try:
        data = json.loads(metrics_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_metrics(data: dict[str, Any]) -> None:
    path = metrics_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError:  # health: allow BLE001 -- a failed write must never break a turn
        logger.debug("abacus-credits-chip: metrics write failed", exc_info=True)


def _credits_from_usage(usage: Any) -> float | None:
    """The provider's own charge for ONE call: ``credits_used`` (fallback: ``compute_points_used``/100)."""
    if not isinstance(usage, dict):
        return None
    value = usage.get("credits_used")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    points = usage.get("compute_points_used")
    if isinstance(points, (int, float)) and not isinstance(points, bool):
        return float(points) / 100.0
    return None


def _entry(data: dict[str, Any], session_id: str) -> dict[str, Any]:
    """The session's metrics record, created on first use (chat total preserved)."""
    entry = data.get(session_id)
    if not isinstance(entry, dict):
        entry = {}
        data[session_id] = entry
    return entry


def _emit(session_id: str, payload: dict[str, Any]) -> None:
    """Push the new numbers to the session's Desktop viewers (no-op without a viewer)."""
    if _CTX is None:
        return
    try:
        _CTX.emit_to_session(session_id, _EVENT_NAME, payload)
    except Exception:  # health: allow BLE001 -- a missing gateway/viewer is not an error
        logger.debug("abacus-credits-chip: event emit failed", exc_info=True)


def _bump_total(credits: float) -> float:
    """Add a call's charge to the all-chats total; caller holds ``_LOCK``."""
    state = read_total()
    total = round(float(state["total"]) + float(credits), 6)
    _write_total({"total": total, "since": state["since"]})
    return total


def _on_pre_llm_call(**kw: Any) -> None:
    """A user request starts: zero this step's counters, keep the chat total."""
    try:
        session_id = str(kw.get("session_id") or "")
        if not session_id:
            return
        with _LOCK:
            data = read_metrics()
            entry = _entry(data, session_id)
            entry["calls"] = 0
            entry["credits"] = 0.0
            entry["chat"] = round(float(entry.get("chat") or 0.0), 6)
            write_metrics(data)
            total = read_total()["total"]
            payload = {"calls": 0, "credits": 0.0, "chat": entry["chat"], "total": total}
        _emit(session_id, payload)
    except Exception:  # health: allow BLE001 -- an observer hook must never break a turn
        logger.debug("abacus-credits-chip: pre_llm_call failed", exc_info=True)


def _is_abacus_call(kw: dict[str, Any]) -> bool:
    """True when the call went to an Abacus host (the only place ``credits_used`` exists).

    ``post_api_request`` carries ``base_url`` (the route the call used). A model on another
    provider (OpenAI direct, a relay, a local server) must not be counted: it neither bills
    Abacus credits nor belongs to the step's call count.
    """
    base_url = str(kw.get("base_url") or "")
    if not base_url:
        return True  # an older payload without a route: keep counting (credits stay 0)
    host = base_url.lower()
    return "abacus.ai" in host


def _on_post_api_request(**kw: Any) -> None:
    """One model call: count it and add its ``credits_used`` to the step and the chat total."""
    try:
        session_id = str(kw.get("session_id") or "")
        if not session_id or not _is_abacus_call(kw):
            return
        credits = _credits_from_usage(kw.get("usage"))
        with _LOCK:
            data = read_metrics()
            entry = _entry(data, session_id)
            calls = int(entry.get("calls") or 0) + 1
            step_credits = float(entry.get("credits") or 0.0) + (credits or 0.0)
            chat = float(entry.get("chat") or 0.0) + (credits or 0.0)
            entry["calls"] = calls
            entry["credits"] = round(step_credits, 6)
            entry["chat"] = round(chat, 6)
            write_metrics(data)
            payload = {"calls": calls, "credits": entry["credits"], "chat": entry["chat"],
                       "total": _bump_total(credits or 0.0)}
        _emit(session_id, payload)
    except Exception:  # health: allow BLE001 -- an observer hook must never break a turn
        logger.debug("abacus-credits-chip: post_api_request failed", exc_info=True)


def _on_post_llm_call(**kw: Any) -> None:
    """The user request is finished: the numbers are already on disk; nothing to freeze."""
    try:
        session_id = str(kw.get("session_id") or "")
        if not session_id:
            return
        data = read_metrics()
        entry = data.get(session_id)
        if isinstance(entry, dict):
            _emit(session_id, {
                "calls": int(entry.get("calls") or 0),
                "credits": float(entry.get("credits") or 0.0),
                "chat": float(entry.get("chat") or 0.0),
                "total": read_total()["total"],
            })
    except Exception:  # health: allow BLE001 -- an observer hook must never break a turn
        logger.debug("abacus-credits-chip: post_llm_call failed", exc_info=True)


_BILLED_FIELDS = ("credits_used", "compute_points_used")


def _install_usage_bridge() -> None:
    """Expose the provider's own charge to ``post_api_request`` without patching the core.

    The core's ``_usage_summary_for_api_request_hook`` drops ``raw_usage`` and carries no
    ``credits_used``, so a plugin hook never sees what Abacus billed. Wrapping the mixin method
    here (idempotent, in memory) adds the two billed fields from the response's raw usage —
    a core update replaces the file but not this wrapper, which re-applies on every load.
    """
    try:
        from agent.api_request_hooks import ApiRequestHooksMixin
    except Exception:  # health: allow BLE001 -- an older/newer core without the mixin is fine
        return
    original = getattr(ApiRequestHooksMixin, "_usage_summary_for_api_request_hook", None)
    if original is None or getattr(original, "_abacus_billed_fields", False):
        return

    def _usage_summary(self, response):
        summary = original(self, response)
        if not isinstance(summary, dict):
            return summary
        raw = getattr(response, "usage", None)
        if raw is None:
            return summary
        for field in _BILLED_FIELDS:
            value = None
            if isinstance(raw, dict):
                value = raw.get(field)
            else:
                value = getattr(raw, field, None)
                if value is None:
                    extra = getattr(raw, "model_extra", None)
                    value = extra.get(field) if isinstance(extra, dict) else None
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                summary[field] = float(value)
        return summary

    _usage_summary._abacus_billed_fields = True  # type: ignore[attr-defined]
    ApiRequestHooksMixin._usage_summary_for_api_request_hook = _usage_summary


def register(ctx) -> None:
    """Hooks for the live metrics; the desktop half reads the dashboard router."""
    global _CTX
    _CTX = ctx
    _install_usage_bridge()
    ctx.register_hook("pre_llm_call", _on_pre_llm_call)
    ctx.register_hook("post_api_request", _on_post_api_request)
    ctx.register_hook("post_llm_call", _on_post_llm_call)
