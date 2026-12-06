"""Clara's InvenTree tools in a cell, through the real tool gateway — as the brain calls them.

    docker compose exec -T claraos-api python3 - zelle-test < inventree_clara_test.py

Runs inside the API container (service token + `X-Claraos-User`, the trust path of an
external brain). The account must have signed in to InvenTree once (inventree_test.py) —
the first tool call then creates the user's own InvenTree token (zellen_zugaenge).
A test location and supplier are set up with the admin login first (a fresh cell has
neither); everything starts with "Nolani-Test", inventree_konto_weg.py removes it.
Prints no passwords or tokens.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from base64 import b64encode

USER = sys.argv[1] if len(sys.argv) > 1 else "zelle-test"
API = "http://localhost:8090/api/claraos/tools/call/inventree"
H = {"Content-Type": "application/json", "X-ClaraOS-Service-Token": os.environ["CLARAOS_SERVICE_TOKEN"],
     "X-Claraos-User": USER}
MARKE = f"Nolani-Test {int(time.time())}"
INV = os.environ.get("INVENTREE_INTERNAL_URL", "http://inventree-server:8000")
ADMIN = "Basic " + b64encode(f"admin:{os.environ['INVENTREE_ADMIN_PASSWORD']}".encode()).decode()


def werkzeug(name, args):
    r = urllib.request.Request(f"{API}/{name}", data=json.dumps(args).encode(), headers=H, method="POST")
    try:
        with urllib.request.urlopen(r, timeout=120) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:300]


def als_admin(pfad, daten):
    r = urllib.request.Request(f"{INV}{pfad}", data=json.dumps(daten).encode(), method="POST",
                               headers={"Content-Type": "application/json", "Authorization": ADMIN})
    with urllib.request.urlopen(r, timeout=30) as resp:
        return json.loads(resp.read().decode())


def antwort(d):
    """The gateway wraps the route's answer; accept both shapes."""
    if isinstance(d, dict) and isinstance(d.get("result"), dict):
        return d["result"]
    return d


ok = True


def pruefe(nr, text, bedingung, info=""):
    global ok
    print(f"{nr} {text}".ljust(56) + ("ok" if bedingung else f"FEHLER {info}"))
    ok = ok and bool(bedingung)


LAGER = als_admin("/api/stock/location/", {"name": f"{MARKE} Lager"})["name"]
LIEFERANT = als_admin("/api/company/", {"name": f"{MARKE} Lieferant", "is_supplier": True})["name"]

s, d = werkzeug("search_parts", {"suche": ""})
pruefe(1, "Zugang beim ersten Aufruf angelegt, Suche läuft", s == 200, f"HTTP {s} {str(d)[:200]}")

TEIL = f"{MARKE} Sensor"
s, d = werkzeug("create_part", {"name": TEIL, "anfangsbestand": 5, "lagerort": LAGER, "mindestbestand": 20})
neu = antwort(d)
pruefe(2, "Teil mit Anfangsbestand angelegt (als der Nutzer)",
       s == 200 and neu.get("angelegt") and neu.get("bestand") == 5, f"HTTP {s} {str(d)[:200]}")

s, d = werkzeug("search_parts", {"suche": TEIL, "nur_knapp": True})
treffer = antwort(d).get("treffer", []) if s == 200 else []
pruefe(3, "unter Mindestbestand gefunden, mit Link",
       len(treffer) == 1 and treffer[0].get("unter_mindestbestand") and "/web/part/" in treffer[0].get("link", ""),
       f"HTTP {s} {str(d)[:200]}")

s, d = werkzeug("book_stock", {"teil": TEIL, "menge": 50, "notiz": "Wareneingang (Nolani-Test)"})
pruefe(4, "Wareneingang gebucht: Bestand 55", s == 200 and float(antwort(d).get("bestand_jetzt") or 0) == 55,
       f"HTTP {s} {str(d)[:200]}")

s, d = werkzeug("book_stock", {"teil": TEIL, "menge": -100})
pruefe(5, "Abbuchung über den Bestand abgelehnt", s == 200 and antwort(d).get("gebucht") is False,
       f"HTTP {s} {str(d)[:200]}")

s, d = werkzeug("create_purchase_order", {"lieferant": LIEFERANT, "teil": TEIL, "menge": 30, "preis": 2.5})
po = antwort(d)
pruefe(6, "Bestellung als Entwurf beim Lieferanten",
       s == 200 and po.get("angelegt") and "/web/purchasing/purchase-order/" in po.get("link", ""),
       f"HTTP {s} {str(d)[:200]}")

