"""Business cases in a cell the way a person meets them: the app in the browser, a mail
folder as inlet set up through its form, an order arriving by mail, and the approval by
button.

    ZELLE_TEST_PW=… python3 vorgang_freigabe_test.py <domain> <user> <output dir>

What vorgang_test.py cannot see from inside the API container:
  - the inlet as the app sets it up: a folder of the user's mailbox, nothing else —
    no address, no secret, and no way to report an event from a browser or from outside,
  - a message in that folder becoming a case,
  - the approval card on screen and the click on "Approve",
  - the case continuing by itself after the decision,
  - Odoo's own state afterwards (order confirmed, vendor bill posted), read from Odoo
    and not from the case log.

Needs the Odoo account of the test user (odoo_test.py) and the demo data
(seed_business.sh). run_tests.sh starts this in the Playwright container and removes
what it leaves: cases and inlets of the test account, its orders, the posted test
bill (odoo_konto_weg.py). Prints no secrets; no screenshot shows one.
Exit code 0 only if every step held; screenshots + bericht.json in the output dir.
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

from playwright.sync_api import sync_playwright

DOM, USER = sys.argv[1], sys.argv[2]
OUT = sys.argv[3] if len(sys.argv) > 3 else "vorgang-freigabe"
PW = os.environ["ZELLE_TEST_PW"]
SHELL = f"https://home.{DOM}"
ODOO = f"https://odoo.{DOM}"
API = "/api/claraos/vorgaenge"
NAME = "Nolani-Test Freigabe"
AUFTRAG = """A customer ordered by e-mail. Work like this:
1. A colleague forwarded the order; the customer's address stands in the text after "Customer:". Find the customer by that address (search_contacts with the address). Only a contact with exactly this address counts; if it belongs to a company, the company is the customer. None or several: STAND: klärung.
2. Match every ordered line to a product (search_records bereich=produkte).
3. Create the quotation (create_quotation), list prices.
4. Read the facts with preview_order_confirmation.
5. Call confirm_order for the quotation.
6. If the order is confirmed: state order number, customer, net amount and the delivery state (order_status). Then STAND: wartet."""
AUFTRAG_RECHNUNG = """A supplier's invoice arrived by mail. Work like this:
1. Take from the message: the supplier's invoice number, the invoice date, the gross total and our purchase order number. If the purchase order number is missing: STAND: klärung.
2. Record the invoice with create_vendor_bill.
3. Read the facts with preview_vendor_bill (rechnung = the id you got, betrag_laut_beleg = the gross total from the event).
4. Call post_vendor_bill with the same two values.
5. If it is posted: state bill number, supplier, gross amount and due date, then STAND: fertig."""
FREIGEBEN = re.compile(r"^\s*(Freigeben|Approve)\s*$")
os.makedirs(OUT, exist_ok=True)
bericht: dict = {"schritte": {}}


def schritt(name, ok, **info):
    bericht["schritte"][name] = {"ok": bool(ok), **info}
    print(("✓ " if ok else "✗ ") + name + (f" — {info}" if info else ""))
    return bool(ok)


def ende():
    json.dump(bericht, open(f"{OUT}/bericht.json", "w"), indent=2, ensure_ascii=False)
    gut = all(s["ok"] for s in bericht["schritte"].values())
    print("VORGANG-FREIGABE-TEST", "GRÜN" if gut else "FEHLER")
    sys.exit(0 if gut else 1)


def von_aussen(adresse: str, geheimnis: str, ereignis: dict):
    """POST without cookies or session — what a stranger can do."""
    r = urllib.request.Request(adresse, data=json.dumps(ereignis).encode(), method="POST",
                               headers={"Content-Type": "application/json", "Authorization": f"Bearer {geheimnis}"})

    class KeinUmweg(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):  # a redirect to the login page is the answer, not a detour
            return None

    try:
        with urllib.request.build_opener(KeinUmweg).open(r, timeout=60) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="replace")[:200]
    except Exception as e:  # noqa: BLE001
        return 0, f"{type(e).__name__}: {str(e)[:160]}"


with sync_playwright() as p:
    b = p.chromium.launch()
    ctx = b.new_context(viewport={"width": 1440, "height": 900}, locale="de-DE")
    page = ctx.new_page()

    def im_browser(methode: str, pfad: str, body=None):
        """An API call with the browser's own session, as the app makes it."""
        return page.evaluate(
            """async ([m, p, b]) => {
                const r = await fetch(p, {method: m, headers: {'Content-Type': 'application/json'},
                                          body: b === null ? undefined : JSON.stringify(b)});
                let d = null; try { d = await r.json(); } catch (e) {}
                return [r.status, d];
            }""", [methode, pfad, body])

    def mail_an_mich(betreff: str, text: str) -> bool:
        """Send a message to the user's own address through the Post app's API; it is
        delivered inside the cell and arrives unread in the inbox."""
        s, ids = im_browser("GET", "/api/claraos/post/identities")
        ident = ((ids or {}).get("identities") or [None])[0] if s == 200 else None
        if not ident:
            return False
        s, _ = im_browser("POST", "/api/claraos/post/send", {
            "identity_id": ident["id"], "to": [{"email": ident["email"]}], "subject": betreff, "text": text,
            "delay_s": 0})
        return s == 200

    def vorgang_aus_mail(betreff: str, sekunden: int = 420) -> str | None:
        """The inlet reads its folder every two minutes; the case carries the subject."""
        schluss = time.time() + sekunden
        while time.time() < schluss:
            s, alle = im_browser("GET", API)
            fall = next((x for x in alle or [] if x.get("titel") == betreff), None) if s == 200 else None
            if fall:
                return fall["id"]
            page.wait_for_timeout(8000)
        return None

    def altes_gelesen() -> int:
        """Mark what lies unread in the inbox as read: the mailbox outlives the test
        account, and every unread message of an earlier run would start a case."""
        s, d = im_browser("GET", "/api/claraos/post/messages?unread=true&threads=false&limit=200")
        ids = [m["id"] for m in ((d or {}).get("messages") or []) if m.get("id")] if s == 200 else []
        if ids:
            im_browser("POST", "/api/claraos/post/set", {"ids": ids, "add_keywords": ["$seen"]})
        return len(ids)

    def eingang_weg(eid: str):
        try:
            im_browser("DELETE", f"{API}/eingaenge/{eid}")
        except Exception:
            pass

    def reiter(name: str):
        page.locator("header button").filter(has_text=re.compile(name)).first.click()

    def vorgang(vid: str) -> dict:
        s, d = im_browser("GET", f"{API}/{vid}")
        return d if s == 200 and isinstance(d, dict) else {}

    def warte_vorgang(vid: str, fertig, sekunden: int) -> dict:
        v, schluss = {}, time.time() + sekunden
        while time.time() < schluss:
            v = vorgang(vid)
            if v and fertig(v):
                break
            page.wait_for_timeout(5000)
        return v

    def karten(v: dict) -> list[dict]:
        return [k for f in v.get("freigaben", []) for k in f["vorschlaege"]]

    # 0. Shell login through Authentik (same pattern as odoo_test.py)
    page.goto(SHELL + "/", wait_until="domcontentloaded")
    page.wait_for_selector("input[name=uidField]", timeout=60000)
    page.fill("input[name=uidField]", USER)
    if page.locator("input[name=password]").count():
        page.fill("input[name=password]", PW)
    page.click("button[type=submit]")
    try:
        page.wait_for_selector("text=Nicht Sie?", timeout=15000)
        page.wait_for_timeout(1000)
        for _ in range(3):
            feld = page.locator("input[name=password]")
            feld.fill(PW)
            page.wait_for_timeout(300)
            if feld.input_value() == PW:
                page.click("button[type=submit]")
                break
    except Exception:
        pass
    for _ in range(90):
        if page.url.startswith(SHELL):
            break
        page.wait_for_timeout(1000)
    if not schritt("anmeldung_shell", page.url.startswith(SHELL), url=page.url.split("?")[0]):
        page.screenshot(path=f"{OUT}/fehler-anmeldung.png")
        ende()
    page.wait_for_timeout(5000)

    # Odoo in a second tab, signed in through the cell: the witness for what really
    # happened there. Read with the user's own rights, nothing is written through it.
    odoo = ctx.new_page()
    odoo.goto(f"{ODOO}/web/login", wait_until="domcontentloaded")
    try:
        odoo.wait_for_selector("a[href*='/application/o/authorize/']", timeout=60000)
        odoo.locator("a[href*='/application/o/authorize/']").first.click()
        odoo.wait_for_selector(".o_main_navbar, .o_home_menu, .o_web_client", timeout=90000)
        drin = True
    except Exception:
        drin = False
    if not schritt("odoo_als_zeuge_angemeldet", drin, url=odoo.url.split("?")[0]):
        odoo.screenshot(path=f"{OUT}/fehler-odoo.png")
        ende()

    def odoo_lesen(model: str, domain: list, felder: list) -> list:
        return odoo.evaluate(
            """async ([model, domain, fields]) => {
                const r = await fetch('/web/dataset/call_kw/' + model + '/search_read', {method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({jsonrpc: '2.0', method: 'call', params: {model, method: 'search_read',
                        args: [domain], kwargs: {fields, limit: 5}}})});
                const j = await r.json();
                return j.result || [];
            }""", [model, domain, felder])

    # 1. The app opens from its tile
    page.goto(f"{SHELL}/?app=clara-vorgaenge", wait_until="domcontentloaded")
    try:
        page.wait_for_selector("h2:has-text('Vorgänge'), h2:has-text('Cases')", timeout=60000)
        da = True
    except Exception:
        da = False
    page.screenshot(path=f"{OUT}/01-app.png")
    if not schritt("app_oeffnet", da):
        ende()

    print(f"  (Posteingang: {altes_gelesen()} alte ungelesene Mails als gelesen markiert)")

    # 2. A new inlet through the form: a name, the task and a mail folder
    reiter(r"^(Eingänge|Inlets)$")
    page.get_by_role("button", name=re.compile(r"^(Neuer Eingang|New inlet)$")).click()
    page.fill("input[maxlength='80']", NAME)
    page.fill("textarea[maxlength='6000']", AUFTRAG)
    page.fill("input[maxlength='120']", "INBOX")
    page.get_by_role("button", name=re.compile(r"^(Anlegen|Create)$")).click()
    page.wait_for_timeout(3000)
    s, liste = im_browser("GET", f"{API}/eingaenge")
    meiner = next((e for e in liste or [] if e.get("name") == NAME), None) if s == 200 else None
    page.screenshot(path=f"{OUT}/02-eingang.png")
    if not schritt("eingang_im_formular_angelegt", bool(meiner and meiner.get("postfach") == "INBOX"),
                   postfach=(meiner or {}).get("postfach")):
        ende()
    eingaenge = [meiner["id"]]

    try:
        # 3. Nothing but the mail folder leads into a case: the app shows no address and
        #    no secret, and the event route answers neither a stranger nor this session.
        text = page.inner_text("body")
        schritt("kein_geheimnis_keine_adresse", page.locator("input[readonly]").count() == 0
                and "/ereignis/" not in text and not any("geheimnis" in k for k in meiner))
        route = f"{SHELL}{API}/ereignis/{meiner['id']}"
        s, _ = von_aussen(route, "x", {"schluessel": "ohne-sitzung"})
        schritt("ereignisweg_ohne_anmeldung_zu", s in (302, 401), status=s)
        s, _ = im_browser("POST", f"{API}/ereignis/{meiner['id']}", {"schluessel": "aus-dem-browser"})
        schritt("ereignisweg_aus_dem_browser_zu", s == 404, status=s)

        # The order arrives as a message in the user's inbox
        betreff = f"{NAME} Auftrag {int(time.time())}"
        gesendet = mail_an_mich(betreff, "Forwarded order.\nCustomer: lea.hoffmann@kestrel.example\n\n"
                                "Hello, please send us 2 ESP32 gateways (GW-ESP32). Regards, Lea Hoffmann, "
                                "Kestrel Engineering")
        if not schritt("bestellmail_gesendet", gesendet):
            ende()
        vid = vorgang_aus_mail(betreff)
        if not schritt("mail_startet_vorgang", bool(vid)):
            ende()

        # 4. The approval card appears on screen with the facts
        reiter(r"^(Vorgänge|Cases)$")
        v = warte_vorgang(vid, lambda x: x.get("status") not in ("neu", "laeuft"), 300)
        offen = [k for k in karten(v) if k["status"] == "offen"]
        knopf = page.get_by_role("button", name=FREIGEBEN)
        try:
            knopf.first.wait_for(timeout=30000)
        except Exception:
            pass
        text = page.inner_text("body")
        page.screenshot(path=f"{OUT}/03-freigabekarte.png")
        if not schritt("freigabekarte_auf_dem_schirm",
                       knopf.count() == 1 and [k["werkzeug"] for k in offen] == ["confirm_order"]
                       and "Kestrel" in text and "298" in text,
                       status=v.get("status"), knoepfe=knopf.count(), offen=[k["werkzeug"] for k in offen],
                       ergebnis=(v.get("ergebnis") or "")[:200]):
            ende()

        # 5. Approve by button
        knopf.first.click()
        v = warte_vorgang(vid, lambda x: not [k for k in karten(x) if k["status"] in ("offen", "in_arbeit")], 150)
        karte = next((k for k in karten(v) if k["werkzeug"] == "confirm_order"), {})
        mensch = next((x for x in v.get("schritte", []) if x["akteur"] == "mensch" and x["art"] == "freigabe"), None)
        schritt("freigabe_fuehrt_aus", karte.get("status") == "ausgefuehrt" and bool(mensch and mensch.get("ok")),
                karte=karte.get("status"), antwort=(karte.get("antwort") or "")[:200])
        page.wait_for_timeout(12000)      # the app refreshes every 10 s
        schritt("karte_verschwindet", page.get_by_role("button", name=FREIGEBEN).count() == 0)

        # 6. Odoo itself: the order is confirmed
        nummer = next(iter(v.get("referenzen") or []), None) or (karte.get("argumente") or {}).get("angebot")
        auftrag = odoo_lesen("sale.order", [["name", "=", nummer or "-"]], ["name", "state", "amount_untaxed"])
        schritt("odoo_auftrag_bestaetigt", bool(auftrag) and auftrag[0]["state"] == "sale",
                nummer=nummer, odoo=auftrag[:1])

        # 7. The case goes on by itself after the decision and comes to rest again
        nach = mensch["id"] if mensch else 0
        v = warte_vorgang(vid, lambda x: x.get("status") not in ("neu", "laeuft")
                          and any(y["id"] > nach and y["akteur"] == "assistent" for y in x.get("schritte", [])), 300)
        weiter = [y for y in v.get("schritte", []) if y["id"] > nach and y["akteur"] == "assistent"]
        schritt("vorgang_laeuft_nach_freigabe_weiter", bool(weiter) and v.get("status") in ("wartet", "fertig"),
                status=v.get("status"), schritte_danach=[(y["art"], y.get("werkzeug")) for y in weiter][:6],
                ergebnis=(v.get("ergebnis") or "")[:200])
        try:
            page.locator(f"button:has(strong:text-is('{betreff}'))").first.click(timeout=15000)
            page.wait_for_timeout(8000)
        except Exception:
            pass
        page.screenshot(path=f"{OUT}/04-protokoll-nach-freigabe.png", full_page=True)
        text = page.inner_text("body")
        schritt("protokoll_zeigt_den_eingriff", bool(re.search(r"freigegeben|approved", text, re.I)))
        # what people read: formatted text and facts, no markup characters, no raw data
        schritt("protokoll_lesbar", "**" not in text and '{"' not in text and "STAND:" not in text
                and "Kestrel" in text, sterne="**" in text, rohdaten='{"' in text, marke="STAND:" in text)

        # 8. A supplier's invoice for the seeded, received order: posting after approval
        seed = odoo_lesen("purchase.order", [["partner_ref", "=", "SEED-FIRST-PO"]],
                          ["name", "amount_total", "amount_untaxed", "invoice_status"])
        if not schritt("seed_bestellung_abrechenbar", bool(seed) and seed[0]["invoice_status"] == "to invoice",
                       odoo=seed[:1]):
            ende()
        po, brutto = seed[0]["name"], seed[0]["amount_total"]
        # one folder, one inlet at a time: the order inlet goes, the invoice inlet comes
        eingang_weg(eingaenge.pop())
        s, e2 = im_browser("POST", f"{API}/eingaenge", {"name": f"{NAME} Rechnung", "auftrag": AUFTRAG_RECHNUNG,
                                                        "module": ["odoo"], "postfach": "INBOX"})
        if not schritt("zweiter_eingang_angelegt", s == 200 and bool(e2 and e2.get("id")), status=s):
            ende()
        eingaenge.append(e2["id"])
        renr = f"Nolani-Test RE-{int(time.time())}"
        rbetreff = f"{NAME} Rechnung {renr}"
        gesendet = mail_an_mich(rbetreff, f"Invoice no. {renr}, invoice date {time.strftime('%Y-%m-%d')}, for your "
                                f"purchase order {po}: 10 x Temperature sensor TMP117. Total due (gross): {brutto:.2f}")
        rvid = vorgang_aus_mail(rbetreff) if gesendet else None
        if not schritt("rechnungsmail_startet_vorgang", bool(rvid), gesendet=gesendet):
            ende()
        v = warte_vorgang(rvid, lambda x: x.get("status") not in ("neu", "laeuft"), 300)
        offen = [k for k in karten(v) if k["status"] == "offen"]
        knopf = page.get_by_role("button", name=FREIGEBEN)
        try:
            knopf.first.wait_for(timeout=30000)
        except Exception:
            pass
        text = page.inner_text("body")
        page.screenshot(path=f"{OUT}/05-rechnungskarte.png")
        if not schritt("rechnungskarte_auf_dem_schirm",
                       knopf.count() == 1 and [k["werkzeug"] for k in offen] == ["post_vendor_bill"] and "Nordic" in text,
                       status=v.get("status"), knoepfe=knopf.count(), offen=[k["werkzeug"] for k in offen],
                       ergebnis=(v.get("ergebnis") or "")[:200]):
            ende()
        rid = str((offen[0].get("argumente") or {}).get("rechnung") or "")
        vorher = odoo_lesen("account.move", [["id", "=", int(rid or 0)]], ["state"])
        schritt("rechnung_vor_freigabe_entwurf", bool(vorher) and vorher[0]["state"] == "draft", odoo=vorher[:1])
        knopf.first.click()
        v = warte_vorgang(rvid, lambda x: not [k for k in karten(x) if k["status"] in ("offen", "in_arbeit")], 150)
        karte = next((k for k in karten(v) if k["werkzeug"] == "post_vendor_bill"), {})
        schritt("rechnungsfreigabe_fuehrt_aus", karte.get("status") == "ausgefuehrt",
                karte=karte.get("status"), antwort=(karte.get("antwort") or "")[:200])
        danach = odoo_lesen("account.move", [["id", "=", int(rid or 0)]], ["name", "state", "amount_total", "ref"])
        schritt("odoo_rechnung_gebucht", bool(danach) and danach[0]["state"] == "posted"
                and abs(danach[0]["amount_total"] - brutto) < 0.01, odoo=danach[:1])
        mensch = next((x for x in v.get("schritte", []) if x["akteur"] == "mensch" and x["art"] == "freigabe"), None)
        nach = mensch["id"] if mensch else 0
        v = warte_vorgang(rvid, lambda x: x.get("status") not in ("neu", "laeuft")
                          and any(y["id"] > nach and y["akteur"] == "assistent" for y in x.get("schritte", [])), 300)
        schritt("rechnungsvorgang_kommt_zum_abschluss", v.get("status") in ("fertig", "wartet"),
                status=v.get("status"), ergebnis=(v.get("ergebnis") or "")[:200])
        page.wait_for_timeout(11000)
        page.screenshot(path=f"{OUT}/06-nach-rechnung.png", full_page=True)
    finally:
        # Inlets go through the app's own API; cases, the test messages and what the
        # cases left in Odoo are removed by run_tests.sh (rows of the test account, its
        # mailbox with the account, odoo_konto_weg.py).
        for eid in eingaenge:
            eingang_weg(eid)
    b.close()

ende()
