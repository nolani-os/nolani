"""Removes the Open WebUI accounts of the throwaway test user — runs inside the API
container (admin key from its environment), called by run_tests.sh after every run:

    docker compose exec -T claraos-api python3 - < owui_konto_weg.py

Why: every run creates `zelle-test+<time>@invalid.example`; the accounts stayed, and after
30 of them the real users fell off the first page of Open WebUI's user list — chat_v2
then found no account for them and every chat answered 503. Prints no secrets.
"""
import os
import sys

import httpx

URL = os.environ.get("OPENWEBUI_URL", "http://open-webui:8080").rstrip("/")
H = {"Authorization": "Bearer " + os.environ["OPENWEBUI_API_KEY"]}
MUSTER = sys.argv[1] if len(sys.argv) > 1 else "zelle-test"

konten, seite = [], 1
while True:
    r = httpx.get(f"{URL}/api/v1/users/", headers=H, params={"page": seite}, timeout=15)
    r.raise_for_status()
    d = r.json()
    teil = d.get("users", d) if isinstance(d, dict) else d
    if not teil:
        break
    konten += teil
    seite += 1
    if seite > 50:
        break
weg = 0
for k in konten:
    mail = (k.get("email") or "").lower()
    if mail.startswith(MUSTER + "+") and mail.endswith("@invalid.example") and k.get("role") != "admin":
        r = httpx.delete(f"{URL}/api/v1/users/{k['id']}", headers=H, timeout=15)
        weg += int(r.status_code == 200)
print(f"OWUI_TEST_GELOESCHT {weg} (Konten gesamt vorher {len(konten)})")
