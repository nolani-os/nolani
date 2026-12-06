"""Odoo tools — pipeline, activities, quotation: route logic offline (Odoo mocked)."""
from __future__ import annotations

from datetime import date, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import auth
from routers import odoo_lesen as ol
from services import zellen_zugaenge as zz

ZUGANG = {"x-odoo-zugang": "7:geheim"}
HEUTE = date.today()


class FakeOdoo:
    """One salesperson's Odoo: an opportunity, a stage list, an activity, two products."""

    def __init__(self):
        self.aufrufe: list[tuple] = []
        self.sales = True

    async def __call__(self, service, method, *args):
        db, uid, pw, model, meth, pos, kw = args
        self.aufrufe.append((uid, pw, model, meth, pos, kw))
        if model == "sale.order" and not self.sales or model == "product.product" and not self.sales:
            raise zz.OdooFehler("odoo.exceptions.UserError", f"Object {model} doesn't exist")
        if model == "crm.lead":
            if meth == "read_group":
                return [{"stage_id": [1, "New"], "__count": 2, "expected_revenue": 15000.0}]
            if meth == "search_read":
                felder = kw.get("fields", [])
                alt = (HEUTE - timedelta(days=20)).isoformat() + " 10:00:00"
                reihen = [{"id": 10, "display_name": "Miller 50 Sensoren", "name": "Miller 50 Sensoren",
                           "partner_id": [3, "Miller Sensors"], "stage_id": [1, "New"], "expected_revenue": 12000.0,
                           "probability": 30.0, "date_deadline": False, "activity_date_deadline": False,
                           "activity_summary": False, "write_date": alt},
                          {"id": 11, "display_name": "Bakery Ofen", "name": "Bakery Ofen",
                           "partner_id": [5, "Northfield"], "stage_id": [2, "Qualified"], "expected_revenue": 3000.0,
                           "probability": 50.0, "date_deadline": False, "activity_date_deadline": HEUTE.isoformat(),
                           "activity_summary": "Call", "write_date": HEUTE.isoformat() + " 09:00:00"}]
                such = [c for c in pos[0] if c[0] == "name"]
                if such:
                    reihen = [r for r in reihen if such[0][2].lower() in r["name"].lower()]
                return [{k: v for k, v in r.items() if k in felder or k == "id"} for r in reihen]
            if meth == "activity_schedule":
                return [77]
            if meth in ("write", "action_set_won", "action_set_lost"):
                return True
        if model == "mail.activity":
            if meth == "search_read":
                return [{"id": 77, "res_model": "crm.lead", "res_id": 10, "res_name": "Miller 50 Sensoren",
                         "summary": "Rückruf", "note": False,
                         "date_deadline": (HEUTE - timedelta(days=1)).isoformat(), "activity_type_id": [1, "Call"]}]
            if meth == "action_feedback":
                return True
        if model == "crm.stage":
            if pos and pos[0] and pos[0][0][2].lower() == "qualified":
                return [{"id": 2, "name": "Qualified", "is_won": False}]
            return [{"id": 1, "name": "New"}, {"id": 2, "name": "Qualified"}, {"id": 4, "name": "Won", "is_won": True}]
        if model == "res.partner":
            return [{"id": 3, "display_name": "Miller Sensors", "name": "Miller Sensors"}]
        if model == "product.product":
            such = pos[0][1][2].lower()
            alle = [{"id": 21, "display_name": "[TMP117] Temperature sensor TMP117", "name": "Temperature sensor TMP117",
                     "default_code": "TMP117", "list_price": 24.0},
                    {"id": 22, "display_name": "Temperature sensor TMP118", "name": "Temperature sensor TMP118",
                     "default_code": False, "list_price": 30.0}]
            return [a for a in alle if such in a["name"].lower() or such == (a["default_code"] or "").lower()]
        if model == "sale.order":
            if meth == "create":
                return 500
            if meth == "read":
                return [{"name": "S00005", "amount_untaxed": 1200.0, "amount_total": 1428.0, "state": "draft"}]
        raise AssertionError(f"unerwartet: {model}.{meth}")


