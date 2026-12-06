"""Odoo order process — status, previews with blockers, confirm, invoice: route logic
offline (Odoo mocked)."""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import auth
from routers import odoo_lesen as ol
from services import zellen_zugaenge as zz

ZUGANG = {"x-odoo-zugang": "7:geheim"}


class FakeOdoo:
    """One quotation S00042 for a customer, one storable product."""

    def __init__(self):
        self.aufrufe: list[tuple] = []
        self.auftrag = {"id": 42, "name": "S00042", "state": "draft", "partner_id": [3, "Miller Sensors"],
                        "amount_untaxed": 400.0, "amount_total": 476.0, "invoice_status": "no",
                        "picking_ids": [], "invoice_ids": []}
        self.zeile = {"id": 1, "product_id": [9, "TMP117"], "product_uom_qty": 50.0, "qty_delivered": 0.0,
                      "qty_to_invoice": 0.0, "price_unit": 8.0, "discount": 0.0, "price_subtotal": 400.0}
        self.frueher, self.bestand, self.lager_lesbar, self.mail = 2, 80.0, True, "einkauf@miller.example"
        self.rechnung_erlaubt = True

    async def __call__(self, service, method, *args):
        db, uid, pw, model, meth, pos, kw = args
        self.aufrufe.append((model, meth, pos, kw))
        felder = kw.get("fields") or []
        if model == "sale.order":
            if meth == "search_read":
                return [{k: v for k, v in self.auftrag.items() if k in felder or k in ("id", "name")}] \
                    if pos[0][0][2].lower() == "s00042" else []
            if meth == "search_count":
                return self.frueher
            if meth == "read":
                return [{k: v for k, v in self.auftrag.items() if k in felder or k == "id"}]
            if meth == "action_confirm":
                self.auftrag.update(state="sale", picking_ids=[70])
                return True
            if meth == "write":
                self.auftrag.update(pos[1])
                return True
            if meth == "action_quotation_send":
                # Odoo names the template for the record's state: quotation 5, confirmation 6
                return {"type": "ir.actions.act_window",
                        "context": {"default_template_id": 6 if self.auftrag["state"] == "sale" else 5}}
        if model == "sale.order.line":
            return [self.zeile]
        if model == "res.partner":
            return [{"id": 3, "commercial_partner_id": [3, "Miller Sensors"], "email": self.mail}]
        if model == "product.product":
            if not self.lager_lesbar:
                raise zz.OdooFehler("odoo.exceptions.AccessError", "no access to stock.quant")
            return [{"id": 9, "is_storable": True, "free_qty": self.bestand}]
        if model == "ir.model.data":
            raise zz.OdooFehler("odoo.exceptions.AccessError", "no access to ir.model.data")
        if model == "mail.template":
            return [{"id": 5}] if meth == "search_read" else 99
        if model == "stock.picking":
            return [{"id": 70, "name": "WH/OUT/00070", "state": "assigned", "scheduled_date": "2026-12-01 08:00:00",
                     "date_done": False}]
        if model == "sale.advance.payment.inv":
            if not self.rechnung_erlaubt:
                raise zz.OdooFehler("odoo.exceptions.AccessError", "no invoicing rights")
            if meth == "create":
                return 300
            self.auftrag["invoice_ids"] = [501]
            return True
        if model == "account.move":
            if meth == "action_post":
                return True
            return [{"id": 501, "name": "INV/2026/00007", "state": "posted", "payment_state": "not_paid",
                     "amount_untaxed": 400.0, "amount_total": 476.0, "amount_residual": 476.0,
                     "invoice_date_due": "2026-12-28"}]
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


def test_vorschau_ohne_sperren(client, odoo):
    d = _post(client, "/auftrag/vorschau", auftrag="s00042", bestaetigung_senden=True)
    assert d["betrag"] == 400.0 and d["sperren"] == [] and d["fruehere_auftraege"] == 2
    assert d["positionen"][0]["verfuegbar"] == 80.0
    assert d["link"] == "https://odoo.demo.example.com/odoo/sale.order/42"
    assert not odoo.rief("sale.order", "action_confirm")          # a preview changes nothing


