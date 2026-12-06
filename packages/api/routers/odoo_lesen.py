"""Odoo tools for Clara (cell and home): find contacts and business records, create a contact,
add a note to a contact's history, create an opportunity in the CRM pipeline.

Identity: the tool gateway (`routers/clara_tools.py`, `per_user: true`) sends the
CALLER's own Odoo access as `x-odoo-zugang` (`uid:password`, created by the cell in
services/zellen_zugaenge.py). Every call runs as that Odoo user — record rules and
access rights apply exactly as in Odoo's own UI; there is no shared account.

Only named models and fields are reachable (not a generic RPC bridge), and results
are compact lines with a link instead of Odoo's full records.
"""
from __future__ import annotations

import os
import re

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from auth import require_caller
from betriebsprofil import IS_CELL
from sprache import sprache_von
from services.zellen_zugaenge import ODOO_DB, OdooFehler, odoo_rpc

BASE_DOMAIN = os.environ.get("CLARAOS_BASE_DOMAIN", "")

router = APIRouter(prefix="/api/claraos/odoo", tags=["odoo"])

# area → (model, fields, field searched by name). Areas only answer when the Odoo app
# that brings the model is installed (CRM, Sales, Invoicing, Project, Inventory).
BEREICHE: dict[str, tuple[str, list[str], str]] = {
    "kontakte":   ("res.partner", ["display_name", "email", "phone", "is_company", "city"], "display_name"),
    "leads":      ("crm.lead", ["display_name", "contact_name", "email_from", "stage_id",
                                "expected_revenue"], "display_name"),
    "angebote":   ("sale.order", ["display_name", "partner_id", "amount_total", "state",
                                  "date_order"], "display_name"),
    "rechnungen": ("account.move", ["display_name", "partner_id", "amount_total", "state",
                                    "payment_state", "invoice_date"], "display_name"),
    "aufgaben":   ("project.task", ["display_name", "project_id", "stage_id",
                                    "date_deadline"], "display_name"),
    "produkte":   ("product.template", ["display_name", "list_price", "default_code"], "display_name"),
}
_APP = {"leads": "CRM", "angebote": "Verkauf", "rechnungen": "Rechnungen",
        "aufgaben": "Projekt", "produkte": "Verkauf oder Lager"}


def _zugang(request: Request) -> tuple[int, str]:
    require_caller(request)
    roh = request.headers.get("x-odoo-zugang", "")
    uid, _, pw = roh.partition(":")
    if not (uid.isdigit() and pw):
        raise HTTPException(409, "Kein Odoo-Zugang für diesen Nutzer.")
    return int(uid), pw


# The state words of an answer (status, payment, invoicing) are German; a user whose
# interface is English gets them in English. Sentences (hints, blockers) stay as written.
_EN = {
    "Entwurf": "draft", "aktiv": "active", "beendet": "ended",
    "Angebot (Entwurf)": "quotation (draft)", "Angebot gesendet": "quotation sent",
    "Auftrag bestätigt": "order confirmed", "storniert": "cancelled",
    "wartet auf Vorgang": "waiting for another operation", "wartet auf Ware": "waiting for goods",
    "bereit": "ready", "erledigt": "done", "gebucht": "posted",
    "nichts abzurechnen": "nothing to invoice", "abzurechnen": "to invoice", "abgerechnet": "invoiced",
    "Mehrmenge möglich": "upselling possible",
    "Anfrage gesendet": "request sent", "wartet auf Genehmigung in Odoo": "waiting for approval in Odoo",
    "bestellt": "ordered", "abgeschlossen": "closed",
    "offen": "open", "Zahlung unterwegs": "payment in transit", "bezahlt": "paid",
    "teilweise bezahlt": "partly paid", "gesperrt": "blocked",
    "überfällig": "overdue", "heute": "today", "geplant": "planned",
}


def _w(request: Request, wort):
    """A state word in the language of the request's user (set by `_rufe`)."""
    if getattr(request.state, "sprache", "de") != "en" or not isinstance(wort, str):
        return wort
    return _EN.get(wort, wort)


async def _rufe(request: Request, model: str, method: str, *args, **kw):
    uid, pw = _zugang(request)
    await sprache_von(request)
    try:
        return await odoo_rpc("object", "execute_kw", ODOO_DB, uid, pw, model, method, list(args), kw)
    except PermissionError:
        # 401 lets the gateway renew a stale access once
        raise HTTPException(401, "Odoo lehnt den Zugang ab.")
    except OdooFehler as e:
        # By exception class — the message is in the user's language. A model of an
        # app that is not installed: UserError "Object <model> doesn't exist" (untranslated).
        if "AccessError" in e.name:
            raise HTTPException(403, f"In Odoo fehlt dir dafür die Berechtigung: {e.message}"[:300])
        if "doesn't exist" in e.message:
            raise HTTPException(404, str(e))
        raise HTTPException(502, str(e))


def _web() -> str:
    """Odoo's public address: `odoo.<domain>` in a cell, the home setup's own host at home."""
    if BASE_DOMAIN:
        return f"https://odoo.{BASE_DOMAIN}"
    if IS_CELL:
        return ""
    import domains_generated as domains
    return domains.url("odoo")


def _link(model: str, rid: int) -> dict:
    web = _web()
    return {"link": f"{web}/odoo/{model}/{rid}"} if web else {}


def _zeile(model: str, r: dict) -> dict:
    out = {"id": r["id"]}
    for k, v in r.items():
        if k == "id" or v in (False, None, ""):
            continue
        # many2one fields come as [id, "name"] — the name is what the user needs
        out[k] = v[1] if isinstance(v, list) and len(v) == 2 else v
    return {**out, **_link(model, r["id"])}


class Suche(BaseModel):
    bereich: str = Field(default="kontakte", pattern="^(" + "|".join(BEREICHE) + ")$")
    suche: str = Field(default="", max_length=200)
    anzahl: int = Field(default=10, ge=1, le=50)


@router.post("/suche")
async def suche(body: Suche, request: Request) -> dict:
    """Records of one area, matched by name (empty search: newest first)."""
    model, felder, feld = BEREICHE[body.bereich]
    domain = [[feld, "ilike", body.suche]] if body.suche else []
    if body.bereich == "kontakte" and body.suche:
        # contacts: also by email and company name
        domain = ["|", "|", ["display_name", "ilike", body.suche], ["email", "ilike", body.suche],
                  ["parent_id.name", "ilike", body.suche]]
    try:
        reihen = await _rufe(request, model, "search_read", domain,
                             fields=felder, limit=body.anzahl, order="id desc")
    except HTTPException as e:
        # Not via ir.model: normal users may not read it. The search itself tells.
        if e.status_code == 404 and body.bereich in _APP:
            return {"anzahl": 0, "treffer": [],
                    "hinweis": f"In Odoo ist die App „{_APP[body.bereich]}“ nicht installiert."}
        raise
    return {"anzahl": len(reihen), "treffer": [_zeile(model, r) for r in reihen]}


class KontaktSuche(BaseModel):
    suche: str = Field(default="", max_length=200)
    anzahl: int = Field(default=10, ge=1, le=50)


@router.post("/kontakte/suche")
async def kontakte_suchen(body: KontaktSuche, request: Request) -> dict:
    """Contacts by name, email or company."""
    return await suche(Suche(bereich="kontakte", suche=body.suche, anzahl=body.anzahl), request)