@pytest.fixture
def odoo(monkeypatch):
    fake = FakeOdoo()
    monkeypatch.setattr(ol, "odoo_rpc", fake)
    monkeypatch.setattr(ol, "BASE_DOMAIN", "demo.example.com")
    monkeypatch.setattr(auth, "ENFORCE", False)
    return fake


@pytest.fixture
def client(odoo):
    app = FastAPI()
    app.include_router(ol.router)
    return TestClient(app)


def test_pipeline_mit_stufen_und_liegengebliebenen(client, odoo):
    r = client.post("/api/claraos/odoo/pipeline", json={}, headers=ZUGANG)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["stufen"] == [{"stufe": "New", "anzahl": 2, "erwarteter_umsatz": 15000.0}]
    miller = [c for c in d["chancen"] if c["id"] == 10][0]
    assert miller["ohne_aktivitaet"] is True and miller["unberuehrt_seit_tagen"] == 20
    assert miller["partner_id"] == "Miller Sensors" and miller["link"].endswith("/odoo/crm.lead/10")
    # only the user's own opportunities, open ones
    uid, _, model, meth, pos, kw = odoo.aufrufe[0]
    assert uid == 7 and ["user_id", "=", 7] in pos[0] and ["type", "=", "opportunity"] in pos[0]
    # stale filter keeps the untouched one without activity only
    r = client.post("/api/claraos/odoo/pipeline", json={"ohne_aktivitaet_seit": 14}, headers=ZUGANG)
    assert [c["id"] for c in r.json()["chancen"]] == [10]


def test_aktivitaeten_mit_status_und_link(client):
    r = client.post("/api/claraos/odoo/aktivitaeten", json={"bis_in_tagen": 7}, headers=ZUGANG)
    assert r.status_code == 200
    a = r.json()["aktivitaeten"][0]
    assert a["status"] == "überfällig" and a["activity_type_id"] == "Call"
    assert a["link"].endswith("/odoo/crm.lead/10")


def test_aktivitaet_an_chance_planen(client, odoo):
    r = client.post("/api/claraos/odoo/aktivitaet", headers=ZUGANG,
                    json={"art": "anruf", "zusammenfassung": "Rückruf", "faellig_am": "2026-11-13",
                          "chance": "Miller 50 Sensoren"})
    assert r.status_code == 200, r.text
    assert r.json()["angelegt"] is True and r.json()["id"] == 77 and r.json()["an"] == "Miller 50 Sensoren"
    plan = [a for a in odoo.aufrufe if a[3] == "activity_schedule"][0]
    assert plan[4] == [[10]] and plan[5]["act_type_xmlid"] == "mail.mail_activity_data_call"
    assert plan[5]["user_id"] == 7 and plan[5]["date_deadline"] == "2026-11-13"


def test_aktivitaet_braucht_genau_ein_ziel(client):
    r = client.post("/api/claraos/odoo/aktivitaet", headers=ZUGANG,
                    json={"zusammenfassung": "x", "faellig_am": "2026-11-13"})
    assert r.status_code == 422
    r = client.post("/api/claraos/odoo/aktivitaet", headers=ZUGANG,
                    json={"zusammenfassung": "x", "faellig_am": "2026-11-13", "chance": "Unbekannt"})
    assert r.status_code == 200 and r.json()["angelegt"] is False and "nicht gefunden" in r.json()["hinweis"]


def test_aktivitaet_erledigen_nur_eigene(client, odoo):
    r = client.post("/api/claraos/odoo/aktivitaet/erledigt", headers=ZUGANG, json={"id": 77, "rueckmeldung": "ok"})
    assert r.status_code == 200 and r.json()["erledigt"] is True
    fb = [a for a in odoo.aufrufe if a[3] == "action_feedback"][0]
    assert fb[4] == [[77]] and fb[5] == {"feedback": "ok"}
    such = [a for a in odoo.aufrufe if a[2] == "mail.activity" and a[3] == "search_read"][0]
    assert ["user_id", "=", 7] in such[4][0]


