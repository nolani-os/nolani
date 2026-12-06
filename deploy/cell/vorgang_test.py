"""A business case in a cell, end to end: an order is reported as an event, the
assistant drafts the quotation, and confirming it waits for approval — or runs by
itself once the amount is inside the user's limit.

    docker compose exec -T claraos-api python3 - zelle-test < vorgang_test.py

Runs inside the API container. Needs the Odoo account of the test user (odoo_test.py)
and the demo data (seed_business.sh: customer Kestrel Engineering, product GW-ESP32
in stock). The inlet and the limit are set directly in the database — in the product
both are a human's decision by button, and an inlet is a mail folder (part 3). The
other parts report their events over the installation's internal event route (service
token and the inlet's secret), which no browser and no outside system reaches. Orders the test creates belong to the test
account; odoo_konto_weg.py removes them. Prints no secrets.
"""
import asyncio
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

import database
from services import vorgaenge

USER = sys.argv[1] if len(sys.argv) > 1 else "zelle-test"
BASIS = "http://localhost:8090/api/claraos/vorgaenge"
H = {"Content-Type": "application/json", "X-ClaraOS-Service-Token": os.environ["CLARAOS_SERVICE_TOKEN"],
     "X-Claraos-User": USER}
NAME = "Nolani-Test Bestellung"
AUFTRAG = """A customer ordered by e-mail. Work like this:
1. Find the customer by the sender's address (search_contacts with the address). Only a contact with exactly this address counts; if it belongs to a company, the company is the customer. None or several: STAND: klärung.
2. Match every ordered line to a product (search_records bereich=produkte).
3. Create the quotation (create_quotation), list prices.
4. Read the facts with preview_order_confirmation. If it names a shortage: create a purchase order for the missing quantity with create_purchase_order (herkunft = the quotation number), then call confirm_purchase_order for it.
5. Call confirm_order for the quotation.
6. If the order is confirmed: state order number, customer, net amount and the delivery state (order_status). Then STAND: wartet."""
MAIL = {"absender": "lea.hoffmann@kestrel.example", "betreff": "Order",
        "text": "Hello, please send us 2 ESP32 gateways (GW-ESP32). Regards, Lea Hoffmann, Kestrel Engineering"}

ok = True
# one loop for every database call: the pool belongs to the loop that created it
LOOP = asyncio.new_event_loop()


def pruefe(nr, text, bedingung, info=""):
    global ok
    print(f"{nr} {text}".ljust(60) + ("ok" if bedingung else f"FEHLER {str(info)[:260]}"))
    ok = ok and bool(bedingung)


def http(pfad, body=None, kopf=None):
    r = urllib.request.Request(f"{BASIS}{pfad}", data=None if body is None else json.dumps(body).encode(),
                               headers=kopf or H, method="GET" if body is None else "POST")
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:300]


def werkzeug(modul, name, args):
    r = urllib.request.Request(f"http://localhost:8090/api/claraos/tools/call/{modul}/{name}",
                               data=json.dumps(args).encode(), headers=H, method="POST")
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:300]


async def postfach_eingang() -> None:
    """An inlet that reads the test user's inbox; its task ends at once (no tools needed)."""
    pool = await database.get_pool()
    async with pool.acquire() as c:
        await c.execute("DELETE FROM claraos_ereignis_eingaenge WHERE username = $1 AND name = $2", USER, NAME)
        await c.execute(
            """INSERT INTO claraos_ereignis_eingaenge (username, name, art, auftrag, module, geheimnis, postfach)
               VALUES ($1, $2, 'auftrag', $3, $4, $5, 'INBOX')""",
            USER, NAME, "This is a test of the mail inlet. Do not call any tool. Answer exactly: STAND: fertig",
            ["odoo"], vorgaenge.geheimnis_hash(vorgaenge.neues_geheimnis()))


AUFTRAG_RECHNUNG = """A supplier's invoice arrived. Work like this:
1. Take from the event: the supplier's invoice number, the invoice date, the gross total and our purchase order number. If the purchase order number is missing: STAND: klärung.
2. Record the invoice with create_vendor_bill.
3. Read the facts with preview_vendor_bill (rechnung = the id you got, betrag_laut_beleg = the gross total from the event).
4. Call post_vendor_bill with the same two values.
5. If it is posted: state bill number, supplier, gross amount and due date, then STAND: fertig."""


