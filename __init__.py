"""abacus-credits-chip — Abacus.AI credit balance and per-request metrics for the Desktop status bar.

The desktop half (`desktop-plugins/abacus-credits-chip/plugin.js`) renders two chips. Both read
this package's dashboard router (`dashboard/plugin_api.py`):

* ``GET /api/plugins/abacus-credits-chip/balance`` — the live credit balance through the user's
  own provider plugin `plugins/model-providers/abacus/__init__.py` (`credit_balance()` →
  `computePointsLeft`). This plugin never talks to Abacus and never holds a key of its own.
* ``GET /api/plugins/abacus-credits-chip/metrics?session_id=…`` — the last finished user
  request's model-call count and summed ``credits_used``, plus the chat's running sum.

The metrics hooks live here too: ``post_api_request`` counts each model call and adds the
provider's ``credits_used``; ``post_llm_call`` (a user request finished) freezes those numbers
into ``plugin-data/abacus-credits-chip/metrics.json`` and adds them to the chat total. Both the
hook and the dashboard route run in the same Hermes process and share one file format; the file
is read and written here so the two halves never import each other.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# session_id -> {"calls": int, "credits": float} for the user request in progress.
_INFLIGHT: dict[str, dict[str, Any]] = {}
_LOCK = threading.Lock()
_MAX_SESSIONS = 128
METRICS_FILE = Path("plugin-data") / "abacus-credits-chip" / "metrics.json"


def metrics_path() -> Path:
    """The file the hooks write and the dashboard route reads (profile-scoped)."""
    from hermes_constants import get_hermes_home

    return Path(get_hermes_home()) / METRICS_FILE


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


def _on_post_api_request(**kw: Any) -> None:
    """Count one model call of the user request in progress."""
    try:
        session_id = str(kw.get("session_id") or "")
        if not session_id:
            return
        credits = _credits_from_usage(kw.get("usage"))
        with _LOCK:
            if len(_INFLIGHT) >= _MAX_SESSIONS and session_id not in _INFLIGHT:
                _INFLIGHT.pop(next(iter(_INFLIGHT)), None)
            acc = _INFLIGHT.setdefault(session_id, {"calls": 0, "credits": 0.0})
            acc["calls"] += 1
            if credits is not None:
                acc["credits"] += credits
    except Exception:  # health: allow BLE001 -- an observer hook must never break a turn
        logger.debug("abacus-credits-chip: post_api_request failed", exc_info=True)


def _on_post_llm_call(**kw: Any) -> None:
    """The user request is finished: freeze its totals into the session and the chat sum."""
    try:
        session_id = str(kw.get("session_id") or "")
        if not session_id:
            return
        with _LOCK:
            acc = _INFLIGHT.pop(session_id, None)
        if acc is None:
            return  # a request that made no model call (or a restart) has nothing to book
        data = read_metrics()
        entry = data.get(session_id) if isinstance(data.get(session_id), dict) else {}
        entry["calls"] = int(acc.get("calls") or 0)
        entry["credits"] = round(float(acc.get("credits") or 0.0), 6)
        entry["chat"] = round(float(entry.get("chat") or 0.0) + entry["credits"], 6)
        data[session_id] = entry
        write_metrics(data)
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
    """Hooks for the metrics; the desktop half reads the dashboard router."""
    _install_usage_bridge()
    ctx.register_hook("post_api_request", _on_post_api_request)
    ctx.register_hook("post_llm_call", _on_post_llm_call)
