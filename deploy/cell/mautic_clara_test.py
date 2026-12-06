"""Clara's Mautic tools in a cell, through the real tool gateway — as the brain calls them.

    docker compose exec -T claraos-api python3 - zelle-test < mautic_clara_test.py

Runs inside the API container (service token + `X-Claraos-User`, the trust path of an
external brain). The account must have signed in to Mautic once (mautic_test.py) — the
first tool call then creates the user's own Mautic access (zellen_zugaenge). Nothing is
sent: emails stay drafts, the campaign stays unpublished. Everything starts with
"Nolani-Test"; mautic_konto_weg.php removes it. Prints no passwords.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

USER = sys.argv[1] if len(sys.argv) > 1 else "zelle-test"
API = "http://localhost:8090/api/claraos/tools/call/mautic"
H = {"Content-Type": "application/json", "X-ClaraOS-Service-Token": os.environ["CLARAOS_SERVICE_TOKEN"],
     "X-Claraos-User": USER}
T = int(time.time())
MARKE = f"Nolani-Test {T}"
MAIL = f"nolani-test-{T}@invalid.example"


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
    print(f"{nr} {text}".ljust(56) + ("ok" if bedingung else f"FEHLER {info}"))
    ok = ok and bool(bedingung)


s, d = werkzeug("search_mautic_contacts", {"suche": ""})
pruefe(1, "Zugang beim ersten Aufruf angelegt, Suche läuft", s == 200, f"HTTP {s} {str(d)[:200]}")

s, d = werkzeug("create_mautic_contact", {"email": MAIL, "vorname": "Anna", "nachname": MARKE,
                                          "firma": f"{MARKE} GmbH"})
pruefe(2, "Kontakt angelegt (als der Nutzer)", s == 200 and antwort(d).get("angelegt"), f"HTTP {s} {str(d)[:200]}")

s, d = werkzeug("create_mautic_contact", {"email": MAIL})
pruefe(3, "zweites Mal: vorhandener Kontakt, kein Duplikat",
       s == 200 and antwort(d).get("vorhanden") is True, f"HTTP {s} {str(d)[:200]}")

s, d = werkzeug("create_segment", {"name": MARKE, "kontakte": [MAIL, f"fehlt-{T}@invalid.example"]})
seg = antwort(d)
pruefe(4, "Segment mit dem Kontakt, fehlende Adresse genannt",
       s == 200 and seg.get("mitglieder") == 1 and len(seg.get("nicht_gefunden", [])) == 1,
       f"HTTP {s} {str(d)[:200]}")

for nr, name in ((5, "Willkommen"), (6, "Nachfassen")):
    s, d = werkzeug("draft_segment_email", {"name": f"{MARKE} {name}", "betreff": f"{name} (Test)",
                                            "text": "Hallo,\n\ndas ist ein Test.", "segment": MARKE})
    pruefe(nr, f"E-Mail „{name}“ als Entwurf", s == 200 and antwort(d).get("angelegt")
           and "Entwurf" in antwort(d).get("status", ""), f"HTTP {s} {str(d)[:200]}")

s, d = werkzeug("create_campaign", {"name": MARKE, "segment": MARKE, "tage_dazwischen": 3,
                                    "emails": [f"{MARKE} Willkommen", f"{MARKE} Nachfassen"]})
k = antwort(d)
pruefe(7, "Kampagne mit zwei Schritten, unveröffentlicht",
       s == 200 and k.get("angelegt") and k.get("schritte") == 2 and "nicht veröffentlicht" in k.get("status", ""),
       f"HTTP {s} {str(d)[:200]}")

# ── what marketing looks at — activity, segments, email stats, campaigns, notes ──
s, d = werkzeug("contact_activity", {"kontakt": MAIL})
a = antwort(d) if s == 200 else {}
pruefe(8, "contact_activity: Kontakt mit Zeitachse", s == 200 and a.get("email") == MAIL and "ereignisse" in a,
       f"HTTP {s} {str(d)[:300]}")
s, d = werkzeug("segment_members", {"segment": MARKE})
m = antwort(d) if s == 200 else {}
pruefe(9, "segment_members: 1 Mitglied, unser Kontakt", s == 200 and m.get("gesamt") == 1
       and m.get("mitglieder", [{}])[0].get("email") == MAIL, f"HTTP {s} {str(d)[:300]}")
s, d = werkzeug("email_stats", {"email": f"{MARKE} Willkommen"})
e = antwort(d) if s == 200 else {}
pruefe(10, "email_stats: Entwurf, 0 gesendet", s == 200 and e.get("anzahl") == 1
       and e["emails"][0].get("gesendet") == 0 and e["emails"][0].get("veroeffentlicht") is False, f"HTTP {s} {str(d)[:300]}")
s, d = werkzeug("list_campaigns", {})
ks = [c for c in antwort(d).get("kampagnen", []) if c.get("name") == MARKE] if s == 200 else []
pruefe(11, "list_campaigns: unsere Kampagne, unveröffentlicht, 2 Schritte", len(ks) == 1
       and ks[0].get("veroeffentlicht") is False and ks[0].get("schritte") == 2, f"HTTP {s} {str(d)[:300]}")
s, d = werkzeug("form_submissions", {})
pruefe(12, "form_submissions antwortet", s == 200 and "einsendungen" in antwort(d), f"HTTP {s} {str(d)[:300]}")
s, d = werkzeug("add_contact_note", {"kontakt": MAIL, "text": "Angerufen, will die Broschüre (Nolani-Test).", "art": "call"})
pruefe(13, "add_contact_note: Notiz am Kontakt", s == 200 and antwort(d).get("angelegt"), f"HTTP {s} {str(d)[:300]}")
s, d = werkzeug("add_to_campaign", {"kontakt": MAIL, "kampagne": MARKE})
pruefe(14, "add_to_campaign: aufgenommen, Hinweis unveröffentlicht", s == 200 and antwort(d).get("aufgenommen")
       and "nicht veröffentlicht" in (antwort(d).get("hinweis") or ""), f"HTTP {s} {str(d)[:300]}")
s, d = werkzeug("create_segment", {"name": f"{MARKE} B"})
pruefe(15, "zweites Segment (leer)", s == 200 and antwort(d).get("mitglieder") == 0, f"HTTP {s} {str(d)[:300]}")
s, d = werkzeug("add_to_segment", {"kontakt": MAIL, "segment": f"{MARKE} B"})
pruefe(16, "add_to_segment: aufgenommen", s == 200 and antwort(d).get("aufgenommen"), f"HTTP {s} {str(d)[:300]}")
s, d = werkzeug("segment_members", {"segment": f"{MARKE} B", "anzahl": 0})
pruefe(17, "…zählt jetzt 1", s == 200 and antwort(d).get("gesamt") == 1, f"HTTP {s} {str(d)[:300]}")
s, d = werkzeug("add_to_segment", {"kontakt": f"niemand-{T}@invalid.example", "segment": MARKE})
pruefe(18, "unbekannter Kontakt: Hinweis", s == 200 and antwort(d).get("aufgenommen") is False, f"HTTP {s} {str(d)[:300]}")

print("\nMAUTIC-CLARA-TEST " + ("GRÜN" if ok else "ROT"))
sys.exit(0 if ok else 1)
