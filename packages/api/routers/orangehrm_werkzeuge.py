"""OrangeHRM tools for Clara in a cell: leave balance, who is out, own leave
requests, request leave, punch in/out, employee directory.

Identity: the tool gateway (`routers/clara_tools.py`, `per_user: true`) sends the
CALLER's own OrangeHRM login as `x-orangehrm-zugang` (`username:password`, set by the cell
in services/zellen_zugaenge._orangehrm). Every call runs in a session of that user — the
role (ESS: own data, Supervisor: the team, Admin: never) decides what is visible, exactly
as in OrangeHRM's UI. Sessions are cached per user; approving, rejecting and anything an
HR administrator does is NOT reachable here.
"""
from __future__ import annotations

import os
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from auth import require_caller
from services.zellen_zugaenge import ORANGEHRM_URL, orangehrm_anmelden
from tlsverify import TLS_VERIFY

BASE_DOMAIN = os.environ.get("CLARAOS_BASE_DOMAIN", "")
ZEITZONE = os.environ.get("CLARAOS_TIMEZONE", "Europe/Berlin")

router = APIRouter(prefix="/api/claraos/orangehrm", tags=["orangehrm"])

_SESSION_TTL = 20 * 60
_sessions: dict[str, tuple[dict, float]] = {}   # username → (cookies, expires)
API = "/web/index.php/api/v2"


def _zugang(request: Request) -> tuple[str, str]:
    require_caller(request)
    name, _, pw = request.headers.get("x-orangehrm-zugang", "").partition(":")
    if not (name and pw):
        raise HTTPException(409, "Kein OrangeHRM-Zugang für diesen Nutzer.")
    return name, pw


async def _rufe(request: Request, methode: str, pfad: str, _zweiter: bool = False, **kw):
    if not ORANGEHRM_URL:
        raise HTTPException(409, "OrangeHRM ist in dieser Zelle nicht eingerichtet.")
    name, pw = _zugang(request)
    eintrag = _sessions.get(name)
    async with httpx.AsyncClient(timeout=40, follow_redirects=False, verify=TLS_VERIFY) as c:
        if eintrag and eintrag[1] > time.monotonic():
            c.cookies.update(eintrag[0])
        else:
            try:
                await orangehrm_anmelden(c, name, pw)
            except PermissionError:
                raise HTTPException(401, "OrangeHRM lehnt den Zugang ab.")   # gateway renews once
            _sessions[name] = (dict(c.cookies), time.monotonic() + _SESSION_TTL)
        r = await c.request(methode, f"{ORANGEHRM_URL}{API}{pfad}",
                            headers={"Accept": "application/json"}, **kw)
    if r.status_code == 401 or (r.status_code in (302, 303) and "/auth/login" in r.headers.get("location", "")):
        _sessions.pop(name, None)
        if not _zweiter:
            return await _rufe(request, methode, pfad, _zweiter=True, **kw)
        raise HTTPException(401, "OrangeHRM lehnt den Zugang ab.")
    if r.status_code == 403:
        raise HTTPException(403, "In OrangeHRM fehlt dir dafür die Berechtigung.")
    if r.status_code == 404:
        raise HTTPException(404, "In OrangeHRM nicht gefunden.")
    if r.status_code >= 400:
        detail = r.text[:300]
        try:
            detail = (r.json().get("error") or {}).get("message") or detail
        except ValueError:
            pass
        raise HTTPException(502 if r.status_code >= 500 else 422, f"OrangeHRM: {detail}")
    try:
        return r.json()
    except ValueError:
        return {}


def _link(pfad: str) -> dict:
    return {"link": f"https://orangehrm.{BASE_DOMAIN}/web/index.php{pfad}"} if BASE_DOMAIN else {}


def _name(e: dict | None) -> str | None:
    if not e:
        return None
    return " ".join(x for x in (e.get("firstName"), e.get("middleName"), e.get("lastName")) if x) or None


def _periode() -> tuple[str, str]:
    heute = date.today()
    return heute.replace(month=1, day=1).isoformat(), heute.replace(month=12, day=31).isoformat()


class Leer(BaseModel):
    pass


@router.post("/urlaubssaldo")
async def urlaubssaldo(body: Leer, request: Request) -> dict:
    """The user's leave balances per leave type (current leave period)."""
    try:
        d = await _rufe(request, "GET", "/leave/employees/leave-balances")
    except HTTPException as e:
        # OrangeHRM answers 500 when no leave period or no leave types exist yet
        if e.status_code == 502:
            return {"anzahl": 0, "salden": [],
                    "hinweis": "OrangeHRM kennt für dieses Konto noch keine Urlaubsperiode oder Urlaubsarten — "
                               "das richtet die Personalabteilung ein.", **_link("/leave/viewLeaveEntitlements")}
        raise
    aus = []
    for e in d.get("data") or []:
        u = e.get("usageBreakdown") or {}
        aus.append({k: v for k, v in {
            "urlaubsart": (e.get("leaveType") or {}).get("name"), "anspruch": u.get("entitled"),
            "genommen": u.get("taken"), "geplant": u.get("scheduled"), "beantragt": u.get("pending"),
            "rest": u.get("balance"), "zeitraum": f"{e.get('fromDate')} – {e.get('toDate')}" if e.get("fromDate") else None,
        }.items() if v is not None})
    return {"anzahl": len(aus), "salden": aus,
            "hinweis": None if aus else "Für dieses Konto sind (noch) keine Urlaubsansprüche eingetragen — das macht die Personalabteilung.",
            **_link("/leave/viewLeaveEntitlements")}


