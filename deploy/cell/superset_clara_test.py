"""Clara's Superset tools in a cell, through the real tool gateway — as the brain calls them.

    docker compose exec -T claraos-api python3 - zelle-test < superset_clara_test.py

Runs inside the API container (service token + `X-Claraos-User`). The account must have
signed in to Superset once (superset_test.py) — the first tool call then creates the
user's own Superset access (zellen_zugaenge._superset: password set by the cell's local
admin). Read-only: nothing is created in Superset. Prints no passwords or tokens.
"""
import json
import os
import sys
import urllib.error
import urllib.request

USER = sys.argv[1] if len(sys.argv) > 1 else "zelle-test"
API = "http://localhost:8090/api/claraos/tools/call/superset"
H = {"Content-Type": "application/json", "X-ClaraOS-Service-Token": os.environ["CLARAOS_SERVICE_TOKEN"],
     "X-Claraos-User": USER}


def werkzeug(name, args):
    r = urllib.request.Request(f"{API}/{name}", data=json.dumps(args).encode(), headers=H, method="POST")
    try:
        with urllib.request.urlopen(r, timeout=180) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()[:300]


def antwort(d):
    if isinstance(d, dict) and isinstance(d.get("result"), dict):
        return d["result"]
    return d


ok = True


def pruefe(nr, text, bedingung, info=""):
    global ok
    print(f"{nr} {text}".ljust(56) + ("ok" if bedingung else f"FEHLER {str(info)[:300]}"))
    ok = ok and bool(bedingung)


s, d = werkzeug("list_dashboards", {})
ds = antwort(d) if s == 200 else {}
pruefe(1, "Zugang beim ersten Aufruf angelegt, Dashboards gelistet", s == 200 and "dashboards" in ds,
       f"HTTP {s} {str(d)[:300]}")

s, d = werkzeug("list_datasets", {})
dat = antwort(d) if s == 200 else {}
pruefe(2, "list_datasets: Datenbanken und Tabellen", s == 200 and "datenbanken" in dat and "datasets" in dat,
       f"HTTP {s} {str(d)[:300]}")

if dat.get("datasets"):
    # a PHYSICAL table (virtual datasets are SQL views and have no table of that name)
    sp, erstes = {}, None
    for kandidat in dat["datasets"][:10]:
        s, d = werkzeug("list_datasets", {"dataset": str(kandidat["id"])})
        if s == 200 and antwort(d).get("spalten") and not antwort(d).get("sql_view"):
            sp, erstes = antwort(d), kandidat
            break
    pruefe(3, f"Spalten von „{(erstes or {}).get('tabelle')}“", bool(sp.get("spalten")), f"HTTP {s} {str(d)[:300]}")
    tabelle = f"{sp.get('schema')}.{sp.get('dataset')}" if sp.get("schema") else sp.get("dataset")
    s, d = werkzeug("run_sql", {"datenbank_id": sp.get("datenbank_id") or (erstes or {}).get("datenbank_id"),
                                "sql": f'SELECT COUNT(*) AS n FROM {tabelle}', "zeilen": 5})
    r = antwort(d) if s == 200 else {}
    pruefe(4, "run_sql: COUNT(*) als der Nutzer (SQL Lab)", s == 200 and r.get("anzahl") == 1 and r.get("spalten") == ["n"],
           f"HTTP {s} {str(d)[:300]}")
else:
    print("3/4 Spalten + run_sql".ljust(56) + "übersprungen — keine Datasets (seed_business.sh lädt Beispiele)")

s, d = werkzeug("run_sql", {"datenbank_id": 1, "sql": "DELETE FROM irgendwas"})
pruefe(5, "run_sql lehnt Änderungen ab (422)", s == 200 and isinstance(d, dict) and d.get("ok") is False
       and d.get("status") == 422, f"HTTP {s} {str(d)[:300]}")

if ds.get("dashboards"):
    db = ds["dashboards"][0]
    s, d = werkzeug("dashboard_charts", {"dashboard": str(db["id"])})
    ch = antwort(d) if s == 200 else {}
    pruefe(6, f"dashboard_charts von „{db.get('titel')}“", s == 200 and "charts" in ch, f"HTTP {s} {str(d)[:300]}")
    if ch.get("charts"):
        s, d = werkzeug("chart_data", {"chart": ch["charts"][0]["id"], "zeilen": 5})
        cd = antwort(d) if s == 200 else {}
        pruefe(7, "chart_data liefert Zeilen oder einen Hinweis", s == 200 and ("zeilen" in cd), f"HTTP {s} {str(d)[:300]}")
else:
    print("6/7 Charts".ljust(56) + "übersprungen — keine Dashboards sichtbar")

print("\nSUPERSET-CLARA-TEST " + ("GRÜN" if ok else "ROT"))
sys.exit(0 if ok else 1)