s, d = werkzeug("create_purchase_order", {"lieferant": f"{MARKE} Unbekannt", "teil": TEIL, "menge": 1})
pruefe(7, "unbekannter Lieferant: Hinweis statt Bestellung",
       s == 200 and antwort(d).get("angelegt") is False and "nicht gefunden" in antwort(d).get("hinweis", ""),
       f"HTTP {s} {str(d)[:200]}")

# ── purchasing and warehouse — orders, suppliers, history, buildability, sales order ──
s, d = werkzeug("list_purchase_orders", {"lieferant": LIEFERANT})
liste = antwort(d) if s == 200 else {}
meine = [b for b in liste.get("bestellungen", []) if b.get("nummer") == po.get("nummer")]
pruefe(8, "list_purchase_orders: Entwurf beim Lieferanten mit Position 30",
       s == 200 and len(meine) == 1 and meine[0].get("positionen", [{}])[0].get("bestellt") == 30,
       f"HTTP {s} {str(d)[:300]}")
s, d = werkzeug("part_suppliers", {"teil": TEIL})
pruefe(9, "part_suppliers: der Lieferant steht am Teil", s == 200
       and any(l.get("lieferant") == LIEFERANT for l in antwort(d).get("lieferanten", [])), f"HTTP {s} {str(d)[:300]}")
s, d = werkzeug("stock_history", {"teil": TEIL})
pruefe(10, "stock_history: Anlage und Wareneingang sichtbar", s == 200 and antwort(d).get("anzahl", 0) >= 2
       and any((b.get("zugang") or 0) == 50 for b in antwort(d).get("bewegungen", [])), f"HTTP {s} {str(d)[:300]}")

# An assembly (as the admin: BOM editing needs rights the test user may lack) with 2 sensors each
GATEWAY = f"{MARKE} Gateway"
sensor_pk = antwort(werkzeug("search_parts", {"suche": TEIL})[1]).get("treffer", [{}])[0].get("id")
gw = als_admin("/api/part/", {"name": GATEWAY, "assembly": True, "salable": True, "component": False, "purchaseable": False})
als_admin("/api/bom/", {"part": gw["pk"], "sub_part": sensor_pk, "quantity": 2})
s, d = werkzeug("check_buildable", {"teil": GATEWAY, "menge": 10})
b = antwort(d) if s == 200 else {}
pruefe(11, "check_buildable: 10 Gateways aus 55 Sensoren baubar (max 27)",
       s == 200 and b.get("baubar") is True and b.get("maximal_baubar") == 27 and not b.get("fehlend"),
       f"HTTP {s} {str(d)[:300]}")
s, d = werkzeug("check_buildable", {"teil": GATEWAY, "menge": 30})
b = antwort(d) if s == 200 else {}
pruefe(12, "…30 nicht: 5 Sensoren fehlen", s == 200 and b.get("baubar") is False
       and b.get("fehlend", [{}])[0].get("fehlt") == 5, f"HTTP {s} {str(d)[:300]}")
s, d = werkzeug("check_buildable", {"teil": TEIL})
pruefe(13, "kein Baugruppe: Hinweis", s == 200 and antwort(d).get("baubar") is None
       and "Stückliste" in antwort(d).get("hinweis", ""), f"HTTP {s} {str(d)[:300]}")

KUNDE = als_admin("/api/company/", {"name": f"{MARKE} Kunde", "is_customer": True, "is_supplier": False})["name"]
s, d = werkzeug("create_sales_order", {"kunde": KUNDE, "referenz": "PO-4711",
                                       "positionen": [{"teil": GATEWAY, "menge": 3, "preis": 149}]})
so = antwort(d) if s == 200 else {}
pruefe(14, "create_sales_order: angelegt, Position nicht gedeckt (0 Gateways am Lager)",
       s == 200 and so.get("angelegt") and so.get("alles_gedeckt") is False
       and "/web/sales/sales-order/" in so.get("link", ""), f"HTTP {s} {str(d)[:300]}")
s, d = werkzeug("create_sales_order", {"kunde": KUNDE, "positionen": [{"teil": TEIL, "menge": 1}]})
pruefe(15, "nicht verkäufliches Teil: Hinweis statt Auftrag", s == 200 and antwort(d).get("angelegt") is False
       and "verkäuflich" in antwort(d).get("hinweis", ""), f"HTTP {s} {str(d)[:300]}")

print("\nINVENTREE-CLARA-TEST " + ("GRÜN" if ok else "ROT"))
sys.exit(0 if ok else 1)
