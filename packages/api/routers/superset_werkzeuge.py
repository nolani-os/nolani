"""Superset tools for Clara in a cell: find dashboards and charts, read a
chart's numbers, list datasets and answer a data question with SQL — READ ONLY.

Identity: the tool gateway (`routers/clara_tools.py`, `per_user: true`) sends the
CALLER's own Superset login as `x-superset-zugang` (`username:password`, set by the cell
in services/zellen_zugaenge._superset). Every call signs in as that user (`provider: db`)
and runs with the user's roles (Alpha + sql_lab): the data sources, row-level security
and database rights apply exactly as in Superset's own UI. Tokens are cached per user
for a few minutes; nothing of Superset's write API is reachable here.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import time

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from auth import require_caller

SUPERSET_URL = os.environ.get("SUPERSET_INTERNAL_URL", "http://superset:8088").rstrip("/")
BASE_DOMAIN = os.environ.get("CLARAOS_BASE_DOMAIN", "")

router = APIRouter(prefix="/api/claraos/superset", tags=["superset"])

_TOKEN_TTL = 8 * 60          # FAB access tokens live 15 min by default
_tokens: dict[str, tuple[str, float, dict]] = {}   # username → (bearer, expires, cookies)
_NUR_LESEN = re.compile(r"^\s*(select|with|show|describe|explain)\b", re.I)
_VERBOTEN = re.compile(r"\b(insert|update|delete|drop|alter|create|truncate|grant|revoke|replace|merge|call|exec)\b", re.I)


def _zugang(request: Request) -> tuple[str, str]:
    require_caller(request)
    name, _, pw = request.headers.get("x-superset-zugang", "").partition(":")
    if not (name and pw):
        raise HTTPException(409, "Kein Superset-Zugang für diesen Nutzer.")
    return name, pw


async def _anmelden(c: httpx.AsyncClient, name: str, pw: str) -> tuple[str, dict]:
    r = await c.post(f"{SUPERSET_URL}/api/v1/security/login",
                     json={"username": name, "password": pw, "provider": "db", "refresh": False})
    if r.status_code != 200 or not r.json().get("access_token"):
        raise HTTPException(401, "Superset lehnt den Zugang ab.")   # gateway renews once
    bearer = r.json()["access_token"]
    # Superset checks CSRF on every POST, bearer or not: fetch the token with the session
    r = await c.get(f"{SUPERSET_URL}/api/v1/security/csrf_token/", headers={"Authorization": f"Bearer {bearer}"})
    kopf = {"Authorization": f"Bearer {bearer}", "Referer": f"{SUPERSET_URL}/"}
    if r.status_code == 200:
        kopf["X-CSRFToken"] = r.json().get("result", "")
    return bearer, kopf


async def _rufe(request: Request, methode: str, pfad: str, **kw):
    name, pw = _zugang(request)
    eintrag = _tokens.get(name)
    async with httpx.AsyncClient(timeout=60) as c:  # cell-internal, plain HTTP
        if not eintrag or eintrag[1] < time.monotonic():
            bearer, kopf = await _anmelden(c, name, pw)
            cookies = dict(c.cookies)
            _tokens[name] = (bearer, time.monotonic() + _TOKEN_TTL, {"kopf": kopf, "cookies": cookies})
        else:
            kopf, cookies = eintrag[2]["kopf"], eintrag[2]["cookies"]
        r = await c.request(methode, f"{SUPERSET_URL}{pfad}", headers=kopf, cookies=cookies, **kw)
        if r.status_code == 401:
            _tokens.pop(name, None)
            raise HTTPException(401, "Superset lehnt den Zugang ab.")
    if r.status_code == 403:
        raise HTTPException(403, "In Superset fehlt dir dafür die Berechtigung.")
    if r.status_code == 404:
        raise HTTPException(404, "In Superset nicht gefunden.")
    if r.status_code >= 400:
        detail = r.text[:400]
        try:
            j = r.json()
            detail = j.get("message") or j.get("errors") or detail
        except ValueError:
            pass
        raise HTTPException(502, f"Superset: {r.status_code} {json.dumps(detail, ensure_ascii=False)[:400]}")
    return r.json() if r.content else {}


def _link(art: str, rid: int | str) -> dict:
    pfade = {"dashboard": f"/superset/dashboard/{rid}/", "chart": f"/explore/?slice_id={rid}",
             "sqllab": "/sqllab/"}
    return {"link": f"https://superset.{BASE_DOMAIN}{pfade[art]}"} if BASE_DOMAIN else {}


def _q(**felder) -> str:
    """Superset's list filter: rison-like JSON in `q`."""
    return json.dumps(felder)


