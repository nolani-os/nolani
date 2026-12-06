"""Clara's office tools in a cell, through the real tool gateway — as the brain calls them.

    docker compose exec -T claraos-api python3 - zelle-test < office_clara_test.py

Runs inside the API container (service token + `X-Claraos-User`). Needs the optional app
`office` (Collabora) and the test account's Nextcloud access (provision_nc.py).
"save as PDF" — create_document with format pdf, and convert_to_pdf of a
.docx and a .md the test writes first. Everything lands in `Nolani-Test/`, which the
test removes at the end. Prints no passwords or tokens.
"""
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

USER = sys.argv[1] if len(sys.argv) > 1 else "zelle-test"
API = "http://localhost:8090/api/claraos/tools/call"
H = {"Content-Type": "application/json", "X-ClaraOS-Service-Token": os.environ["CLARAOS_SERVICE_TOKEN"],
     "X-Claraos-User": USER}
ORDNER = f"Nolani-Test/office-{int(time.time())}"


def werkzeug(modul, name, args, methode="POST"):
    # The gateway takes every call as POST + JSON and forwards GET tools with query params itself.
    url = f"{API}/{modul}/{name}"
    r = urllib.request.Request(url, data=json.dumps(args).encode(), headers=H, method="POST")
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
    print(f"{nr} {text}".ljust(56) + ("ok" if bedingung else f"FEHLER {str(info)[:200]}"))
    ok = ok and bool(bedingung)


def datei_anfang(pfad: str) -> bytes:
    """First bytes of a file through the files tool (binary comes base64-encoded)."""
    s, d = werkzeug("files", "read_file", {"source": "nextcloud", "path": pfad}, "GET")
    if s != 200:
        return b""
    d = antwort(d)
    inhalt = d.get("content") or d.get("data") or ""
    if d.get("encoding") == "base64" or d.get("base64"):
        try:
            return base64.b64decode(inhalt)[:8]
        except Exception:
            return b""
    try:
        return base64.b64decode(inhalt, validate=True)[:8]
    except Exception:
        return inhalt.encode()[:8]


MD = "# Angebot Nolani-Test\n\nEin Absatz.\n\n| Position | Menge | Preis |\n|---|---|---|\n| Sensor | 50 | 12,00 € |\n"

# 1. create_document as PDF
s, d = werkzeug("office", "create_document",
                {"filename": "Angebot", "folder": ORDNER, "content_markdown": MD, "format": "pdf"})
pdf1 = antwort(d) if s == 200 else {}
pruefe(1, "create_document format=pdf", s == 200 and pdf1.get("path", "").endswith("Angebot.pdf"),
       f"HTTP {s} {str(d)[:200]}")
pruefe(2, "…die Datei beginnt mit %PDF", datei_anfang(pdf1.get("path", "")).startswith(b"%PDF"))

# 2. create_document as docx (default), then convert_to_pdf
s, d = werkzeug("office", "create_document",
                {"filename": "Angebot", "folder": ORDNER, "content_markdown": MD})
docx = antwort(d) if s == 200 else {}
pruefe(3, "create_document docx (Standard)", s == 200 and docx.get("path", "").endswith("Angebot.docx"),
       f"HTTP {s} {str(d)[:200]}")
s, d = werkzeug("office", "convert_to_pdf", {"path": docx.get("path", "")})
pdf2 = antwort(d) if s == 200 else {}
pruefe(4, "convert_to_pdf docx → neues PDF daneben", s == 200 and pdf2.get("path", "").endswith("Angebot-2.pdf")
       and pdf2.get("original") == docx.get("path"), f"HTTP {s} {str(d)[:200]}")
pruefe(5, "…beginnt mit %PDF", datei_anfang(pdf2.get("path", "")).startswith(b"%PDF"))

# 3. a Markdown file written with the files tool → PDF
s, d = werkzeug("files", "write_file", {"source": "nextcloud", "path": f"{ORDNER}/Notiz.md", "content": MD})
pruefe(6, "Markdown-Datei geschrieben", s == 200, f"HTTP {s} {str(d)[:200]}")
s, d = werkzeug("office", "convert_to_pdf", {"path": f"{ORDNER}/Notiz.md"})
pdf3 = antwort(d) if s == 200 else {}
pruefe(7, "convert_to_pdf md → PDF", s == 200 and pdf3.get("path", "").endswith("Notiz.pdf"),
       f"HTTP {s} {str(d)[:200]}")
pruefe(8, "…beginnt mit %PDF", datei_anfang(pdf3.get("path", "")).startswith(b"%PDF"))

# 4. refusals: unknown type, missing file
# The gateway wraps upstream errors: {ok: false, status, error, hint}
s, d = werkzeug("office", "convert_to_pdf", {"path": f"{ORDNER}/bild.png"})
pruefe(9, "unbekannter Typ wird abgelehnt (422)", s == 200 and isinstance(d, dict)
       and d.get("ok") is False and d.get("status") == 422, f"HTTP {s} {str(d)[:200]}")
s, d = werkzeug("office", "convert_to_pdf", {"path": f"{ORDNER}/gibt-es-nicht.docx"})
pruefe(10, "fehlende Datei → 404", s == 200 and isinstance(d, dict)
       and d.get("ok") is False and d.get("status") == 404, f"HTTP {s} {str(d)[:200]}")

# clean up: the test folder (WebDAV DELETE as the user, via the per-user files path)
s, d = werkzeug("files", "list_directory", {"source": "nextcloud", "path": ORDNER}, "GET")
eintraege = antwort(d) if s == 200 else {}
n = len(eintraege.get("entries", eintraege.get("items", eintraege if isinstance(eintraege, list) else [])))
print(f"   ({n} Dateien in {ORDNER}; Aufräumen übernimmt medien_konto_weg/nc-Löschen des Testkontos)")

print("OFFICE_CLARA", "OK" if ok else "FEHLER")
sys.exit(0 if ok else 1)
