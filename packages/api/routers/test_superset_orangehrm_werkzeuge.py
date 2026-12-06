"""Clara's Superset and OrangeHRM tools in a cell: route logic and per-user
access, offline (the apps mocked)."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import auth
from routers import orangehrm_werkzeuge as ow
from routers import superset_werkzeuge as sw
from services import zellen_zugaenge as zz


class App:
    def __init__(self, antworten):
        self.antworten = antworten
        self.anfragen: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.anfragen.append(request)
        a = self.antworten.get((request.method, request.url.path))
        if a is None:
            return httpx.Response(404, json={"detail": f"unerwartet {request.method} {request.url.path}"})
        a = a(request) if callable(a) else a
        if isinstance(a, httpx.Response):
            return a
        return httpx.Response(200, json=a)

    def gesendet(self, methode, pfad):
        return [json.loads(r.content or b"{}") for r in self.anfragen
                if r.method == methode and r.url.path == pfad]


def _client(monkeypatch, modul, app):
    original = httpx.AsyncClient
    monkeypatch.setattr(modul.httpx, "AsyncClient",
                        lambda **kw: original(transport=httpx.MockTransport(app), **{k: v for k, v in kw.items() if k != "verify"}))
    monkeypatch.setattr(modul, "BASE_DOMAIN", "demo.example.com")
    monkeypatch.setattr(auth, "ENFORCE", False)
    f = FastAPI()
    f.include_router(modul.router)
    return TestClient(f)


# ── Superset ───────────────────────────────────────────────────────────────────
SS = {"x-superset-zugang": "anna:pw"}


@pytest.fixture
def superset(monkeypatch):
    sw._tokens.clear()
    return App({
        ("POST", "/api/v1/security/login"): lambda r: {"access_token": "jwt"} if json.loads(r.content)["password"] == "pw"
        else httpx.Response(401, json={"message": "Not authorized"}),
        ("GET", "/api/v1/security/csrf_token/"): {"result": "csrf"},
        ("GET", "/api/v1/dashboard/"): {"count": 1, "result": [{"id": 3, "dashboard_title": "Sales", "slug": "sales",
                                                                  "status": "published", "changed_on_delta_humanized": "2 days ago"}]},
        ("GET", "/api/v1/dashboard/3/charts"): {"result": [{"id": 9, "slice_name": "Revenue by month", "form_data": {"viz_type": "echarts_timeseries_bar"}}]},
        ("GET", "/api/v1/chart/9/data/"): {"result": [{"colnames": ["month", "revenue"], "data": [{"month": "2026-10", "revenue": 12000}],
                                                      "query": "SELECT month, SUM(revenue) …"}]},
        ("GET", "/api/v1/database/"): {"result": [{"id": 1, "database_name": "examples", "allow_dml": False}]},
        ("GET", "/api/v1/dataset/"): {"count": 1, "result": [{"id": 5, "table_name": "sales", "schema": "public",
                                                                "database": {"id": 1, "database_name": "examples"}}]},
        ("GET", "/api/v1/dataset/5"): {"result": {"table_name": "sales", "schema": "public", "database": {"id": 1, "database_name": "examples"},
                                                  "columns": [{"column_name": "month", "type": "DATE"}, {"column_name": "revenue", "type": "NUMERIC"}],
                                                  "metrics": [{"metric_name": "count", "expression": "COUNT(*)"}]}},
        ("POST", "/api/v1/sqllab/execute/"): {"status": "success", "columns": [{"name": "n"}], "data": [{"n": 42}],
                                              "query": {"limitingFactor": "NOT_LIMITED"}},
    })


def test_superset_anmeldung_als_nutzer_mit_csrf(monkeypatch, superset):
    c = _client(monkeypatch, sw, superset)
    r = c.post("/api/claraos/superset/dashboards", headers=SS, json={})
    assert r.status_code == 200, r.text
    assert r.json()["dashboards"][0]["titel"] == "Sales" and r.json()["dashboards"][0]["link"].endswith("/superset/dashboard/sales/")
    login = superset.gesendet("POST", "/api/v1/security/login")[0]
    assert login == {"username": "anna", "password": "pw", "provider": "db", "refresh": False}
    liste = [a for a in superset.anfragen if a.url.path == "/api/v1/dashboard/"][0]
    assert liste.headers["authorization"] == "Bearer jwt" and liste.headers["x-csrftoken"] == "csrf"
    # second call: token cached, no second login
    c.post("/api/claraos/superset/dashboards", headers=SS, json={})
    assert len(superset.gesendet("POST", "/api/v1/security/login")) == 1


def test_superset_falscher_zugang_401(monkeypatch, superset):
    c = _client(monkeypatch, sw, superset)
    assert c.post("/api/claraos/superset/dashboards", headers={"x-superset-zugang": "anna:falsch"}, json={}).status_code == 401
    assert c.post("/api/claraos/superset/dashboards", json={}).status_code == 409


def test_superset_charts_und_daten(monkeypatch, superset):
    c = _client(monkeypatch, sw, superset)
    r = c.post("/api/claraos/superset/dashboard/charts", headers=SS, json={"dashboard": "Sales"})
    assert r.json()["charts"] == [{"id": 9, "name": "Revenue by month", "typ": "echarts_timeseries_bar",
                                   "link": "https://superset.demo.example.com/explore/?slice_id=9"}]
    r = c.post("/api/claraos/superset/chart/daten", headers=SS, json={"chart": 9})
    assert r.json()["spalten"] == ["month", "revenue"] and r.json()["zeilen"][0]["revenue"] == 12000


def test_superset_datasets_und_spalten(monkeypatch, superset):
    c = _client(monkeypatch, sw, superset)
    r = c.post("/api/claraos/superset/datasets", headers=SS, json={})
    assert r.json()["datenbanken"] == [{"id": 1, "name": "examples", "schreibend_erlaubt": False}]
    assert r.json()["datasets"][0]["tabelle"] == "sales"
    r = c.post("/api/claraos/superset/datasets", headers=SS, json={"dataset": "sales"})
    assert [s["name"] for s in r.json()["spalten"]] == ["month", "revenue"] and r.json()["datenbank_id"] == 1


def test_superset_sql_nur_lesend(monkeypatch, superset):
    c = _client(monkeypatch, sw, superset)
    r = c.post("/api/claraos/superset/sql", headers=SS, json={"datenbank_id": 1, "sql": "SELECT COUNT(*) AS n FROM sales;"})
    assert r.status_code == 200 and r.json()["zeilen"] == [{"n": 42}]
    sent = superset.gesendet("POST", "/api/v1/sqllab/execute/")[0]
    assert sent["sql"] == "SELECT COUNT(*) AS n FROM sales" and sent["runAsync"] is False and sent["queryLimit"] == 100
    for sql in ("DELETE FROM sales", "SELECT 1; DROP TABLE sales", "UPDATE sales SET x=1", "select * from a where b in (select c from d) ; truncate e"):
        assert c.post("/api/claraos/superset/sql", headers=SS, json={"datenbank_id": 1, "sql": sql}).status_code == 422, sql
    assert len(superset.gesendet("POST", "/api/v1/sqllab/execute/")) == 1


def test_superset_zugang_per_admin(monkeypatch):
    app = App({
        ("POST", "/api/v1/security/login"): lambda r: {"access_token": "adm" if json.loads(r.content)["username"] == "nolani-admin" else "usr"},
        ("GET", "/api/v1/security/users/"): {"result": [{"id": 12, "username": "anna", "roles": [{"name": "Alpha"}]}]},
        ("GET", "/api/v1/security/csrf_token/"): {"result": "csrf"},
        ("PUT", "/api/v1/security/users/12"): {"result": {"id": 12}},
    })
    original = httpx.AsyncClient
    monkeypatch.setattr(zz.httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(app), **kw))
    monkeypatch.setenv("SUPERSET_ADMIN_PASSWORD", "admin-pw")
    werte = asyncio.run(zz._superset("anna"))
    name, _, pw = werte["zugang"].partition(":")
    assert name == "anna" and len(pw) > 20
    put = app.gesendet("PUT", "/api/v1/security/users/12")[0]
    assert put == {"password": pw}
    logins = app.gesendet("POST", "/api/v1/security/login")
    assert logins[-1] == {"username": "anna", "password": pw, "provider": "db", "refresh": False}  # verified


def test_superset_kein_zugang_fuer_admins(monkeypatch):
    app = App({
        ("POST", "/api/v1/security/login"): {"access_token": "adm"},
        ("GET", "/api/v1/security/users/"): {"result": [{"id": 1, "username": "boss", "roles": [{"name": "Admin"}, {"name": "Alpha"}]}]},
    })
    original = httpx.AsyncClient
    monkeypatch.setattr(zz.httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(app), **kw))
    monkeypatch.setenv("SUPERSET_ADMIN_PASSWORD", "admin-pw")
    with pytest.raises(zz.ZugangFehlt, match="Administratoren"):
        asyncio.run(zz._superset("boss"))
    assert not [a for a in app.anfragen if a.method == "PUT"]


# ── OrangeHRM ──────────────────────────────────────────────────────────────────
OH = {"x-orangehrm-zugang": "anna:pw"}
LOGIN_HTML = '<oxd-login :token="&quot;abc.def&quot;" />'


def _ohrm_app(extra=None):
    def validate(r):
        form = dict(p.split("=") for p in r.content.decode().split("&"))
        ok = (form["username"], form["password"]) in (("anna", "pw"), ("Admin", "admin-pw"))
        kopf = {"location": "/web/index.php/dashboard/index" if ok else "/web/index.php/auth/login"}
        if ok:
            kopf["set-cookie"] = "orangehrm=s1; Path=/"      # OrangeHRM sets the session cookie on the redirect
        return httpx.Response(302, headers=kopf)
    antworten = {
        ("GET", "/web/index.php/auth/login"): httpx.Response(200, text=LOGIN_HTML),
        ("POST", "/web/index.php/auth/validate"): validate,
        ("GET", "/web/index.php/api/v2/leave/employees/leave-balances"): {"data": [
            {"leaveType": {"name": "Annual Leave"}, "usageBreakdown": {"entitled": 30, "taken": 5, "scheduled": 2, "pending": 1, "balance": 22},
             "fromDate": "2026-01-01", "toDate": "2026-12-31"}]},
        ("GET", "/web/index.php/api/v2/dashboard/employees/leaves"): {"data": [
            {"employee": {"firstName": "Tom", "lastName": "Weiss"}, "leaveType": {"name": "Annual Leave"}, "duration": {"type": "full_day"}}]},
        ("GET", "/web/index.php/api/v2/leave/leave-types/eligible"): {"data": [{"id": 1, "name": "Annual Leave"}]},
        ("POST", "/web/index.php/api/v2/leave/leave-requests"): {"data": {"id": 77}},
        ("GET", "/web/index.php/api/v2/attendance/current-datetime"): {"data": {"utcDate": "2026-11-09", "utcTime": "17:30"}},
        ("GET", "/web/index.php/api/v2/attendance/records/latest"): {"data": {"id": 5, "state": {"name": "PUNCHED IN"},
                                                                               "punchIn": {"userDate": "2026-11-09", "userTime": "08:00"}}},
        ("POST", "/web/index.php/api/v2/attendance/records"): {"data": {"id": 6}},
        ("GET", "/web/index.php/api/v2/directory/employees"): {"data": [
            {"empNumber": 9, "firstName": "Anna", "lastName": "Becker", "jobTitle": {"title": "CEO"}, "subunit": {"name": "Management"},
             "location": None, "workEmail": "anna@kunde.example"}], "meta": {"total": 1}},
    }
    antworten.update(extra or {})
    return App(antworten)


@pytest.fixture
def ohrm(monkeypatch):
    ow._sessions.clear()
    monkeypatch.setattr(zz, "ORANGEHRM_URL", "https://orangehrm.demo.example.com")
    monkeypatch.setattr(ow, "ORANGEHRM_URL", "https://orangehrm.demo.example.com")
    return _ohrm_app()


def test_ohrm_anmeldung_per_formular_und_saldo(monkeypatch, ohrm):
    c = _client(monkeypatch, ow, ohrm)
    r = c.post("/api/claraos/orangehrm/urlaubssaldo", headers=OH, json={})
    assert r.status_code == 200, r.text
    assert r.json()["salden"][0] == {"urlaubsart": "Annual Leave", "anspruch": 30, "genommen": 5, "geplant": 2,
                                     "beantragt": 1, "rest": 22, "zeitraum": "2026-01-01 – 2026-12-31"}
    login = [a for a in ohrm.anfragen if a.url.path.endswith("/auth/login")][0]
    assert login.url.params["local"] == "1"
    assert b"_token=abc.def" in [a for a in ohrm.anfragen if a.url.path.endswith("/auth/validate")][0].content
    c.post("/api/claraos/orangehrm/urlaubssaldo", headers=OH, json={})
    assert len([a for a in ohrm.anfragen if a.url.path.endswith("/auth/validate")]) == 1   # session cached


def test_ohrm_falsches_passwort_401(monkeypatch, ohrm):
    c = _client(monkeypatch, ow, ohrm)
    assert c.post("/api/claraos/orangehrm/urlaubssaldo", headers={"x-orangehrm-zugang": "anna:x"}, json={}).status_code == 401


def test_ohrm_wer_fehlt_und_verzeichnis(monkeypatch, ohrm):
    c = _client(monkeypatch, ow, ohrm)
    r = c.post("/api/claraos/orangehrm/wer-fehlt", headers=OH, json={"datum": "2026-11-10"})
    assert r.json()["abwesend"] == [{"name": "Tom Weiss", "urlaubsart": "Annual Leave", "dauer": "full_day"}]
    assert [a for a in ohrm.anfragen if a.url.path.endswith("/employees/leaves")][0].url.params["date"] == "2026-11-10"
    r = c.post("/api/claraos/orangehrm/verzeichnis", headers=OH, json={"suche": "Anna"})
    m = r.json()["mitarbeiter"][0]
    assert m["name"] == "Anna Becker" and m["stelle"] == "CEO" and m["email"] == "anna@kunde.example"


def test_ohrm_antrag_mit_einziger_urlaubsart(monkeypatch, ohrm):
    c = _client(monkeypatch, ow, ohrm)
    r = c.post("/api/claraos/orangehrm/antrag", headers=OH, json={"von": "2026-12-15", "bis": "2026-12-19", "kommentar": "Ski"})
    assert r.json()["beantragt"] is True and r.json()["id"] == 77
    sent = ohrm.gesendet("POST", "/web/index.php/api/v2/leave/leave-requests")[0]
    assert sent == {"leaveTypeId": 1, "fromDate": "2026-12-15", "toDate": "2026-12-19", "duration": {"type": "full_day"},
                    "partialOption": "none", "comment": "Ski"}
    assert c.post("/api/claraos/orangehrm/antrag", headers=OH, json={"von": "2026-12-15", "bis": "2026-12-10"}).status_code == 422


def test_ohrm_stempeln_mit_aktueller_zeit(monkeypatch, ohrm):
    c = _client(monkeypatch, ow, ohrm)
    r = c.post("/api/claraos/orangehrm/stempel/status", headers=OH, json={})
    assert r.json()["status"] == "eingestempelt" and r.json()["seit"] == "2026-11-09 08:00"
    r = c.post("/api/claraos/orangehrm/stempel", headers=OH, json={"aktion": "ein", "notiz": "Büro"})
    assert r.json()["gestempelt"] is True
    sent = ohrm.gesendet("POST", "/web/index.php/api/v2/attendance/records")[0]
    assert sent["date"] == "2026-11-09" and sent["time"] == "18:30" and sent["timezoneOffset"] == 1.0   # Berlin in November
    assert sent["timezoneName"] == "Europe/Berlin" and sent["note"] == "Büro"


def test_ohrm_zugang_per_admin(monkeypatch):
    app = _ohrm_app({
        ("GET", "/web/index.php/api/v2/admin/users"): {"data": [
            {"id": 4, "userName": "anna", "status": True, "userRole": {"id": 2, "name": "ESS"}, "employee": {"empNumber": 9}}]},
        ("PUT", "/web/index.php/api/v2/admin/users/4"): {"data": {"id": 4}},
    })
    # the user's new password must work at the form: accept whatever the PUT set
    gesetzt = {}

    def validate(r):
        form = dict(p.split("=") for p in r.content.decode().split("&"))
        from urllib.parse import unquote
        ok = (form["username"], unquote(form["password"])) in (("Admin", "admin-pw"), ("anna", gesetzt.get("pw")))
        return httpx.Response(302, headers={"location": "/web/index.php/dashboard/index" if ok else "/web/index.php/auth/login"})

    def put(r):
        gesetzt["pw"] = json.loads(r.content)["password"]
        return {"data": {"id": 4}}
    app.antworten[("POST", "/web/index.php/auth/validate")] = validate
    app.antworten[("PUT", "/web/index.php/api/v2/admin/users/4")] = put
    original = httpx.AsyncClient
    monkeypatch.setattr(zz.httpx, "AsyncClient",
                        lambda **kw: original(transport=httpx.MockTransport(app), **{k: v for k, v in kw.items() if k != "verify"}))
    monkeypatch.setattr(zz, "ORANGEHRM_URL", "https://orangehrm.demo.example.com")
    monkeypatch.setenv("ORANGEHRM_ADMIN_PASSWORD", "admin-pw")
    werte = asyncio.run(zz._orangehrm("anna"))
    assert werte["zugang"] == f"anna:{gesetzt['pw']}"
    put_body = [json.loads(a.content) for a in app.anfragen if a.method == "PUT"][0]
    assert put_body["changePassword"] is True and put_body["userRoleId"] == 2 and put_body["empNumber"] == 9
    pw = gesetzt["pw"]
    assert any(ch.isupper() for ch in pw) and any(ch.islower() for ch in pw) and any(ch.isdigit() for ch in pw) and "!" in pw