class WerFehlt(BaseModel):
    datum: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$", description="default today")


@router.post("/wer-fehlt")
async def wer_fehlt(body: WerFehlt, request: Request) -> dict:
    """Who is on leave on a day (as far as the user may see)."""
    tag = body.datum or date.today().isoformat()
    d = await _rufe(request, "GET", "/dashboard/employees/leaves", params={"date": tag, "limit": 50})
    aus = []
    for e in d.get("data") or []:
        aus.append({k: v for k, v in {
            "name": _name(e.get("employee")), "urlaubsart": (e.get("leaveType") or {}).get("name"),
            "dauer": (e.get("duration") or {}).get("type") if isinstance(e.get("duration"), dict) else e.get("duration"),
            "status": (e.get("leaveStatus") or e.get("status") or {}).get("name") if isinstance(e.get("leaveStatus") or e.get("status"), dict) else None,
        }.items() if v not in (None, "")})
    return {"datum": tag, "anzahl": len(aus), "abwesend": aus, **_link("/leave/viewLeaveList")}


class MeineAntraege(BaseModel):
    von: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    bis: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    anzahl: int = Field(default=20, ge=1, le=100)


_STATUS = {-1: "abgelehnt", 0: "storniert", 1: "beantragt", 2: "genehmigt", 3: "genommen"}


def _antrag_zeile(a: dict) -> dict:
    daten = a.get("dates") or {}
    status = a.get("leaveStatuses") or a.get("leaveStatus") or []
    if isinstance(status, dict):
        status = [status]
    return {k: v for k, v in {
        "id": a.get("id"), "von": daten.get("fromDate"), "bis": daten.get("toDate") or daten.get("fromDate"),
        "urlaubsart": (a.get("leaveType") or {}).get("name"), "tage": a.get("noOfDays"),
        "status": ", ".join(str(s.get("name") or _STATUS.get(s.get("id"), s.get("id"))) for s in status if isinstance(s, dict)) or None,
        "kommentar": (a.get("lastComment") or {}).get("comment") if isinstance(a.get("lastComment"), dict) else None,
        "mitarbeiter": _name(a.get("employee")),
    }.items() if v not in (None, "")}


@router.post("/antraege")
async def meine_antraege(body: MeineAntraege, request: Request) -> dict:
    """The user's own leave requests (default: this leave period)."""
    von, bis = _periode()
    params = {"fromDate": body.von or von, "toDate": body.bis or bis, "limit": body.anzahl}
    try:
        d = await _rufe(request, "GET", "/leave/leave-requests", params=params)
    except HTTPException as e:
        if e.status_code != 422:
            raise
        # Without a leave period OrangeHRM rejects the date filter — list without it.
        d = await _rufe(request, "GET", "/leave/leave-requests", params={"limit": body.anzahl})
    aus = [_antrag_zeile(a) for a in d.get("data") or []]
    return {"anzahl": len(aus), "antraege": aus, **_link("/leave/viewMyLeaveList")}


class Antrag(BaseModel):
    urlaubsart: str | None = Field(default=None, max_length=100, description="leave type name; empty = the only/first eligible one")
    von: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    bis: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$", description="default = von")
    dauer: str = Field(default="ganzer_tag", pattern="^(ganzer_tag|vormittag|nachmittag)$")
    kommentar: str | None = Field(default=None, max_length=250)


_DAUER = {"ganzer_tag": "full_day", "vormittag": "half_day_morning", "nachmittag": "half_day_afternoon"}


@router.post("/antrag")
async def antrag_stellen(body: Antrag, request: Request) -> dict:
    """A leave request for the user (status: pending — the supervisor approves in OrangeHRM)."""
    bis = body.bis or body.von
    if bis < body.von:
        raise HTTPException(422, "`bis` liegt vor `von`.")
    if body.dauer != "ganzer_tag" and bis != body.von:
        raise HTTPException(422, "Halbe Tage nur für einen einzelnen Tag.")
    arten = (await _rufe(request, "GET", "/leave/leave-types/eligible")).get("data") or []
    if not arten:
        return {"beantragt": False, "hinweis": "Für dieses Konto gibt es keine Urlaubsart mit Anspruch — "
                                                "das richtet die Personalabteilung ein."}
    if body.urlaubsart:
        genau = [a for a in arten if (a.get("name") or "").strip().lower() == body.urlaubsart.strip().lower()]
        teil = [a for a in arten if body.urlaubsart.strip().lower() in (a.get("name") or "").lower()]
        wahl = (genau or teil)[0] if len(genau) == 1 or len(teil) == 1 else None
        if not wahl:
            return {"beantragt": False, "hinweis": f"Urlaubsart „{body.urlaubsart}“ nicht eindeutig.",
                    "kandidaten": [a.get("name") for a in arten]}
    elif len(arten) == 1:
        wahl = arten[0]
    else:
        return {"beantragt": False, "hinweis": "Welche Urlaubsart?", "kandidaten": [a.get("name") for a in arten]}
    werte: dict = {"leaveTypeId": wahl["id"], "fromDate": body.von, "toDate": bis,
                   "duration": {"type": _DAUER[body.dauer]}}
    if bis != body.von:
        werte["partialOption"] = "none"
    if body.kommentar:
        werte["comment"] = body.kommentar
    try:
        d = await _rufe(request, "POST", "/leave/leave-requests", json=werte)
    except HTTPException as e:
        if e.status_code == 422:
            return {"beantragt": False, "hinweis": str(e.detail)}
        raise
    a = d.get("data") or {}
    return {"beantragt": True, "id": a.get("id"), "urlaubsart": wahl.get("name"), "von": body.von, "bis": bis,
            "status": "beantragt — wartet auf Genehmigung", **_link("/leave/viewMyLeaveList")}