async def odoo_admin(model: str, method: str, *args, **kw):
    """As the cell's Odoo admin — only to look up the seeded order and to clear the test's draft."""
    from services.zellen_zugaenge import ODOO_DB, odoo_rpc
    pw = os.environ["ODOO_ADMIN_PASSWORD"]
    uid = await odoo_rpc("common", "authenticate", ODOO_DB, "admin", pw, {})
    return await odoo_rpc("object", "execute_kw", ODOO_DB, uid, pw, model, method, list(args), kw)


async def vorbereiten(geheimnis: str, limit: float, auftrag: str = AUFTRAG,
                      grenze: str = "auftrag_bestaetigen") -> str:
    pool = await database.get_pool()
    async with pool.acquire() as c:
        await c.execute("DELETE FROM claraos_ereignis_eingaenge WHERE username = $1 AND name = $2", USER, NAME)
        await c.execute(
            """INSERT INTO claraos_prozess_grenzen (username, schluessel, wert) VALUES ($1, $3, $2)
               ON CONFLICT (username, schluessel) DO UPDATE SET wert = EXCLUDED.wert""", USER, limit, grenze)
        return str(await c.fetchval(
            """INSERT INTO claraos_ereignis_eingaenge (username, name, art, auftrag, module, geheimnis)
               VALUES ($1, $2, 'auftrag', $3, $4, $5) RETURNING id""",
            USER, NAME, auftrag, ["odoo"], vorgaenge.geheimnis_hash(geheimnis)))


async def aufraeumen() -> None:
    pool = await database.get_pool()
    async with pool.acquire() as c:
        await c.execute("DELETE FROM claraos_ereignis_eingaenge WHERE username = $1 AND name = $2", USER, NAME)
        await c.execute("DELETE FROM claraos_prozess_grenzen WHERE username = $1", USER)
        await c.execute("DELETE FROM claraos_routine_laeufe WHERE username = $1 AND routine_id IS NULL", USER)
        await c.execute("DELETE FROM claraos_vorgaenge WHERE username = $1 AND quelle = $2", USER, NAME)


def lauf(nr: str, limit: float, mail: dict | None = None, **eingang) -> dict:
    geheimnis = vorgaenge.neues_geheimnis()
    eid = LOOP.run_until_complete(vorbereiten(geheimnis, limit, **eingang))
    dienst = {"Content-Type": "application/json", "X-ClaraOS-Service-Token": H["X-ClaraOS-Service-Token"]}
    s, _ = http(f"/ereignis/{eid}", MAIL, {**dienst, "Authorization": "Bearer falsch"})
    s0, _ = http(f"/ereignis/{eid}", MAIL, {"Content-Type": "application/json", "Authorization": f"Bearer {geheimnis}"})
    pruefe(f"{nr}a", "Ereignisweg: falsches Geheimnis und fehlender Dienst-Token abgewiesen",
           s == 404 and s0 == 404, (s, s0))
    ereignis = {**(mail or MAIL), "schluessel": f"test-{nr}-{int(time.time())}", "titel": f"{NAME} {nr}"}
    s, d = http(f"/ereignis/{eid}", ereignis, {**dienst, "Authorization": f"Bearer {geheimnis}"})
    pruefe(f"{nr}b", "Ereignis angenommen, Vorgang gestartet", s == 200 and d.get("neu"), d)
    s2, d2 = http(f"/ereignis/{eid}", ereignis, {**dienst, "Authorization": f"Bearer {geheimnis}"})
    pruefe(f"{nr}c", "dasselbe Ereignis startet keinen zweiten Vorgang",
           s2 == 200 and d2.get("vorgang") == d.get("vorgang") and d2.get("neu") is False, d2)
    vid, v = d.get("vorgang"), {}
    ende = time.time() + 300
    while vid and time.time() < ende:
        time.sleep(5)
        _, v = http(f"/{vid}")
        if isinstance(v, dict) and v.get("status") not in ("neu", "laeuft"):
            break
    return v if isinstance(v, dict) else {}


def schritt(v: dict, art: str, werkzeug: str) -> dict | None:
    return next((s for s in v.get("schritte", []) if s["art"] == art and s.get("werkzeug") == werkzeug), None)