@pytest.mark.parametrize("aendern, wort", [
    (lambda o: setattr(o, "frueher", 0), "Neuer Kunde"),
    (lambda o: setattr(o, "bestand", 12.0), "Fehlmenge"),
    (lambda o: o.zeile.update(discount=15.0), "Rabatt"),
    (lambda o: o.auftrag.update(state="sale"), "nicht mehr im Angebotsstatus"),
    (lambda o: setattr(o, "lager_lesbar", False), "nicht prüfbar"),
])
def test_vorschau_nennt_sperren(client, odoo, aendern, wort):
    aendern(odoo)
    d = _post(client, "/auftrag/vorschau", auftrag="S00042")
    assert any(wort in s for s in d["sperren"]), d["sperren"]


def test_vorschau_unbekannter_auftrag_sperrt(client):
    d = _post(client, "/auftrag/vorschau", auftrag="S99999")
    assert d["gefunden"] is False and d["sperren"] and "betrag" not in d


def test_bestaetigen_mit_bestaetigungsmail(client, odoo):
    d = _post(client, "/auftrag/bestaetigen", auftrag="S00042")
    assert d["bestaetigt"] and d["lieferungen"] == 1 and d["bestaetigung_gesendet"] is True
    # the confirmation template, not the quotation one
    assert [x[2][0] for x in odoo.aufrufe if x[:2] == ("mail.template", "send_mail")] == [[6]]
    # a second call confirms nothing again
    odoo.aufrufe.clear()
    d = _post(client, "/auftrag/bestaetigen", auftrag="S00042")
    assert d["bestaetigt"] and not odoo.rief("sale.order", "action_confirm")


def test_bestaetigen_ohne_mailadresse_bestaetigt_trotzdem(client, odoo):
    odoo.mail = False
    d = _post(client, "/auftrag/bestaetigen", auftrag="S00042")
    assert d["bestaetigt"] and d["bestaetigung_gesendet"] is False and "E-Mail" in d["hinweis"]


def test_angebot_senden(client, odoo):
    d = _post(client, "/angebot/senden", auftrag="S00042")
    assert d["gesendet"] and d["an"] == "einkauf@miller.example" and odoo.auftrag["state"] == "sent"
    odoo.mail = False
    assert _post(client, "/angebot/senden", auftrag="S00042")["gesendet"] is False


def test_status(client, odoo):
    odoo.auftrag.update(state="sale", picking_ids=[70], invoice_ids=[501], invoice_status="invoiced")
    d = _post(client, "/auftrag/status", auftrag="S00042")
    assert d["status"] == "Auftrag bestätigt" and d["lieferungen"][0]["status"] == "bereit"
    assert d["rechnungen"][0]["offen"] == 476.0


def test_status_in_der_sprache_des_nutzers(client, odoo):
    """State words follow the user's language; without a stored setting the browser's."""
    odoo.auftrag.update(state="sale", picking_ids=[70], invoice_ids=[501], invoice_status="invoiced")
    r = client.post("/api/claraos/odoo/auftrag/status", json={"auftrag": "S00042"},
                    headers={**ZUGANG, "Accept-Language": "en-GB,en;q=0.9"})
    d = r.json()
    assert d["status"] == "order confirmed" and d["lieferungen"][0]["status"] == "ready"
    assert d["abrechnung"] == "invoiced"


def test_rechnung_vorschau_und_stellen(client, odoo):
    odoo.auftrag.update(state="sale", invoice_status="to invoice")
    odoo.zeile.update(qty_delivered=20.0, qty_to_invoice=20.0)
    d = _post(client, "/rechnung/vorschau", auftrag="S00042")
    assert d["betrag"] == 160.0 and any("Teillieferung" in s for s in d["sperren"])
    odoo.zeile.update(qty_delivered=50.0, qty_to_invoice=50.0)
    d = _post(client, "/rechnung/vorschau", auftrag="S00042")
    assert d["betrag"] == 400.0 and d["sperren"] == []
    d = _post(client, "/rechnung/stellen", auftrag="S00042")
    assert d["gestellt"] and d["rechnungen"][0]["nummer"] == "INV/2026/00007"
    assert odoo.rief("account.move", "action_post")


def test_rechnung_nicht_ohne_anlass_und_nicht_ohne_recht(client, odoo):
    assert _post(client, "/rechnung/stellen", auftrag="S00042")["gestellt"] is False
    assert not odoo.rief("sale.advance.payment.inv", "create")
    odoo.auftrag.update(state="sale", invoice_status="to invoice")
    odoo.rechnung_erlaubt = False
    d = _post(client, "/rechnung/stellen", auftrag="S00042")
    assert d["gestellt"] is False and "Recht" in d["hinweis"]