async def _jetzt(request: Request) -> tuple[str, str, float, str]:
    """Current local date/time plus offset — OrangeHRM only accepts the real current time."""
    tz = ZoneInfo(ZEITZONE)
    try:
        d = (await _rufe(request, "GET", "/attendance/current-datetime")).get("data") or {}
        utc = datetime.fromisoformat(f"{d['utcDate']}T{d['utcTime']}").replace(tzinfo=timezone.utc)
    except Exception:
        utc = datetime.now(timezone.utc)
    lokal = utc.astimezone(tz)
    offset = lokal.utcoffset() or timedelta()
    return lokal.strftime("%Y-%m-%d"), lokal.strftime("%H:%M"), offset.total_seconds() / 3600, ZEITZONE


@router.post("/stempel/status")
async def stempel_status(body: Leer, request: Request) -> dict:
    """Punched in or out right now, since when."""
    try:
        d = (await _rufe(request, "GET", "/attendance/records/latest")).get("data") or {}
    except HTTPException as e:
        if e.status_code != 404:       # no record yet → 404
            raise
        d = {}
    if not d:
        return {"status": "ausgestempelt", "hinweis": "Noch nie gestempelt.", **_link("/attendance/punchIn")}
    zustand = ((d.get("state") or {}).get("name") or "").upper().replace("_", " ")
    ein = d.get("punchIn") or {}
    aus = d.get("punchOut") or {}
    return {"status": "eingestempelt" if "IN" in zustand and "OUT" not in zustand else "ausgestempelt",
            "seit": f"{ein.get('userDate')} {ein.get('userTime')}".strip() if ein else None,
            "bis": f"{aus.get('userDate')} {aus.get('userTime')}".strip() if aus and aus.get("userTime") else None,
            **_link("/attendance/punchIn")}


class Stempel(BaseModel):
    aktion: str = Field(pattern="^(ein|aus)$")
    notiz: str | None = Field(default=None, max_length=250)


@router.post("/stempel")
async def stempeln(body: Stempel, request: Request) -> dict:
    """Punch in or out now (current time; OrangeHRM rejects other times unless configured)."""
    datum, zeit, offset, tz = await _jetzt(request)
    werte: dict = {"date": datum, "time": zeit, "timezoneOffset": offset, "timezoneName": tz}
    if body.notiz:
        werte["note"] = body.notiz
    try:
        d = await _rufe(request, "POST" if body.aktion == "ein" else "PUT", "/attendance/records", json=werte)
    except HTTPException as e:
        if e.status_code == 422:
            return {"gestempelt": False, "hinweis": str(e.detail)}
        raise
    a = d.get("data") or {}
    return {"gestempelt": True, "aktion": "eingestempelt" if body.aktion == "ein" else "ausgestempelt",
            "zeit": f"{datum} {zeit}", "id": a.get("id"), **_link("/attendance/punchIn")}


class Verzeichnis(BaseModel):
    suche: str = Field(default="", max_length=100, description="name or id")
    anzahl: int = Field(default=20, ge=1, le=100)


@router.post("/verzeichnis")
async def verzeichnis(body: Verzeichnis, request: Request) -> dict:
    """The corporate directory: name, job title, unit, location, contact."""
    params: dict = {"limit": body.anzahl, "model": "detailed"}
    if body.suche.strip():
        params["nameOrId"] = body.suche.strip()
    d = await _rufe(request, "GET", "/directory/employees", params=params)
    aus = []
    for e in d.get("data") or []:
        aus.append({k: v for k, v in {
            "empNumber": e.get("empNumber"), "name": _name(e), "stelle": (e.get("jobTitle") or {}).get("title"),
            "abteilung": (e.get("subunit") or {}).get("name"), "standort": (e.get("location") or {}).get("name"),
            "email": e.get("workEmail"), "telefon": e.get("workTelephone"),
        }.items() if v not in (None, "")} | _link(f"/directory/viewDirectory/{e.get('empNumber')}"))
    return {"anzahl": len(aus), "gesamt": (d.get("meta") or {}).get("total"), "mitarbeiter": aus}