def test_chance_aendern_stufe_und_zahlen(client, odoo):
    r = client.post("/api/claraos/odoo/verkaufschance/aendern", headers=ZUGANG,
                    json={"chance": "Miller 50 Sensoren", "stufe": "Qualified", "wahrscheinlichkeit": 60})
    assert r.status_code == 200, r.text
    assert r.json()["geaendert"] is True and r.json()["felder"] == ["probability", "stage_id"]
    w = [a for a in odoo.aufrufe if a[3] == "write"][0]
    assert w[4] == [[10], {"stage_id": 2, "probability": 60.0}]


def test_chance_aendern_gewonnen_nicht_ueber_stufe(client):
    r = client.post("/api/claraos/odoo/verkaufschance/aendern", headers=ZUGANG,
                    json={"chance": "Miller 50 Sensoren", "stufe": "Won"})
    assert r.json()["geaendert"] is False and "close_opportunity" in r.json()["hinweis"]
    r = client.post("/api/claraos/odoo/verkaufschance/aendern", headers=ZUGANG,
                    json={"chance": "Miller 50 Sensoren", "stufe": "Egal"})
    assert r.json()["geaendert"] is False and "Qualified" in r.json()["kandidaten"]
    r = client.post("/api/claraos/odoo/verkaufschance/aendern", headers=ZUGANG, json={"chance": "Miller 50 Sensoren"})
    assert r.status_code == 422


def test_chance_abschliessen(client, odoo):
    r = client.post("/api/claraos/odoo/verkaufschance/abschliessen", headers=ZUGANG,
                    json={"chance": "Miller 50 Sensoren", "ergebnis": "gewonnen"})
    assert r.status_code == 200 and r.json()["abgeschlossen"] is True
    assert [a[3] for a in odoo.aufrufe if a[2] == "crm.lead"][-1] == "action_set_won"


def test_angebot_mit_positionen(client, odoo):
    r = client.post("/api/claraos/odoo/angebot", headers=ZUGANG,
                    json={"kontakt": "Miller Sensors", "chance": "Miller 50 Sensoren", "gueltig_bis": "2026-12-01",
                          "positionen": [{"produkt": "TMP117", "menge": 50}, {"produkt": "TMP118", "menge": 2, "preis": 28}]})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["angelegt"] is True and d["nummer"] == "S00005" and d["netto"] == 1200.0 and d["positionen"] == 2
    assert d["link"].endswith("/odoo/sale.order/500")
    werte = [a for a in odoo.aufrufe if a[2] == "sale.order" and a[3] == "create"][0][4][0]
    assert werte["partner_id"] == 3 and werte["user_id"] == 7 and werte["opportunity_id"] == 10
    assert werte["validity_date"] == "2026-12-01"
    assert [list(z) for z in werte["order_line"]] == [
        [0, 0, {"product_id": 21, "product_uom_qty": 50.0}],
        [0, 0, {"product_id": 22, "product_uom_qty": 2.0, "price_unit": 28.0}]]


def test_angebot_unbekanntes_produkt_wird_nicht_angelegt(client, odoo):
    r = client.post("/api/claraos/odoo/angebot", headers=ZUGANG,
                    json={"kontakt": "Miller Sensors", "positionen": [{"produkt": "Temperature sensor"}]})
    d = r.json()
    assert d["angelegt"] is False and d["nicht_gefunden"][0]["produkt"] == "Temperature sensor"
    assert len(d["nicht_gefunden"][0]["kandidaten"]) == 2        # ambiguous → both named
    assert not [a for a in odoo.aufrufe if a[3] == "create"]


def test_angebot_ohne_verkaufsapp_sagt_es(client, odoo):
    odoo.sales = False
    r = client.post("/api/claraos/odoo/angebot", headers=ZUGANG,
                    json={"kontakt": "Miller Sensors", "positionen": [{"produkt": "TMP117"}]})
    assert r.json()["angelegt"] is False and "Verkauf" in r.json()["hinweis"]


