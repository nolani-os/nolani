"""Per-user app access in a cell, created on demand.

At home every user connects their own app accounts in ClaraOS (the encrypted
credentials store), and Clara's tools use that user's own token
(routers/clara_tools.py, `per_user`). In a cell people only sign in through ClaraOS
(OIDC) and have no app passwords or keys. So when Clara needs app X for user U and
no stored access exists, the cell creates one itself through X's admin interface and
stores it exactly like a user-connected account. From then on the normal per-user
path applies — the tool sees only what U may see in X.

Rules:
  * only for accounts that already exist in the app (the user opened it once via
    the tile) — creating app accounts here would collide with the app's own OIDC
    sign-up;
  * never for administrators of the app;
  * the stored value is the app's own per-user token, never an admin credential.
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets

import httpx

from betriebsprofil import ASSISTANT_NAME, IS_CELL
from tlsverify import TLS_VERIFY  # central switch: CLARAOS_TLS_VERIFY / CLARAOS_TLS_CA

logger = logging.getLogger(__name__)


class ZugangFehlt(Exception):
    """The app account does not exist yet — the message tells the user what to do."""


# ── Paperless ─────────────────────────────────────────────────────────────────
PAPERLESS_URL = os.environ.get("PAPERLESS_INTERNAL_URL", "http://paperless:8000").rstrip("/")


async def _paperless(username: str) -> dict:
    """A Paperless API token for `username`.

    Paperless has no admin endpoint to issue a token for someone else. The user signs
    in only via OIDC and has no usable password, so: the admin sets a random password
    for that (non-admin) account, the token is obtained once with it, and the password
    is forgotten. Interactive login stays OIDC-only (PAPERLESS_DISABLE_REGULAR_LOGIN)."""
    admin_pw = os.environ.get("PAPERLESS_ADMIN_PASSWORD", "")
    if not admin_pw:
        raise ZugangFehlt(f"Paperless ist in dieser Zelle nicht für {ASSISTANT_NAME} eingerichtet.")
    admin = ("admin", admin_pw)
    async with httpx.AsyncClient(base_url=PAPERLESS_URL, timeout=30) as c:
        r = await c.get("/api/users/", params={"username__iexact": username}, auth=admin)
        r.raise_for_status()
        treffer = [u for u in r.json().get("results", []) if u.get("username") == username]
        if not treffer:
            raise ZugangFehlt(f"Öffne Paperless einmal über die Kachel — danach kann {ASSISTANT_NAME} "
                              "auf deine Dokumente zugreifen.")
        u = treffer[0]
        if u.get("is_superuser") or u.get("is_staff"):
            raise ZugangFehlt(f"Für Paperless-Administratoren legt {ASSISTANT_NAME} keinen Zugang an.")
        pw = secrets.token_urlsafe(32)
        r = await c.patch(f"/api/users/{u['id']}/", json={"password": pw}, auth=admin)
        r.raise_for_status()
        r = await c.post("/api/token/", data={"username": username, "password": pw})
        r.raise_for_status()
        token = r.json().get("token")
    if not token:
        raise RuntimeError("Paperless hat keinen Schlüssel ausgegeben")
    return {"api_token": token}


# ── Mastodon ──────────────────────────────────────────────────────────────────

async def _ueber_ctl(app: str, name: str, username: str) -> str:
    """A per-user key from the browser controller (deploy/cell/browser/ctl.py /zugang) —
    for apps without an admin API to issue one (Mastodon: rails, Immich: its database)."""
    from services import zellen_browser
    if not zellen_browser.CTL_URL:
        raise ZugangFehlt(f"{name} ist in dieser Zelle nicht für {ASSISTANT_NAME} eingerichtet.")
    async with httpx.AsyncClient(timeout=260) as c:          # Mastodon boots rails: ~1 min
        r = await c.post(f"{zellen_browser.CTL_URL}/zugang", json={"user": username, "app": app},
                         headers={"X-Browser-Ctl-Token": zellen_browser.CTL_TOKEN})
    d = r.json() if r.content else {}
    if r.status_code == 200 and d.get("token"):
        return d["token"]
    grund = d.get("reason")
    if grund == "KEIN_KONTO":
        raise ZugangFehlt(f"Öffne {name} einmal über die Kachel und melde dich an — danach "
                          f"kann {ASSISTANT_NAME} dort für dich lesen.")
    if grund == "PRIVILEGIERT":
        raise ZugangFehlt(f"Für {name}-Konten mit Admin- oder Moderationsrechten legt {ASSISTANT_NAME} "
                          f"keinen Zugang an.")
    if grund == "no_app":
        raise ZugangFehlt(f"In dieser Zelle läuft kein {name}.")
    raise RuntimeError(f"{name}-Zugang: HTTP {r.status_code}")


async def _mastodon(username: str) -> dict:
    """Mastodon: read + post (posting waits for the user's approval, `freigabe`)."""
    return {"access_token": await _ueber_ctl("mastodon", "Mastodon", username)}


async def _immich(username: str) -> dict:
    """Immich: read-only key (photos, albums, people) — no upload, delete or share."""
    return {"api_key": await _ueber_ctl("immich", "Immich", username)}


# ── Odoo ──────────────────────────────────────────────────────────────────────
# At home the Odoo address is the one the adapters use (ODOO_URL); a cell names its own.
ODOO_URL = (os.environ.get("ODOO_INTERNAL_URL") or (not IS_CELL and os.environ.get("ODOO_URL"))
            or "http://odoo:8069").rstrip("/")
ODOO_DB = os.environ.get("ODOO_DB", "odoo")


def _odoo_aussteller() -> tuple[str, str]:
    """Login that may issue assistant keys. A cell uses its Odoo admin. At home the API has
    no Odoo admin login: its service account is an ordinary user in the group
    `claraos_zugang.group_schluesselausgabe`, which may issue keys and nothing else."""
    admin_pw = os.environ.get("ODOO_ADMIN_PASSWORD", "")
    if admin_pw:
        return "admin", admin_pw
    if not IS_CELL:
        return os.environ.get("ODOO_USER", ""), os.environ.get("ODOO_PASSWORD", "")
    return "", ""


class OdooFehler(RuntimeError):
    """An error Odoo reported: `name` is the exception class (e.g.
    odoo.exceptions.AccessError) — classify by it, the message is translated."""

    def __init__(self, name: str, message: str):
        super().__init__(f"Odoo: {message}"[:300])
        self.name = name
        self.message = message


async def odoo_rpc(service: str, method: str, *args):
    """One JSON-RPC call to Odoo (`/jsonrpc`). Raises PermissionError on a rejected
    login, OdooFehler on any other Odoo error (message without the traceback)."""
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post(f"{ODOO_URL}/jsonrpc", json={
            "jsonrpc": "2.0", "method": "call", "id": 1,
            "params": {"service": service, "method": method, "args": list(args)}})
    r.raise_for_status()
    d = r.json()
    if "error" in d:
        data = d["error"].get("data") or {}
        name = data.get("name", "")
        if "AccessDenied" in name:
            raise PermissionError("Odoo lehnt die Anmeldung ab")
        raise OdooFehler(name, str(data.get("message") or d["error"].get("message") or ""))
    return d.get("result")


async def _email(username: str) -> str:
    """The cell account's email address — Odoo accounts created through the cell's
    login use it as their login."""
    from routers.teams_admin import AUTHENTIK_URL, _ak_headers
    async with httpx.AsyncClient(verify=TLS_VERIFY, timeout=15) as c:
        r = await c.get(f"{AUTHENTIK_URL}/api/v3/core/users/", headers=_ak_headers(),
                        params={"username": username})
    r.raise_for_status()
    treffer = [u for u in r.json().get("results", []) if u.get("username") == username]
    mail = (treffer[0].get("email") or "").strip() if treffer else ""
    if not mail:
        raise ZugangFehlt(f"Dein Konto hat keine E-Mail-Adresse — ohne sie findet {ASSISTANT_NAME} "
                          "dein Odoo-Konto nicht.")
    return mail


async def _odoo(username: str) -> dict:
    """Odoo: the user's own account, with exactly the rights it has in Odoo.

    Odoo issues API keys only to the signed-in user themselves (behind an identity
    check), and the user signs in via OIDC without a password. The cell's Odoo module
    claraos_zugang lets the admin issue an API key for that (internal, non-admin) account;
    the cell stores `uid:key` as the user's access. JSON-RPC calls with it run as that
    user: record rules and access rights apply as in the UI. (Until 05.11. the admin set a
    random password — that ended the user's open Odoo sessions.)"""
    admin_login, admin_pw = _odoo_aussteller()
    if not (admin_login and admin_pw):
        raise ZugangFehlt(f"Odoo ist hier nicht für {ASSISTANT_NAME} eingerichtet.")
    mail = await _email(username)
    admin_uid = await odoo_rpc("common", "authenticate", ODOO_DB, admin_login, admin_pw, {})
    if not admin_uid:
        raise RuntimeError("Odoo: Verwaltungszugang abgelehnt")

    async def als_admin(model, method, *args, **kw):
        return await odoo_rpc("object", "execute_kw", ODOO_DB, admin_uid, admin_pw,
                              model, method, list(args), kw)

    konten = await als_admin("res.users", "search_read", [["login", "=ilike", mail]],
                             fields=["id", "share", "groups_id"], limit=2)
    if not konten:
        raise ZugangFehlt(f"Öffne Odoo einmal über die Kachel und melde dich an — danach kann "
                          f"{ASSISTANT_NAME} dort für dich arbeiten.")
    konto = konten[0]
    if konto.get("share"):
        raise ZugangFehlt("Dein Odoo-Konto ist ein Portal-Konto ohne Zugriff auf die Firmendaten.")
    kein_admin = f"Für Odoo-Administratoren legt {ASSISTANT_NAME} keinen Zugang an."
    try:
        gruppen = await als_admin("ir.model.data", "search_read",
                                  [["model", "=", "res.groups"], ["module", "=", "base"],
                                   ["name", "in", ["group_system", "group_erp_manager"]]],
                                  fields=["res_id"])
    except OdooFehler as e:
        # The home issuer is no admin and may not read ir.model.data — the module below
        # refuses administrators itself, so the rule holds either way.
        if "AccessError" not in e.name:
            raise
        gruppen = []
    if {g["res_id"] for g in gruppen} & set(konto.get("groups_id") or []):
        raise ZugangFehlt(kein_admin)
    # An API key of the user's own account, issued by the admin through the cell's module
    # claraos_zugang (deploy/cell/odoo). Not a new password: the password is part of Odoo's
    # session token, and changing it ended the user's open Odoo sessions.
    try:
        schluessel = await als_admin("res.users", "claraos_assistent_schluessel", konto["id"], ASSISTANT_NAME)
    except OdooFehler as e:
        if "claraos_assistent_schluessel" in e.message or "AttributeError" in e.name:
            raise ZugangFehlt(f"Odoo ist hier noch nicht für {ASSISTANT_NAME} vorbereitet "
                              "(Modul claraos_zugang fehlt).") from e
        if "No assistant keys for administrators" in e.message:
            raise ZugangFehlt(kein_admin) from e
        raise
    return {"zugang": f"{konto['id']}:{schluessel}"}


# ── InvenTree ─────────────────────────────────────────────────────────────────
INVENTREE_URL = os.environ.get("INVENTREE_INTERNAL_URL", "http://inventree-server:8000").rstrip("/")


async def _inventree(username: str) -> dict:
    """InvenTree: an API token of the user's own account (roles of their group apply).

    A superuser may issue a token for another user (POST /api/user/tokens/ with `user`),
    so the cell's admin login does exactly that for the (non-staff) account, named after
    the assistant; earlier tokens of that name are revoked. Only the token is stored.
    (Until 05.11. the admin set a random password and the account fetched its own token —
    Django then ended the user's open InvenTree sessions.)"""
    admin_pw = os.environ.get("INVENTREE_ADMIN_PASSWORD", "")
    if not admin_pw:
        raise ZugangFehlt(f"InvenTree ist in dieser Zelle nicht für {ASSISTANT_NAME} eingerichtet.")
    admin = httpx.BasicAuth(os.environ.get("INVENTREE_ADMIN_USER", "admin"), admin_pw)
    async with httpx.AsyncClient(timeout=20) as c:  # cell-internal, plain HTTP
        r = await c.get(f"{INVENTREE_URL}/api/user/", auth=admin, params={"search": username, "limit": 20})
        r.raise_for_status()
        daten = r.json()
        konten = [k for k in (daten.get("results", []) if isinstance(daten, dict) else daten)
                  if k.get("username") == username]
        if not konten:
            raise ZugangFehlt(f"Öffne InvenTree einmal über die Kachel und melde dich an — danach kann "
                              f"{ASSISTANT_NAME} dort für dich arbeiten.")
        konto = konten[0]
        if konto.get("is_staff") or konto.get("is_superuser"):
            raise ZugangFehlt(f"Für InvenTree-Administratoren legt {ASSISTANT_NAME} keinen Zugang an.")
        r = await c.get(f"{INVENTREE_URL}/api/user/tokens/", auth=admin,
                        params={"all_users": "true", "user": konto["pk"], "limit": 50})
        r.raise_for_status()
        daten = r.json()
        for alt in (daten.get("results", []) if isinstance(daten, dict) else daten):
            if alt.get("name") == ASSISTANT_NAME and alt.get("user") == konto["pk"] and not alt.get("revoked"):
                await c.delete(f"{INVENTREE_URL}/api/user/tokens/{alt['id']}/", auth=admin,
                               params={"all_users": "true"})
        r = await c.post(f"{INVENTREE_URL}/api/user/tokens/", auth=admin,
                         json={"name": ASSISTANT_NAME, "user": konto["pk"]})
        r.raise_for_status()
        token = r.json().get("token")
    if not token:
        raise RuntimeError("InvenTree: kein Token erhalten")
    return {"token": token}


# ── Mautic ────────────────────────────────────────────────────────────────────
MAUTIC_URL = os.environ.get("MAUTIC_INTERNAL_URL", "http://mautic").rstrip("/")
# The cell's door that sets an account's password (service mautic-zugang, deploy/cell)
MAUTIC_ZUGANG_URL = os.environ.get("MAUTIC_ZUGANG_URL", "http://mautic-zugang:8099").rstrip("/")


async def _mautic(username: str) -> dict:
    """Mautic: Basic auth of the user's own account (role "Nutzer", provision_mautic.php).

    Mautic accounts of a cell come through SAML and have a random password nobody knows.
    The admin login only looks the account up (and refuses administrators); the new
    random password is set through the cell's own door (service mautic-zugang,
    key-protected, internal network only), because Mautic's user API refuses it. The cell stores
    `username:password`; the API (internal only) then runs with that role's rights."""
    admin_pw = os.environ.get("MAUTIC_ADMIN_PASSWORD", "")
    if not admin_pw:
        raise ZugangFehlt(f"Mautic ist in dieser Zelle nicht für {ASSISTANT_NAME} eingerichtet.")
    from routers.mautic_werkzeuge import proxy_kopf  # Mautic redirects plain HTTP otherwise
    admin = httpx.BasicAuth("admin", admin_pw)
    async with httpx.AsyncClient(timeout=20, headers=proxy_kopf()) as c:  # cell-internal, plain HTTP
        r = await c.get(f"{MAUTIC_URL}/api/users", auth=admin, params={"search": username, "limit": 20})
        r.raise_for_status()
        alle = r.json().get("users") or {}  # Mautic lists as {id: user} (or a plain list)
        konten = [k for k in (alle.values() if isinstance(alle, dict) else alle)
                  if k.get("username") == username]
        if not konten:
            raise ZugangFehlt(f"Öffne Mautic einmal über die Kachel und melde dich an — danach kann "
                              f"{ASSISTANT_NAME} dort für dich arbeiten.")
        konto = konten[0]
        if (konto.get("role") or {}).get("isAdmin"):
            raise ZugangFehlt(f"Für Mautic-Administratoren legt {ASSISTANT_NAME} keinen Zugang an.")
        # Mautic's user API refuses password changes of existing accounts (drops the field,
        # still answers 200) — the cell's own door does it (deploy/cell/mautic_zugang.php).
        schluessel = os.environ.get("MAUTIC_ZUGANG_KEY", "")
        if not schluessel:
            raise ZugangFehlt(f"Mautic ist in dieser Zelle nicht für {ASSISTANT_NAME} eingerichtet.")
        pw = secrets.token_urlsafe(32)
        r = await c.post(f"{MAUTIC_ZUGANG_URL}/", headers={"X-Zelle-Schluessel": schluessel},
                         json={"username": username, "password": pw})
        r.raise_for_status()
        # The new password works for the account itself — otherwise nothing is stored.
        r = await c.get(f"{MAUTIC_URL}/api/users/self", auth=httpx.BasicAuth(username, pw))
        r.raise_for_status()
    return {"zugang": f"{username}:{pw}"}


# ── Superset ───────────────────────────────────────────────────────
SUPERSET_URL = os.environ.get("SUPERSET_INTERNAL_URL", "http://superset:8088").rstrip("/")
SUPERSET_ADMIN_USER = "nolani-admin"   # deploy/cell/superset_admin.py


async def _superset(username: str) -> dict:
    """Superset: the user's own account (role Alpha + sql_lab), signed in with a password.

    Accounts of a cell come through OIDC and have no password. Superset's security API
    (FAB, on by default) lets an administrator set one — the cell's local admin account
    (superset_admin.py) does that for the user's NON-admin account with a random value,
    then the API signs in as the user (`provider: db` — FAB's db login does not look at
    AUTH_TYPE). Record-level rights, data access and row-level security apply as in the UI.
    The OIDC login of the user is untouched (OAuth never checks the password)."""
    admin_pw = os.environ.get("SUPERSET_ADMIN_PASSWORD", "")
    if not admin_pw:
        raise ZugangFehlt(f"Superset ist in dieser Zelle nicht für {ASSISTANT_NAME} eingerichtet.")
    async with httpx.AsyncClient(timeout=30) as c:  # cell-internal, plain HTTP
        r = await c.post(f"{SUPERSET_URL}/api/v1/security/login",
                         json={"username": SUPERSET_ADMIN_USER, "password": admin_pw, "provider": "db",
                               "refresh": False})
        if r.status_code != 200 or not r.json().get("access_token"):
            raise RuntimeError(f"Superset: Verwaltungszugang abgelehnt ({r.status_code})")
        kopf = {"Authorization": f"Bearer {r.json()['access_token']}"}
        q = json.dumps({"filters": [{"col": "username", "opr": "eq", "value": username}], "page_size": 5})
        r = await c.get(f"{SUPERSET_URL}/api/v1/security/users/", headers=kopf, params={"q": q})
        r.raise_for_status()
        konten = [k for k in r.json().get("result", []) if k.get("username") == username]
        if not konten:
            raise ZugangFehlt(f"Öffne Superset einmal über die Kachel und melde dich an — danach kann "
                              f"{ASSISTANT_NAME} dort für dich arbeiten.")
        konto = konten[0]
        if any((rolle.get("name") == "Admin") for rolle in (konto.get("roles") or [])):
            raise ZugangFehlt(f"Für Superset-Administratoren legt {ASSISTANT_NAME} keinen Zugang an.")
        # Superset's security API needs a CSRF token even with a bearer token
        r = await c.get(f"{SUPERSET_URL}/api/v1/security/csrf_token/", headers=kopf)
        r.raise_for_status()
        kopf["X-CSRFToken"] = r.json().get("result", "")
        kopf["Referer"] = f"{SUPERSET_URL}/"
        pw = secrets.token_urlsafe(32)
        r = await c.put(f"{SUPERSET_URL}/api/v1/security/users/{konto['id']}", headers=kopf,
                        json={"password": pw})
        if r.status_code not in (200, 201):
            raise RuntimeError(f"Superset: Passwort des Kontos nicht gesetzt ({r.status_code} {r.text[:120]})")
        # The new password works for the account itself — otherwise nothing is stored.
        r = await c.post(f"{SUPERSET_URL}/api/v1/security/login",
                         json={"username": username, "password": pw, "provider": "db", "refresh": False})
        if r.status_code != 200 or not r.json().get("access_token"):
            raise RuntimeError(f"Superset: Anmeldung als Nutzer schlägt fehl ({r.status_code})")
    return {"zugang": f"{username}:{pw}"}


# ── OrangeHRM ──────────────────────────────────────────────────────
# Through the cell's Caddy under the public name: OrangeHRM binds its session cookie to
# the request host (learned at home — via the container name the API answered 401
# "Session expired" after a successful login).
ORANGEHRM_URL = os.environ.get("ORANGEHRM_PUBLIC_URL", "").rstrip("/") or (
    f"https://orangehrm.{os.environ.get('CLARAOS_BASE_DOMAIN', '')}" if os.environ.get("CLARAOS_BASE_DOMAIN") else "")
ORANGEHRM_ADMIN_USER = os.environ.get("ORANGEHRM_ADMIN_USER", "Admin")
_OHRM_TOKEN_RE = re.compile(r':token="&quot;([^&]+)&quot;')


async def orangehrm_anmelden(c: httpx.AsyncClient, username: str, password: str) -> None:
    """Sign a cookie-jar client in at OrangeHRM's local form (`?local=1` — the cell's login
    page otherwise goes straight to OIDC). Raises PermissionError when rejected."""
    r = await c.get(f"{ORANGEHRM_URL}/web/index.php/auth/login", params={"local": "1"})
    m = _OHRM_TOKEN_RE.search(r.text)
    if not m:
        raise RuntimeError("OrangeHRM: Anmeldeseite ohne Formular-Token")
    r = await c.post(f"{ORANGEHRM_URL}/web/index.php/auth/validate",
                     data={"_token": m.group(1), "username": username, "password": password})
    ziel = r.headers.get("location", "")
    if r.status_code not in (302, 303) or "/auth/login" in ziel or "changeWeakPassword" in ziel:
        raise PermissionError("OrangeHRM lehnt die Anmeldung ab")


def _ohrm_passwort() -> str:
    """Policy-conform (upper, lower, digit, special) random password."""
    return secrets.token_urlsafe(24).replace("-", "x").replace("_", "y") + "-9aZ!"


async def _orangehrm(username: str) -> dict:
    """OrangeHRM: the user's own account (role ESS), signed in with a password.

    Accounts come through OIDC (the cell's patched controller creates employee + user on
    the first login) and have a password nobody knows. OrangeHRM has no API keys and only
    an authorization-code OAuth, so the cell's local Admin sets a random password on the
    user's NON-admin account (PUT /api/v2/admin/users/{id}, changePassword) and the API
    signs in as the user through the login form. The OIDC login stays: the controller
    links by identity, not by password; PHP sessions survive a password change."""
    admin_pw = os.environ.get("ORANGEHRM_ADMIN_PASSWORD", "")
    if not (admin_pw and ORANGEHRM_URL):
        raise ZugangFehlt(f"OrangeHRM ist in dieser Zelle nicht für {ASSISTANT_NAME} eingerichtet.")
    async with httpx.AsyncClient(timeout=30, follow_redirects=False, verify=TLS_VERIFY) as c:
        try:
            await orangehrm_anmelden(c, ORANGEHRM_ADMIN_USER, admin_pw)
        except PermissionError:
            raise RuntimeError("OrangeHRM: Verwaltungszugang abgelehnt")
        # The OIDC login names the OrangeHRM user after the account's e-mail, not the
        # ClaraOS username — accept either, and store the name OrangeHRM actually uses.
        namen = {username}
        try:
            namen.add(await _email(username))
        except Exception:  # pragma: no cover — no e-mail known: username alone
            pass
        konten = []
        for name in namen:
            r = await c.get(f"{ORANGEHRM_URL}/web/index.php/api/v2/admin/users",
                            params={"username": name, "limit": 50})
            r.raise_for_status()
            konten += [k for k in r.json().get("data", []) if (k.get("userName") or "").lower() == name.lower()]
        if not konten:
            raise ZugangFehlt(f"Öffne OrangeHRM einmal über die Kachel und melde dich an — danach kann "
                              f"{ASSISTANT_NAME} dort für dich arbeiten.")
        konto = konten[0]
        login_name = konto.get("userName") or username
        rolle = (konto.get("userRole") or {})
        if (rolle.get("name") or "").lower() == "admin":
            raise ZugangFehlt(f"Für OrangeHRM-Administratoren legt {ASSISTANT_NAME} keinen Zugang an.")
        emp = (konto.get("employee") or {}).get("empNumber")
        if not emp:
            raise ZugangFehlt("Dein OrangeHRM-Konto hat keinen Mitarbeiter-Datensatz.")
        pw = _ohrm_passwort()
        r = await c.put(f"{ORANGEHRM_URL}/web/index.php/api/v2/admin/users/{konto['id']}",
                        json={"username": login_name, "password": pw, "changePassword": True,
                              "userRoleId": rolle.get("id"), "empNumber": emp, "status": bool(konto.get("status", True))})
        if r.status_code != 200:
            raise RuntimeError(f"OrangeHRM: Passwort des Kontos nicht gesetzt ({r.status_code} {r.text[:120]})")
    # The new password works for the account itself — otherwise nothing is stored.
    async with httpx.AsyncClient(timeout=30, follow_redirects=False, verify=TLS_VERIFY) as c:
        try:
            await orangehrm_anmelden(c, login_name, pw)
        except PermissionError:
            raise RuntimeError("OrangeHRM: Anmeldung als Nutzer schlägt fehl")
    return {"zugang": f"{login_name}:{pw}"}


_ERZEUGER = {"paperless": _paperless, "mastodon": _mastodon, "immich": _immich, "odoo": _odoo,
             "inventree": _inventree, "mautic": _mautic, "superset": _superset, "orangehrm": _orangehrm}


# At home users connect their own app accounts, except where the app only issues a key
# through an admin interface: there the home setup creates the access like a cell does.
HEIM_ERZEUGER: frozenset[str] = frozenset({"odoo"})


def kann(app_id: str) -> bool:
    """Does this setup create access for `app_id` itself (so a stale one can be renewed)?"""
    return app_id in _ERZEUGER and (IS_CELL or app_id in HEIM_ERZEUGER)


async def anlegen(app_id: str, username: str) -> bool:
    """Create and store access for (`app_id`, `username`) if this cell knows how.

    Returns False when there is nothing to do here (unknown app, or at home an app
    whose accounts users connect themselves).
    Raises ZugangFehlt when the user has to do something first."""
    erzeuger = _ERZEUGER.get(app_id)
    if not (kann(app_id) and erzeuger and username):
        return False
    from database import user_tx
    from encryption import encrypt_credentials
    werte = await erzeuger(username)
    async with user_tx(username) as conn:          # row-level security (migrations/042)
        await conn.execute(
            """INSERT INTO claraos_app_credentials (username, app_id, account_name, credentials, is_active)
               VALUES ($1, $2, 'Clara', $3, TRUE)
               ON CONFLICT (username, app_id, account_name)
               DO UPDATE SET credentials = EXCLUDED.credentials, is_active = TRUE, updated_at = NOW()""",
            username, app_id, encrypt_credentials(werte))
    logger.info("cell access created: %s for %s", app_id, username)
    return True
