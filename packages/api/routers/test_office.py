"""Office tools: PDF as target format and file → PDF, offline (Collabora and WebDAV mocked)."""
from __future__ import annotations

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import auth
from routers import office as of

DOCX = b"PK\x03\x04docx"
PDF = b"%PDF-1.7 pdf"


class FakeNextcloud:
    """The user's WebDAV: a dict path → bytes; records uploads."""

    def __init__(self):
        self.dateien: dict[str, bytes] = {"Dokumente/Angebot.docx": DOCX,
                                          "Notizen/Plan.md": b"# Plan\n\nText"}
        self.hochgeladen: list[str] = []


@pytest.fixture
def nc(monkeypatch):
    fake = FakeNextcloud()
    konvertiert: list[tuple[str, str]] = []

    async def convert(data, name, mime, target):
        konvertiert.append((name, target))
        return PDF if target == "pdf" else DOCX

    async def creds(username):
        return ("u", "p")

    async def ensure(nc_user, nc_pass, folder):
        return None

    async def dedupe(nc_user, nc_pass, folder, filename):
        voll = f"{folder}/{filename}" if folder else filename
        if voll not in fake.dateien:
            return filename
        stem, dot, ext = filename.rpartition(".")
        return f"{stem}-2.{ext}"

    async def store(nc_user, nc_pass, folder, filename, data):
        filename = await dedupe(nc_user, nc_pass, folder, filename)
        path = f"{folder}/{filename}" if folder else filename
        fake.dateien[path] = data
        fake.hochgeladen.append(path)
        return path

    async def file_id(nc_user, nc_pass, path):
        return "17"

    class Resp:
        def __init__(self, path):
            self.content = fake.dateien.get(path, b"")
            self.status_code = 200 if path in fake.dateien else 404
            self.headers = {"content-type": "application/octet-stream"}

    class Client:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return None

        async def get(self, url, headers=None):
            # _webdav_url → …/remote.php/dav/files/u/<path>
            return Resp(url.split("/files/u/", 1)[1].replace("%20", " "))

    monkeypatch.setattr(of, "_convert", convert)
    monkeypatch.setattr(of, "_per_user_creds", creds)
    monkeypatch.setattr(of, "_ensure_folder", ensure)
    monkeypatch.setattr(of, "_dedupe_name", dedupe)
    monkeypatch.setattr(of, "_store", store)
    monkeypatch.setattr(of, "_fetch_file_id", file_id)
    monkeypatch.setattr(of.httpx, "AsyncClient", Client)
    monkeypatch.setattr(of, "_webdav_url", lambda u, p="/": f"http://nc/remote.php/dav/files/{u}/{p}")
    monkeypatch.setattr(of, "_auth_header", lambda u, p: {})
    monkeypatch.setattr(auth, "ENFORCE", False)
    fake.konvertiert = konvertiert
    return fake


@pytest.fixture
def client(nc):
    app = FastAPI()
    app.include_router(of.router)
    return TestClient(app)


def test_dateiname_folgt_dem_format():
    assert of._sanitize_filename("Bericht", None) == "Bericht.docx"
    assert of._sanitize_filename("Bericht", None, ".pdf") == "Bericht.pdf"
    assert of._sanitize_filename("Bericht.docx", None, ".pdf") == "Bericht.pdf"
    assert of._sanitize_filename("Bericht.pdf", None, ".docx") == "Bericht.docx"


def test_create_document_als_pdf(client, nc):
    r = client.post("/api/claraos/office/create-document",
                    json={"filename": "Angebot", "folder": "Dokumente", "content_markdown": "# Hi",
                          "format": "pdf"}, headers={"X-Claraos-User": "u"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["path"] == "Dokumente/Angebot.pdf" and d["format"] == "pdf"
    assert nc.konvertiert == [("input.html", "pdf")]
    assert nc.dateien["Dokumente/Angebot.pdf"] == PDF


def test_create_document_unbekanntes_format(client):
    r = client.post("/api/claraos/office/create-document",
                    json={"filename": "A", "content_markdown": "x", "format": "odt"},
                    headers={"X-Claraos-User": "u"})
    assert r.status_code == 422


def test_convert_docx_nach_pdf_daneben(client, nc):
    r = client.post("/api/claraos/office/convert-to-pdf", json={"path": "Dokumente/Angebot.docx"},
                    headers={"X-Claraos-User": "u"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["path"] == "Dokumente/Angebot.pdf" and d["original"] == "Dokumente/Angebot.docx"
    assert nc.konvertiert == [("Angebot.docx", "pdf")]
    assert "Dokumente/Angebot.docx" in nc.dateien  # the original stays


def test_convert_markdown_geht_ueber_html(client, nc):
    r = client.post("/api/claraos/office/convert-to-pdf", json={"path": "Notizen/Plan.md"},
                    headers={"X-Claraos-User": "u"})
    assert r.status_code == 200, r.text
    assert r.json()["path"] == "Notizen/Plan.pdf"
    assert nc.konvertiert == [("Plan.html", "pdf")]


@pytest.mark.parametrize("pfad,status", [("Bilder/foto.png", 422), ("Dokumente/fehlt.docx", 404),
                                         ("Dokumente/schon.pdf", 422), ("", 422)])
def test_convert_lehnt_ab(client, pfad, status):
    r = client.post("/api/claraos/office/convert-to-pdf", json={"path": pfad},
                    headers={"X-Claraos-User": "u"})
    assert r.status_code == status, r.text
