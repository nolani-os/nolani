"""InvenTree tools for Clara in a cell: find parts, create a part with stock, book stock,
create a purchase order at a supplier.

Identity: the tool gateway (`routers/clara_tools.py`, `per_user: true`) sends the
CALLER's own InvenTree API token as `x-inventree-token` (created by the cell in
services/zellen_zugaenge._inventree). Every call runs as that InvenTree user — the
roles of their group apply exactly as in InvenTree's own UI; there is no shared account.

Only these operations are reachable (not a generic REST bridge); answers are compact
and carry a `link` to the record in InvenTree.
"""
from __future__ import annotations

import os

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from auth import require_caller

INVENTREE_URL = os.environ.get("INVENTREE_INTERNAL_URL", "http://inventree-server:8000").rstrip("/")
BASE_DOMAIN = os.environ.get("CLARAOS_BASE_DOMAIN", "")

router = APIRouter(prefix="/api/claraos/inventree", tags=["inventree"])


def _token(request: Request) -> str:
    require_caller(request)
    token = request.headers.get("x-inventree-token", "")
    if not token:
        raise HTTPException(409, "Kein InvenTree-Zugang für diesen Nutzer.")
    return token


async def _rufe(request: Request, methode: str, pfad: str, **kw):
    headers = {"Authorization": f"Token {_token(request)}", "Accept": "application/json"}
    async with httpx.AsyncClient(timeout=30) as c:  # cell-internal, plain HTTP
        r = await c.request(methode, f"{INVENTREE_URL}{pfad}", headers=headers, **kw)
    if r.status_code == 401:
        raise HTTPException(401, "InvenTree lehnt den Zugang ab.")  # gateway renews once
    if r.status_code == 403:
        raise HTTPException(403, "In InvenTree fehlt dir dafür die Berechtigung.")
    if r.status_code >= 400:
        raise HTTPException(502, f"InvenTree: {r.status_code} {r.text[:300]}")
    return r.json() if r.content else {}


def _link(art: str, pk: int) -> dict:
    pfade = {"part": f"/web/part/{pk}/details", "stock": f"/web/stock/item/{pk}/details",
             "po": f"/web/purchasing/purchase-order/{pk}/detail",
             "so": f"/web/sales/sales-order/{pk}/detail"}
    return {"link": f"https://inventree.{BASE_DOMAIN}{pfade[art]}"} if BASE_DOMAIN else {}


def _liste(antwort) -> list:
    """InvenTree lists come paginated ({results: [...]}) or plain."""
    return antwort.get("results", []) if isinstance(antwort, dict) else antwort


async def _eins(request: Request, pfad: str, name: str, was: str, feld: str = "name",
                **filter_) -> tuple[dict | None, dict | None]:
    """The one record of that name — an exact match wins over partial ones."""
    treffer = _liste(await _rufe(request, "GET", pfad, params={"search": name, "limit": 10, **filter_}))
    genau = [t for t in treffer if str(t.get(feld, "")).strip().lower() == name.strip().lower()]
    if len(genau) == 1:
        return genau[0], None
    if len(treffer) == 1:
        return treffer[0], None
    return None, {"hinweis": f"{was} „{name}“ " + ("nicht gefunden." if not treffer else "ist nicht eindeutig."),
                  "kandidaten": [t.get(feld) for t in treffer]}


def _teil_zeile(t: dict) -> dict:
    out = {"id": t["pk"], "name": t.get("full_name") or t.get("name"),
           "bestand": t.get("in_stock"), "mindestbestand": t.get("minimum_stock"),
           "kategorie": (t.get("category_detail") or {}).get("name") or t.get("category_name")}
    if t.get("IPN"):
        out["ipn"] = t["IPN"]
    if t.get("minimum_stock") and (t.get("in_stock") or 0) < t["minimum_stock"]:
        out["unter_mindestbestand"] = True
    return {k: v for k, v in out.items() if v not in (None, "")} | _link("part", t["pk"])


class TeileSuche(BaseModel):
    suche: str = Field(default="", max_length=200)
    nur_knapp: bool = Field(default=False, description="only parts below their minimum stock")
    anzahl: int = Field(default=10, ge=1, le=50)


