"""Dateien lesen: Excel ohne Endung im Pfad, LibreOffice."""

import zipfile

import openpyxl

from indexer import extract

CONTENT = """<?xml version="1.0" encoding="UTF-8"?>
<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"
  xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"
  xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0"><office:body>{body}</office:body>
</office:document-content>"""


def odf(path, body: str) -> str:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("mimetype", "application/vnd.oasis.opendocument")
        archive.writestr("content.xml", CONTENT.format(body=body))
    return str(path)


def test_excel_auch_ohne_endung(tmp_path):
    book = openpyxl.Workbook()
    book.active.title = "Zähler"
    book.active.append(["Wasser", 1234.5])
    target = tmp_path / "datei"  # so heißt die Kopie von der Freigabe, wenn die Endung fehlt
    book.save(tmp_path / "datei.xlsx")
    (tmp_path / "datei.xlsx").rename(target)
    result = extract.extract(str(target), "xlsx", "", False, "deu", 0)
    assert result["count"] == 1 and "Zähler" in result["pages"][0] and "Wasser | 1234.5" in result["pages"][0]


def test_libreoffice_text(tmp_path):
    body = ('<office:text><text:h>Mieterhöhung</text:h><text:p>Sehr geehrte Frau Beispiel,<text:line-break/>'
            'die Miete<text:s text:c="2"/>beträgt <text:span>ab 01.07. 560 €</text:span>.</text:p></office:text>')
    result = extract.extract(odf(tmp_path / "brief.odt", body), "odt", "", False, "deu", 0)
    assert result["skipped"] == "" and "Mieterhöhung" in result["pages"][0]
    assert "die Miete beträgt ab 01.07. 560 €." in " ".join(result["pages"][0].split())


def test_libreoffice_tabelle(tmp_path):
    def row(*cells: str) -> str:
        return "<table:table-row>" + "".join(
            f"<table:table-cell><text:p>{cell}</text:p></table:table-cell>" for cell in cells) + "</table:table-row>"

    body = ('<office:spreadsheet><table:table table:name="NK 2019">' + row("Grundsteuer", "412,80") + row("", "")
            + '</table:table><table:table table:name="Zähler">' + row("Wasser", "1234") + "</table:table></office:spreadsheet>")
    result = extract.extract(odf(tmp_path / "nk.ods", body), "ods", "", False, "deu", 0)
    assert result["count"] == 2 and "NK 2019" in result["pages"][0] and "Grundsteuer | 412,80" in result["pages"][0]
    assert "Wasser | 1234" in result["pages"][1]
    assert "ods" in extract.SUPPORTED and "odt" in extract.SUPPORTED