class Suche(BaseModel):
    suche: str = Field(default="", max_length=200)
    anzahl: int = Field(default=20, ge=1, le=50)


@router.post("/dashboards")
async def dashboards(body: Suche, request: Request) -> dict:
    """The dashboards the user may see, newest change first."""
    q: dict = {"page_size": body.anzahl, "order_column": "changed_on_delta_humanized", "order_direction": "asc"}
    if body.suche:
        q["filters"] = [{"col": "dashboard_title", "opr": "ct", "value": body.suche}]
    d = await _rufe(request, "GET", "/api/v1/dashboard/", params={"q": _q(**q)})
    aus = [{k: v for k, v in {
        "id": r.get("id"), "titel": r.get("dashboard_title"), "status": r.get("status"),
        "geaendert": r.get("changed_on_delta_humanized"), "von": (r.get("changed_by") or {}).get("first_name"),
    }.items() if v not in (None, "")} | _link("dashboard", r.get("slug") or r.get("id")) for r in d.get("result", [])]
    return {"anzahl": len(aus), "gesamt": d.get("count"), "dashboards": aus}


class DashboardId(BaseModel):
    dashboard: str = Field(min_length=1, max_length=200, description="title or id")


async def _dashboard(request: Request, wer: str) -> tuple[dict | None, dict | None]:
    if wer.isdigit():
        d = await _rufe(request, "GET", f"/api/v1/dashboard/{wer}")
        return d.get("result"), None
    d = await _rufe(request, "GET", "/api/v1/dashboard/",
                    params={"q": _q(filters=[{"col": "dashboard_title", "opr": "ct", "value": wer}], page_size=10)})
    treffer = d.get("result", [])
    genau = [t for t in treffer if (t.get("dashboard_title") or "").strip().lower() == wer.strip().lower()]
    if len(genau) == 1 or len(treffer) == 1:
        return (genau or treffer)[0], None
    return None, {"hinweis": f"Dashboard „{wer}“ " + ("nicht gefunden." if not treffer else "ist nicht eindeutig."),
                  "kandidaten": [t.get("dashboard_title") for t in treffer]}


@router.post("/dashboard/charts")
async def dashboard_charts(body: DashboardId, request: Request) -> dict:
    """The charts of one dashboard (id, name, chart type) — ids for chart_data."""
    db, hinweis = await _dashboard(request, body.dashboard)
    if hinweis:
        return {"anzahl": 0, "charts": [], **hinweis}
    d = await _rufe(request, "GET", f"/api/v1/dashboard/{db['id']}/charts")
    charts = []
    for c in d.get("result", []):
        fd = c.get("form_data") or {}
        charts.append({k: v for k, v in {
            "id": c.get("id"), "name": c.get("slice_name"), "typ": fd.get("viz_type"),
            "beschreibung": c.get("description") or None,
        }.items() if v not in (None, "")} | _link("chart", c.get("id")))
    return {"dashboard": db.get("dashboard_title"), "anzahl": len(charts), "charts": charts,
            **_link("dashboard", db.get("slug") or db.get("id"))}


class ChartId(BaseModel):
    chart: int = Field(ge=1, description="chart id from dashboard_charts")
    zeilen: int = Field(default=50, ge=1, le=500)


@router.post("/chart/daten")
async def chart_daten(body: ChartId, request: Request) -> dict:
    """The numbers behind a chart (its saved query), as rows."""
    try:
        d = await _rufe(request, "GET", f"/api/v1/chart/{body.chart}/data/", params={"format": "json", "type": "full"})
    except HTTPException as e:
        if e.status_code == 502 and "query context" in str(e.detail).lower():
            return {"zeilen": [], "hinweis": "Dieser Chart hat keine gespeicherte Abfrage — öffne ihn einmal in Superset "
                                             "und speichere ihn, oder frage die Daten mit run_sql ab."}
        raise
    ergebnis = (d.get("result") or [{}])[0]
    zeilen = ergebnis.get("data") or []
    return {"chart": body.chart, "spalten": ergebnis.get("colnames") or (list(zeilen[0]) if zeilen else []),
            "anzahl": len(zeilen), "zeilen": zeilen[: body.zeilen],
            "abgeschnitten": len(zeilen) > body.zeilen, "abfrage": (ergebnis.get("query") or "")[:1500],
            **_link("chart", body.chart)}


class Datasets(BaseModel):
    suche: str = Field(default="", max_length=200)
    dataset: str | None = Field(default=None, max_length=200, description="table name or id → its columns")
    anzahl: int = Field(default=30, ge=1, le=100)


