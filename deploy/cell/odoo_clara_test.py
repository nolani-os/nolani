"""Clara's Odoo tools in a cell, through the real tool gateway — as the brain calls them.

    docker compose exec -T claraos-api python3 - zelle-test < odoo_clara_test.py

Runs inside the API container (service token + `X-Claraos-User`, the trust path of
an external brain). The account must have signed in to Odoo once (odoo_test.py) —
the first tool call then creates the user's own Odoo access (zellen_zugaenge).
The contact created here starts with "Nolani-Test", odoo_konto_weg.py removes it.
Prints no passwords or tokens.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

USER = sys.argv[1] if len(sys.argv) > 1 else "zelle-test"
API = "http://localhost:8090/api/claraos/tools/call/odoo"
H = {"Content-Type": "application/json", "X-ClaraOS-Service-Token": os.environ["CLARAOS_SERVICE_TOKEN"],
     "X-Claraos-User": USER}
MARKE = f"Nolani-Test {int(time.time())}"


def werkzeug(name, args):
    r = urllib.request.Request(f"{API}/{name}", data=json.dumps(args).encode(), headers=H, method="POST")
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:300]


def antwort(d):
    """The gateway wraps the route's answer; accept both shapes."""
    if isinstance(d, dict) and isinstance(d.get("result"), dict):
        return d["result"]
    return d


ok = True


def pruefe(nr, text, bedingung, info=""):
    global ok
    print(f"{nr} {text}".ljust(52) + ("ok" if bedingung else f"FEHLER {info}"))
    ok = ok and bool(bedingung)


s, d = werkzeug("search_contacts", {"suche": ""})
pruefe(1, "Zugang beim ersten Aufruf angelegt, Suche läuft", s == 200, f"HTTP {s} {str(d)[:200]}")

s, d = werkzeug("create_contact", {"name": MARKE, "email": "nolani-test@invalid.example", "ort": "Köln"})
neu = antwort(d)
pruefe(2, "Kontakt angelegt (als der Nutzer)", s == 200 and neu.get("angelegt") and neu.get("id"),
       f"HTTP {s} {str(d)[:200]}")

s, d = werkzeug("search_contacts", {"suche": MARKE})
treffer = antwort(d).get("treffer", []) if s == 200 else []
pruefe(3, "neuer Kontakt gefunden, mit Link", len(treffer) == 1 and "/odoo/res.partner/" in treffer[0].get("link", ""),
       f"HTTP {s} {str(d)[:200]}")

# Project tasks: no Project app in the cell — the tool must say so, not fail (invoicing
# comes with Sales, so "rechnungen" answers with a list now)
s, d = werkzeug("search_records", {"bereich": "aufgaben"})
pruefe(4, "Bereich ohne installierte App: Hinweis statt Fehler",
       s == 200 and ("nicht installiert" in antwort(d).get("hinweis", "") or "treffer" in antwort(d)),
       f"HTTP {s} {str(d)[:200]}")

s, d = werkzeug("search_records", {"bereich": "res.users"})
pruefe(5, "fremdes Modell abgelehnt (422)", s == 422, f"HTTP {s}")

# A customer with a contact person, a note and an opportunity — the demo story
FIRMA = f"{MARKE} GmbH"
s, d = werkzeug("create_contact", {"name": FIRMA, "firma": True, "ort": "Köln"})
pruefe(6, "Firma angelegt", s == 200 and antwort(d).get("angelegt"), f"HTTP {s} {str(d)[:200]}")
s, d = werkzeug("create_contact", {"name": f"{MARKE} Anna", "funktion": "CEO", "zugehoerig_zu": FIRMA})
pruefe(7, "Ansprechpartnerin mit Funktion an der Firma", s == 200 and antwort(d).get("angelegt"),
       f"HTTP {s} {str(d)[:200]}")
# The company's logo from a public image URL (set_contact_image), checked in Odoo itself
s, d = werkzeug("set_contact_image", {"kontakt": FIRMA,
                                      "bild_url": "https://www.python.org/static/community_logos/python-logo-master-v3-TM.png"})
pruefe("7b", "set_contact_image: Logo gesetzt", s == 200 and antwort(d).get("bild") is True
       and (antwort(d).get("bild_bytes") or 0) > 1000, f"HTTP {s} {str(d)[:300]}")
s, d = werkzeug("set_contact_image", {"kontakt": FIRMA, "bild_url": "https://www.python.org/"})
pruefe("7c", "Webseite statt Bild: Hinweis, kein Fehler", s == 200 and antwort(d).get("bild") is False
       and "kein Bild" in antwort(d).get("bild_hinweis", ""), f"HTTP {s} {str(d)[:300]}")
