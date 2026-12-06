"""Business processes — cases, their log, event inlets and the user's limits
(services/vorgaenge.py).

Every path is per user (row-level security via database.user_tx), except the event
route: services of this installation report events there (service token and the
inlet's secret). Nothing is connected from outside; a case starts from a mail folder
of its owner, which this API reads itself.
Whatever sets the frame an automated case acts in — creating an inlet, setting a
limit, answering a question, cancelling — is a human decision: by button in the
shell only (auth.require_browser_user), never by a tool or a model.
"""
from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from auth import is_service_call, require_browser_user, require_caller
from database import user_tx
from services import vorgaenge
from services.clara_tools_registry import registry

router = APIRouter(prefix="/api/claraos/vorgaenge", tags=["vorgaenge"])

MAX_EREIGNIS_BYTES = 64 * 1024
MAX_EINGAENGE = 20


class EingangIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    art: str = Field(default="allgemein", min_length=1, max_length=40, pattern=r"^[a-z0-9_-]+$")
    auftrag: str = Field(min_length=10, max_length=6000)
    module: list[str] = Field(min_length=1, max_length=8)
    postfach: str = Field(min_length=1, max_length=120,
                          description="mail folder of the user; every unread message there starts a case")


class GrenzeIn(BaseModel):
    wert: float = Field(ge=0, le=1e9)


class HinweisIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


def _row(r) -> dict:
    d = dict(r)
    d.pop("geheimnis", None)
    d.pop("tenant_id", None)
    for k in ("id", "vorgang_id", "eingang_id"):
        if d.get(k) is not None:
            d[k] = str(d[k])
    for k in ("erstellt", "geaendert", "beendet", "zeit", "letzter_eingang", "frist", "gestartet", "erinnert"):
        if d.get(k) is not None:
            d[k] = d[k].isoformat()
    for k in ("argumente", "vorschlaege"):
        if isinstance(d.get(k), str):
            d[k] = json.loads(d[k])
    if "wert" in d:
        d["wert"] = float(d["wert"])
    return d


# ── Event inlet (inside the installation only) ───────────────────────────────

@router.post("/ereignis/{eingang_id}")
async def ereignis(eingang_id: str, request: Request) -> dict:
    """A service of this installation reports an event: service token plus the inlet's
    secret as `Authorization: Bearer <secret>`; the JSON body is the event. The same
    `schluessel` (or `id`) continues the same case, and so does a `referenz` (or `origin`)
    naming something a running case produced.
    Not an address for outside systems: nothing is connected from outside, and the app
    offers only mail folders as inlets. Without the service token the inlet does not
    exist — a browser session or a guessed secret gets the same 404 as an unknown id."""
    if not is_service_call(request):
        raise HTTPException(404, "unbekannt")
    kopf = request.headers.get("Authorization", "")
    geheimnis = kopf[7:].strip() if kopf.lower().startswith("bearer ") else ""
    roh = await request.body()
    if len(roh) > MAX_EREIGNIS_BYTES:
        raise HTTPException(413, "Ereignis zu groß")
    try:
        daten = json.loads(roh or b"{}")
    except ValueError:
        raise HTTPException(400, "Ereignis muss JSON sein")
    if not isinstance(daten, dict):
        raise HTTPException(400, "Ereignis muss ein JSON-Objekt sein")
    try:
        return await vorgaenge.ereignis(eingang_id, geheimnis, daten)
    except vorgaenge.EingangFehler as exc:
        raise HTTPException(exc.status, str(exc))


# ── Inlets ───────────────────────────────────────────────────────────────────

@router.get("/eingaenge")
async def eingaenge(request: Request) -> list[dict]:
    user = require_caller(request)
    async with user_tx(user) as conn:
        rows = await conn.fetch("SELECT * FROM claraos_ereignis_eingaenge ORDER BY erstellt")
    return [_row(r) for r in rows]


@router.post("/eingaenge")
async def eingang_anlegen(body: EingangIn, request: Request) -> dict:
    """Create an inlet on a mail folder of the user. Its events come from this API
    itself (the folder is read here), so the secret the table requires is random and
    handed to nobody."""
    user = require_browser_user(request)
    fehlend = [m for m in body.module if registry.get_module(m) is None]
    if fehlend:
        raise HTTPException(422, f"Unbekannte Werkzeug-Module: {', '.join(fehlend)}")
    postfach = body.postfach.strip()
    if not postfach:
        raise HTTPException(422, "Ein Eingang braucht einen Mail-Ordner.")
    async with user_tx(user) as conn:
        if await conn.fetchval("SELECT COUNT(*) FROM claraos_ereignis_eingaenge") >= MAX_EINGAENGE:
            raise HTTPException(409, f"Höchstens {MAX_EINGAENGE} Eingänge.")
        r = await conn.fetchrow(
            """INSERT INTO claraos_ereignis_eingaenge (username, name, art, auftrag, module, geheimnis, postfach)
               VALUES ($1, $2, $3, $4, $5, $6, $7) RETURNING *""",
            user, body.name, body.art, body.auftrag, body.module,
            vorgaenge.geheimnis_hash(vorgaenge.neues_geheimnis()), postfach)
    return _row(r)


@router.patch("/eingaenge/{eid}")
async def eingang_schalten(eid: str, request: Request) -> dict:
    user = require_browser_user(request)
    async with user_tx(user) as conn:
        r = await conn.fetchrow(
            "UPDATE claraos_ereignis_eingaenge SET aktiv = NOT aktiv WHERE id = $1::uuid RETURNING *", eid)
    if not r:
        raise HTTPException(404, "Eingang nicht gefunden")
    return _row(r)


