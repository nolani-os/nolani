"""Business processes: what a case may do on its own, the limit check, the one-time
approval ticket and one round of the runner — without database or model."""
import asyncio
import json

import pytest

from services import freigabe_ticket, routinen, vorgaenge


def _lauf(coro):
    return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(coro)


def test_einordnen():
    assert vorgaenge.einordnen("odoo", "search_contacts") == "lesen"
    assert vorgaenge.einordnen("odoo", "create_quotation") == "entwurf"
    # binding: everything that is neither read nor a listed draft — also the unknown
    for modul, werkzeug in (("odoo", "create_contact"), ("odoo", "confirm_order"), ("mail", "send_mail"),
                            ("inventree", "book_stock"), ("odoo", "neues_werkzeug"), ("unbekannt", "x")):
        assert vorgaenge.einordnen(modul, werkzeug) == "bindend", (modul, werkzeug)


def test_ticket_gilt_einmal_und_nur_fuer_diesen_aufruf():
    t = freigabe_ticket.ausstellen("anna", "odoo", "confirm_order", {"auftrag": "S1"})
    assert not freigabe_ticket.einloesen(t, "bernd", "odoo", "confirm_order", {"auftrag": "S1"})
    # a failed attempt uses the ticket up as well
    assert not freigabe_ticket.einloesen(t, "anna", "odoo", "confirm_order", {"auftrag": "S1"})
    t = freigabe_ticket.ausstellen("anna", "odoo", "confirm_order", {"auftrag": "S1"})
    assert not freigabe_ticket.einloesen(t, "anna", "odoo", "confirm_order", {"auftrag": "S2"})
    t = freigabe_ticket.ausstellen("anna", "odoo", "confirm_order", {"auftrag": "S1"})
    assert freigabe_ticket.einloesen(t, "anna", "odoo", "confirm_order", {"auftrag": "S1"})
    assert not freigabe_ticket.einloesen(t, "anna", "odoo", "confirm_order", {"auftrag": "S1"})
    assert not freigabe_ticket.einloesen(None, "anna", "odoo", "confirm_order", {"auftrag": "S1"})


def test_ticket_laeuft_ab(monkeypatch):
    t = freigabe_ticket.ausstellen("anna", "m", "w", {})
    echt = freigabe_ticket.time.monotonic
    monkeypatch.setattr(freigabe_ticket.time, "monotonic", lambda: echt() + freigabe_ticket.GUELTIG_SEKUNDEN + 1)
    assert not freigabe_ticket.einloesen(t, "anna", "m", "w", {})


SPEC = {"name": "confirm_order", "freigabe": True,
        "mandat": {"grenze": "auftrag_bestaetigen", "vorschau": "preview_order"}}


@pytest.mark.parametrize("fakten, limit, darf", [
    ({"betrag": 400.0, "sperren": []}, 500, True),
    ({"betrag": 500.0}, 500, True),
    ({"betrag": 500.01}, 500, False),
    ({"betrag": 10.0}, 0, False),                              # no limit set = always ask
    ({"betrag": 10.0, "sperren": ["Neuer Kunde"]}, 500, False),
    ({"betrag": "10"}, 500, False),                            # not a number
    ({"betrag": True}, 500, False),
    ({}, 500, False),
])
def test_mandat(monkeypatch, fakten, limit, darf):
    async def rufe(user, modul, werkzeug, argumente, ticket=None):
        assert (modul, werkzeug) == ("odoo", "preview_order")
        return True, fakten

    async def grenze(user, schluessel):
        assert schluessel == "auftrag_bestaetigen"
        return float(limit)
    monkeypatch.setattr(vorgaenge, "_rufe", rufe)
    monkeypatch.setattr(vorgaenge, "grenze", grenze)
    assert _lauf(vorgaenge._im_mandat("anna", "odoo", SPEC, {"auftrag": "S1"}))[0] is darf


def test_mandat_ohne_vorschau_oder_bei_fehler(monkeypatch):
    async def kaputt(*a, **k):
        return False, {"ok": False}
    monkeypatch.setattr(vorgaenge, "_rufe", kaputt)
    assert _lauf(vorgaenge._im_mandat("anna", "odoo", SPEC, {}))[0] is False
    assert _lauf(vorgaenge._im_mandat("anna", "odoo", {"name": "send_mail"}, {}))[0] is False