try:
    # 1. No limit: the order confirmation waits for the user.
    v = lauf("1", 0)
    pruefe("1d", "Vorgang wartet", v.get("status") == "wartet", (v.get("status"), v.get("ergebnis")))
    angebot = schritt(v, "entwurf", "create_quotation")
    pruefe("1e", "Angebot als Entwurf angelegt", bool(angebot and angebot.get("ok")),
           [(s["art"], s.get("werkzeug"), (s.get("ergebnis") or "")[:120]) for s in v.get("schritte", [])][-6:])
    offen = [p for f in v.get("freigaben", []) for p in f["vorschlaege"]]
    karte = next((p for p in offen if p["werkzeug"] == "confirm_order"), None)
    pruefe("1f", "Bestätigung liegt zur Freigabe vor, nicht ausgeführt",
           bool(karte and karte["status"] == "offen") and not schritt(v, "automatisch", "confirm_order"), offen)
    vs = (karte or {}).get("vorschau") or {}
    pruefe("1g", "Freigabekarte nennt Betrag und Kunde", vs.get("betrag") == 298.0 and "Kestrel" in str(vs.get("kunde")), vs)
    pruefe("1h", "Karte nennt den Grund (keine Grenze gesetzt)", re.search("Grenze|limit", str((karte or {}).get("grund"))), karte)
    frist = next((f.get("frist") for f in v.get("freigaben", [])), None)
    pruefe("1i", "Freigabe hat eine Frist", bool(frist), v.get("freigaben"))

    # 2. Limit 500: the same order is confirmed without a human.
    v = lauf("2", 500)
    auto = schritt(v, "automatisch", "confirm_order")
    pruefe("2d", "innerhalb der Grenze selbst bestätigt", bool(auto and auto.get("ok")),
           ([(s["art"], s.get("werkzeug"), (s.get("ergebnis") or "")[:200]) for s in v.get("schritte", [])][-5:],
            [p.get("grund") for f in v.get("freigaben", []) for p in f["vorschlaege"]]))
    pruefe("2e", "keine Freigabe offen, kein Eingriff eines Menschen",
           not [p for f in v.get("freigaben", []) for p in f["vorschlaege"] if p["status"] == "offen"]
           and not [s for s in v.get("schritte", []) if s["akteur"] == "mensch"], v.get("freigaben"))
    pruefe("2f", "Auftragsnummer am Vorgang vermerkt", bool(v.get("referenzen")), v.get("referenzen"))
    beob = [s for s in v.get("schritte", []) if s["art"] == "lesen" and s.get("werkzeug") == "order_status"]
    pruefe("2g", "Vorgang wartet auf die Lieferung (STAND: wartet)", v.get("status") == "wartet",
           (v.get("status"), (v.get("ergebnis") or "")[:200], len(beob)))

    # The mail tools speak IMAP; a cell without an IMAP host (MAIL_IMAP_HOST) has no mail
    # folder to read — the inlet is then not testable here.
    if not os.environ.get("MAIL_IMAP_HOST"):
        print("3 Mail-Ordner als Eingang".ljust(60) + "übersprungen (kein IMAP-Host in dieser Zelle)")
    else:
        # 3. A mail folder as inlet: an unread message becomes a case and is marked read.
        betreff = f"Nolani-Test Bestellung {int(time.time())}"
        adresse = f"{USER}@{os.environ.get('CLARAOS_BASE_DOMAIN', '')}"
        LOOP.run_until_complete(postfach_eingang())
        # The message is put straight into the inbox (IMAP), so this checks the inlet and not
        # the outgoing mail path.
        abgelegt = ""
        try:
            import imaplib
            from email.message import EmailMessage

            from routers import mail as postfach
            addr, pw = LOOP.run_until_complete(postfach._mail_credentials(USER))
            msg = EmailMessage()
            msg["From"], msg["To"], msg["Subject"] = "Lea Hoffmann <lea.hoffmann@kestrel.example>", addr, betreff
            msg.set_content("2 x GW-ESP32, please.")
            M = postfach._imap_connect(addr, pw)
            try:
                # the mailbox outlives the test account: what earlier runs left unread
                # would each start a case
                if M.select("INBOX")[0] == "OK" and M.search(None, "UNSEEN")[1][0]:
                    M.store("1:*", "+FLAGS", "\\Seen")
                typ, _ = M.append("INBOX", "", imaplib.Time2Internaldate(time.time()), msg.as_bytes())
            finally:
                M.logout()
            adresse = "lea.hoffmann@kestrel.example"
        except Exception as exc:  # noqa: BLE001
            typ, abgelegt = "FEHLER", f"{type(exc).__name__}: {str(exc)[:200]}"
        pruefe("3a", "Testmail ungelesen im Postfach abgelegt", typ == "OK", abgelegt)
        fall, ende = None, time.time() + 420
        while time.time() < ende and not fall:
            time.sleep(10)
            _, alle = http("")
            fall = next((x for x in alle if isinstance(alle, list) and x.get("titel") == betreff), None)
        pruefe("3b", "aus der Mail wurde ein Vorgang", bool(fall), "kein Vorgang nach 7 Minuten")
        if fall:
            _, voll = http(f"/{fall['id']}")
            ereignis = next((x for x in voll.get("schritte", []) if x["art"] == "ereignis"), {})
            pruefe("3c", "Ereignis trägt Absender und Text der Mail",
                   adresse in (ereignis.get("ergebnis") or "") and "GW-ESP32" in (ereignis.get("ergebnis") or ""),
                   ereignis.get("ergebnis"))
            s, d = werkzeug("mail", "list_messages", {"mailbox": "INBOX", "unread_only": True, "query": betreff})
            pruefe("3d", "die Mail ist danach als gelesen markiert", s == 200 and not d.get("messages"), d)

    # 5. Replenishment through the gateway: what is short, a draft, facts, and the gate.
    s, d = werkzeug("odoo", "stock_shortages", {})
    pruefe("5a", "Engpassliste nennt den Sensor mit Bestellvorschlag",
           s == 200 and any("TMP117" in e["produkt"] and e["bestellvorschlag"] > 0 for e in d.get("engpaesse", [])), d)
    s, d = werkzeug("odoo", "create_purchase_order", {"positionen": [{"produkt": "TMP117", "menge": 100}],
                                                      "herkunft": "Nolani-Test"})
    nummer = d.get("nummer") if s == 200 else None
    pruefe("5b", "Bestellentwurf beim hinterlegten Lieferanten zum Staffelpreis",
           bool(nummer) and d.get("lieferant") == "Nordic Components" and d.get("netto") == 1250.0, d)
    s, d = werkzeug("odoo", "preview_purchase_order", {"bestellung": nummer or "-"})
    pruefe("5c", "Vorschau: Betrag, bekannter Lieferant, keine Sperren",
           s == 200 and d.get("betrag") == 1250.0 and d.get("sperren") == [], d)
    s, d = werkzeug("odoo", "confirm_purchase_order", {"bestellung": nummer or "-"})
    pruefe("5d", "Bestellung aufgeben läuft ohne Freigabe nicht", s == 200 and d.get("status") == "wartet auf Freigabe", d)
    s, d = werkzeug("odoo", "purchase_status", {"bestellung": nummer or "-"})
    pruefe("5e", "Bestellung ist weiter ein Entwurf", s == 200 and d.get("status") in ("Entwurf", "draft"), d)

    # 6. An order larger than the stock: the confirmation waits because of the shortage,
    #    and the purchase order for the missing quantity is drafted and waits as well.
    v = lauf("6", 5000, {"absender": "lea.hoffmann@kestrel.example", "betreff": "Order",
                         "text": "Hello, please send us 50 temperature sensors TMP117. Regards, Lea Hoffmann"})
    karten = [p for f in v.get("freigaben", []) for p in f["vorschlaege"]]
    vorschau = schritt(v, "lesen", "preview_order_confirmation") or {}
    # Whether the model already asks for the confirmation or first waits for the purchase
    # is its call; what must hold: the shortage was seen and nothing was confirmed unattended.
    pruefe("6a", "Fehlmenge erkannt, Auftrag nicht selbst bestätigt (trotz hoher Grenze)",
           "Fehlmenge" in (vorschau.get("ergebnis") or "") and not schritt(v, "automatisch", "confirm_order"),
           ([(p["werkzeug"], p.get("grund")) for p in karten], (v.get("ergebnis") or "")[:300]))
    pruefe("6b", "Bestellung über die Fehlmenge als Entwurf angelegt",
           bool(schritt(v, "entwurf", "create_purchase_order")),
           [(x["art"], x.get("werkzeug"), (x.get("ergebnis") or "")[:160]) for x in v.get("schritte", []) if x["art"] != "lesen"])
    pruefe("6c", "Bestellung aufgeben liegt zur Freigabe vor (keine Grenze dafür gesetzt)",
           any(p["werkzeug"] == "confirm_purchase_order" and p["status"] == "offen" for p in karten),
           [(p["werkzeug"], p["status"]) for p in karten])
    # 7. A supplier's invoice for the seeded, received order: the bill is drafted from the
    #    order, the three-way match finds nothing, and posting still waits (no limit set).
    try:
        seed = LOOP.run_until_complete(odoo_admin(
            "purchase.order", "search_read", [["partner_ref", "=", "SEED-FIRST-PO"]],
            fields=["name", "amount_untaxed", "amount_total", "invoice_status"], limit=1))
    except Exception as exc:  # noqa: BLE001
        seed = []
        print(f"  (Bestellung aus dem Seed nicht lesbar: {type(exc).__name__} {str(exc)[:160]})")
    if not seed or seed[0].get("invoice_status") != "to invoice":
        pruefe("7", "Seed-Bestellung ist eingegangen und abrechenbar (seed_business.sh)", False, seed)
    else:
        po, brutto, netto = seed[0]["name"], seed[0]["amount_total"], seed[0]["amount_untaxed"]
        renr = f"Nolani-Test RE-{int(time.time())}"
        v = lauf("7", 0, {"absender": "billing@nordic-components.example", "betreff": f"Invoice {renr}",
                          "text": f"Invoice no. {renr}, invoice date {time.strftime('%Y-%m-%d')}, for your purchase "
                                  f"order {po}: 10 x Temperature sensor TMP117. Total due (gross): {brutto:.2f}"},
                 auftrag=AUFTRAG_RECHNUNG, grenze="eingangsrechnung_buchen")
        entwurf = schritt(v, "entwurf", "create_vendor_bill")
        try:
            rid = str(json.loads((entwurf or {}).get("ergebnis") or "{}").get("id") or "")
        except ValueError:
            rid = ""
        pruefe("7d", "Eingangsrechnung als Entwurf aus der Bestellung angelegt", bool(entwurf and entwurf.get("ok") and rid),
               [(x["art"], x.get("werkzeug"), (x.get("ergebnis") or "")[:200]) for x in v.get("schritte", []) if x["art"] != "lesen"])
        karten = [p for f in v.get("freigaben", []) for p in f["vorschlaege"]]
        karte = next((p for p in karten if p["werkzeug"] == "post_vendor_bill"), None)
        pruefe("7e", "Buchen liegt zur Freigabe vor, nicht ausgeführt",
               bool(karte and karte["status"] == "offen") and not schritt(v, "automatisch", "post_vendor_bill"),
               ([(p["werkzeug"], p["status"]) for p in karten], (v.get("ergebnis") or "")[:300]))
        vs = (karte or {}).get("vorschau") or {}
        pruefe("7f", "Karte: Lieferant, Nettobetrag, Abgleich ohne Abweichung",
               vs.get("betrag") == netto and "Nordic" in str(vs.get("lieferant")) and vs.get("sperren") == [], vs)
        s, d = werkzeug("odoo", "preview_vendor_bill", {"rechnung": rid or "0", "betrag_laut_beleg": round(brutto + 5, 2)})
        pruefe("7g", "abweichender Betrag laut Beleg wird als Sperre genannt",
               s == 200 and any("weicht" in x for x in d.get("sperren", [])), d)
        s, d = werkzeug("odoo", "create_vendor_bill", {"bestellung": po, "rechnungsnummer": renr,
                                                       "rechnungsdatum": time.strftime("%Y-%m-%d")})
        pruefe("7h", "dieselbe Rechnungsnummer wird kein zweites Mal erfasst",
               s == 200 and d.get("angelegt") is False and "schon erfasst" in str(d.get("hinweis")), d)
        s, d = werkzeug("odoo", "post_vendor_bill", {"rechnung": rid or "0", "betrag_laut_beleg": brutto})
        pruefe("7i", "Buchen läuft ohne Freigabe nicht", s == 200 and d.get("status") == "wartet auf Freigabe", d)
        s, d = werkzeug("odoo", "vendor_bill_status", {"rechnung": rid or "0"})
        pruefe("7j", "Rechnung ist weiter ein Entwurf", s == 200 and d.get("status") in ("Entwurf", "draft"), d)
        try:
            LOOP.run_until_complete(odoo_admin("account.move", "unlink", LOOP.run_until_complete(odoo_admin(
                "account.move", "search", [["move_type", "=", "in_invoice"], ["state", "=", "draft"],
                                           ["ref", "=like", "Nolani-Test %"]]))))
        except Exception as exc:  # noqa: BLE001
            print(f"  (Entwurf nicht entfernt: {type(exc).__name__} {str(exc)[:160]})")
    s, k = http("/kennzahlen")
    pruefe("4", "Kennzahlen zählen die Vorgänge", s == 200 and k.get("gesamt", 0) >= 2, k)
finally:
    LOOP.run_until_complete(aufraeumen())

print("VORGANG_TEST", "ok" if ok else "FEHLER")
sys.exit(0 if ok else 1)
