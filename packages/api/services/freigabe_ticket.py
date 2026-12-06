"""One-time tickets that let a tool marked `freigabe: true` pass the tool gateway.

Such a tool never runs on a machine's word alone (routers/clara_tools.call_tool):
without a ticket the call is stored as a proposal for the user. A ticket is issued
in exactly two places — when the user approved the proposal by button
(services/routinen.vorschlag_ausfuehren) and when a business process acts inside a
limit the user set (services/vorgaenge). It is bound to user, tool and arguments,
valid once and only briefly, and lives in this process only.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time

GUELTIG_SEKUNDEN = 120
KOPF = "X-Claraos-Freigabe-Ticket"

_lock = threading.Lock()
_tickets: dict[str, tuple[str, float]] = {}


def _abdruck(username: str, modul: str, werkzeug: str, argumente: dict) -> str:
    roh = json.dumps([username, modul, werkzeug, argumente], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(roh.encode()).hexdigest()


def ausstellen(username: str, modul: str, werkzeug: str, argumente: dict) -> str:
    ticket = secrets.token_urlsafe(32)
    jetzt = time.monotonic()
    with _lock:
        for alt in [t for t, (_, bis) in _tickets.items() if bis <= jetzt]:
            _tickets.pop(alt, None)
        _tickets[ticket] = (_abdruck(username, modul, werkzeug, argumente), jetzt + GUELTIG_SEKUNDEN)
    return ticket


def einloesen(ticket: str | None, username: str, modul: str, werkzeug: str, argumente: dict) -> bool:
    """True exactly once for the call the ticket was issued for."""
    if not ticket:
        return False
    with _lock:
        treffer = _tickets.pop(ticket, None)
    if not treffer or treffer[1] <= time.monotonic():
        return False
    return secrets.compare_digest(treffer[0], _abdruck(username, modul, werkzeug, argumente))
