"""Odoo replenishment — shortages, purchase order draft, preview with blockers, placing:
route logic offline (Odoo mocked)."""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import auth
from routers import odoo_lesen as ol
from services import zellen_zugaenge as zz

ZUGANG = {"x-odoo-zugang": "7:geheim"}


class FakeOdoo:
    """One product with one supplier (price 15 from 1 piece, 12 from 100)."""

    def __init__(self):
        self.aufrufe: list[tuple] = []
        self.einkauf = True
        self.bestellung = {"id": 7, "name": "P00007", "state": "draft", "partner_id": [20, "Nordic Components"],
                           "amount_untaxed": 1200.0, "amount_total": 1428.0, "origin": "S00042",
                           "picking_ids": [], "date_planned": "2026-12-08 12:00:00"}
        self.zeile = {"id": 1, "product_id": [9, "[TMP117] Temperature sensor TMP117"], "product_qty": 100.0,
                      "qty_received": 0.0, "price_unit": 12.0, "price_subtotal": 1200.0}
        self.frueher, self.mail, self.preise = 3, "sales@nordic.example", [{"price": 12.0, "min_qty": 100.0},
                                                                         {"price": 15.0, "min_qty": 1.0}]
        self.angelegt: dict | None = None

    async def __call__(self, service, method, *args):
        db, uid, pw, model, meth, pos, kw = args
        self.aufrufe.append((model, meth, pos, kw))
        felder = kw.get("fields") or []
        if model.startswith("purchase.") and not self.einkauf:
            raise zz.OdooFehler("odoo.exceptions.UserError", f"Object {model} doesn't exist")
        if model == "stock.warehouse.orderpoint":
            return [{"id": 1, "product_id": [9, "[TMP117] Temperature sensor TMP117"], "product_min_qty": 100.0,
                     "product_max_qty": 300.0, "qty_on_hand": 12.0, "qty_forecast": 12.0, "qty_to_order": 288.0,
                     "supplier_id": [4, "Nordic Components"]}]
        if model == "product.product":
            such = pos[0][1][2].lower()
            return [{"id": 9, "display_name": "[TMP117] Temperature sensor TMP117", "name": "Temperature sensor TMP117",
                     "default_code": "TMP117", "seller_ids": [4]}] if "tmp117" in such or "sensor" in such else []
        if model == "product.supplierinfo":
            if meth == "read":
                return [{"id": 4, "partner_id": [20, "Nordic Components"]}]
            return self.preise
        if model == "purchase.order":
            if meth == "create":
                self.angelegt = pos[0]
                return 7
            if meth == "search_read":
                return [{k: v for k, v in self.bestellung.items() if k in felder or k in ("id", "name")}] \
                    if pos[0][0][2].lower() == "p00007" else []
            if meth == "search_count":
                return self.frueher
            if meth == "read":
                return [{k: v for k, v in self.bestellung.items() if k in felder or k == "id"}]
            if meth == "button_confirm":
                self.bestellung.update(state="purchase", picking_ids=[80])
                return True
            if meth == "action_rfq_send":
                return {"context": {"default_template_id": 31 if self.bestellung["state"] == "purchase" else 30}}
        if model == "purchase.order.line":
            return [self.zeile]
        if model == "res.partner":
            if meth == "search_read":
                return [{"id": 21, "display_name": "Other Parts Ltd", "name": "Other Parts Ltd"}]
            return [{"id": 20, "email": self.mail}]
        if model == "mail.template":
            return 99
        if model == "stock.picking":
            return [{"id": 80, "name": "WH/IN/00080", "state": "assigned", "date_done": False}]
        raise AssertionError(f"unexpected call {model}.{meth}")

    def rief(self, model: str, meth: str) -> bool:
        return any(a[0] == model and a[1] == meth for a in self.aufrufe)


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


def _post(client, pfad, **body):
    r = client.post(f"/api/claraos/odoo{pfad}", json=body, headers=ZUGANG)
    assert r.status_code == 200, r.text
    return r.json()


def test_engpaesse(client):
    d = _post(client, "/lager/engpaesse")
    assert d["anzahl"] == 1 and d["engpaesse"][0]["bestellvorschlag"] == 288.0
    assert d["engpaesse"][0]["lieferant"] == "Nordic Components"


def test_bestellentwurf_mit_erstem_lieferanten(client, odoo):
    d = _post(client, "/bestellung", positionen=[{"produkt": "[TMP117] Temperature sensor TMP117", "menge": 100}],
              herkunft="S00042")
    assert d["angelegt"] and d["nummer"] == "P00007" and d["lieferant"] == "Nordic Components"
    assert odoo.angelegt["partner_id"] == 20 and odoo.angelegt["origin"] == "S00042"
    # no price given: the stored price break for 100 pieces, not the price for one
    assert odoo.angelegt["order_line"][0][2]["price_unit"] == 12.0
    assert not odoo.rief("purchase.order", "button_confirm")


def test_bestellentwurf_unbekanntes_produkt_und_ohne_einkauf(client, odoo):
    d = _post(client, "/bestellung", positionen=[{"produkt": "Flux capacitor", "menge": 1}])
    assert d["angelegt"] is False and d["nicht_gefunden"] and odoo.angelegt is None
    odoo.einkauf = False
    d = _post(client, "/bestellung", positionen=[{"produkt": "TMP117", "menge": 1}])
    assert d["angelegt"] is False and "Einkauf" in d["hinweis"]


def test_vorschau_ohne_sperren(client, odoo):
    d = _post(client, "/bestellung/vorschau", bestellung="P00007")
    assert d["betrag"] == 1200.0 and d["sperren"] == [] and d["fruehere_bestellungen"] == 3


@pytest.mark.parametrize("aendern, wort", [
    (lambda o: setattr(o, "frueher", 0), "Neuer Lieferant"),
    (lambda o: o.zeile.update(price_unit=14.0), "über dem hinterlegten"),
    (lambda o: setattr(o, "preise", []), "kein Preis hinterlegt"),
    (lambda o: o.bestellung.update(state="purchase"), "kein Entwurf mehr"),
])
def test_vorschau_nennt_sperren(client, odoo, aendern, wort):
    aendern(odoo)
    d = _post(client, "/bestellung/vorschau", bestellung="P00007")
    assert any(wort in s for s in d["sperren"]), d["sperren"]


def test_staffelpreis_zaehlt_nach_menge(client, odoo):
    # 50 pieces at 15 is the stored price for that quantity — no blocker
    odoo.zeile.update(product_qty=50.0, price_unit=15.0)
    assert _post(client, "/bestellung/vorschau", bestellung="P00007")["sperren"] == []


def test_aufgeben_mit_bestellmail(client, odoo):
    d = _post(client, "/bestellung/aufgeben", bestellung="P00007")
    assert d["aufgegeben"] and d["wareneingaenge"] == 1 and d["versendet"] is True
    # the purchase order template, not the request for quotation
    assert [x[2][0] for x in odoo.aufrufe if x[:2] == ("mail.template", "send_mail")] == [[31]]
    odoo.aufrufe.clear()
    d = _post(client, "/bestellung/aufgeben", bestellung="P00007")
    assert d["aufgegeben"] and not odoo.rief("purchase.order", "button_confirm")


def test_status(client, odoo):
    odoo.bestellung.update(state="purchase", picking_ids=[80])
    d = _post(client, "/bestellung/status", bestellung="P00007")
    assert d["status"] == "bestellt" and d["positionen"][0]["eingegangen"] == 0.0
    assert d["wareneingaenge"][0]["status"] == "bereit" and d["herkunft"] == "S00042"
