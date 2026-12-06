"""Odoo incoming invoice — draft from the purchase order, three-way match, posting:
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
    """One placed purchase order P00007 (10 sensors at 15.00), received in full."""

    def __init__(self):
        self.aufrufe: list[tuple] = []
        self.bestellung = {"id": 7, "name": "P00007", "state": "purchase", "partner_id": [4, "Nordic Components"],
                           "invoice_ids": [], "invoice_status": "to invoice"}
        self.bzeile = {"id": 70, "product_qty": 10.0, "qty_received": 10.0, "qty_invoiced": 0.0, "price_unit": 15.0}
        self.rechnung: dict | None = None
        self.vorhandene_nummer: str | None = None
        self.abrechenbar, self.buchen_erlaubt = True, True

    async def __call__(self, service, method, *args):
        db, uid, pw, model, meth, pos, kw = args
        self.aufrufe.append((model, meth, pos, kw))
        felder = kw.get("fields") or []
        if model == "purchase.order":
            if meth == "search_read":
                return [{k: v for k, v in self.bestellung.items() if k in felder or k in ("id", "name")}] \
                    if pos[0][0][2].lower() == "p00007" else []
            if meth == "read":
                return [{k: v for k, v in self.bestellung.items() if k in felder or k == "id"}]
            if meth == "action_create_invoice":
                if not self.abrechenbar:
                    raise zz.OdooFehler("odoo.exceptions.UserError", "There is no invoiceable line.")
                self.rechnung = {"id": 900, "name": "/", "state": "draft", "move_type": "in_invoice",
                                 "partner_id": [4, "Nordic Components"], "ref": False, "invoice_date": False,
                                 "amount_untaxed": 150.0, "amount_total": 178.5, "amount_residual": 178.5,
                                 "invoice_date_due": "2026-12-29", "payment_state": "not_paid",
                                 "invoice_origin": "P00007"}
                self.zeile = {"id": 1, "product_id": [9, "TMP117"], "quantity": 10.0, "price_unit": 15.0,
                              "price_subtotal": 150.0, "purchase_line_id": [70, "P00007: TMP117"]}
                self.bestellung["invoice_ids"] = [900]
                self.bzeile["qty_invoiced"] = 10.0
                return {"type": "ir.actions.act_window"}
        if model == "purchase.order.line":
            return [self.bzeile]
        if model == "account.move.line":
            return [self.zeile]
        if model == "account.move":
            if meth == "search_read":
                bereich = pos[0]
                if any(isinstance(b, list) and b[0] == "ref" for b in bereich):       # duplicate check
                    nummer = next(b[2] for b in bereich if isinstance(b, list) and b[0] == "ref")
                    return [{"id": 800, "name": "BILL/2026/11/0001", "state": "posted"}] \
                        if self.vorhandene_nummer == nummer else []
                rid = next(b[2] for b in bereich if isinstance(b, list) and b[0] == "id")
                return [self.rechnung] if self.rechnung and rid == self.rechnung["id"] else []
            if meth == "write":
                self.rechnung.update(pos[1])
                return True
            if meth == "action_post":
                if not self.buchen_erlaubt:
                    raise zz.OdooFehler("odoo.exceptions.AccessError", "no posting rights")
                self.rechnung.update(state="posted", name="BILL/2026/11/0002")
                return True
            if meth == "read":
                return [self.rechnung]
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


def _anlegen(client):
    return _post(client, "/eingangsrechnung", bestellung="p00007", rechnungsnummer="RE-4711",
                 rechnungsdatum="2026-11-29")


def test_entwurf_aus_der_bestellung(client, odoo):
    d = _anlegen(client)
    assert d["angelegt"] and d["id"] == "900" and d["netto"] == 150.0 and d["brutto"] == 178.5
    assert d["lieferant"] == "Nordic Components" and d["status"] == "Entwurf"
    assert odoo.rechnung["ref"] == "RE-4711" and odoo.rechnung["invoice_date"] == "2026-11-29"
    assert not odoo.rief("account.move", "action_post")           # a draft posts nothing


def test_nichts_abzurechnen_und_bestellung_nicht_aufgegeben(client, odoo):
    odoo.abrechenbar = False
    d = _anlegen(client)
    assert d["angelegt"] is False and "nichts abzurechnen" in d["hinweis"]
    odoo.bestellung["state"] = "draft"
    assert "nicht aufgegeben" in _anlegen(client)["hinweis"]
    assert "nicht gefunden" in _post(client, "/eingangsrechnung", bestellung="P99999", rechnungsnummer="X",
                                     rechnungsdatum="2026-11-29")["hinweis"]


def test_rechnungsnummer_nicht_doppelt(client, odoo):
    odoo.vorhandene_nummer = "RE-4711"
    d = _anlegen(client)
    assert d["angelegt"] is False and "schon erfasst" in d["hinweis"] and d["id"] == "800"
    assert not odoo.rief("purchase.order", "action_create_invoice")


def test_vorschau_ohne_sperren(client, odoo):
    _anlegen(client)
    d = _post(client, "/eingangsrechnung/vorschau", rechnung="900", betrag_laut_beleg=178.5)
    assert d["betrag"] == 150.0 and d["sperren"] == [] and d["lieferant"] == "Nordic Components"
    assert d["positionen"][0] == {"produkt": "TMP117", "berechnet": 10.0, "einzelpreis": 15.0, "netto": 150.0,
                                  "bestellt": 10.0, "eingegangen": 10.0, "bestellpreis": 15.0}
    assert not odoo.rief("account.move", "action_post")           # a preview changes nothing


@pytest.mark.parametrize("aendern, betrag, wort", [
    (lambda o: None, 190.0, "weicht von der Rechnung"),
    (lambda o: None, None, "nicht angegeben"),
    (lambda o: o.bzeile.update(qty_received=6.0), 178.5, "eingegangen erst 6"),
    (lambda o: o.bzeile.update(qty_invoiced=12.0), 178.5, "bestellt nur 10"),
    (lambda o: o.zeile.update(price_unit=16.5), 178.5, "weicht vom Bestellpreis"),
    (lambda o: o.zeile.update(purchase_line_id=False), 178.5, "keinen Bezug"),
    (lambda o: o.rechnung.update(ref=False), 178.5, "Rechnungsnummer des Lieferanten fehlt"),
    (lambda o: o.rechnung.update(state="posted"), 178.5, "kein Entwurf mehr"),
])
def test_vorschau_nennt_sperren(client, odoo, aendern, betrag, wort):
    _anlegen(client)
    aendern(odoo)
    body = {"rechnung": "900"} | ({"betrag_laut_beleg": betrag} if betrag is not None else {})
    d = _post(client, "/eingangsrechnung/vorschau", **body)
    assert any(wort in s for s in d["sperren"]), d["sperren"]


def test_vorschau_unbekannte_rechnung_sperrt(client):
    d = _post(client, "/eingangsrechnung/vorschau", rechnung="123", betrag_laut_beleg=1.0)
    assert d["gefunden"] is False and d["sperren"]


def test_buchen_und_status(client, odoo):
    _anlegen(client)
    assert _post(client, "/eingangsrechnung/status", rechnung="900")["status"] == "Entwurf"
    d = _post(client, "/eingangsrechnung/buchen", rechnung="900", betrag_laut_beleg=178.5)
    assert d["gebucht"] and d["nummer"] == "BILL/2026/11/0002" and d["brutto"] == 178.5 and d["zahlung"] == "offen"
    s = _post(client, "/eingangsrechnung/status", rechnung="900")
    assert s["status"] == "gebucht" and s["offen"] == 178.5 and s["nummer"] == "BILL/2026/11/0002"
    nochmal = _post(client, "/eingangsrechnung/buchen", rechnung="900", betrag_laut_beleg=178.5)
    assert nochmal["gebucht"] and "schon gebucht" in nochmal["hinweis"]


def test_buchen_ohne_recht(client, odoo):
    _anlegen(client)
    odoo.buchen_erlaubt = False
    d = _post(client, "/eingangsrechnung/buchen", rechnung="900", betrag_laut_beleg=178.5)
    assert d["gebucht"] is False and "Recht" in d["hinweis"]