class Welt:
    """Stand-ins for database and gateway; records what the policy did."""

    def __init__(self, monkeypatch, limit=0.0, fakten=None):
        self.rufe, self.schritte, self.vorschlaege, self.offen, self.frueher = [], [], [], [], None
        self.fakten = fakten if fakten is not None else {"betrag": 100.0}

        async def rufe(user, modul, werkzeug, argumente, ticket=None):
            self.rufe.append((modul, werkzeug, argumente, bool(ticket)))
            if werkzeug == "preview_order":
                return True, self.fakten
            if ticket:
                assert freigabe_ticket.einloesen(ticket, user, modul, werkzeug, argumente)
            return True, {"ok": True, "getan": werkzeug}

        async def protokoll(vid, user, akteur, art, **kw):
            self.schritte.append((akteur, art, kw.get("werkzeug")))

        async def vorschlag(user, modul, werkzeug, argumente, **kw):
            self.vorschlaege.append((modul, werkzeug, argumente, kw))
            return "L1", 0

        async def offene(vid):
            return self.offen

        async def schon(vid, modul, werkzeug, argumente):
            return self.frueher

        async def grenze(user, schluessel):
            return limit
        monkeypatch.setattr(vorgaenge, "_rufe", rufe)
        monkeypatch.setattr(vorgaenge, "protokoll", protokoll)
        monkeypatch.setattr(routinen, "chat_vorschlag", vorschlag)
        monkeypatch.setattr(vorgaenge, "_offene_vorschlaege", offene)
        monkeypatch.setattr(vorgaenge, "_schon_ausgefuehrt", schon)
        monkeypatch.setattr(vorgaenge, "grenze", grenze)


def test_lesen_und_entwurf_laufen(monkeypatch):
    w = Welt(monkeypatch)
    _lauf(vorgaenge.werkzeug("V", "anna", "odoo", "search_contacts", {}, {"suche": "x"}))
    _lauf(vorgaenge.werkzeug("V", "anna", "odoo", "create_quotation", {}, {"kontakt": "x"}))
    assert [r[1] for r in w.rufe] == ["search_contacts", "create_quotation"]
    assert w.schritte == [("assistent", "lesen", "search_contacts"), ("assistent", "entwurf", "create_quotation")]
    assert not w.vorschlaege


def test_bindend_ohne_grenze_wird_vorschlag_mit_frist(monkeypatch):
    w = Welt(monkeypatch)
    antwort = _lauf(vorgaenge.werkzeug("V", "anna", "mail", "send_mail", {"name": "send_mail"}, {"an": "k@x"}))
    assert antwort["status"] == "wartet auf Freigabe"
    assert w.rufe == []                                   # nothing was executed
    (modul, werkzeug, _arg, kw), = w.vorschlaege
    assert (modul, werkzeug) == ("mail", "send_mail") and kw["vorgang_id"] == "V" and kw["frist"] is not None
    assert w.schritte == [("assistent", "vorschlag", "send_mail")]


def test_bindend_ueber_der_grenze_wird_vorschlag_mit_fakten(monkeypatch):
    w = Welt(monkeypatch, limit=50.0)
    _lauf(vorgaenge.werkzeug("V", "anna", "odoo", "confirm_order", SPEC, {"auftrag": "S1"}))
    assert [r[1] for r in w.rufe] == ["preview_order"]    # only the preview ran
    assert w.vorschlaege[0][3]["vorschau"] == {"betrag": 100.0}
    assert "über der Grenze" in w.vorschlaege[0][3]["grund"]


def test_bindend_im_mandat_laeuft_mit_ticket(monkeypatch):
    w = Welt(monkeypatch, limit=500.0)
    antwort = _lauf(vorgaenge.werkzeug("V", "anna", "odoo", "confirm_order", SPEC, {"auftrag": "S1"}))
    assert antwort == {"ok": True, "getan": "confirm_order"}
    assert w.rufe[-1] == ("odoo", "confirm_order", {"auftrag": "S1"}, True)
    assert w.schritte == [("assistent", "automatisch", "confirm_order")] and not w.vorschlaege