# ── contact picture from a public URL ──────────────────────────────────────────
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40


def test_bild_setzen_schreibt_image_1920(client, odoo, monkeypatch):
    async def laden(url):
        assert url == "https://example.com/logo.png"
        return PNG
    monkeypatch.setattr(ol, "_bild_laden", laden)
    r = client.post("/api/claraos/odoo/kontakte/bild", headers=ZUGANG,
                    json={"kontakt": "Miller Sensors", "bild_url": "https://example.com/logo.png"})
    assert r.status_code == 200, r.text
    assert r.json()["bild"] is True and r.json()["kontakt"] == "Miller Sensors"
    w = [a for a in odoo.aufrufe if a[3] == "write"][0]
    import base64
    assert w[4] == [[3], {"image_1920": base64.b64encode(PNG).decode()}]


def test_bild_fehler_wird_hinweis(client, odoo, monkeypatch):
    async def laden(url):
        raise ol.BildFehler("Das ist kein Bild (PNG/JPEG/WebP/GIF), sondern text/html")
    monkeypatch.setattr(ol, "_bild_laden", laden)
    r = client.post("/api/claraos/odoo/kontakte/bild", headers=ZUGANG,
                    json={"kontakt": "Miller Sensors", "bild_url": "https://example.com/seite"})
    assert r.json()["bild"] is False and "kein Bild" in r.json()["bild_hinweis"]
    assert not [a for a in odoo.aufrufe if a[3] == "write"]


def test_kontakt_anlegen_mit_bild(client, odoo, monkeypatch):
    async def laden(url):
        return PNG
    monkeypatch.setattr(ol, "_bild_laden", laden)
    r = client.post("/api/claraos/odoo/kontakte", headers=ZUGANG,
                    json={"name": "Neu GmbH", "firma": True, "bild_url": "https://example.com/logo.png"})
    assert r.json()["angelegt"] is True and r.json()["bild"] is True
    assert [a[3] for a in odoo.aufrufe if a[2] == "res.partner"][-2:] == ["create", "write"]


def test_bild_laden_lehnt_interne_adressen_ab():
    import asyncio
    with pytest.raises(ol.BildFehler, match="interne Netz"):
        asyncio.run(ol._bild_laden("http://10.0.0.5:8090/logo.png"))
    with pytest.raises(ol.BildFehler, match="http"):
        asyncio.run(ol._bild_laden("ftp://example.com/logo.png"))


# ── customer agreements (OCA agreement_legal) ─────────────────────────────────
class FakeOdooVertraege(FakeOdoo):
    """Adds the agreement model: one template, one agreement, a quotation with one line."""

    def __init__(self):
        super().__init__()
        self.app = True
        self.geschrieben = None

    async def __call__(self, service, method, *args):
        db, uid, pw, model, meth, pos, kw = args
        if model == "agreement":
            self.aufrufe.append((uid, pw, model, meth, pos, kw))
            if not self.app:
                raise zz.OdooFehler("odoo.exceptions.UserError", "Object agreement doesn't exist")
            if meth == "search_read":
                dom = pos[0]
                if ["is_template", "=", True] in dom:
                    return [{"id": 5, "name": "Wartungsvertrag", "code": "TPL-WART", "agreement_type_id": [1, "Wartung"],
                             "description": False, "expiration_notice": 90}]
                if ["template_id", "=", 5] in dom:
                    return [{"id": 61}]
                return [{"id": 60, "display_name": "[A-0060] Wartung Miller", "name": "Wartung Miller", "code": "A-0060",
                         "partner_id": [3, "Miller Sensors"], "agreement_type_id": [1, "Wartung"],
                         "start_date": "2026-01-01", "end_date": (HEUTE + timedelta(days=20)).isoformat(),
                         "state": "active", "stage_id": [2, "Active"], "assigned_user_id": [7, "Anna"],
                         "to_review_date": False, "expiration_notice": 90, "version": 1}]
            if meth == "create_new_agreement":
                return {"type": "ir.actions.act_window", "res_id": 61}
            if meth == "write":
                self.geschrieben = pos
                return True
            if meth == "read":
                return [{"code": "A-0061", "name": "Wartungsvertrag Miller", "state": "draft"}]
        if model == "sale.order" and meth == "search_read":
            self.aufrufe.append((uid, pw, model, meth, pos, kw))
            return [{"id": 500, "name": "S00005"}]
        if model == "sale.order.line":
            self.aufrufe.append((uid, pw, model, meth, pos, kw))
            return [{"product_id": [21, "TMP117"], "name": "Temperature sensor TMP117", "product_uom_qty": 50.0,
                     "product_uom": [1, "Units"]}]
        return await super().__call__(service, method, *args)


