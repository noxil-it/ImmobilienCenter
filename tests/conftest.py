"""Gemeinsame Fixtures. Datenbanktests laufen gegen den Wegwerf-Dienst `testdb` aus dem Compose-Profil
`test`; die Tabellen werden vor jedem Test geleert. Die echte Datenbank ist aus dem Test-Container nicht
erreichbar (eigenes Netz)."""

import os
import re

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.auth.service import create_user
from app.config import Settings
from app.main import ENGINE_ARGS, create_app

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")
PASSWORD = "Sehr-geheim-2026"
KEY = "ein-schluessel-nur-fuer-die-tests-mit-genug-zeichen"


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


@pytest.fixture(scope="session")
def migrated_db() -> str:
    if not TEST_DATABASE_URL:
        pytest.skip("TEST_DATABASE_URL ist nicht gesetzt (Tests über docker compose --profile test starten)")
    assert "@testdb" in TEST_DATABASE_URL, "Datenbanktests dürfen nur gegen den Dienst testdb laufen"
    from alembic import command
    from alembic.config import Config

    from app.config import get_settings

    os.environ["DATABASE_URL"] = TEST_DATABASE_URL
    get_settings.cache_clear()
    command.upgrade(Config("alembic.ini"), "head")
    return TEST_DATABASE_URL


@pytest.fixture
async def engine(migrated_db):
    engine = create_async_engine(migrated_db, connect_args=ENGINE_ARGS)
    async with engine.begin() as conn:
        # cost_types bleibt: der Katalog kommt aus der Migration; eigene Kostenarten der Tests gehen wieder
        await conn.execute(text(
            "TRUNCATE users, sessions, settings, houses, units, leases, lease_terms, shares, share_folders, documents, "
            "document_pages, document_thumbs, bookings, rent_unpaid, nk_statements, nk_positions, nk_values, nk_results, reminders, "
            "claims, meters, meter_readings, house_owners, tenants, audit_log, house_cost_keys, works, work_documents, "
            "work_folders, user_leases, tenant_meters, tenant_meter_readings, tenant_threads, tenant_messages, notices, "
            "notice_reads "
            "RESTART IDENTITY CASCADE"))
        await conn.execute(text("DELETE FROM cost_types WHERE NOT builtin"))
        await conn.execute(text("UPDATE cost_types SET active = true, heating = false"))
    yield engine
    await engine.dispose()


def make_settings(tmp_path=None, **overrides) -> Settings:
    values = {"database_url": TEST_DATABASE_URL or "postgresql+psycopg://ic:ic@127.0.0.1:1/ic", "settings_key": KEY,
              **overrides}
    if tmp_path is not None:
        (tmp_path / "uploads").mkdir(exist_ok=True)
        values.setdefault("upload_dir", str(tmp_path / "uploads"))
    return Settings(_env_file=None, **values)


async def add_user(engine, username: str, role: str = "leser", *, must_change: bool = False) -> int:
    async with engine.begin() as conn:
        return await create_user(conn, username=username, display_name=username.title(), email=None, role=role,
                                 password=PASSWORD, must_change_password=must_change, settings=make_settings())


class Client(httpx.AsyncClient):
    """HTTP-Client gegen die App im selben Prozess, mit Hilfen für Anmeldung und CSRF-Token."""

    csrf: str = ""

    async def login(self, username: str, password: str = PASSWORD) -> httpx.Response:
        page = await self.get("/anmelden")
        token = re.search(r'name="login_token" value="([^"]+)"', page.text).group(1)
        response = await self.post("/anmelden", data={"username": username, "password": password, "login_token": token})
        if response.status_code == 303 and "ic_session" in self.cookies:
            landing = await self.get(response.headers["location"])
            found = re.search(r'name="csrf-token" content="([^"]*)"', landing.text)
            self.csrf = found.group(1) if found else ""
        return response

    async def form(self, url: str, data: dict | None = None, **kwargs) -> httpx.Response:
        """Formular mit dem CSRF-Token der Sitzung absenden."""
        return await self.post(url, data={"csrf_token": self.csrf, **(data or {})}, **kwargs)


def make_client(engine, tmp_path=None, **settings) -> Client:
    """Ohne Angabe läuft die App wie in der Entwicklung über HTTP; https=True prüft den Betrieb hinter einem Proxy."""
    settings.setdefault("https", False)
    app = create_app(make_settings(tmp_path, **settings))
    app.state.engine = engine
    scheme = "https" if settings["https"] else "http"
    return Client(transport=httpx.ASGITransport(app=app), base_url=f"{scheme}://test")
