"""Backend routes for the desktop half: balance and per-request metrics for the status bar.

``GET /api/plugins/abacus-credits-chip/balance``  → ``{ok, left, monthly, total}`` — the live
Abacus.AI credit balance, read through the user's own provider plugin
(``plugins/model-providers/abacus/__init__.py::credit_balance()``); this file never talks to
Abacus and never holds a key.

``GET /api/plugins/abacus-credits-chip/metrics?session_id=<runtime id>`` → ``{ok, calls, credits,
chat}`` — the last finished user request's model-call count and summed ``credits_used``, and the
session's running sum. The numbers are written by this plugin's own hooks
(``__init__.py::_on_post_llm_call``) into ``plugin-data/abacus-credits-chip/metrics.json``;
this route only reads that file.
"""

from __future__ import annotations

import importlib
import json
import sys
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter

router = APIRouter()

_METRICS_FILE = Path("plugin-data") / "abacus-credits-chip" / "metrics.json"
_TOTAL_FILE = Path("plugin-data") / "abacus-credits-chip" / "total.json"


def _abacus_helper():
    """The Abacus provider helper module (balance reader), or None when it is not installed."""
    candidates = ("plugins.model_providers.abacus", "plugins.model_providers.custom.abacus")
    for name in candidates:
        module = sys.modules.get(name)
        if module is not None and hasattr(module, "credit_balance"):
            return module
    for name in candidates:
        try:
            module = importlib.import_module(name)
        except Exception:  # health: allow BLE001 -- the provider plugin is optional
            continue
        if hasattr(module, "credit_balance"):
            return module
    return None


def _account_payload(helper) -> dict | None:
    """The account's credit payload from the helper, whichever module name it loaded under.

    The user's provider plugin loads as ``_hermes_user_provider_<digest>_abacus`` and its
    ``credits_account`` requires an explicit key (``None`` returns nothing); the older
    ``custom/abacus.py`` accepts ``(None, None)`` and resolves the key from the config itself.
    So try the keyed call first (with the route the helper itself resolves), then the plain one.
    """
    route_for = getattr(helper, "route_for", None)
    if callable(route_for):
        try:
            endpoint, key = route_for(None, None)
            if key:
                account = helper.credits_account(endpoint, key)
                if isinstance(account, dict) and account:
                    return account
        except Exception:  # health: allow BLE001 -- fall through to the plain call
            pass
    try:
        account = helper.credits_account(None, None)
    except Exception:  # health: allow BLE001 -- an unreadable payload is a missing field, not a crash
        return None
    return account if isinstance(account, dict) and account else None


@router.get("/balance")
def balance() -> dict:
    """``{ok, left, monthly, total, pct}`` — the live credit balance for the status-bar chip."""
    helper = _abacus_helper()
    if helper is None:
        return {"ok": False, "error": "provider plugin 'abacus' is not installed"}
    try:
        account = _account_payload(helper) or {}
        left = helper.credit_balance()
    except Exception as error:  # health: allow BLE001 -- a failed read is a status, not a crash
        return {"ok": False, "error": str(error)[:200]}
    if left is None:
        return {"ok": False, "error": "balance unreadable"}
    monthly = account.get("normalMonthlyCredits") or account.get("monthlyPtsPerUser")
    total = account.get("totalComputePoints")
    pct = round(left / total * 100, 1) if isinstance(total, (int, float)) and total > 0 else None
    return {"ok": True, "left": float(left), "monthly": monthly, "total": total, "pct": pct}


def _metrics_path() -> Path:
    from hermes_constants import get_hermes_home

    return Path(get_hermes_home()) / _METRICS_FILE


def _read_metrics() -> dict:
    try:
        data = json.loads(_metrics_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _read_total() -> float:
    """The all-chats credit total, rolling over to 0 on the 23rd at 15:20 (local time)."""
    path = _metrics_path().parent / "total.json"
    now = datetime.now()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    value = data.get("total")
    total = float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0
    try:
        since = datetime.fromisoformat(str(data.get("since") or "")) if data.get("since") else None
    except ValueError:
        since = None
    if since is not None and now >= _next_reset(since):
        total = 0.0
        try:
            path.write_text(json.dumps({"total": 0.0, "since": now.isoformat(timespec="seconds")}),
                            encoding="utf-8")
        except OSError:  # health: allow BLE001 -- the next hook write will roll it over
            pass
    return round(total, 6)


def _next_reset(after: datetime) -> datetime:
    reset = after.replace(day=23, hour=15, minute=20, second=0, microsecond=0)
    if reset <= after:
        year = after.year + (1 if after.month == 12 else 0)
        month = 1 if after.month == 12 else after.month + 1
        reset = reset.replace(year=year, month=month)
    return reset


@router.get("/metrics")
def metrics(session_id: str = "") -> dict:
    """``{ok, calls, credits, chat, total}`` — the step, the chat total and the all-chats total."""
    data = _read_metrics()
    if not data:
        return {"ok": True, "calls": 0, "credits": 0.0, "chat": 0.0, "total": _read_total()}
    entry = data.get(session_id) if session_id else None
    if not isinstance(entry, dict):
        entry = next(reversed(data.values())) if not session_id else {}
        if not isinstance(entry, dict):
            entry = {}
    return {
        "ok": True,
        "calls": int(entry.get("calls") or 0),
        "credits": float(entry.get("credits") or 0.0),
        "chat": float(entry.get("chat") or 0.0),
        "total": _read_total(),
    }