@router.post("/datasets")
async def datasets(body: Datasets, request: Request) -> dict:
    """Databases and datasets (tables) the user may query; with `dataset` the columns of one."""
    if body.dataset:
        if body.dataset.isdigit():
            ds = (await _rufe(request, "GET", f"/api/v1/dataset/{body.dataset}")).get("result") or {}
        else:
            d = await _rufe(request, "GET", "/api/v1/dataset/",
                            params={"q": _q(filters=[{"col": "table_name", "opr": "ct", "value": body.dataset}], page_size=10)})
            treffer = d.get("result", [])
            genau = [t for t in treffer if (t.get("table_name") or "").lower() == body.dataset.lower()]
            if not (len(genau) == 1 or len(treffer) == 1):
                return {"hinweis": f"Dataset „{body.dataset}“ " + ("nicht gefunden." if not treffer else "ist nicht eindeutig."),
                        "kandidaten": [t.get("table_name") for t in treffer]}
            ds = (await _rufe(request, "GET", f"/api/v1/dataset/{(genau or treffer)[0]['id']}")).get("result") or {}
        db = ds.get("database") or {}
        return {"dataset": ds.get("table_name"), "schema": ds.get("schema"), "datenbank": db.get("database_name"),
                "datenbank_id": db.get("id"), "sql_view": (ds.get("sql") or None),
                "spalten": [{"name": s.get("column_name"), "typ": s.get("type"),
                             **({"beschreibung": s["description"]} if s.get("description") else {})}
                            for s in ds.get("columns") or []],
                "kennzahlen": [{"name": m.get("metric_name"), "ausdruck": m.get("expression")} for m in ds.get("metrics") or []]}
    dbs = await _rufe(request, "GET", "/api/v1/database/", params={"q": _q(page_size=50)})
    q: dict = {"page_size": body.anzahl, "order_column": "changed_on_delta_humanized", "order_direction": "asc"}
    if body.suche:
        q["filters"] = [{"col": "table_name", "opr": "ct", "value": body.suche}]
    d = await _rufe(request, "GET", "/api/v1/dataset/", params={"q": _q(**q)})
    return {
        "datenbanken": [{"id": x.get("id"), "name": x.get("database_name"), "schreibend_erlaubt": bool(x.get("allow_dml"))}
                        for x in dbs.get("result", [])],
        "anzahl": len(d.get("result", [])), "gesamt": d.get("count"),
        "datasets": [{"id": t.get("id"), "tabelle": t.get("table_name"), "schema": t.get("schema"),
                      "datenbank": (t.get("database") or {}).get("database_name"),
                      "datenbank_id": (t.get("database") or {}).get("id")} for t in d.get("result", [])],
    }


class Sql(BaseModel):
    datenbank_id: int = Field(ge=1, description="from list_datasets")
    sql: str = Field(min_length=6, max_length=8000)
    schema_: str | None = Field(default=None, alias="schema", max_length=200)
    zeilen: int = Field(default=100, ge=1, le=500)

    model_config = {"populate_by_name": True}


@router.post("/sql")
async def sql(body: Sql, request: Request) -> dict:
    """Run ONE read-only SQL statement as the user (SQL Lab, synchronous). Superset itself
    refuses DML on databases without allow_dml; this route refuses it before asking."""
    text = body.sql.strip().rstrip(";")
    if ";" in text:
        raise HTTPException(422, "Nur eine Anweisung je Aufruf.")
    if not _NUR_LESEN.match(text) or _VERBOTEN.search(text):
        raise HTTPException(422, "Nur lesende Abfragen (SELECT/WITH) — Ändern bleibt in Superset.")
    # Only fields of Superset's ExecutePayloadSchema — anything else is "Unknown field" (400).
    # client_id is an 11-character column in Superset's query table.
    werte = {"database_id": body.datenbank_id, "sql": text, "runAsync": False, "queryLimit": body.zeilen,
             "select_as_cta": False, "client_id": secrets.token_hex(5)}
    if body.schema_:
        werte["schema"] = body.schema_
    d = await _rufe(request, "POST", "/api/v1/sqllab/execute/", json=werte)
    if d.get("status") not in (None, "success"):
        return {"ok": False, "status": d.get("status"), "fehler": (d.get("errors") or d.get("message") or "")[:500] if isinstance(
            d.get("errors") or d.get("message"), str) else d.get("errors")}
    spalten = [s.get("name") for s in d.get("columns") or []]
    zeilen = d.get("data") or []
    return {"spalten": spalten, "anzahl": len(zeilen), "zeilen": zeilen[: body.zeilen],
            "abgeschnitten": bool((d.get("query") or {}).get("limitingFactor") not in (None, "NOT_LIMITED")),
            **_link("sqllab", 0)}