def test_nichts_doppelt(monkeypatch):
    w = Welt(monkeypatch, limit=500.0)
    w.frueher = '{"ok": true}'
    antwort = _lauf(vorgaenge.werkzeug("V", "anna", "odoo", "confirm_order", SPEC, {"auftrag": "S1"}))
    assert antwort["status"] == "bereits ausgeführt" and w.rufe == []
    w.frueher = None
    w.offen = [{"modul": "mail", "werkzeug": "send_mail", "argumente": {"an": "k@x"}}]
    antwort = _lauf(vorgaenge.werkzeug("V", "anna", "mail", "send_mail", {}, {"an": "k@x"}))
    assert antwort["status"] == "wartet auf Freigabe" and not w.vorschlaege


def test_runde(monkeypatch):
    """The model calls a read tool, then a binding one, then reports — the case waits."""
    w = Welt(monkeypatch)
    monkeypatch.setattr(vorgaenge, "_werkzeugliste", lambda module: (
        [], {"odoo__search_contacts": ("odoo", "search_contacts", {}),
             "mail__send_mail": ("mail", "send_mail", {"name": "send_mail"})}))

    async def kontext(v):
        return "Auftrag"
    monkeypatch.setattr(vorgaenge, "_kontext", kontext)
    antworten = iter([
        {"tool_calls": [{"id": "1", "function": {"name": "odoo__search_contacts", "arguments": '{"suche": "ACME"}'}},
                        {"id": "2", "function": {"name": "erfunden__x", "arguments": "{}"}}]},
        {"tool_calls": [{"id": "3", "function": {"name": "mail__send_mail", "arguments": '{"an": "k@x"}'}}]},
        {"content": "STAND: fertig\nAlles erledigt."},
    ])
    gesehen = []

    async def modell(nachrichten, funktionen):
        gesehen.append(json.dumps(nachrichten[-1], ensure_ascii=False))
        a = next(antworten)
        if a.get("tool_calls") and a["tool_calls"][0]["id"] == "3":
            w.offen = [{"modul": "mail", "werkzeug": "send_mail", "argumente": {"an": "k@x"}}]
        return a
    monkeypatch.setattr(vorgaenge, "_modell", modell)
    status, text = _lauf(vorgaenge._runde({"id": "V", "username": "anna", "module": ["odoo", "mail"]}))
    # an open proposal outweighs what the model claims
    assert status == "wartet" and "Alles erledigt" in text
    assert "unbekanntes Werkzeug" in gesehen[1]
    assert [r[1] for r in w.rufe] == ["search_contacts"]


def test_runde_stand(monkeypatch):
    w = Welt(monkeypatch)
    monkeypatch.setattr(vorgaenge, "_werkzeugliste", lambda module: ([], {}))

    async def kontext(v):
        return "Auftrag"
    monkeypatch.setattr(vorgaenge, "_kontext", kontext)
    for kopf, erwartet in (("STAND: fertig", "fertig"), ("STAND: klärung\nWelcher Kunde?", "klaerung"),
                           ("STAND: wartet", "wartet"), ("", "fertig")):
        async def modell(nachrichten, funktionen, kopf=kopf):
            return {"content": kopf}
        monkeypatch.setattr(vorgaenge, "_modell", modell)
        assert _lauf(vorgaenge._runde({"id": "V", "username": "anna", "module": []}))[0] == erwartet
    assert w.rufe == []


def test_geheimnis_wird_nur_als_hash_gehalten():
    g = vorgaenge.neues_geheimnis()
    assert len(g) >= 40 and vorgaenge.geheimnis_hash(g) != g and len(vorgaenge.geheimnis_hash(g)) == 64


def test_abdruck_ohne_links():
    a = {"status": "bereit", "link": "https://a/1", "lieferungen": [{"nummer": "OUT/1", "status": "bereit", "link": "x"}]}
    b = {"lieferungen": [{"status": "bereit", "nummer": "OUT/1", "link": "y"}], "status": "bereit"}
    assert vorgaenge._abdruck(a) == vorgaenge._abdruck(b)
    b["lieferungen"][0]["status"] = "erledigt"
    assert vorgaenge._abdruck(a) != vorgaenge._abdruck(b)