@router.delete("/eingaenge/{eid}")
async def eingang_loeschen(eid: str, request: Request) -> dict:
    user = require_browser_user(request)
    async with user_tx(user) as conn:
        n = await conn.execute("DELETE FROM claraos_ereignis_eingaenge WHERE id = $1::uuid", eid)
    if n.endswith(" 0"):
        raise HTTPException(404, "Eingang nicht gefunden")
    return {"ok": True}


# ── Limits ───────────────────────────────────────────────────────────────────

@router.get("/grenzen")
async def grenzen(request: Request) -> list[dict]:
    """Every limit a tool knows, with the user's value (0 = always ask)."""
    user = require_caller(request)
    async with user_tx(user) as conn:
        werte = {r["schluessel"]: float(r["wert"]) for r in
                 await conn.fetch("SELECT schluessel, wert FROM claraos_prozess_grenzen")}
    return [{**g, "wert": werte.get(g["schluessel"], 0.0)} for g in vorgaenge.grenzen_katalog()]


@router.put("/grenzen/{schluessel}")
async def grenze_setzen(schluessel: str, body: GrenzeIn, request: Request) -> dict:
    user = require_browser_user(request)
    if schluessel not in {g["schluessel"] for g in vorgaenge.grenzen_katalog()}:
        raise HTTPException(404, "Diese Grenze gibt es nicht.")
    async with user_tx(user) as conn:
        await conn.execute(
            """INSERT INTO claraos_prozess_grenzen (username, schluessel, wert) VALUES ($1, $2, $3)
               ON CONFLICT (username, schluessel) DO UPDATE SET wert = EXCLUDED.wert, geaendert = NOW()""",
            user, schluessel, body.wert)
    return {"schluessel": schluessel, "wert": body.wert}


# ── Cases ────────────────────────────────────────────────────────────────────

@router.get("/kennzahlen")
async def kennzahlen(request: Request) -> dict:
    return await vorgaenge.kennzahlen(require_caller(request))


@router.get("/freigaben")
async def freigaben(request: Request) -> list[dict]:
    """Everything waiting for the user's decision — from cases and from the chat."""
    user = require_caller(request)
    async with user_tx(user) as conn:
        rows = await conn.fetch(
            """SELECT l.id, l.gestartet, l.frist, l.vorgang_id, l.status, l.vorschlaege, g.titel AS vorgang_titel
               FROM claraos_routine_laeufe l LEFT JOIN claraos_vorgaenge g ON g.id = l.vorgang_id
               WHERE l.routine_id IS NULL AND l.status = 'wartet' ORDER BY l.gestartet DESC LIMIT 50""")
    return [_row(r) for r in rows]


@router.get("")
async def liste(request: Request) -> list[dict]:
    user = require_caller(request)
    async with user_tx(user) as conn:
        rows = await conn.fetch(
            """SELECT g.id, g.art, g.titel, g.status, g.quelle, g.ergebnis, g.erstellt, g.geaendert, g.beendet,
                      (SELECT COUNT(*) FROM claraos_vorgang_schritte s
                        WHERE s.vorgang_id = g.id AND s.akteur = 'mensch') AS eingriffe
               FROM claraos_vorgaenge g ORDER BY g.geaendert DESC LIMIT 100""")
    return [_row(r) for r in rows]


@router.get("/{vid}")
async def einer(vid: str, request: Request) -> dict:
    user = require_caller(request)
    async with user_tx(user) as conn:
        try:
            v = await conn.fetchrow("SELECT * FROM claraos_vorgaenge WHERE id = $1::uuid", vid)
        except Exception:  # noqa: BLE001 — not a UUID
            v = None
        if not v:
            raise HTTPException(404, "Vorgang nicht gefunden")
        schritte = await conn.fetch(
            "SELECT * FROM claraos_vorgang_schritte WHERE vorgang_id = $1::uuid ORDER BY id", vid)
        laeufe = await conn.fetch(
            """SELECT id, gestartet, frist, status, vorschlaege FROM claraos_routine_laeufe
               WHERE vorgang_id = $1::uuid ORDER BY gestartet""", vid)
    return {**_row(v), "schritte": [_row(s) for s in schritte], "freigaben": [_row(l) for l in laeufe]}


@router.post("/{vid}/hinweis")
async def hinweis(vid: str, body: HinweisIn, request: Request) -> dict:
    """Answer an open question of the case; it continues with the answer."""
    user = require_browser_user(request)
    try:
        await vorgaenge.hinweis(user, vid, body.text)
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    return {"ok": True}


@router.post("/{vid}/abbrechen")
async def abbrechen(vid: str, request: Request) -> dict:
    """Stop the case for good. Open proposals are discarded; nothing already done is undone."""
    user = require_browser_user(request)
    async with user_tx(user) as conn:
        da = await conn.fetchval(
            """UPDATE claraos_vorgaenge SET status = 'abgebrochen', beendet = NOW()
               WHERE id = $1::uuid AND status NOT IN ('fertig', 'abgebrochen') RETURNING id""", vid)
        if not da:
            raise HTTPException(404, "Vorgang nicht gefunden oder schon beendet")
        await conn.execute(
            """UPDATE claraos_routine_laeufe SET status = 'erledigt', vorschlaege = (
                   SELECT COALESCE(jsonb_agg(CASE WHEN v->>'status' = 'offen'
                          THEN jsonb_set(v, '{status}', '"verworfen"') ELSE v END), '[]'::jsonb)
                   FROM jsonb_array_elements(vorschlaege) v)
               WHERE vorgang_id = $1::uuid AND status = 'wartet'""", vid)
    await vorgaenge.protokoll(vid, user, "mensch", "abbruch", ok=True)
    return {"ok": True}
