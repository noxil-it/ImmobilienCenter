"""Dokumente: ohne Suche die Ordner der Speicherorte, mit Suche die Treffer."""

import pytest
from sqlalchemy import text

from app import docs
from tests.conftest import add_user, make_client

pytestmark = pytest.mark.anyio

FILES = ("Lindenstraße 12/Rechnungen/2025/Wasser.pdf", "Lindenstraße 12/Rechnungen/2025/Strom.pdf",
         "Lindenstraße 12/Rechnungen/Schornsteinfeger.pdf", "Lindenstraße 12/Mietvertrag Winter.pdf",
         "Gartenweg 4/Versicherung.pdf", "Hinweise.txt")


async def share_with_files(engine) -> int:
    async with engine.begin() as conn:
        share_id = (await conn.execute(text(
            "INSERT INTO shares (name, host, share) VALUES ('Verwaltung', 'server', 'immobilien') RETURNING id"))).scalar_one()
        for path in FILES:
            name = path.rsplit("/", 1)[-1]
            await conn.execute(text(
                "INSERT INTO documents (share_id, path, name, ext, state) VALUES (:s, :p, :n, :e, 'ok')"),
                {"s": share_id, "p": path, "n": name, "e": name.rsplit(".", 1)[-1]})
        await conn.execute(text(
            "INSERT INTO document_pages (document_id, page, body) SELECT id, 1, 'Abrechnung über Trinkwasser' "
            "FROM documents WHERE name = 'Wasser.pdf'"))
    return share_id


def test_baum_zaehlt_alles_darunter():
    direct = {"": 1, "A/B/C": 2, "A/B": 1, "A": 1, "D": 4}
    nodes, below, current = docs.tree(direct, "A/B")
    assert current == "A/B"
    assert [(node["path"], node["count"], node["depth"]) for node in nodes] == [
        ("A", 4, 0), ("A/B", 3, 1), ("A/B/C", 2, 2), ("D", 4, 0)]
    assert below == [{"path": "A/B/C", "name": "C", "count": 2}]
    assert docs.tree(direct, "gibt/es/nicht")[2] == ""
    assert [node["path"] for node in docs.tree(direct, "")[0]] == ["A", "D"]


async def test_ordner_durchblaettern(engine, tmp_path):
    await add_user(engine, "lesen", "leser")
    share_id = await share_with_files(engine)
    async with make_client(engine, tmp_path) as client:
        await client.login("lesen")
        # ein einziger Speicherort: seine oberste Ebene, ohne Umweg
        page = (await client.get("/dokumente")).text
        assert 'aria-label="Ordner"' in page and "Gartenweg 4" in page and "Hinweise.txt" in page
        assert "Wasser.pdf" not in page and "2 Ordner · 1 Datei" in page
        page = (await client.get(f"/dokumente?ort={share_id}&pfad=Lindenstraße 12/Rechnungen")).text
        assert "Schornsteinfeger.pdf" in page and "Wasser.pdf" not in page and "1 Ordner · 1 Datei" in page and "0 Dateien" not in page
        assert f"/dokumente?ort={share_id}&amp;pfad=Lindenstra%C3%9Fe+12%2FRechnungen%2F2025" in page
        page = (await client.get(f"/dokumente?ort={share_id}&pfad=Lindenstraße 12/Rechnungen/2025")).text
        assert "Wasser.pdf" in page and "Strom.pdf" in page and "Schornsteinfeger.pdf" not in page
        # ein Ordner, den es nicht gibt, führt auf die oberste Ebene
        assert "Hinweise.txt" in (await client.get(f"/dokumente?ort={share_id}&pfad=../etc")).text
        # ein Verweis auf ein Dokument zeigt dessen Ordner mit der Vorschau
        async with engine.connect() as conn:
            water = (await conn.execute(text("SELECT id FROM documents WHERE name = 'Wasser.pdf'"))).scalar_one()
        page = (await client.get(f"/dokumente?d={water}")).text
        assert 'aria-label="Vorschau"' in page and "Strom.pdf" in page and "\\\\server\\immobilien" in page
        # gesucht: Treffer über alle Ordner statt der Ordner
        page = (await client.get("/dokumente?q=Trinkwasser")).text
        assert 'aria-label="Treffer"' in page and 'aria-label="Ordner"' not in page and "Wasser.pdf" in page
        assert "Ordner anzeigen" in page
        assert 'aria-label="Treffer"' in (await client.get("/dokumente?ohne=1")).text


async def test_ablage_neben_speicherort(engine, tmp_path):
    await add_user(engine, "verwalterin", "verwalter")
    await share_with_files(engine)
    async with make_client(engine, tmp_path) as client:
        await client.login("verwalterin")
        assert (await client.form("/haeuser/neu", {"name": "Lindenstraße 12"})).status_code == 303
        response = await client.post("/dokumente/hochladen", data={"csrf_token": client.csrf, "target": "h:1"},
                                     files=[("files", ("Protokoll.txt", b"Uebergabe der Wohnung", "text/plain"))])
        assert response.status_code == 303
        page = (await client.get("/dokumente")).text  # zwei Orte: erst die Auswahl
        assert "Verwaltung" in page and "Ablage der Anwendung" in page and "Protokoll.txt" not in page
        page = (await client.get("/dokumente?ort=ablage")).text
        assert "Lindenstraße 12" in page and "Protokoll.txt" not in page
        assert "Protokoll.txt" in (await client.get("/dokumente?ort=ablage&pfad=Lindenstraße 12")).text