@router.post("/teile/suche")
async def teile_suchen(body: TeileSuche, request: Request) -> dict:
    """Parts by name/IPN/description, with stock; optionally only those running low."""
    params: dict = {"search": body.suche, "limit": body.anzahl, "category_detail": "true"}
    if body.nur_knapp:
        params["low_stock"] = "true"
    teile = _liste(await _rufe(request, "GET", "/api/part/", params=params))
    return {"anzahl": len(teile), "treffer": [_teil_zeile(t) for t in teile]}


class NeuesTeil(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    beschreibung: str | None = Field(default=None, max_length=250)
    kategorie: str | None = Field(default=None, max_length=100, description="existing category")
    anfangsbestand: float | None = Field(default=None, ge=0, le=1e9)
    lagerort: str | None = Field(default=None, max_length=100, description="existing location")
    mindestbestand: float | None = Field(default=None, ge=0, le=1e9)


@router.post("/teile")
async def teil_anlegen(body: NeuesTeil, request: Request) -> dict:
    """A new purchasable part, optionally with initial stock at a location."""
    werte: dict = {"name": body.name, "description": body.beschreibung or "", "purchaseable": True,
                   "component": True, "active": True}
    if body.kategorie:
        kat, hinweis = await _eins(request, "/api/part/category/", body.kategorie, "Kategorie")
        if hinweis:
            return {"angelegt": False, **hinweis}
        werte["category"] = kat["pk"]
    if body.mindestbestand is not None:
        werte["minimum_stock"] = body.mindestbestand
    ort = None
    if body.anfangsbestand:
        if not body.lagerort:
            return {"angelegt": False, "hinweis": "Für einen Anfangsbestand fehlt der Lagerort."}
        ort, hinweis = await _eins(request, "/api/stock/location/", body.lagerort, "Lagerort")
        if hinweis:
            return {"angelegt": False, **hinweis}
    teil = await _rufe(request, "POST", "/api/part/", json=werte)
    antwort = {"angelegt": True, "id": teil["pk"], "name": teil.get("name"), **_link("part", teil["pk"])}
    if ort:
        posten = await _rufe(request, "POST", "/api/stock/",
                             json={"part": teil["pk"], "quantity": body.anfangsbestand, "location": ort["pk"]})
        posten = posten[0] if isinstance(posten, list) else posten
        antwort["bestand"] = body.anfangsbestand
        antwort["lagerort"] = ort.get("name")
    return antwort


class Buchung(BaseModel):
    teil: str = Field(min_length=1, max_length=100)
    menge: float = Field(description="positive = into stock, negative = out of stock", ge=-1e9, le=1e9)
    notiz: str | None = Field(default=None, max_length=250)


@router.post("/bestand")
async def bestand_buchen(body: Buchung, request: Request) -> dict:
    """Book stock in or out on the part's largest stock item (no new locations)."""
    if body.menge == 0:
        return {"gebucht": False, "hinweis": "Menge 0 — nichts zu buchen."}
    teil, hinweis = await _eins(request, "/api/part/", body.teil, "Teil")
    if hinweis:
        return {"gebucht": False, **hinweis}
    posten = _liste(await _rufe(request, "GET", "/api/stock/",
                                params={"part": teil["pk"], "in_stock": "true", "limit": 50}))
    if not posten:
        return {"gebucht": False, "hinweis": f"„{teil['name']}“ hat noch keinen Lagerbestand — "
                                             "lege ihn beim Anlegen des Teils mit an."}
    groesster = max(posten, key=lambda p: float(p.get("quantity") or 0))
    if body.menge < 0 and float(groesster.get("quantity") or 0) < -body.menge:
        return {"gebucht": False, "hinweis": f"Nur {groesster.get('quantity')} auf Lager."}
    pfad = "/api/stock/add/" if body.menge > 0 else "/api/stock/remove/"
    await _rufe(request, "POST", pfad, json={"items": [{"pk": groesster["pk"], "quantity": abs(body.menge)}],
                                             "notes": body.notiz or ""})
    neu = await _rufe(request, "GET", f"/api/part/{teil['pk']}/")
    return {"gebucht": True, "teil": teil["name"], "menge": body.menge, "bestand_jetzt": neu.get("in_stock"),
            **_link("part", teil["pk"])}


class Bestellung(BaseModel):
    lieferant: str = Field(min_length=1, max_length=100, description="existing supplier company")
    teil: str = Field(min_length=1, max_length=100)
    menge: float = Field(gt=0, le=1e9)
    preis: float | None = Field(default=None, ge=0, le=1e9, description="unit price")
    notiz: str | None = Field(default=None, max_length=250)


@router.post("/bestellung")
async def bestellung_anlegen(body: Bestellung, request: Request) -> dict:
    """A purchase order (draft, not sent) at a supplier with one line for the part."""
    firma, hinweis = await _eins(request, "/api/company/", body.lieferant, "Lieferant", is_supplier="true")
    if hinweis:
        return {"angelegt": False, **hinweis}
    teil, hinweis = await _eins(request, "/api/part/", body.teil, "Teil")
    if hinweis:
        return {"angelegt": False, **hinweis}
    # Order lines point to a supplier part (part at this supplier) — create it once.
    sp = _liste(await _rufe(request, "GET", "/api/company/part/",
                            params={"supplier": firma["pk"], "part": teil["pk"], "limit": 1}))
    if sp:
        sp_pk = sp[0]["pk"]
    else:
        sku = (teil.get("IPN") or teil["name"])[:100]
        sp_pk = (await _rufe(request, "POST", "/api/company/part/",
                             json={"supplier": firma["pk"], "part": teil["pk"], "SKU": sku}))["pk"]
    po = await _rufe(request, "POST", "/api/order/po/",
                     json={"supplier": firma["pk"], "description": (body.notiz or f"{body.teil}")[:250]})
    zeile: dict = {"order": po["pk"], "part": sp_pk, "quantity": body.menge}
    if body.preis is not None:
        zeile["purchase_price"] = body.preis
    await _rufe(request, "POST", "/api/order/po-line/", json=zeile)
    return {"angelegt": True, "id": po["pk"], "nummer": po.get("reference"), "lieferant": firma["name"],
            "teil": teil["name"], "menge": body.menge, "status": "Entwurf (nicht versendet)",
            **_link("po", po["pk"])}


# ── what purchasing and the warehouse do every day ─────────────────

def _datum(wert) -> str | None:
    return str(wert)[:10] if wert else None


class Bestellungen(BaseModel):
    nur_offene: bool = Field(default=True, description="pending, placed or partly received orders only")
    lieferant: str | None = Field(default=None, max_length=100)
    anzahl: int = Field(default=20, ge=1, le=50)


@router.post("/bestellungen")
async def bestellungen(body: Bestellungen, request: Request) -> dict:
    """Purchase orders with status, supplier, target date and their lines (ordered/received)."""
    from datetime import date
    params: dict = {"limit": body.anzahl, "supplier_detail": "true", "ordering": "-creation_date"}
    if body.nur_offene:
        params["outstanding"] = "true"
    if body.lieferant:
        firma, hinweis = await _eins(request, "/api/company/", body.lieferant, "Lieferant", is_supplier="true")
        if hinweis:
            return {"anzahl": 0, "bestellungen": [], **hinweis}
        params["supplier"] = firma["pk"]
    heute = date.today().isoformat()
    aus = []
    for po in _liste(await _rufe(request, "GET", "/api/order/po/", params=params)):
        zeilen = _liste(await _rufe(request, "GET", "/api/order/po-line/",
                                    params={"order": po["pk"], "part_detail": "true", "limit": 50}))
        ziel = _datum(po.get("target_date"))
        aus.append({k: v for k, v in {
            "id": po["pk"], "nummer": po.get("reference"),
            "lieferant": (po.get("supplier_detail") or {}).get("name"),
            "status": po.get("status_text") or po.get("status"), "liefertermin": ziel,
            "ueberfaellig": bool(ziel and ziel < heute and (po.get("status_text") or "") not in ("Complete", "Cancelled")),
            "angelegt": _datum(po.get("creation_date")), "beschreibung": po.get("description") or None,
            "positionen": [{"teil": ((z.get("part_detail") or {}).get("part_detail") or {}).get("name")
                            or (z.get("part_detail") or {}).get("SKU") or z.get("part"),
                            "bestellt": z.get("quantity"), "erhalten": z.get("received"),
                            "preis": z.get("purchase_price")} for z in zeilen],
        }.items() if v not in (None, "", [])} | _link("po", po["pk"]))
    return {"anzahl": len(aus), "bestellungen": aus}


class TeilName(BaseModel):
    teil: str = Field(min_length=1, max_length=100)


@router.post("/teile/lieferanten")
async def teil_lieferanten(body: TeilName, request: Request) -> dict:
    """Who supplies a part, under which SKU, at which prices (price breaks)."""
    teil, hinweis = await _eins(request, "/api/part/", body.teil, "Teil")
    if hinweis:
        return {"anzahl": 0, "lieferanten": [], **hinweis}
    sps = _liste(await _rufe(request, "GET", "/api/company/part/",
                             params={"part": teil["pk"], "supplier_detail": "true", "limit": 50}))
    aus = []
    for sp in sps:
        preise = _liste(await _rufe(request, "GET", "/api/company/price-break/",
                                    params={"part": sp["pk"], "limit": 20}))
        aus.append({k: v for k, v in {
            "lieferant": (sp.get("supplier_detail") or {}).get("name"), "sku": sp.get("SKU"),
            "verpackung": sp.get("pack_quantity") or None, "link_lieferant": sp.get("link") or None,
            "preise": sorted([{"ab_menge": p.get("quantity"), "preis": p.get("price"),
                               "waehrung": p.get("price_currency")} for p in preise],
                             key=lambda p: float(p["ab_menge"] or 0)),
        }.items() if v not in (None, "", [])})
    return {"teil": teil["name"], "bestand": teil.get("in_stock"), "anzahl": len(aus), "lieferanten": aus,
            **_link("part", teil["pk"])}


class Auftragsposition(BaseModel):
    teil: str = Field(min_length=1, max_length=100)
    menge: float = Field(gt=0, le=1e9)
    preis: float | None = Field(default=None, ge=0, le=1e9, description="unit sale price")


class Kundenauftrag(BaseModel):
    kunde: str = Field(min_length=1, max_length=100, description="existing customer company")
    positionen: list[Auftragsposition] = Field(min_length=1, max_length=30)
    referenz: str | None = Field(default=None, max_length=100, description="the customer's order number")
    notiz: str | None = Field(default=None, max_length=250)


@router.post("/kundenauftrag")
async def kundenauftrag_anlegen(body: Kundenauftrag, request: Request) -> dict:
    """A sales order (pending, nothing shipped) for a customer with part lines; says per
    line whether stock covers it."""
    kunde, hinweis = await _eins(request, "/api/company/", body.kunde, "Kunde", is_customer="true")
    if hinweis:
        return {"angelegt": False, **hinweis}
    teile = []
    for p in body.positionen:
        teil, hinweis = await _eins(request, "/api/part/", p.teil, "Teil")
        if hinweis:
            return {"angelegt": False, **hinweis}
        if teil.get("salable") is False:
            return {"angelegt": False, "hinweis": f"„{teil['name']}“ ist in InvenTree nicht als verkäuflich markiert."}
        teile.append((teil, p))
    werte: dict = {"customer": kunde["pk"], "description": (body.notiz or "")[:250]}
    if body.referenz:
        werte["customer_reference"] = body.referenz
    so = await _rufe(request, "POST", "/api/order/so/", json=werte)
    zeilen = []
    for teil, p in teile:
        z: dict = {"order": so["pk"], "part": teil["pk"], "quantity": p.menge}
        if p.preis is not None:
            z["sale_price"] = p.preis
        await _rufe(request, "POST", "/api/order/so-line/", json=z)
        bestand = float(teil.get("in_stock") or 0)
        zeilen.append({"teil": teil["name"], "menge": p.menge, "bestand": bestand,
                       "gedeckt": bestand >= p.menge})
    return {"angelegt": True, "id": so["pk"], "nummer": so.get("reference"), "kunde": kunde["name"],
            "positionen": zeilen, "alles_gedeckt": all(z["gedeckt"] for z in zeilen),
            "status": "angelegt (nichts zugeteilt oder versendet)", **_link("so", so["pk"])}


class Baubarkeit(BaseModel):
    teil: str = Field(min_length=1, max_length=100, description="the assembly")
    menge: float = Field(default=1, gt=0, le=1e6, description="how many to build")


@router.post("/baubarkeit")
async def baubarkeit(body: Baubarkeit, request: Request) -> dict:
    """Bill of materials × stock: how many can be built, which components are short."""
    import math
    teil, hinweis = await _eins(request, "/api/part/", body.teil, "Teil")
    if hinweis:
        return {"baubar": None, **hinweis}
    if not teil.get("assembly"):
        return {"baubar": None, "teil": teil["name"],
                "hinweis": f"„{teil['name']}“ ist keine Baugruppe (keine Stückliste)."}
    bom = _liste(await _rufe(request, "GET", "/api/bom/",
                             params={"part": teil["pk"], "sub_part_detail": "true", "limit": 100}))
    if not bom:
        return {"baubar": None, "teil": teil["name"], "hinweis": "Die Stückliste ist leer."}
    komponenten, maximal = [], None
    for z in bom:
        sub = z.get("sub_part_detail") or {}
        pk = z.get("sub_part")
        bestand = sub.get("unallocated_stock")
        if bestand is None:
            det = await _rufe(request, "GET", f"/api/part/{pk}/")
            bestand = det.get("unallocated_stock", det.get("in_stock"))
        bestand = float(bestand or 0)
        je = float(z.get("quantity") or 0)
        noetig = je * body.menge
        reicht_fuer = math.floor(bestand / je) if je else None
        if reicht_fuer is not None:
            maximal = reicht_fuer if maximal is None else min(maximal, reicht_fuer)
        komponenten.append({"teil": sub.get("full_name") or sub.get("name") or pk, "je_stueck": je,
                            "noetig": noetig, "verfuegbar": bestand, "fehlt": max(0.0, noetig - bestand),
                            **_link("part", pk)})
    fehlend = [k for k in komponenten if k["fehlt"] > 0]
    return {"teil": teil["name"], "gewuenscht": body.menge, "baubar": maximal is not None and maximal >= body.menge,
            "maximal_baubar": maximal, "komponenten": komponenten, "fehlend": fehlend,
            **_link("part", teil["pk"])}


class Historie(BaseModel):
    teil: str = Field(min_length=1, max_length=100)
    anzahl: int = Field(default=20, ge=1, le=100)


@router.post("/teile/historie")
async def teil_historie(body: Historie, request: Request) -> dict:
    """Stock movements of a part — what happened, when, by whom."""
    teil, hinweis = await _eins(request, "/api/part/", body.teil, "Teil")
    if hinweis:
        return {"anzahl": 0, "bewegungen": [], **hinweis}
    spuren = _liste(await _rufe(request, "GET", "/api/stock/track/",
                                params={"part": teil["pk"], "limit": body.anzahl, "ordering": "-date",
                                        "user_detail": "true"}))
    aus = []
    for s in spuren:
        d = s.get("deltas") or {}
        aus.append({k: v for k, v in {
            "datum": str(s.get("date") or "")[:16].replace("T", " ") or None, "was": s.get("label"),
            "menge": d.get("quantity"), "zugang": d.get("added"), "abgang": d.get("removed"),
            "von": (s.get("user_detail") or {}).get("username"), "notiz": s.get("notes") or None,
            "posten": s.get("item"),
        }.items() if v not in (None, "")})
    return {"teil": teil["name"], "bestand": teil.get("in_stock"), "anzahl": len(aus), "bewegungen": aus,
            **_link("part", teil["pk"])}