class NeuerKontakt(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    email: str | None = Field(default=None, max_length=200)
    telefon: str | None = Field(default=None, max_length=60)
    firma: bool = False
    funktion: str | None = Field(default=None, max_length=120, description="job title of a person")
    zugehoerig_zu: str | None = Field(default=None, max_length=200,
                                      description="company the person belongs to (existing contact)")
    strasse: str | None = Field(default=None, max_length=200)
    plz: str | None = Field(default=None, max_length=20)
    ort: str | None = Field(default=None, max_length=100)
    notiz: str | None = Field(default=None, max_length=2000)
    bild_url: str | None = Field(default=None, max_length=2000, description="public image URL for the picture/logo")


# ── Contact picture from a public URL ──────────────────────────────────────────
_BILD_MAX = 5 * 1024 * 1024
_BILD_TYPEN = {"image/png": b"\x89PNG", "image/jpeg": b"\xff\xd8\xff", "image/webp": b"RIFF",
               "image/gif": b"GIF8"}


class BildFehler(ValueError):
    """The picture could not be fetched — the message is shown to the user."""


async def _bild_laden(url: str) -> bytes:
    """Fetch a PUBLIC image (png/jpeg/webp/gif, ≤ 5 MB). Every hop is checked against
    private addresses (services/kb_clip) — the URL comes from the model and may stem from
    an injected instruction on a foreign page."""
    from services.kb_clip import ClipError, _check_host, _pinned
    current = url.strip()
    async with httpx.AsyncClient(timeout=15, follow_redirects=False, trust_env=False) as c:
        for _ in range(4):
            try:
                host, ip = _check_host(current)
            except ClipError as e:
                raise BildFehler(str(e)) from e
            port = httpx.URL(current).port
            req = c.build_request("GET", _pinned(current, ip), headers={
                "Host": host if not port else f"{host}:{port}",
                "User-Agent": "Mozilla/5.0 (compatible; ClaraOS-Odoo/1.0)",
                "Accept": "image/png,image/jpeg,image/webp,image/gif;q=0.9,*/*;q=0.5"},
                extensions={"sni_hostname": host})
            r = await c.send(req, stream=True)
            try:
                if r.status_code in (301, 302, 303, 307, 308):
                    loc = r.headers.get("location")
                    if not loc:
                        raise BildFehler("Weiterleitung ohne Ziel")
                    current = str(httpx.URL(current).join(loc))
                    continue
                if r.status_code != 200:
                    raise BildFehler(f"Bild nicht abrufbar (HTTP {r.status_code})")
                if int(r.headers.get("content-length") or 0) > _BILD_MAX:
                    raise BildFehler("Bild größer als 5 MB")
                daten = b""
                async for teil in r.aiter_bytes():
                    daten += teil
                    if len(daten) > _BILD_MAX:
                        raise BildFehler("Bild größer als 5 MB")
            finally:
                await r.aclose()
            typ = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
            magic = _BILD_TYPEN.get(typ)
            if not magic or not daten.startswith(magic):
                # trust the bytes, not the header
                if not any(daten.startswith(m) for m in _BILD_TYPEN.values()):
                    raise BildFehler(f"Das ist kein Bild (PNG/JPEG/WebP/GIF), sondern {typ or 'unbekannt'}")
            return daten
    raise BildFehler("Zu viele Weiterleitungen")


async def _bild_setzen(request: Request, partner_id: int, url: str) -> dict:
    """image_1920 of a contact from a URL → {"bild": True} or {"bild": False, "bild_hinweis": …}."""
    import base64
    try:
        daten = await _bild_laden(url)
    except BildFehler as e:
        return {"bild": False, "bild_hinweis": str(e)}
    except httpx.HTTPError as e:
        return {"bild": False, "bild_hinweis": f"Bild nicht abrufbar ({type(e).__name__})"}
    await _rufe(request, "res.partner", "write", [partner_id], {"image_1920": base64.b64encode(daten).decode()})
    return {"bild": True, "bild_bytes": len(daten)}


async def _eindeutig(request: Request, name: str, nur_firmen: bool = False) -> tuple[dict | None, dict | None]:
    """The one contact (or company) of that name — exact match wins over partial ones."""
    domain = [["name", "ilike", name]] + ([["is_company", "=", True]] if nur_firmen else [])
    treffer = await _rufe(request, "res.partner", "search_read", domain,
                          fields=["id", "display_name", "name"], limit=10)
    genau = [t for t in treffer if t["name"].strip().lower() == name.strip().lower()]
    if len(genau) == 1:
        return genau[0], None
    if len(treffer) == 1:
        return treffer[0], None
    was = "Firma" if nur_firmen else "Kontakt"
    return None, {"hinweis": f"{was} „{name}“ " + ("nicht gefunden." if not treffer else "ist nicht eindeutig."),
                  "kandidaten": [t["display_name"] for t in treffer]}


@router.post("/kontakte")
async def kontakt_anlegen(body: NeuerKontakt, request: Request) -> dict:
    """Create a contact (person or company) as the user."""
    werte: dict = {"name": body.name, "is_company": body.firma}
    for feld, wert in (("email", body.email), ("phone", body.telefon), ("function", body.funktion),
                       ("street", body.strasse),
                       ("zip", body.plz), ("city", body.ort), ("comment", body.notiz)):
        if wert:
            werte[feld] = wert
    if body.zugehoerig_zu:
        firma, hinweis = await _eindeutig(request, body.zugehoerig_zu, nur_firmen=True)
        if hinweis:
            return {"angelegt": False, **hinweis}
        werte["parent_id"] = firma["id"]
    rid = await _rufe(request, "res.partner", "create", werte)
    aus = {"angelegt": True, "id": rid, "name": body.name, **_link("res.partner", rid)}
    if body.bild_url:
        aus.update(await _bild_setzen(request, rid, body.bild_url))
    return aus


class KontaktBild(BaseModel):
    kontakt: str = Field(min_length=1, max_length=200, description="name of the contact or company")
    bild_url: str = Field(min_length=8, max_length=2000, description="public image URL")


@router.post("/kontakte/bild")
async def kontakt_bild(body: KontaktBild, request: Request) -> dict:
    """Set a contact's picture (a company's logo) from a public image URL."""
    kontakt, hinweis = await _eindeutig(request, body.kontakt)
    if hinweis:
        return {"bild": False, **hinweis}
    aus = await _bild_setzen(request, kontakt["id"], body.bild_url)
    return {"kontakt": kontakt["display_name"], **aus, **_link("res.partner", kontakt["id"])}


class Notiz(BaseModel):
    kontakt: str = Field(min_length=1, max_length=200, description="name of the contact or company")
    text: str = Field(min_length=1, max_length=4000)


@router.post("/notiz")
async def notiz_anlegen(body: Notiz, request: Request) -> dict:
    """An internal note in the contact's history (chatter) — not sent to anyone."""
    kontakt, hinweis = await _eindeutig(request, body.kontakt)
    if hinweis:
        return {"angelegt": False, **hinweis}
    # message_post with the note subtype: internal, no follower gets an email.
    mid = await _rufe(request, "res.partner", "message_post", [kontakt["id"]],
                      body=body.text, message_type="comment", subtype_xmlid="mail.mt_note")
    return {"angelegt": True, "nachricht": mid, "kontakt": kontakt["display_name"],
            **_link("res.partner", kontakt["id"])}


class Verkaufschance(BaseModel):
    titel: str = Field(min_length=1, max_length=200)
    kontakt: str = Field(min_length=1, max_length=200, description="customer (contact or company)")
    erwarteter_umsatz: float | None = Field(default=None, ge=0, le=1e10)
    wahrscheinlichkeit: float | None = Field(default=None, ge=0, le=100)
    abschluss_bis: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    notiz: str | None = Field(default=None, max_length=2000)


@router.post("/verkaufschance")
async def verkaufschance_anlegen(body: Verkaufschance, request: Request) -> dict:
    """An opportunity in the user's CRM pipeline, assigned to the user."""
    kontakt, hinweis = await _eindeutig(request, body.kontakt)
    if hinweis:
        return {"angelegt": False, **hinweis}
    uid, _ = _zugang(request)
    werte: dict = {"name": body.titel, "type": "opportunity", "partner_id": kontakt["id"], "user_id": uid}
    if body.erwarteter_umsatz is not None:
        werte["expected_revenue"] = body.erwarteter_umsatz
    if body.wahrscheinlichkeit is not None:
        werte["probability"] = body.wahrscheinlichkeit
    if body.abschluss_bis:
        werte["date_deadline"] = body.abschluss_bis
    if body.notiz:
        werte["description"] = body.notiz
    try:
        rid = await _rufe(request, "crm.lead", "create", werte)
    except HTTPException as e:
        if e.status_code == 404:
            return {"angelegt": False, "hinweis": "In Odoo ist die App „CRM“ nicht installiert."}
        raise
    return {"angelegt": True, "id": rid, "titel": body.titel, "kunde": kontakt["display_name"],
            **_link("crm.lead", rid)}


# ── what a salesperson does every day — pipeline, activities, quotation ──

_LEAD_FELDER = ["display_name", "partner_id", "stage_id", "expected_revenue", "probability",
                "date_deadline", "activity_date_deadline", "activity_summary", "write_date"]


def _tage_seit(datum: str | None) -> int | None:
    if not datum:
        return None
    from datetime import date, datetime
    try:
        return (date.today() - datetime.fromisoformat(str(datum)[:19]).date()).days
    except ValueError:
        return None


class Pipeline(BaseModel):
    nur_meine: bool = Field(default=True, description="only opportunities assigned to the user")
    ohne_aktivitaet_seit: int | None = Field(default=None, ge=0, le=365,
                                             description="only opportunities without a planned activity and untouched for n days")
    anzahl: int = Field(default=20, ge=1, le=50)


@router.post("/pipeline")
async def pipeline(body: Pipeline, request: Request) -> dict:
    """Open opportunities by stage (count, expected revenue), with the next activity per
    opportunity — and the ones that are going stale (no planned activity for n days)."""
    uid, _ = _zugang(request)
    domain = [["type", "=", "opportunity"], ["active", "=", True],
              ["stage_id.is_won", "=", False], ["probability", "<", 100]]
    if body.nur_meine:
        domain.append(["user_id", "=", uid])
    try:
        stufen = await _rufe(request, "crm.lead", "read_group", domain, ["expected_revenue:sum"],
                             ["stage_id"], lazy=False)
        reihen = await _rufe(request, "crm.lead", "search_read", domain, fields=_LEAD_FELDER,
                             limit=200, order="stage_id, date_deadline")
    except HTTPException as e:
        if e.status_code == 404:
            return {"anzahl": 0, "stufen": [], "chancen": [],
                    "hinweis": "In Odoo ist die App „CRM“ nicht installiert."}
        raise
    chancen = []
    for r in reihen:
        z = _zeile("crm.lead", r)
        z["ohne_aktivitaet"] = not r.get("activity_date_deadline")
        z["unberuehrt_seit_tagen"] = _tage_seit(r.get("write_date"))
        z.pop("write_date", None)
        if body.ohne_aktivitaet_seit is not None and not (
                z["ohne_aktivitaet"] and (z["unberuehrt_seit_tagen"] or 0) >= body.ohne_aktivitaet_seit):
            continue
        chancen.append(z)
    return {
        "anzahl": len(chancen),
        "stufen": [{"stufe": (s.get("stage_id") or [None, "–"])[1], "anzahl": s.get("__count", 0),
                    "erwarteter_umsatz": round(s.get("expected_revenue") or 0, 2)} for s in stufen],
        "chancen": chancen[: body.anzahl],
    }


class Aktivitaeten(BaseModel):
    bis_in_tagen: int = Field(default=7, ge=0, le=90, description="due within the next n days (overdue always included)")
    anzahl: int = Field(default=30, ge=1, le=100)


@router.post("/aktivitaeten")
async def aktivitaeten(body: Aktivitaeten, request: Request) -> dict:
    """The user's planned activities (calls, meetings, to-dos) — overdue first."""
    from datetime import date, timedelta
    uid, _ = _zugang(request)
    bis = (date.today() + timedelta(days=body.bis_in_tagen)).isoformat()
    reihen = await _rufe(request, "mail.activity", "search_read",
                         [["user_id", "=", uid], ["date_deadline", "<=", bis]],
                         fields=["res_model", "res_id", "res_name", "summary", "note",
                                 "date_deadline", "activity_type_id"],
                         limit=body.anzahl, order="date_deadline")
    heute = date.today().isoformat()
    aus = []
    for r in reihen:
        z = _zeile("mail.activity", r)
        z["status"] = _w(request, "überfällig" if r["date_deadline"] < heute else ("heute" if r["date_deadline"] == heute else "geplant"))
        if r.get("res_model") and r.get("res_id"):
            z.update(_link(r["res_model"], r["res_id"]))
        aus.append(z)
    return {"anzahl": len(aus), "aktivitaeten": aus}


_AKTIVITAET_ART = {"anruf": "mail.mail_activity_data_call", "termin": "mail.mail_activity_data_meeting",
                   "aufgabe": "mail.mail_activity_data_todo", "email": "mail.mail_activity_data_email"}


async def _chance(request: Request, titel: str) -> tuple[dict | None, dict | None]:
    """The one open opportunity of that name (exact match wins)."""
    treffer = await _rufe(request, "crm.lead", "search_read",
                          [["name", "ilike", titel], ["type", "=", "opportunity"]],
                          fields=["id", "display_name", "name", "partner_id", "stage_id"], limit=10)
    genau = [t for t in treffer if t["name"].strip().lower() == titel.strip().lower()]
    if len(genau) == 1:
        return genau[0], None
    if len(treffer) == 1:
        return treffer[0], None
    return None, {"hinweis": f"Verkaufschance „{titel}“ " + ("nicht gefunden." if not treffer else "ist nicht eindeutig."),
                  "kandidaten": [t["display_name"] for t in treffer]}


class Aktivitaet(BaseModel):
    art: str = Field(default="anruf", pattern="^(anruf|termin|aufgabe|email)$")
    zusammenfassung: str = Field(min_length=1, max_length=200)
    faellig_am: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    chance: str | None = Field(default=None, max_length=200, description="opportunity title")
    kontakt: str | None = Field(default=None, max_length=200, description="contact or company name")
    notiz: str | None = Field(default=None, max_length=2000)


@router.post("/aktivitaet")
async def aktivitaet_planen(body: Aktivitaet, request: Request) -> dict:
    """Plan an activity for the user on an opportunity or a contact (Odoo's own
    activity_schedule — appears in the chatter and the user's activity view)."""
    if bool(body.chance) == bool(body.kontakt):
        raise HTTPException(422, "Entweder `chance` oder `kontakt` angeben.")
    if body.chance:
        ziel, hinweis = await _chance(request, body.chance)
        model = "crm.lead"
    else:
        ziel, hinweis = await _eindeutig(request, body.kontakt)
        model = "res.partner"
    if hinweis:
        return {"angelegt": False, **hinweis}
    uid, _ = _zugang(request)
    kw = {"act_type_xmlid": _AKTIVITAET_ART[body.art], "date_deadline": body.faellig_am,
          "summary": body.zusammenfassung, "user_id": uid}
    if body.notiz:
        kw["note"] = body.notiz
    try:
        await _rufe(request, model, "activity_schedule", [ziel["id"]], **kw)
    except HTTPException as e:
        if e.status_code == 404 and model == "crm.lead":
            return {"angelegt": False, "hinweis": "In Odoo ist die App „CRM“ nicht installiert."}
        raise
    # activity_schedule returns a recordset, which the RPC layer renders as a string
    # ("mail.activity(12,)") — read the id back instead of parsing that.
    neu = await _rufe(request, "mail.activity", "search_read",
                      [["res_model", "=", model], ["res_id", "=", ziel["id"]], ["user_id", "=", uid]],
                      fields=["id"], limit=1, order="id desc")
    aid = neu[0]["id"] if neu else None
    return {"angelegt": True, "id": aid, "art": body.art, "faellig_am": body.faellig_am,
            "an": ziel["display_name"], **_link(model, ziel["id"])}


class AktivitaetErledigt(BaseModel):
    id: int = Field(ge=1, description="activity id from my_activities")
    rueckmeldung: str | None = Field(default=None, max_length=2000)


@router.post("/aktivitaet/erledigt")
async def aktivitaet_erledigen(body: AktivitaetErledigt, request: Request) -> dict:
    """Mark one of the user's activities as done (with an optional note in the chatter)."""
    uid, _ = _zugang(request)
    eigene = await _rufe(request, "mail.activity", "search_read",
                         [["id", "=", body.id], ["user_id", "=", uid]],
                         fields=["id", "summary", "res_name"], limit=1)
    if not eigene:
        return {"erledigt": False, "hinweis": "Diese Aktivität gehört nicht dem Nutzer oder gibt es nicht mehr."}
    kw = {"feedback": body.rueckmeldung} if body.rueckmeldung else {}
    await _rufe(request, "mail.activity", "action_feedback", [body.id], **kw)
    return {"erledigt": True, "id": body.id, "zusammenfassung": eigene[0].get("summary"),
            "an": eigene[0].get("res_name")}


class ChanceAendern(BaseModel):
    chance: str = Field(min_length=1, max_length=200, description="opportunity title")
    stufe: str | None = Field(default=None, max_length=100, description="target stage name")
    erwarteter_umsatz: float | None = Field(default=None, ge=0, le=1e10)
    wahrscheinlichkeit: float | None = Field(default=None, ge=0, le=100)
    abschluss_bis: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    neuer_titel: str | None = Field(default=None, min_length=1, max_length=200)


@router.post("/verkaufschance/aendern")
async def verkaufschance_aendern(body: ChanceAendern, request: Request) -> dict:
    """Move an opportunity to another stage or update its figures. Won/lost is a
    separate, approval-gated tool."""
    ziel, hinweis = await _chance(request, body.chance)
    if hinweis:
        return {"geaendert": False, **hinweis}
    werte: dict = {}
    if body.stufe:
        stufen = await _rufe(request, "crm.stage", "search_read", [["name", "ilike", body.stufe]],
                             fields=["id", "name", "is_won"], limit=10)
        genau = [s for s in stufen if s["name"].strip().lower() == body.stufe.strip().lower()] or stufen
        if len(genau) != 1:
            alle = await _rufe(request, "crm.stage", "search_read", [], fields=["name"], limit=20, order="sequence")
            return {"geaendert": False, "hinweis": f"Stufe „{body.stufe}“ " + ("nicht gefunden." if not stufen else "ist nicht eindeutig."),
                    "kandidaten": [s["name"] for s in alle]}
        if genau[0].get("is_won"):
            return {"geaendert": False, "hinweis": "Als gewonnen markieren geht nur über close_opportunity (Freigabe des Nutzers)."}
        werte["stage_id"] = genau[0]["id"]
    if body.erwarteter_umsatz is not None:
        werte["expected_revenue"] = body.erwarteter_umsatz
    if body.wahrscheinlichkeit is not None:
        werte["probability"] = body.wahrscheinlichkeit
    if body.abschluss_bis:
        werte["date_deadline"] = body.abschluss_bis
    if body.neuer_titel:
        werte["name"] = body.neuer_titel
    if not werte:
        raise HTTPException(422, "Nichts zu ändern angegeben.")
    await _rufe(request, "crm.lead", "write", [ziel["id"]], werte)
    return {"geaendert": True, "id": ziel["id"], "chance": body.neuer_titel or ziel["display_name"],
            "felder": sorted(werte), **_link("crm.lead", ziel["id"])}


class ChanceAbschliessen(BaseModel):
    chance: str = Field(min_length=1, max_length=200)
    ergebnis: str = Field(pattern="^(gewonnen|verloren)$")
    grund: str | None = Field(default=None, max_length=500, description="why it was lost")


@router.post("/verkaufschance/abschliessen")
async def verkaufschance_abschliessen(body: ChanceAbschliessen, request: Request) -> dict:
    """Mark an opportunity won or lost — approval-gated in the tool file (`freigabe: true`):
    the gateway turns the brain's call into a proposal the user confirms by button."""
    ziel, hinweis = await _chance(request, body.chance)
    if hinweis:
        return {"abgeschlossen": False, **hinweis}
    if body.ergebnis == "gewonnen":
        await _rufe(request, "crm.lead", "action_set_won", [ziel["id"]])
    else:
        kw = {}
        if body.grund:
            gruende = await _rufe(request, "crm.lost.reason", "search_read", [["name", "ilike", body.grund]],
                                  fields=["id"], limit=1)
            if gruende:
                kw["lost_reason_id"] = gruende[0]["id"]
        await _rufe(request, "crm.lead", "action_set_lost", [ziel["id"]], **kw)
    return {"abgeschlossen": True, "id": ziel["id"], "ergebnis": body.ergebnis,
            "chance": ziel["display_name"], **_link("crm.lead", ziel["id"])}


# ── Customer agreements (OCA agreement_legal) ──────────────────────────────────

_VERTRAG_FELDER = ["display_name", "name", "code", "partner_id", "agreement_type_id", "start_date", "end_date",
                   "state", "stage_id", "assigned_user_id", "to_review_date", "expiration_notice", "version"]
_VERTRAG_STATUS = {"draft": "Entwurf", "active": "aktiv", "inactive": "beendet"}


def _vertrag_zeile(r: dict, request: Request) -> dict:
    z = _zeile("agreement", r)
    z["status"] = _w(request, _VERTRAG_STATUS.get(r.get("state"), r.get("state")))
    z.pop("state", None)
    rest = _tage_seit(r.get("end_date"))
    if rest is not None:
        z["tage_bis_ende"] = -rest
    return z


def _vertragsapp_fehlt(e: HTTPException) -> dict:
    """404 from the agreement model = the app is not installed; anything else is re-raised."""
    if e.status_code == 404:
        return {"anzahl": 0, "treffer": [], "hinweis": "In Odoo ist die App „Verträge“ (agreement_legal) nicht installiert."}
    raise e


class Vorlagen(BaseModel):
    suche: str = Field(default="", max_length=200)


@router.post("/vertraege/vorlagen")
async def vertrag_vorlagen(body: Vorlagen, request: Request) -> dict:
    """The agreement templates (name, reference, type) — pick one for create_agreement."""
    domain = [["is_template", "=", True]]
    if body.suche:
        domain.append(["name", "ilike", body.suche])
    try:
        reihen = await _rufe(request, "agreement", "search_read", domain,
                             fields=["name", "code", "agreement_type_id", "description", "expiration_notice"],
                             limit=50, order="name")
    except HTTPException as e:
        return _vertragsapp_fehlt(e)
    return {"anzahl": len(reihen), "vorlagen": [_zeile("agreement", r) for r in reihen]}


class VertragSuche(BaseModel):
    suche: str = Field(default="", max_length=200, description="title, reference or customer")
    kunde: str | None = Field(default=None, max_length=200)
    nur_aktive: bool = False
    anzahl: int = Field(default=20, ge=1, le=50)


@router.post("/vertraege/suche")
async def vertraege_suchen(body: VertragSuche, request: Request) -> dict:
    """Customer agreements with term, state, stage and review date."""
    domain: list = [["is_template", "=", False]]
    if body.suche:
        domain += ["|", "|", ["name", "ilike", body.suche], ["code", "ilike", body.suche],
                   ["partner_id.name", "ilike", body.suche]]
    if body.kunde:
        domain.append(["partner_id.name", "ilike", body.kunde])
    if body.nur_aktive:
        domain.append(["state", "=", "active"])
    try:
        reihen = await _rufe(request, "agreement", "search_read", domain, fields=_VERTRAG_FELDER,
                             limit=body.anzahl, order="end_date asc, id desc")
    except HTTPException as e:
        return _vertragsapp_fehlt(e)
    return {"anzahl": len(reihen), "treffer": [_vertrag_zeile(r, request) for r in reihen]}


class Auslaufend(BaseModel):
    innerhalb_tagen: int = Field(default=90, ge=0, le=730)
    anzahl: int = Field(default=30, ge=1, le=100)


@router.post("/vertraege/auslaufend")
async def vertraege_auslaufend(body: Auslaufend, request: Request) -> dict:
    """Agreements whose end date (or review date) lies within the next n days, or has passed."""
    from datetime import date, timedelta
    bis = (date.today() + timedelta(days=body.innerhalb_tagen)).isoformat()
    domain = [["is_template", "=", False], ["state", "!=", "inactive"],
              "|", ["end_date", "<=", bis], ["to_review_date", "<=", bis]]
    try:
        reihen = await _rufe(request, "agreement", "search_read", domain, fields=_VERTRAG_FELDER,
                             limit=body.anzahl, order="end_date asc")
    except HTTPException as e:
        return _vertragsapp_fehlt(e)
    aus = [_vertrag_zeile(r, request) for r in reihen]
    for z in aus:
        z["abgelaufen"] = (z.get("tage_bis_ende") or 0) < 0
    return {"anzahl": len(aus), "bis": bis, "vertraege": aus}


class NeuerVertrag(BaseModel):
    vorlage: str = Field(min_length=1, max_length=200, description="template title or reference")
    kunde: str = Field(min_length=1, max_length=200, description="customer (contact or company)")
    titel: str = Field(min_length=1, max_length=200)
    beginn: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    ende: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    kuendigungsfrist_tage: int | None = Field(default=None, ge=0, le=730)
    angebot: str | None = Field(default=None, max_length=50, description="quotation number (S000xx) whose lines become the agreement's products/services")
    notiz: str | None = Field(default=None, max_length=4000)


@router.post("/vertraege")
async def vertrag_anlegen(body: NeuerVertrag, request: Request) -> dict:
    """A customer agreement from a template (DRAFT) — the template's sections and clauses
    come along; optionally the products of a quotation. Signing stays the user's click."""
    kunde, hinweis = await _eindeutig(request, body.kunde)
    if hinweis:
        return {"angelegt": False, **hinweis}
    try:
        vorlagen = await _rufe(request, "agreement", "search_read",
                               [["is_template", "=", True], "|", ["name", "ilike", body.vorlage], ["code", "ilike", body.vorlage]],
                               fields=["id", "name", "code"], limit=10)
    except HTTPException as e:
        return {"angelegt": False, "hinweis": _vertragsapp_fehlt(e)["hinweis"]}
    genau = [v for v in vorlagen if body.vorlage.strip().lower() in ((v.get("name") or "").lower(), (v.get("code") or "").lower())]
    if not (len(genau) == 1 or len(vorlagen) == 1):
        return {"angelegt": False, "hinweis": f"Vorlage „{body.vorlage}“ " + ("nicht gefunden." if not vorlagen else "ist nicht eindeutig."),
                "kandidaten": [v.get("name") for v in vorlagen]}
    vorlage = (genau or vorlagen)[0]
    # the module's own "new agreement from template": copies sections, clauses, terms
    aktion = await _rufe(request, "agreement", "create_new_agreement", [vorlage["id"]])
    vid = (aktion or {}).get("res_id") if isinstance(aktion, dict) else None
    if not vid:
        neu = await _rufe(request, "agreement", "search_read",
                          [["template_id", "=", vorlage["id"]], ["is_template", "=", False]],
                          fields=["id"], limit=1, order="id desc")
        vid = neu[0]["id"] if neu else None
    if not vid:
        raise HTTPException(502, "Odoo hat den Vertrag aus der Vorlage nicht angelegt.")
    uid, _ = _zugang(request)
    werte: dict = {"name": body.titel, "partner_id": kunde["id"], "assigned_user_id": uid}
    if body.beginn:
        werte["start_date"] = body.beginn
    if body.ende:
        werte["end_date"] = body.ende
    if body.kuendigungsfrist_tage is not None:
        werte["expiration_notice"] = body.kuendigungsfrist_tage
    if body.notiz:
        werte["description"] = body.notiz
    positionen = 0
    if body.angebot:
        auftraege = await _rufe(request, "sale.order", "search_read", [["name", "=", body.angebot.strip()]],
                                fields=["id", "name"], limit=1)
        if not auftraege:
            return {"angelegt": False, "hinweis": f"Angebot „{body.angebot}“ nicht gefunden."}
        zeilen = await _rufe(request, "sale.order.line", "search_read",
                             [["order_id", "=", auftraege[0]["id"]], ["display_type", "=", False]],
                             fields=["product_id", "name", "product_uom_qty", "product_uom"], limit=100)
        werte["line_ids"] = [(0, 0, {"product_id": (z.get("product_id") or [None])[0], "name": (z.get("name") or "")[:500],
                                     "qty": z.get("product_uom_qty") or 1, "uom_id": (z.get("product_uom") or [None])[0]})
                             for z in zeilen]
        positionen = len(zeilen)
        werte["description"] = ((body.notiz + "\n\n") if body.notiz else "") + f"Grundlage: Angebot {auftraege[0]['name']}"
    await _rufe(request, "agreement", "write", [vid], werte)
    v = (await _rufe(request, "agreement", "read", [vid], fields=["code", "name", "state"]) or [{}])[0]
    return {"angelegt": True, "id": vid, "nummer": v.get("code"), "titel": v.get("name"), "kunde": kunde["display_name"],
            "vorlage": vorlage.get("name"), "status": _w(request, _VERTRAG_STATUS.get(v.get("state"), "Entwurf")),
            "positionen": positionen, "beginn": body.beginn, "ende": body.ende, **_link("agreement", vid)}


class Position(BaseModel):
    produkt: str = Field(min_length=1, max_length=200, description="product name or internal reference")
    menge: float = Field(default=1, gt=0, le=1e6)
    preis: float | None = Field(default=None, ge=0, description="unit price; empty = list price")


class Angebot(BaseModel):
    kontakt: str = Field(min_length=1, max_length=200, description="customer (contact or company)")
    positionen: list[Position] = Field(min_length=1, max_length=30)
    gueltig_bis: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    chance: str | None = Field(default=None, max_length=200, description="link to this opportunity")
    notiz: str | None = Field(default=None, max_length=4000, description="terms shown on the quotation")


@router.post("/angebot")
async def angebot_anlegen(body: Angebot, request: Request) -> dict:
    """A quotation (sale.order, DRAFT) for a customer with product lines. Products must
    exist; unknown ones come back as `nicht_gefunden` with candidates. Nothing is sent —
    sending and confirming stay the user's click in Odoo."""
    kunde, hinweis = await _eindeutig(request, body.kontakt)
    if hinweis:
        return {"angelegt": False, **hinweis}
    zeilen, fehlend = [], []
    for p in body.positionen:
        # Odoo shows a product as "[REF] Name"; a search by that display form finds nothing
        such = re.sub(r"^\s*\[([^\]]+)\]\s*", "", p.produkt).strip() or p.produkt
        ref = re.match(r"^\s*\[([^\]]+)\]", p.produkt)
        try:
            treffer = await _rufe(request, "product.product", "search_read",
                                  ["|", ["name", "ilike", such], ["default_code", "ilike", ref.group(1) if ref else such],
                                   ["sale_ok", "=", True]],
                                  fields=["id", "display_name", "name", "default_code", "list_price"], limit=10)
        except HTTPException as e:
            if e.status_code == 404:
                return {"angelegt": False, "hinweis": "In Odoo ist die App „Verkauf“ nicht installiert."}
            raise
        genau = [t for t in treffer if p.produkt.strip().lower() in (
            (t.get("name") or "").strip().lower(), (t.get("default_code") or "").strip().lower(),
            (t.get("display_name") or "").strip().lower())]
        wahl = genau[0] if len(genau) == 1 else (treffer[0] if len(treffer) == 1 else None)
        if not wahl:
            fehlend.append({"produkt": p.produkt, "kandidaten": [t["display_name"] for t in treffer]})
            continue
        zeile = {"product_id": wahl["id"], "product_uom_qty": p.menge}
        if p.preis is not None:
            zeile["price_unit"] = p.preis
        zeilen.append((0, 0, zeile))
    if fehlend:
        return {"angelegt": False, "hinweis": "Produkte nicht (eindeutig) gefunden — Angebot nicht angelegt.",
                "nicht_gefunden": fehlend}
    uid, _ = _zugang(request)
    werte: dict = {"partner_id": kunde["id"], "order_line": zeilen, "user_id": uid}
    if body.gueltig_bis:
        werte["validity_date"] = body.gueltig_bis
    if body.notiz:
        werte["note"] = body.notiz
    if body.chance:
        chance, hinweis = await _chance(request, body.chance)
        if hinweis:
            return {"angelegt": False, **hinweis}
        werte["opportunity_id"] = chance["id"]
    try:
        rid = await _rufe(request, "sale.order", "create", werte)
    except HTTPException as e:
        if e.status_code == 404:
            return {"angelegt": False, "hinweis": "In Odoo ist die App „Verkauf“ nicht installiert."}
        raise
    auftrag = await _rufe(request, "sale.order", "read", [rid], fields=["name", "amount_untaxed", "amount_total", "state"])
    a = auftrag[0] if auftrag else {}
    return {"angelegt": True, "id": rid, "nummer": a.get("name"), "kunde": kunde["display_name"],
            "netto": a.get("amount_untaxed"), "brutto": a.get("amount_total"), "status": _w(request, "Entwurf"),
            "positionen": len(zeilen), **_link("sale.order", rid)}


# ── Order process: status, previews, and the binding steps ───────────────────
# The binding steps (send a quotation, confirm an order, issue an invoice) carry
# `freigabe: true` in clara-tools.d/odoo.yaml: the tool gateway runs them only after
# the user's approval or, inside a business process, within a limit the user set.
# Each has a preview that states the amount and what speaks against running it
# unattended (`sperren`) — facts read from Odoo, never judged by a model.

class AuftragRef(BaseModel):
    auftrag: str = Field(min_length=1, max_length=50, description="quotation / order number, e.g. S00042")
    # accepted so a preview takes the same arguments as the step it previews
    bestaetigung_senden: bool | None = None


async def _auftrag(request: Request, nummer: str, felder: list[str]) -> tuple[dict | None, dict | None]:
    try:
        treffer = await _rufe(request, "sale.order", "search_read", [["name", "=ilike", nummer.strip()]],
                              fields=["name", *felder], limit=2)
    except HTTPException as e:
        if e.status_code == 404:
            return None, {"hinweis": "In Odoo ist die App „Verkauf“ nicht installiert."}
        raise
    if len(treffer) != 1:
        return None, {"hinweis": f"Auftrag „{nummer}“ nicht gefunden. Die Nummer genau so angeben, wie Odoo sie führt."}
    return treffer[0], None


async def _optional(request: Request, model: str, method: str, *args, **kw):
    """A read that may fail for lack of rights or a missing app → None instead of an error."""
    try:
        return await _rufe(request, model, method, *args, **kw)
    except HTTPException as e:
        if e.status_code in (403, 404):
            return None
        raise


_STATUS = {"draft": "Angebot (Entwurf)", "sent": "Angebot gesendet", "sale": "Auftrag bestätigt",
           "cancel": "storniert"}
_LIEFER = {"draft": "Entwurf", "waiting": "wartet auf Vorgang", "confirmed": "wartet auf Ware",
           "assigned": "bereit", "done": "erledigt", "cancel": "storniert"}


@router.post("/auftrag/status")
async def auftrag_status(body: AuftragRef, request: Request) -> dict:
    """Where an order stands: state, deliveries, invoices and their payment."""
    a, hinweis = await _auftrag(request, body.auftrag, ["state", "partner_id", "amount_untaxed", "amount_total",
                                                        "invoice_status", "picking_ids", "invoice_ids"])
    if hinweis:
        return {"gefunden": False, **hinweis}
    out = {"gefunden": True, "nummer": a["name"], "kunde": (a.get("partner_id") or [0, ""])[1],
           "status": _w(request, _STATUS.get(a["state"], a["state"])), "netto": a["amount_untaxed"],
           "brutto": a["amount_total"],
           "abrechnung": _w(request, {"no": "nichts abzurechnen", "to invoice": "abzurechnen",
                                      "invoiced": "abgerechnet", "upselling": "Mehrmenge möglich"}.get(
                                          a.get("invoice_status"), a.get("invoice_status"))),
           **_link("sale.order", a["id"])}
    if a.get("picking_ids"):
        lief = await _optional(request, "stock.picking", "read", a["picking_ids"],
                               fields=["name", "state", "scheduled_date", "date_done"])
        out["lieferungen"] = ("nicht lesbar (Lagerrechte fehlen)" if lief is None else
                              [{"nummer": p["name"], "status": _w(request, _LIEFER.get(p["state"], p["state"])),
                                "geplant": p.get("scheduled_date") or None, "erledigt": p.get("date_done") or None}
                               for p in lief])
    if a.get("invoice_ids"):
        rech = await _optional(request, "account.move", "read", a["invoice_ids"],
                               fields=["name", "state", "payment_state", "amount_total", "amount_residual"])
        out["rechnungen"] = ("nicht lesbar (Rechnungsrechte fehlen)" if rech is None else
                             [{"nummer": r["name"], "status": _w(request, _BELEG.get(r["state"], r["state"])),
                               "zahlung": _w(request, _ZAHLUNG.get(r.get("payment_state"), r.get("payment_state"))), "brutto": r["amount_total"],
                               "offen": r["amount_residual"]} for r in rech])
    return out


async def _zeilen(request: Request, auftrag_id: int) -> list[dict]:
    return await _rufe(request, "sale.order.line", "search_read",
                       [["order_id", "=", auftrag_id], ["display_type", "=", False]],
                       fields=["product_id", "product_uom_qty", "qty_delivered", "qty_to_invoice",
                               "price_unit", "discount", "price_subtotal"])


@router.post("/auftrag/vorschau")
async def auftrag_vorschau(body: AuftragRef, request: Request) -> dict:
    """What confirming this quotation would bind the company to, and what speaks against
    doing it unattended."""
    a, hinweis = await _auftrag(request, body.auftrag, ["state", "partner_id", "amount_untaxed", "amount_total"])
    if hinweis:
        return {"gefunden": False, "sperren": [hinweis["hinweis"]], **hinweis}
    sperren: list[str] = []
    if a["state"] not in ("draft", "sent"):
        sperren.append(f"Der Auftrag ist nicht mehr im Angebotsstatus ({_STATUS.get(a['state'], a['state'])}).")
    kunde = a.get("partner_id") or [0, ""]
    partner = await _rufe(request, "res.partner", "read", [kunde[0]],
                          fields=["commercial_partner_id", "email"])
    stamm = (partner[0].get("commercial_partner_id") or [kunde[0]])[0] if partner else kunde[0]
    frueher = await _rufe(request, "sale.order", "search_count",
                          [["partner_id", "child_of", stamm], ["state", "=", "sale"], ["id", "!=", a["id"]]])
    if not frueher:
        sperren.append("Neuer Kunde: bisher kein bestätigter Auftrag.")
    zeilen = await _zeilen(request, a["id"])
    if not zeilen:
        sperren.append("Der Auftrag hat keine Positionen.")
    positionen = []
    produkte: list | None = []
    if zeilen:
        try:
            produkte = await _rufe(request, "product.product", "read",
                                   [z["product_id"][0] for z in zeilen if z.get("product_id")],
                                   fields=["is_storable", "free_qty"])
        except HTTPException as e:
            if e.status_code == 403:
                produkte = None
            elif "is_storable" in str(e.detail) or "free_qty" in str(e.detail):
                produkte = []           # no Inventory app: there is no stock to check
            else:
                raise
    bestand = {p["id"]: p for p in produkte or []}
    if zeilen and produkte is None:
        sperren.append("Verfügbarkeit nicht prüfbar (Lagerrechte fehlen).")
    for z in zeilen:
        pid, name = (z.get("product_id") or [0, "?"])[:2]
        pos = {"produkt": name, "menge": z["product_uom_qty"], "einzelpreis": z["price_unit"],
               "netto": z["price_subtotal"]}
        if z.get("discount"):
            pos["rabatt_prozent"] = z["discount"]
            sperren.append(f"Rabatt {z['discount']:g} % auf „{name}“.")
        b = bestand.get(pid)
        if b and b.get("is_storable"):
            pos["verfuegbar"] = b.get("free_qty")
            if (b.get("free_qty") or 0) < z["product_uom_qty"]:
                sperren.append(f"Fehlmenge bei „{name}“: {b.get('free_qty') or 0:g} von {z['product_uom_qty']:g} verfügbar.")
        positionen.append(pos)
    return {"gefunden": True, "nummer": a["name"], "kunde": kunde[1], "betrag": a["amount_untaxed"],
            "brutto": a["amount_total"], "fruehere_auftraege": frueher, "positionen": positionen,
            "kunde_hat_mail": bool(partner and partner[0].get("email")), "sperren": sperren,
            **_link("sale.order", a["id"])}


async def _vorlage_senden(request: Request, modul: str, name: str, model: str, rid: int,
                          aktion: str | None = None) -> tuple[bool, str]:
    """Send Odoo's own mail template for a record. Returns (sent, note).

    Which template fits is Odoo's knowledge: `aktion` is the record's own "send" action
    (the button in Odoo's UI) — it names the template for the record's current state
    (quotation vs. order confirmation, request vs. purchase order). Only where there is
    no such action the template is looked up by its id."""
    tid = None
    if aktion:
        akt = await _optional(request, model, aktion, [rid])
        if isinstance(akt, dict):
            tid = (akt.get("context") or {}).get("default_template_id") or None
    if not tid:
        ref = await _optional(request, "ir.model.data", "search_read",
                              [["module", "=", modul], ["name", "=", name], ["model", "=", "mail.template"]],
                              fields=["res_id"], limit=1)
        tid = ref[0]["res_id"] if ref else None
    if not tid and not aktion:
        # ordinary users may not read ir.model.data — the oldest template of the model is Odoo's own
        vorl = await _optional(request, "mail.template", "search_read", [["model", "=", model]],
                               fields=["id"], limit=1, order="id")
        tid = vorl[0]["id"] if vorl else None
    if not tid:
        return False, "Keine passende Mailvorlage in Odoo gefunden."
    try:
        await _rufe(request, "mail.template", "send_mail", [tid], rid, force_send=True)
    except HTTPException as e:
        return False, f"Odoo konnte die Mail nicht senden ({str(e.detail)[:160]})."
    return True, ""


class AngebotSenden(BaseModel):
    auftrag: str = Field(min_length=1, max_length=50)


@router.post("/angebot/senden")
async def angebot_senden(body: AngebotSenden, request: Request) -> dict:
    """Mail the quotation to the customer with Odoo's template and mark it as sent."""
    a, hinweis = await _auftrag(request, body.auftrag, ["state", "partner_id"])
    if hinweis:
        return {"gesendet": False, **hinweis}
    if a["state"] not in ("draft", "sent"):
        return {"gesendet": False, "hinweis": f"Kein Angebot mehr ({_STATUS.get(a['state'], a['state'])})."}
    partner = await _rufe(request, "res.partner", "read", [a["partner_id"][0]], fields=["email"])
    if not (partner and partner[0].get("email")):
        return {"gesendet": False, "hinweis": "Der Kunde hat in Odoo keine E-Mail-Adresse."}
    ok, notiz = await _vorlage_senden(request, "sale", "email_template_edi_sale", "sale.order", a["id"],
                                      aktion="action_quotation_send")
    if not ok:
        return {"gesendet": False, "hinweis": notiz}
    if a["state"] == "draft":
        await _rufe(request, "sale.order", "write", [a["id"]], {"state": "sent"})
    return {"gesendet": True, "nummer": a["name"], "an": partner[0]["email"], **_link("sale.order", a["id"])}


class AuftragBestaetigen(BaseModel):
    auftrag: str = Field(min_length=1, max_length=50)
    bestaetigung_senden: bool = Field(default=True, description="mail the order confirmation to the customer")


@router.post("/auftrag/bestaetigen")
async def auftrag_bestaetigen(body: AuftragBestaetigen, request: Request) -> dict:
    """Confirm a quotation: it becomes a binding sales order, Odoo creates the delivery."""
    a, hinweis = await _auftrag(request, body.auftrag, ["state", "partner_id"])
    if hinweis:
        return {"bestaetigt": False, **hinweis}
    if a["state"] == "sale":
        return {"bestaetigt": True, "nummer": a["name"], "hinweis": "War schon bestätigt.",
                **_link("sale.order", a["id"])}
    if a["state"] not in ("draft", "sent"):
        return {"bestaetigt": False, "hinweis": f"Nicht bestätigbar ({_STATUS.get(a['state'], a['state'])})."}
    await _rufe(request, "sale.order", "action_confirm", [a["id"]])
    nach = await _rufe(request, "sale.order", "read", [a["id"]],
                       fields=["state", "amount_untaxed", "amount_total", "picking_ids"])
    n = nach[0] if nach else {}
    out = {"bestaetigt": n.get("state") == "sale", "nummer": a["name"], "kunde": a["partner_id"][1],
           "netto": n.get("amount_untaxed"), "brutto": n.get("amount_total"),
           "lieferungen": len(n.get("picking_ids") or []), **_link("sale.order", a["id"])}
    if out["bestaetigt"] and body.bestaetigung_senden:
        partner = await _rufe(request, "res.partner", "read", [a["partner_id"][0]], fields=["email"])
        if partner and partner[0].get("email"):
            ok, notiz = await _vorlage_senden(request, "sale", "mail_template_sale_confirmation",
                                              "sale.order", a["id"], aktion="action_quotation_send")
            out["bestaetigung_gesendet"] = ok
            if not ok:
                out["hinweis"] = notiz
        else:
            out.update(bestaetigung_gesendet=False, hinweis="Der Kunde hat in Odoo keine E-Mail-Adresse.")
    return out


class RechnungRef(BaseModel):
    auftrag: str = Field(min_length=1, max_length=50)
    senden: bool = Field(default=True, description="mail the posted invoice to the customer")


@router.post("/rechnung/vorschau")
async def rechnung_vorschau(body: RechnungRef, request: Request) -> dict:
    """What an invoice for this order would cover, and what speaks against issuing it unattended."""
    a, hinweis = await _auftrag(request, body.auftrag, ["state", "partner_id", "invoice_status"])
    if hinweis:
        return {"gefunden": False, "sperren": [hinweis["hinweis"]], **hinweis}
    sperren: list[str] = []
    if a["state"] != "sale":
        sperren.append("Der Auftrag ist nicht bestätigt.")
    if a.get("invoice_status") != "to invoice":
        sperren.append("Zu diesem Auftrag ist gerade nichts abzurechnen.")
    zeilen = await _zeilen(request, a["id"])
    betrag, positionen = 0.0, []
    for z in zeilen:
        name = (z.get("product_id") or [0, "?"])[1]
        menge = z["product_uom_qty"] or 0
        anteil = (z["price_subtotal"] / menge * z["qty_to_invoice"]) if menge else 0.0
        betrag += anteil
        positionen.append({"produkt": name, "bestellt": menge, "geliefert": z["qty_delivered"],
                           "abzurechnen": z["qty_to_invoice"], "netto": round(anteil, 2)})
        if z["qty_delivered"] < menge:
            sperren.append(f"Teillieferung bei „{name}“: {z['qty_delivered']:g} von {menge:g} geliefert.")
    return {"gefunden": True, "nummer": a["name"], "kunde": a["partner_id"][1], "betrag": round(betrag, 2),
            "positionen": positionen, "sperren": sperren, **_link("sale.order", a["id"])}


@router.post("/rechnung/stellen")
async def rechnung_stellen(body: RechnungRef, request: Request) -> dict:
    """Create the invoice for what the order has to be invoiced, and post it."""
    a, hinweis = await _auftrag(request, body.auftrag, ["state", "invoice_status", "invoice_ids", "partner_id"])
    if hinweis:
        return {"gestellt": False, **hinweis}
    if a["state"] != "sale" or a.get("invoice_status") != "to invoice":
        return {"gestellt": False, "hinweis": "Zu diesem Auftrag ist gerade nichts abzurechnen."}
    vorher = set(a.get("invoice_ids") or [])
    try:
        wid = await _rufe(request, "sale.advance.payment.inv", "create",
                          {"advance_payment_method": "delivered", "sale_order_ids": [(6, 0, [a["id"]])]})
        await _rufe(request, "sale.advance.payment.inv", "create_invoices", [wid])
    except HTTPException as e:
        if e.status_code == 403:
            return {"gestellt": False, "hinweis": "In Odoo fehlt dir das Recht, Rechnungen zu erstellen."}
        raise
    nach = await _rufe(request, "sale.order", "read", [a["id"]], fields=["invoice_ids"])
    neu = sorted(set((nach[0] if nach else {}).get("invoice_ids") or []) - vorher)
    if not neu:
        return {"gestellt": False, "hinweis": "Odoo hat keine Rechnung erzeugt."}
    await _rufe(request, "account.move", "action_post", neu)
    rech = await _rufe(request, "account.move", "read", neu,
                       fields=["name", "state", "amount_untaxed", "amount_total", "invoice_date_due"])
    out = {"gestellt": all(r["state"] == "posted" for r in rech), "auftrag": a["name"],
           "kunde": a["partner_id"][1],
           "rechnungen": [{"nummer": r["name"], "netto": r["amount_untaxed"], "brutto": r["amount_total"],
                           "faellig": r.get("invoice_date_due") or None, **_link("account.move", r["id"])}
                          for r in rech]}
    if not (out["gestellt"] and body.senden):
        out["versendet"] = False
        return out
    partner = await _rufe(request, "res.partner", "read", [a["partner_id"][0]], fields=["email"])
    if not (partner and partner[0].get("email")):
        out.update(versendet=False, hinweis="Gebucht. Nicht versendet: der Kunde hat in Odoo keine E-Mail-Adresse.")
        return out
    gesendet = []
    for r in rech:
        ok, notiz = await _vorlage_senden(request, "account", "email_template_edi_invoice", "account.move", r["id"])
        gesendet.append(ok)
        if not ok:
            out["hinweis"] = f"Gebucht. Versand fehlgeschlagen: {notiz}"
    out["versendet"] = all(gesendet)
    if out["versendet"]:
        out["an"] = partner[0]["email"]
    return out


# ── Replenishment: what is short, purchase order as a draft, placing it ──────
# Placing a purchase order binds the company like confirming a sale does: it carries
# `freigabe: true` and a limit of its own; its preview names what speaks against it.

class Engpass(BaseModel):
    anzahl: int = Field(default=20, ge=1, le=50)


@router.post("/lager/engpaesse")
async def lager_engpaesse(body: Engpass, request: Request) -> dict:
    """Products below their reordering rule: on hand, forecast, minimum, and what to order."""
    try:
        regeln = await _rufe(request, "stock.warehouse.orderpoint", "search_read", [["qty_to_order", ">", 0]],
                             fields=["product_id", "product_min_qty", "product_max_qty", "qty_on_hand",
                                     "qty_forecast", "qty_to_order", "supplier_id"], limit=body.anzahl)
    except HTTPException as e:
        if e.status_code == 404:
            return {"anzahl": 0, "engpaesse": [], "hinweis": "In Odoo ist die App „Lager“ nicht installiert."}
        raise
    out = []
    for r in regeln:
        zeile = {"produkt": (r.get("product_id") or [0, "?"])[1], "bestand": r["qty_on_hand"],
                 "prognose": r["qty_forecast"], "mindestbestand": r["product_min_qty"],
                 "hoechstbestand": r["product_max_qty"], "bestellvorschlag": r["qty_to_order"]}
        if r.get("supplier_id"):
            zeile["lieferant"] = r["supplier_id"][1]
        out.append(zeile)
    return {"anzahl": len(out), "engpaesse": out}


class BestellPosition(BaseModel):
    produkt: str = Field(min_length=1, max_length=200, description="product name or internal reference")
    menge: float = Field(gt=0, le=1e6)
    preis: float | None = Field(default=None, ge=0, description="unit price; empty = the supplier's price in Odoo")


class Bestellung(BaseModel):
    positionen: list[BestellPosition] = Field(min_length=1, max_length=30)
    lieferant: str | None = Field(default=None, max_length=200,
                                  description="supplier; empty = the product's first supplier in Odoo")
    herkunft: str | None = Field(default=None, max_length=80, description="what caused it, e.g. the sales order number")


async def _hinterlegter_preis(request: Request, lieferant_id: int, produkt_id: int, menge: float) -> float | None:
    """The supplier's stored unit price for this quantity (the price break that applies),
    or None where none is stored."""
    preise = await _rufe(request, "product.supplierinfo", "search_read",
                         [["partner_id", "=", lieferant_id], "|", ["product_id", "=", produkt_id],
                          ["product_tmpl_id.product_variant_ids", "in", [produkt_id]]],
                         fields=["price", "min_qty"], order="min_qty desc")
    if not preise:
        return None
    passend = next((x for x in preise if x["min_qty"] <= menge), None)
    return (passend or preise[-1])["price"]


async def _produkt(request: Request, text: str, feld: str) -> tuple[dict | None, list[str]]:
    such = re.sub(r"^\s*\[([^\]]+)\]\s*", "", text).strip() or text
    ref = re.match(r"^\s*\[([^\]]+)\]", text)
    treffer = await _rufe(request, "product.product", "search_read",
                          ["|", ["name", "ilike", such], ["default_code", "ilike", ref.group(1) if ref else such],
                           [feld, "=", True]],
                          fields=["id", "display_name", "name", "default_code", "seller_ids"], limit=10)
    genau = [t for t in treffer if text.strip().lower() in (
        (t.get("name") or "").strip().lower(), (t.get("default_code") or "").strip().lower(),
        (t.get("display_name") or "").strip().lower())]
    wahl = genau[0] if len(genau) == 1 else (treffer[0] if len(treffer) == 1 else None)
    return wahl, [t["display_name"] for t in treffer]


@router.post("/bestellung")
async def bestellung_anlegen(body: Bestellung, request: Request) -> dict:
    """A purchase order as a DRAFT (request for quotation). Nothing is sent or ordered."""
    produkte, fehlend = [], []
    try:
        for p in body.positionen:
            wahl, kandidaten = await _produkt(request, p.produkt, "purchase_ok")
            if not wahl:
                fehlend.append({"produkt": p.produkt, "kandidaten": kandidaten})
            produkte.append((p, wahl))
    except HTTPException as e:
        if e.status_code == 404:
            return {"angelegt": False, "hinweis": "In Odoo ist die App „Einkauf“ nicht installiert."}
        raise
    if fehlend:
        return {"angelegt": False, "hinweis": "Produkte nicht (eindeutig) gefunden — Bestellung nicht angelegt.",
                "nicht_gefunden": fehlend}
    if body.lieferant:
        lieferant, hinweis = await _eindeutig(request, body.lieferant)
        if hinweis:
            return {"angelegt": False, **hinweis}
        lid, lname = lieferant["id"], lieferant["display_name"]
    else:
        erster = produkte[0][1].get("seller_ids") or []
        info = await _rufe(request, "product.supplierinfo", "read", erster[:1], fields=["partner_id"]) if erster else []
        if not info:
            return {"angelegt": False, "hinweis": f"Für „{produkte[0][1]['display_name']}“ ist in Odoo kein "
                                                  "Lieferant hinterlegt — nenne den Lieferanten."}
        lid, lname = info[0]["partner_id"]
    zeilen = []
    for p, wahl in produkte:
        zeile = {"product_id": wahl["id"], "product_qty": p.menge}
        # No price given: the stored price break for this quantity, set here — Odoo's own
        # default took the price for one piece on an order of a hundred.
        preis = p.preis if p.preis is not None else await _hinterlegter_preis(request, lid, wahl["id"], p.menge)
        if preis is not None:
            zeile["price_unit"] = preis
        zeilen.append((0, 0, zeile))
    werte: dict = {"partner_id": lid, "order_line": zeilen}
    if body.herkunft:
        werte["origin"] = body.herkunft
    try:
        rid = await _rufe(request, "purchase.order", "create", werte)
    except HTTPException as e:
        if e.status_code == 404:
            return {"angelegt": False, "hinweis": "In Odoo ist die App „Einkauf“ nicht installiert."}
        raise
    b = (await _rufe(request, "purchase.order", "read", [rid], fields=["name", "amount_untaxed", "amount_total"]))[0]
    return {"angelegt": True, "id": rid, "nummer": b["name"], "lieferant": lname, "netto": b["amount_untaxed"],
            "brutto": b["amount_total"], "status": _w(request, "Entwurf"), "positionen": len(zeilen),
            **_link("purchase.order", rid)}


class BestellRef(BaseModel):
    bestellung: str = Field(min_length=1, max_length=50, description="purchase order number, e.g. P00007")
    senden: bool = Field(default=True, description="mail the order to the supplier")


_EINKAUF = {"draft": "Entwurf", "sent": "Anfrage gesendet", "to approve": "wartet auf Genehmigung in Odoo",
            "purchase": "bestellt", "done": "abgeschlossen", "cancel": "storniert"}


async def _bestellung(request: Request, nummer: str, felder: list[str]) -> tuple[dict | None, dict | None]:
    try:
        treffer = await _rufe(request, "purchase.order", "search_read", [["name", "=ilike", nummer.strip()]],
                              fields=["name", *felder], limit=2)
    except HTTPException as e:
        if e.status_code == 404:
            return None, {"hinweis": "In Odoo ist die App „Einkauf“ nicht installiert."}
        raise
    if len(treffer) != 1:
        return None, {"hinweis": f"Bestellung „{nummer}“ nicht gefunden. Die Nummer genau so angeben, wie Odoo sie führt."}
    return treffer[0], None


@router.post("/bestellung/status")
async def bestellung_status(body: BestellRef, request: Request) -> dict:
    """Where a purchase order stands: state, receipts, how much has arrived."""
    b, hinweis = await _bestellung(request, body.bestellung, ["state", "partner_id", "amount_untaxed", "origin",
                                                             "picking_ids", "date_planned"])
    if hinweis:
        return {"gefunden": False, **hinweis}
    zeilen = await _rufe(request, "purchase.order.line", "search_read",
                         [["order_id", "=", b["id"]], ["display_type", "=", False]],
                         fields=["product_id", "product_qty", "qty_received"])
    out = {"gefunden": True, "nummer": b["name"], "lieferant": b["partner_id"][1],
           "status": _w(request, _EINKAUF.get(b["state"], b["state"])), "netto": b["amount_untaxed"],
           "herkunft": b.get("origin") or None, "erwartet": b.get("date_planned") or None,
           "positionen": [{"produkt": (z.get("product_id") or [0, "?"])[1], "bestellt": z["product_qty"],
                           "eingegangen": z["qty_received"]} for z in zeilen],
           **_link("purchase.order", b["id"])}
    if b.get("picking_ids"):
        ein = await _optional(request, "stock.picking", "read", b["picking_ids"], fields=["name", "state", "date_done"])
        if ein is not None:
            out["wareneingaenge"] = [{"nummer": p["name"], "status": _w(request, _LIEFER.get(p["state"], p["state"])),
                                      "erledigt": p.get("date_done") or None} for p in ein]
    return out


@router.post("/bestellung/vorschau")
async def bestellung_vorschau(body: BestellRef, request: Request) -> dict:
    """What placing this purchase order would bind the company to, and what speaks
    against doing it unattended."""
    b, hinweis = await _bestellung(request, body.bestellung, ["state", "partner_id", "amount_untaxed", "amount_total"])
    if hinweis:
        return {"gefunden": False, "sperren": [hinweis["hinweis"]], **hinweis}
    sperren: list[str] = []
    if b["state"] not in ("draft", "sent"):
        sperren.append(f"Die Bestellung ist kein Entwurf mehr ({_EINKAUF.get(b['state'], b['state'])}).")
    frueher = await _rufe(request, "purchase.order", "search_count",
                          [["partner_id", "child_of", b["partner_id"][0]], ["state", "in", ["purchase", "done"]],
                           ["id", "!=", b["id"]]])
    if not frueher:
        sperren.append("Neuer Lieferant: bisher keine aufgegebene Bestellung.")
    zeilen = await _rufe(request, "purchase.order.line", "search_read",
                         [["order_id", "=", b["id"]], ["display_type", "=", False]],
                         fields=["product_id", "product_qty", "price_unit", "price_subtotal"])
    if not zeilen:
        sperren.append("Die Bestellung hat keine Positionen.")
    positionen = []
    for z in zeilen:
        pid, name = (z.get("product_id") or [0, "?"])[:2]
        pos = {"produkt": name, "menge": z["product_qty"], "einzelpreis": z["price_unit"], "netto": z["price_subtotal"]}
        hinterlegt = await _hinterlegter_preis(request, b["partner_id"][0], pid, z["product_qty"])
        if hinterlegt is None:
            sperren.append(f"Für „{name}“ ist bei diesem Lieferanten kein Preis hinterlegt.")
        elif z["price_unit"] > hinterlegt * 1.005:
            pos["hinterlegter_preis"] = hinterlegt
            sperren.append(f"Preis für „{name}“ ({z['price_unit']:g}) liegt über dem hinterlegten ({hinterlegt:g}).")
        positionen.append(pos)
    return {"gefunden": True, "nummer": b["name"], "lieferant": b["partner_id"][1],
            "betrag": b["amount_untaxed"], "brutto": b["amount_total"], "fruehere_bestellungen": frueher,
            "positionen": positionen, "sperren": sperren, **_link("purchase.order", b["id"])}


@router.post("/bestellung/aufgeben")
async def bestellung_aufgeben(body: BestellRef, request: Request) -> dict:
    """Place a draft purchase order: binding towards the supplier; Odoo creates the receipt."""
    b, hinweis = await _bestellung(request, body.bestellung, ["state", "partner_id"])
    if hinweis:
        return {"aufgegeben": False, **hinweis}
    if b["state"] in ("purchase", "done"):
        return {"aufgegeben": True, "nummer": b["name"], "hinweis": "War schon aufgegeben.",
                **_link("purchase.order", b["id"])}
    if b["state"] not in ("draft", "sent"):
        return {"aufgegeben": False, "hinweis": f"Nicht bestellbar ({_EINKAUF.get(b['state'], b['state'])})."}
    await _rufe(request, "purchase.order", "button_confirm", [b["id"]])
    n = (await _rufe(request, "purchase.order", "read", [b["id"]],
                     fields=["state", "amount_untaxed", "date_planned", "picking_ids"]))[0]
    out = {"aufgegeben": n["state"] in ("purchase", "done"), "nummer": b["name"], "lieferant": b["partner_id"][1],
           "netto": n["amount_untaxed"], "erwartet": n.get("date_planned") or None,
           "wareneingaenge": len(n.get("picking_ids") or []), **_link("purchase.order", b["id"])}
    if n["state"] == "to approve":
        out["hinweis"] = "Odoo verlangt für diesen Betrag zusätzlich die Genehmigung eines Einkaufsleiters."
    elif out["aufgegeben"] and body.senden:
        partner = await _rufe(request, "res.partner", "read", [b["partner_id"][0]], fields=["email"])
        if partner and partner[0].get("email"):
            ok, notiz = await _vorlage_senden(request, "purchase", "email_template_edi_purchase_done",
                                              "purchase.order", b["id"], aktion="action_rfq_send")
            out["versendet"] = ok
            if not ok:
                out["hinweis"] = notiz
        else:
            out.update(versendet=False, hinweis="Der Lieferant hat in Odoo keine E-Mail-Adresse.")
    return out


# ── Incoming invoice: bill from the purchase order, three-way match, posting ──
# The bill is created from the order (never typed in freely), so every line carries its
# order line. Posting makes it a liability in the books: `freigabe: true` and a limit of
# its own; the preview compares order, receipt and bill and names every difference.

class NeueEingangsrechnung(BaseModel):
    bestellung: str = Field(min_length=1, max_length=50, description="purchase order number, e.g. P00007")
    rechnungsnummer: str = Field(min_length=1, max_length=80, description="the supplier's invoice number as printed")
    rechnungsdatum: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$", description="invoice date, YYYY-MM-DD")


class EingangsrechnungRef(BaseModel):
    rechnung: str = Field(pattern=r"^\d+$", max_length=12, description="id of the bill, as create_vendor_bill returned it")
    betrag_laut_beleg: float | None = Field(default=None, ge=0, le=1e9,
                                            description="gross total printed on the supplier's invoice")


_ZAHLUNG = {"not_paid": "offen", "in_payment": "Zahlung unterwegs", "paid": "bezahlt", "partial": "teilweise bezahlt",
            "reversed": "storniert", "blocked": "gesperrt"}
_BELEG = {"draft": "Entwurf", "posted": "gebucht", "cancel": "storniert"}


async def _eingangsrechnung(request: Request, rid: str, felder: list[str]) -> tuple[dict | None, dict | None]:
    try:
        treffer = await _rufe(request, "account.move", "search_read",
                              [["id", "=", int(rid)], ["move_type", "=", "in_invoice"]],
                              fields=["name", *felder], limit=1)
    except HTTPException as e:
        if e.status_code == 404:
            return None, {"hinweis": "In Odoo ist die App „Rechnungen“ nicht installiert."}
        raise
    if not treffer:
        return None, {"hinweis": f"Eingangsrechnung {rid} nicht gefunden. Die id aus create_vendor_bill angeben."}
    return treffer[0], None


@router.post("/eingangsrechnung")
async def eingangsrechnung_anlegen(body: NeueEingangsrechnung, request: Request) -> dict:
    """A vendor bill as a DRAFT, created from what the purchase order has to be billed."""
    b, hinweis = await _bestellung(request, body.bestellung, ["state", "partner_id", "invoice_ids", "invoice_status"])
    if hinweis:
        return {"angelegt": False, **hinweis}
    if b["state"] not in ("purchase", "done"):
        return {"angelegt": False, "hinweis": f"Die Bestellung ist nicht aufgegeben ({_EINKAUF.get(b['state'], b['state'])})."}
    try:
        doppelt = await _rufe(request, "account.move", "search_read",
                              [["move_type", "=", "in_invoice"], ["partner_id", "child_of", b["partner_id"][0]],
                               ["ref", "=ilike", body.rechnungsnummer.strip()], ["state", "!=", "cancel"]],
                              fields=["name", "state"], limit=1)
    except HTTPException as e:
        if e.status_code == 404:
            return {"angelegt": False, "hinweis": "In Odoo ist die App „Rechnungen“ nicht installiert."}
        raise
    if doppelt:
        return {"angelegt": False, "id": str(doppelt[0]["id"]),
                "hinweis": f"Die Rechnungsnummer „{body.rechnungsnummer}“ dieses Lieferanten ist in Odoo schon erfasst "
                           f"({_BELEG.get(doppelt[0]['state'], doppelt[0]['state'])}). Nicht doppelt anlegen.",
                **_link("account.move", doppelt[0]["id"])}
    vorher = set(b.get("invoice_ids") or [])
    try:
        await _rufe(request, "purchase.order", "action_create_invoice", [b["id"]])
    except HTTPException as e:
        if e.status_code == 403:
            return {"angelegt": False, "hinweis": "In Odoo fehlt dir das Recht, Lieferantenrechnungen zu erstellen."}
        if e.status_code == 502:
            # Odoo's own refusal: nothing received yet, or everything is billed already
            return {"angelegt": False, "hinweis": "Zu dieser Bestellung ist gerade nichts abzurechnen — die Ware ist "
                                                  "noch nicht eingegangen oder schon vollständig berechnet."}
        raise
    nach = await _rufe(request, "purchase.order", "read", [b["id"]], fields=["invoice_ids"])
    neu = sorted(set((nach[0] if nach else {}).get("invoice_ids") or []) - vorher)
    if not neu:
        return {"angelegt": False, "hinweis": "Odoo hat keine Rechnung erzeugt."}
    await _rufe(request, "account.move", "write", neu[:1],
                {"ref": body.rechnungsnummer.strip(), "invoice_date": body.rechnungsdatum})
    r = (await _rufe(request, "account.move", "read", neu[:1],
                     fields=["amount_untaxed", "amount_total", "invoice_date_due"]))[0]
    return {"angelegt": True, "id": str(r["id"]), "bestellung": b["name"], "lieferant": b["partner_id"][1],
            "rechnungsnummer": body.rechnungsnummer.strip(), "netto": r["amount_untaxed"], "brutto": r["amount_total"],
            "faellig": r.get("invoice_date_due") or None, "status": _w(request, "Entwurf"), **_link("account.move", r["id"])}


@router.post("/eingangsrechnung/vorschau")
async def eingangsrechnung_vorschau(body: EingangsrechnungRef, request: Request) -> dict:
    """Order, receipt and bill side by side, and what speaks against posting unattended."""
    r, hinweis = await _eingangsrechnung(request, body.rechnung, [
        "state", "partner_id", "ref", "invoice_date", "amount_untaxed", "amount_total", "invoice_origin"])
    if hinweis:
        return {"gefunden": False, "sperren": [hinweis["hinweis"]], **hinweis}
    sperren: list[str] = []
    if r["state"] != "draft":
        sperren.append(f"Die Rechnung ist kein Entwurf mehr ({_BELEG.get(r['state'], r['state'])}).")
    if not r.get("ref"):
        sperren.append("Die Rechnungsnummer des Lieferanten fehlt.")
    if not r.get("invoice_date"):
        sperren.append("Das Rechnungsdatum fehlt.")
    if body.betrag_laut_beleg is None:
        sperren.append("Der Bruttobetrag laut Beleg ist nicht angegeben — kein Abgleich mit dem Dokument.")
    elif abs(body.betrag_laut_beleg - r["amount_total"]) > 0.01:
        sperren.append(f"Betrag laut Beleg ({body.betrag_laut_beleg:.2f}) weicht von der Rechnung aus der "
                       f"Bestellung ab ({r['amount_total']:.2f}).")
    zeilen = await _rufe(request, "account.move.line", "search_read",
                         [["move_id", "=", r["id"]], ["display_type", "=", "product"]],
                         fields=["product_id", "quantity", "price_unit", "price_subtotal", "purchase_line_id"])
    if not zeilen:
        sperren.append("Die Rechnung hat keine Positionen.")
    pids = [z["purchase_line_id"][0] for z in zeilen if z.get("purchase_line_id")]
    bestellt = {p["id"]: p for p in (await _rufe(
        request, "purchase.order.line", "read", pids,
        fields=["product_qty", "qty_received", "qty_invoiced", "price_unit"]) if pids else [])}
    positionen = []
    for z in zeilen:
        name = (z.get("product_id") or [0, "?"])[1]
        pos = {"produkt": name, "berechnet": z["quantity"], "einzelpreis": z["price_unit"], "netto": z["price_subtotal"]}
        p = bestellt.get((z.get("purchase_line_id") or [0])[0])
        if not p:
            sperren.append(f"„{name}“ hat keinen Bezug zu einer Bestellposition.")
        else:
            pos.update(bestellt=p["product_qty"], eingegangen=p["qty_received"], bestellpreis=p["price_unit"])
            # qty_invoiced counts every bill of the line that is not cancelled, this draft included
            if p["qty_invoiced"] > p["qty_received"] + 1e-6:
                sperren.append(f"„{name}“: berechnet {p['qty_invoiced']:g}, eingegangen erst {p['qty_received']:g}.")
            if p["qty_invoiced"] > p["product_qty"] + 1e-6:
                sperren.append(f"„{name}“: berechnet {p['qty_invoiced']:g}, bestellt nur {p['product_qty']:g}.")
            if abs(z["price_unit"] - p["price_unit"]) > max(0.005 * p["price_unit"], 0.005):
                sperren.append(f"Preis für „{name}“ ({z['price_unit']:g}) weicht vom Bestellpreis ab ({p['price_unit']:g}).")
        positionen.append(pos)
    return {"gefunden": True, "id": str(r["id"]), "lieferant": r["partner_id"][1], "rechnungsnummer": r.get("ref") or None,
            "bestellung": r.get("invoice_origin") or None, "betrag": r["amount_untaxed"], "brutto": r["amount_total"],
            "positionen": positionen, "sperren": sperren, **_link("account.move", r["id"])}


@router.post("/eingangsrechnung/buchen")
async def eingangsrechnung_buchen(body: EingangsrechnungRef, request: Request) -> dict:
    """Post a draft vendor bill: from then on it is a liability to be paid."""
    r, hinweis = await _eingangsrechnung(request, body.rechnung, ["state", "partner_id", "ref", "invoice_date"])
    if hinweis:
        return {"gebucht": False, **hinweis}
    if r["state"] == "posted":
        return {"gebucht": True, "nummer": r["name"], "hinweis": "War schon gebucht.", **_link("account.move", r["id"])}
    if r["state"] != "draft":
        return {"gebucht": False, "hinweis": f"Nicht buchbar ({_BELEG.get(r['state'], r['state'])})."}
    if not r.get("invoice_date"):
        return {"gebucht": False, "hinweis": "Das Rechnungsdatum fehlt."}
    try:
        await _rufe(request, "account.move", "action_post", [r["id"]])
    except HTTPException as e:
        if e.status_code == 403:
            return {"gebucht": False, "hinweis": "In Odoo fehlt dir das Recht, Rechnungen zu buchen."}
        raise
    n = (await _rufe(request, "account.move", "read", [r["id"]],
                     fields=["name", "state", "amount_untaxed", "amount_total", "invoice_date_due", "payment_state"]))[0]
    return {"gebucht": n["state"] == "posted", "id": str(r["id"]), "nummer": n["name"], "lieferant": r["partner_id"][1],
            "rechnungsnummer": r.get("ref") or None, "netto": n["amount_untaxed"], "brutto": n["amount_total"],
            "faellig": n.get("invoice_date_due") or None,
            "zahlung": _w(request, _ZAHLUNG.get(n.get("payment_state"), n.get("payment_state"))), **_link("account.move", r["id"])}


@router.post("/eingangsrechnung/status")
async def eingangsrechnung_status(body: EingangsrechnungRef, request: Request) -> dict:
    """Where a vendor bill stands: draft or posted, due date, what is still open."""
    r, hinweis = await _eingangsrechnung(request, body.rechnung, [
        "state", "partner_id", "ref", "amount_total", "amount_residual", "invoice_date_due", "payment_state",
        "invoice_origin"])
    if hinweis:
        return {"gefunden": False, **hinweis}
    return {"gefunden": True, "id": str(r["id"]), "nummer": r["name"] if r["state"] == "posted" else None,
            "lieferant": r["partner_id"][1], "rechnungsnummer": r.get("ref") or None,
            "bestellung": r.get("invoice_origin") or None, "status": _w(request, _BELEG.get(r["state"], r["state"])),
            "brutto": r["amount_total"], "offen": r["amount_residual"], "faellig": r.get("invoice_date_due") or None,
            "zahlung": _w(request, _ZAHLUNG.get(r.get("payment_state"), r.get("payment_state"))), **_link("account.move", r["id"])}