s, d = werkzeug("add_note", {"kontakt": FIRMA, "text": "Auf der Messe getroffen (Nolani-Test)."})
pruefe(8, "interne Notiz im Verlauf der Firma", s == 200 and antwort(d).get("angelegt"),
       f"HTTP {s} {str(d)[:200]}")
s, d = werkzeug("create_opportunity", {"titel": f"{MARKE} 50 Sensoren", "kontakt": FIRMA,
                                       "erwarteter_umsatz": 12000})
chance = antwort(d)
pruefe(9, "Verkaufschance in der Pipeline (CRM, als der Nutzer)",
       s == 200 and chance.get("angelegt") and "/odoo/crm.lead/" in chance.get("link", ""),
       f"HTTP {s} {str(d)[:200]}")
s, d = werkzeug("search_records", {"bereich": "leads", "suche": MARKE})
pruefe(10, "Verkaufschance wiederfindbar", s == 200 and antwort(d).get("anzahl") == 1,
       f"HTTP {s} {str(d)[:200]}")

# ── the salesperson's day — pipeline, activity, quotation ──
import datetime as dt
CHANCE = f"{MARKE} 50 Sensoren"
morgen = (dt.date.today() + dt.timedelta(days=1)).isoformat()
s, d = werkzeug("my_pipeline", {})
pipe = antwort(d) if s == 200 else {}
pruefe(11, "my_pipeline listet die neue Chance mit Stufe",
       s == 200 and any(c.get("display_name") == CHANCE for c in pipe.get("chancen", []))
       and pipe.get("stufen"), f"HTTP {s} {str(d)[:300]}")
s, d = werkzeug("schedule_activity", {"art": "anruf", "zusammenfassung": f"{MARKE} Rückruf Angebot",
                                      "faellig_am": morgen, "chance": CHANCE})
akt = antwort(d) if s == 200 else {}
pruefe(12, "schedule_activity: Anruf an der Chance geplant", s == 200 and akt.get("angelegt") and akt.get("id"),
       f"HTTP {s} {str(d)[:300]}")
s, d = werkzeug("my_activities", {"bis_in_tagen": 3})
meine = antwort(d) if s == 200 else {}
treffer = [a for a in meine.get("aktivitaeten", []) if a.get("summary") == f"{MARKE} Rückruf Angebot"]
pruefe(13, "my_activities zeigt sie (Status geplant, mit Link)", s == 200 and len(treffer) == 1
       and treffer[0].get("status") in ("geplant", "planned") and "/odoo/crm.lead/" in treffer[0].get("link", ""),
       f"HTTP {s} {str(d)[:300]}")
s, d = werkzeug("my_pipeline", {"ohne_aktivitaet_seit": 0})
pruefe(14, "Chance mit geplanter Aktivität zählt nicht als liegengeblieben",
       s == 200 and not any(c.get("display_name") == CHANCE for c in antwort(d).get("chancen", [])),
       f"HTTP {s} {str(d)[:300]}")
s, d = werkzeug("update_opportunity", {"chance": CHANCE, "wahrscheinlichkeit": 60, "erwarteter_umsatz": 12500})
pruefe(15, "update_opportunity: Zahlen geändert", s == 200 and antwort(d).get("geaendert")
       and sorted(antwort(d).get("felder", [])) == ["expected_revenue", "probability"], f"HTTP {s} {str(d)[:300]}")
s, d = werkzeug("update_opportunity", {"chance": CHANCE, "stufe": "gibt-es-nicht"})
pruefe(16, "unbekannte Stufe: Hinweis mit Stufenliste", s == 200 and antwort(d).get("geaendert") is False
       and antwort(d).get("kandidaten"), f"HTTP {s} {str(d)[:300]}")
s, d = werkzeug("complete_activity", {"id": akt.get("id", 0), "rueckmeldung": "Erreicht, Angebot gewünscht."})
pruefe(17, "complete_activity: erledigt", s == 200 and antwort(d).get("erledigt"), f"HTTP {s} {str(d)[:300]}")

# A product for the quotation — as the admin (a normal user may not create products)
import asyncio
from services.zellen_zugaenge import odoo_rpc, ODOO_DB
PRODUKT = f"{MARKE} Sensor"


async def produkt_anlegen():
    pw = os.environ["ODOO_ADMIN_PASSWORD"]
    uid = await odoo_rpc("common", "authenticate", ODOO_DB, "admin", pw, {})
    try:
        return await odoo_rpc("object", "execute_kw", ODOO_DB, uid, pw, "product.template", "create",
                              [{"name": PRODUKT, "list_price": 24.0, "sale_ok": True, "type": "consu"}], {})
    except Exception as e:
        return str(e)[:200]

