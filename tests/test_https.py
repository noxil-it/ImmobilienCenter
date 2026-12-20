"""Betrieb hinter einem Reverse-Proxy mit HTTPS: Cookies, Kopfzeilen, Umleitung."""

import pytest

from app.config import Settings
from tests.conftest import add_user, make_client

pytestmark = pytest.mark.anyio


def test_https_ist_die_vorgabe():
    settings = Settings(_env_file=None, database_url="postgresql+psycopg://ic:ic@127.0.0.1:1/ic")
    assert settings.https is True and settings.hsts_max_age == 31536000


async def test_cookies_nur_ueber_https(engine, tmp_path):
    await add_user(engine, "verwalterin", "verwalter")
    async with make_client(engine, tmp_path, https=True) as client:
        page = await client.get("/anmelden")
        assert page.headers["strict-transport-security"] == "max-age=31536000"
        assert "Die Anmeldung geht nur über HTTPS" in page.text
        response = await client.login("verwalterin")
        assert response.status_code == 303
        cookies = response.headers.get_list("set-cookie")
        assert cookies and all("; secure" in cookie.lower() for cookie in cookies)
        assert any(cookie.startswith("ic_session=") and "httponly" in cookie.lower() for cookie in cookies)
        assert (await client.get("/")).status_code == 200
        # auch die Meldung nach einem Formular und das Löschen beim Abmelden
        saved = await client.form("/haeuser/neu", {"name": "Testhaus"})
        assert saved.status_code == 303 and all("; secure" in c.lower() for c in saved.headers.get_list("set-cookie"))
        gone = await client.form("/abmelden")
        assert all("; secure" in cookie.lower() for cookie in gone.headers.get_list("set-cookie"))


async def test_aufruf_ueber_http_wird_umgeleitet(engine, tmp_path):
    async with make_client(engine, tmp_path, https=True) as client:
        via_http = {"x-forwarded-proto": "http", "x-forwarded-host": "ic.example.org"}
        response = await client.get("/dokumente?q=Miete&art=vertrag", headers=via_http)
        assert response.status_code == 308
        assert response.headers["location"] == "https://ic.example.org/dokumente?q=Miete&art=vertrag"
        # ohne Angabe des Proxys gilt der Name der Anfrage; ein unbrauchbarer Name wird nicht übernommen
        assert (await client.get("/", headers={"x-forwarded-proto": "http"})).headers["location"] == "https://test/"
        odd = await client.get("/", headers={"x-forwarded-proto": "http", "x-forwarded-host": "fremd.example/@x"})
        assert odd.headers["location"] == "https://test/"
        # über HTTPS angekommen oder ohne Kopfzeile (Prüfung des Containers): keine Umleitung
        assert (await client.get("/anmelden", headers={"x-forwarded-proto": "https"})).status_code == 200
        assert (await client.get("/api/health")).status_code == 200


async def test_ohne_https_bleibt_alles_beim_alten(engine, tmp_path):
    await add_user(engine, "lesen", "leser")
    async with make_client(engine, tmp_path) as client:
        page = await client.get("/anmelden", headers={"x-forwarded-proto": "http"})
        assert page.status_code == 200 and "strict-transport-security" not in page.headers
        assert "Die Anmeldung geht nur über HTTPS" not in page.text
        response = await client.login("lesen")
        assert response.status_code == 303
        assert not any("; secure" in cookie.lower() for cookie in response.headers.get_list("set-cookie"))
