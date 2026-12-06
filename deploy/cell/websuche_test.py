#!/usr/bin/env python3
"""Web search through the brain, from a cell (layer 3) — through the ClaraOS API, like the
frontend.

    ZELLE_TEST_PW=… python3 websuche_test.py <domain> <user>

Only with a brain (CLARAOS_BRAIN_TOKEN): the assistant must answer a question that needs
the web (today's news headline of a named site) with a source URL — and must NOT say the
web search is unavailable. Without a brain the test is skipped. Costs a few cents.
"""
import json
import os
import re
import sys
import urllib.request

from zelle_client import Zelle

DOM, USER = sys.argv[1], sys.argv[2]
if not os.environ.get("CLARAOS_BRAIN_TOKEN"):
    print("übersprungen — kein Gehirn angebunden (CLARAOS_BRAIN_TOKEN)")
    sys.exit(0)
z = Zelle(DOM)
z.anmelden(USER, os.environ["ZELLE_TEST_PW"])


def frage(text: str) -> str:
    body = {"model": "clara/everyday", "stream": True,
            "messages": [{"role": "user", "content": text}], "meta": {"app_id": "planner"}}
    r = urllib.request.Request(z.shell + "/api/claraos/chat/v2/completions",
                               data=json.dumps(body).encode(), method="POST",
                               headers={"Content-Type": "application/json", "Accept": "text/event-stream"})
    out = []
    with z.op.open(r, timeout=240) as resp:
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:") or line == "data: [DONE]":
                continue
            try:
                d = json.loads(line[5:].strip())
            except ValueError:
                continue
            if d.get("error"):
                raise AssertionError(f"Stream-Fehler: {d.get('error')} {d.get('detail', '')[:200]}")
            for ch in d.get("choices", []):
                out.append((ch.get("delta") or {}).get("content") or "")
    return "".join(out).strip()


a = frage("Suche im Web: Welche Schlagzeile steht gerade ganz oben auf heise.de? "
          "Nenne die Schlagzeile und die Quelle als URL. Wenn du nicht suchen kannst, sag genau das.")
unten = a.lower()
nicht = any(s in unten for s in ("nicht verfügbar", "nicht suchen", "keine websuche", "kann nicht im web",
                                 "not available", "cannot search"))
quelle = bool(re.search(r"https?://\S*heise\.de", a))
print(f"1 Antwort ({len(a)} Zeichen): {a[:160]!r}")
print("2 sagt NICHT „Websuche nicht verfügbar“".ljust(48) + ("ok" if not nicht else "FEHLER"))
print("3 nennt eine heise.de-Quelle".ljust(48) + ("ok" if quelle else "FEHLER"))
ok = (not nicht) and quelle
print("\nWEBSUCHE-TEST " + ("GRÜN" if ok else "ROT"))
sys.exit(0 if ok else 1)