pid = asyncio.run(produkt_anlegen())
s, d = werkzeug("create_quotation", {"kontakt": FIRMA, "chance": CHANCE, "gueltig_bis": morgen,
                                     "positionen": [{"produkt": PRODUKT, "menge": 50}]})
ang = antwort(d) if s == 200 else {}
if s == 200 and "Verkauf" in ang.get("hinweis", ""):
    print("18 create_quotation".ljust(56) + "übersprungen — App Verkauf nicht installiert")
else:
    pruefe(18, "create_quotation: Angebot (Entwurf) mit Nummer, Netto, Link",
           s == 200 and ang.get("angelegt") and str(ang.get("nummer", "")).startswith("S")
           and ang.get("netto") == 1200.0 and "/odoo/sale.order/" in ang.get("link", ""), f"HTTP {s} {str(d)[:300]} produkt={pid}")
    s, d = werkzeug("create_quotation", {"kontakt": FIRMA, "positionen": [{"produkt": "Gibt es nicht XYZ"}]})
    pruefe(19, "unbekanntes Produkt: nicht angelegt, nicht_gefunden", s == 200 and antwort(d).get("angelegt") is False
           and antwort(d).get("nicht_gefunden"), f"HTTP {s} {str(d)[:300]}")
    s, d = werkzeug("search_records", {"bereich": "angebote", "suche": ang.get("nummer", "")})
    pruefe(20, "Angebot über search_records wiederfindbar", s == 200 and antwort(d).get("anzahl") == 1,
           f"HTTP {s} {str(d)[:300]}")

    # ── customer agreements (OCA agreement_legal): template as admin, the rest as the user ──
    VORLAGE = f"{MARKE} Vorlage"

    async def vorlage_anlegen():
        pw = os.environ["ODOO_ADMIN_PASSWORD"]
        uid = await odoo_rpc("common", "authenticate", ODOO_DB, "admin", pw, {})
        try:
            if not await odoo_rpc("object", "execute_kw", ODOO_DB, uid, pw, "ir.model", "search_count",
                                  [[["model", "=", "agreement"]]], {}):
                return None
            return await odoo_rpc("object", "execute_kw", ODOO_DB, uid, pw, "agreement", "create",
                                  [{"name": VORLAGE, "code": f"TPL-{int(time.time()) % 100000}", "is_template": True,
                                    "description": "Wartung und Support (Nolani-Test)", "expiration_notice": 90}], {})
        except Exception as e:
            return str(e)[:200]

    tpl = asyncio.run(vorlage_anlegen())
    if tpl is None:
        print("21–24 Verträge".ljust(56) + "übersprungen — App Verträge (agreement_legal) nicht installiert")
    else:
        s, d = werkzeug("list_agreement_templates", {"suche": MARKE})
        pruefe(21, "list_agreement_templates: Vorlage gefunden", s == 200
               and any(v.get("name") == VORLAGE for v in antwort(d).get("vorlagen", [])), f"HTTP {s} {str(d)[:300]} tpl={tpl}")
        ende = (dt.date.today() + dt.timedelta(days=30)).isoformat()
        s, d = werkzeug("create_agreement", {"vorlage": VORLAGE, "kunde": FIRMA, "titel": f"{MARKE} Wartungsvertrag",
                                             "beginn": dt.date.today().isoformat(), "ende": ende,
                                             "kuendigungsfrist_tage": 60, "angebot": ang.get("nummer", "")})
        v = antwort(d) if s == 200 else {}
        pruefe(22, "create_agreement: Vertrag aus Vorlage mit Angebotsposition (Entwurf)",
               s == 200 and v.get("angelegt") and v.get("positionen") == 1 and "/odoo/agreement/" in v.get("link", ""),
               f"HTTP {s} {str(d)[:300]}")
        s, d = werkzeug("search_agreements", {"kunde": FIRMA})
        pruefe(23, "search_agreements findet ihn mit Laufzeit", s == 200 and antwort(d).get("anzahl") == 1
               and antwort(d)["treffer"][0].get("tage_bis_ende") in (29, 30), f"HTTP {s} {str(d)[:300]}")
        s, d = werkzeug("expiring_agreements", {"innerhalb_tagen": 45})
        pruefe(24, "expiring_agreements: läuft in 30 Tagen aus", s == 200
               and any(x.get("name") == f"{MARKE} Wartungsvertrag" and x.get("abgelaufen") is False
                       for x in antwort(d).get("vertraege", [])), f"HTTP {s} {str(d)[:300]}")

print("\nODOO-CLARA-TEST " + ("GRÜN" if ok else "ROT"))
sys.exit(0 if ok else 1)
