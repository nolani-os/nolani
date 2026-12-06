"""Clara's OrangeHRM tools in a cell, through the real tool gateway — as the brain calls them.

    docker compose exec -T claraos-api python3 - zelle-test < orangehrm_clara_test.py

Runs inside the API container (service token + `X-Claraos-User`). The account must have
signed in to OrangeHRM once (orangehrm_test.py: that creates employee + ESS user) — the
first tool call then creates the user's own access (zellen_zugaenge._orangehrm: the cell's
Admin sets a password on the ESS account). orangehrm_konto_weg.sh removes employee, user,
attendance and leave of the test account. Prints no passwords.
"""
import json
import os
import sys
import urllib.error
import urllib.request

USER = sys.argv[1] if len(sys.argv) > 1 else "zelle-test"
API = "http://localhost:8090/api/claraos/tools/call/orangehrm"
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


s, d = werkzeug("my_leave_balance", {})
pruefe(1, "Zugang beim ersten Aufruf angelegt, Saldo antwortet", s == 200 and "salden" in antwort(d),
       f"HTTP {s} {str(d)[:300]}")

s, d = werkzeug("search_employees", {"suche": ""})
v = antwort(d) if s == 200 else {}
pruefe(2, "search_employees: Verzeichnis mit Einträgen", s == 200 and v.get("anzahl", 0) >= 1, f"HTTP {s} {str(d)[:300]}")

s, d = werkzeug("attendance_status", {})
pruefe(3, "attendance_status antwortet", s == 200 and antwort(d).get("status") in ("eingestempelt", "ausgestempelt"),
       f"HTTP {s} {str(d)[:300]}")
if antwort(d).get("status") == "eingestempelt":
    werkzeug("punch", {"aktion": "aus"})   # leftover from an earlier run

s, d = werkzeug("punch", {"aktion": "ein", "notiz": "Nolani-Test"})
pruefe(4, "punch ein", s == 200 and antwort(d).get("gestempelt"), f"HTTP {s} {str(d)[:300]}")
s, d = werkzeug("attendance_status", {})
pruefe(5, "…Status eingestempelt", s == 200 and antwort(d).get("status") == "eingestempelt", f"HTTP {s} {str(d)[:300]}")
s, d = werkzeug("punch", {"aktion": "ein"})
pruefe(6, "zweites Einstempeln: Hinweis statt Fehler", s == 200 and antwort(d).get("gestempelt") is False,
       f"HTTP {s} {str(d)[:300]}")
s, d = werkzeug("punch", {"aktion": "aus"})
pruefe(7, "punch aus", s == 200 and antwort(d).get("gestempelt"), f"HTTP {s} {str(d)[:300]}")

s, d = werkzeug("who_is_out", {})
pruefe(8, "who_is_out antwortet", s == 200 and "abwesend" in antwort(d), f"HTTP {s} {str(d)[:300]}")

s, d = werkzeug("my_leave_requests", {})
pruefe(9, "my_leave_requests antwortet", s == 200 and "antraege" in antwort(d), f"HTTP {s} {str(d)[:300]}")

import datetime as dt
tag = dt.date.today() + dt.timedelta(days=(7 - dt.date.today().weekday()) % 7 + 7)   # a Monday next week+
s, d = werkzeug("request_leave", {"von": tag.isoformat(), "kommentar": "Nolani-Test"})
a = antwort(d) if s == 200 else {}
if a.get("beantragt"):
    pruefe(10, "request_leave: Antrag beantragt", a.get("id") is not None, f"{str(d)[:300]}")
    s, d = werkzeug("my_leave_requests", {})
    pruefe(11, "…erscheint in my_leave_requests", s == 200
           and any(x.get("von") == tag.isoformat() for x in antwort(d).get("antraege", [])), f"HTTP {s} {str(d)[:300]}")
else:
    # a fresh ESS account has no entitlements: the tool must say so, not fail
    pruefe(10, "request_leave ohne Anspruch: Hinweis statt Fehler", s == 200 and a.get("beantragt") is False
           and a.get("hinweis"), f"HTTP {s} {str(d)[:300]}")

print("\nORANGEHRM-CLARA-TEST " + ("GRÜN" if ok else "ROT"))
sys.exit(0 if ok else 1)