@pytest.fixture
def vertraege(monkeypatch):
    fake = FakeOdooVertraege()
    monkeypatch.setattr(ol, "odoo_rpc", fake)
    monkeypatch.setattr(ol, "BASE_DOMAIN", "demo.example.com")
    monkeypatch.setattr(auth, "ENFORCE", False)
    app = FastAPI()
    app.include_router(ol.router)
    return TestClient(app), fake


def test_vertragsvorlagen_und_suche(vertraege):
    c, fake = vertraege
    r = c.post("/api/claraos/odoo/vertraege/vorlagen", headers=ZUGANG, json={})
    assert r.json()["vorlagen"][0]["code"] == "TPL-WART"
    r = c.post("/api/claraos/odoo/vertraege/suche", headers=ZUGANG, json={"kunde": "Miller"})
    t = r.json()["treffer"][0]
    assert t["status"] == "aktiv" and t["tage_bis_ende"] == 20 and t["link"].endswith("/odoo/agreement/60")
    assert ["partner_id.name", "ilike", "Miller"] in fake.aufrufe[-1][4][0]


def test_auslaufende_vertraege(vertraege):
    c, fake = vertraege
    r = c.post("/api/claraos/odoo/vertraege/auslaufend", headers=ZUGANG, json={"innerhalb_tagen": 30})
    v = r.json()["vertraege"][0]
    assert v["abgelaufen"] is False and v["tage_bis_ende"] == 20
    dom = fake.aufrufe[-1][4][0]
    assert ["state", "!=", "inactive"] in dom and ["is_template", "=", False] in dom


def test_vertrag_aus_vorlage_mit_angebot(vertraege):
    c, fake = vertraege
    r = c.post("/api/claraos/odoo/vertraege", headers=ZUGANG,
               json={"vorlage": "Wartungsvertrag", "kunde": "Miller Sensors", "titel": "Wartungsvertrag Miller",
                     "beginn": "2026-12-01", "ende": "2027-11-30", "kuendigungsfrist_tage": 90, "angebot": "S00005"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["angelegt"] is True and d["nummer"] == "A-0061" and d["positionen"] == 1 and d["link"].endswith("/odoo/agreement/61")
    assert [a[3] for a in fake.aufrufe if a[2] == "agreement"][1] == "create_new_agreement"
    ids, werte = fake.geschrieben
    assert ids == [61] and werte["partner_id"] == 3 and werte["assigned_user_id"] == 7
    assert werte["end_date"] == "2027-11-30" and werte["expiration_notice"] == 90
    assert werte["line_ids"][0][2] == {"product_id": 21, "name": "Temperature sensor TMP117", "qty": 50.0, "uom_id": 1}
    assert "S00005" in werte["description"]


def test_vertrag_ohne_app_sagt_es(vertraege):
    c, fake = vertraege
    fake.app = False
    r = c.post("/api/claraos/odoo/vertraege/suche", headers=ZUGANG, json={})
    assert r.status_code == 200 and "nicht installiert" in r.json()["hinweis"]
    r = c.post("/api/claraos/odoo/vertraege", headers=ZUGANG,
               json={"vorlage": "x", "kunde": "Miller Sensors", "titel": "t"})
    assert r.json()["angelegt"] is False and "nicht installiert" in r.json()["hinweis"]