def test_beobachtung_nur_mit_lesendem_werkzeug(monkeypatch):
    """What a tool asks to watch is only taken when it is a read tool — a tool file
    cannot make the watch loop call something that changes data."""
    gerufen = []

    async def rufe(user, modul, werkzeug, argumente, ticket=None):
        gerufen.append((werkzeug, argumente))
        return False, {}

    async def merken(vid, antwort):
        return None
    monkeypatch.setattr(vorgaenge, "_rufe", rufe)
    monkeypatch.setattr(vorgaenge, "_referenz_merken", merken)
    spec = {"beobachten": {"werkzeug": "confirm_order", "argumente": {"auftrag": "{auftrag}"}}}
    _lauf(vorgaenge._nach_ausfuehrung("V", "anna", "odoo", spec, {"auftrag": "S1"}, {"ok": True}))
    assert gerufen == []
    # a field the call does not have: no watch, no error
    spec = {"beobachten": {"werkzeug": "order_status", "argumente": {"auftrag": "{gibt_es_nicht}"}}}
    _lauf(vorgaenge._nach_ausfuehrung("V", "anna", "odoo", spec, {"auftrag": "S1"}, {"ok": True}))
    assert gerufen == []


def test_stand_auch_ausserhalb_der_ersten_zeile():
    assert vorgaenge.stand_aus("Der Auftrag ist bestätigt.\n\nSTAND: wartet\n- Lieferung bereit") == "wartet"
    assert vorgaenge.stand_aus("**STAND: fertig**") == "fertig"
    assert vorgaenge.stand_aus("STAND: **Klärung** — welcher Kunde?") == "klaerung"
    assert vorgaenge.stand_aus("stand: klaerung") == "klaerung"
    assert vorgaenge.stand_aus("Alles erledigt.") == "fertig"


def test_postfach_macht_aus_ungelesener_mail_ein_ereignis(monkeypatch):
    rufe, ereignisse = [], []

    async def rufe_(user, modul, werkzeug, argumente, ticket=None):
        rufe.append((user, werkzeug, argumente))
        if werkzeug == "list_messages":
            return True, {"messages": [{"uid": "41"}]}
        if werkzeug == "get_message":
            return True, {"from": "Lea Hoffmann <Lea.Hoffmann@Kestrel.example>", "subject": "Order",
                          "date": "Sat, 28 Nov 2026 10:00:00 +0100", "body": "2 x GW-ESP32", "attachments": []}
        return True, {"status": "marked_read"}

    async def ereignis(eingang_id, geheimnis, daten, *, intern=False):
        ereignisse.append((eingang_id, geheimnis, intern, daten))
        return {"ok": True}

    class Pool:
        def acquire(self):
            return self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def fetch(self, *a):
            return [{"id": "E1", "username": "anna", "postfach": "Bestellungen"}]

    async def get_pool():
        return Pool()
    import database
    monkeypatch.setattr(database, "get_pool", get_pool)
    monkeypatch.setattr(vorgaenge, "_rufe", rufe_)
    monkeypatch.setattr(vorgaenge, "ereignis", ereignis)
    _lauf(vorgaenge._postfaecher())
    (eid, geheimnis, intern, daten), = ereignisse
    # internal event without a secret, sender as a bare lower-case address, key from the message
    assert (eid, geheimnis, intern) == ("E1", None, True)
    assert daten["absender"] == "lea.hoffmann@kestrel.example" and daten["text"] == "2 x GW-ESP32"
    assert daten["schluessel"].startswith("mail-") and daten["titel"] == "Order"
    assert [r[1] for r in rufe] == ["list_messages", "get_message", "mark_read"]
    assert rufe[0][2] == {"mailbox": "Bestellungen", "unread_only": True, "limit": 20}


def test_betrag_im_grund_wie_auf_der_karte():
    # the reason on an approval card writes amounts like the card's own amount field
    assert vorgaenge._geld(298.0) == "298,00"
    assert vorgaenge._geld(1250) == "1.250,00"
    assert vorgaenge._geld(0) == "0,00"
    assert vorgaenge._geld(1250, "en") == "1,250.00"
    assert set(vorgaenge._GRUND["en"]) == set(vorgaenge._GRUND["de"])
