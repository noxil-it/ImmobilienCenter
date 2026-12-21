"""Text und Vorschaubild einer Datei lesen. Läuft als eigener Prozess, damit eine kaputte Datei den Dienst nicht
aufhält (indexer/service.py startet ihn mit einer Frist):

    python -m indexer.extract <Datei> <Endung> <Ergebnis.json> <Vorschau.jpg> <ocr 0|1> <Sprachen> <höchstens Seiten>

Ergebnis: {"pages": [Text je Seite], "count": Seiten der Datei, "ocr": Texterkennung benutzt?, "skipped": Grund}.
PDF: der enthaltene Text; Seiten ohne Text (Scans) gehen durch die Texterkennung. Bilder: Texterkennung.
Word, Excel und Textdateien: ihr Text als eine Seite je Blatt bzw. als ganzes Dokument.
"""

import io
import json
import subprocess
import sys

TEXT_EXTS = {"txt", "md", "csv", "log", "eml"}
IMAGE_EXTS = {"jpg", "jpeg", "png", "tif", "tiff", "bmp", "gif", "webp"}
SUPPORTED = TEXT_EXTS | IMAGE_EXTS | {"pdf", "docx", "xlsx", "odt", "ods"}
ODF_MAX_BYTES = 80 * 1024 * 1024  # entpackter Inhalt einer LibreOffice-Datei; darüber wird sie nicht gelesen
MIN_TEXT = 24  # weniger Zeichen auf einer PDF-Seite: vermutlich ein Scan
THUMB_WIDTH = 560
OCR_SCALE = 2.0
PAGE_CHARS = 200_000
# Grenzen für die ganze Datei: Eine kleine Tabelle mit tausenden Blättern ergäbe sonst hunderte Megabyte Text.
# Was darüber hinausgeht, bleibt ohne Text; die Zahl der Seiten stimmt weiter.
TOTAL_CHARS = 10_000_000
MAX_PAGES = 20_000
# Pillow erkennt das Format am Inhalt, nicht an der Endung: nur die Formate lesen, die IMAGE_EXTS nennt
IMAGE_FORMATS = ["JPEG", "PNG", "TIFF", "BMP", "GIF", "WEBP"]


def clean(text: str) -> str:
    return text.replace("\x00", " ").strip()[:PAGE_CHARS]


def ocr_image(image, langs: str) -> str:
    """Texterkennung mit Tesseract; ohne Programm oder bei einem Fehler kein Text."""
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="PNG")
    try:
        done = subprocess.run(["tesseract", "stdin", "stdout", "-l", langs, "--psm", "3"], input=buffer.getvalue(),  # noqa: S603, S607
                              capture_output=True, timeout=120, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else ""


def save_thumb(image, target: str) -> None:
    image = image.convert("RGB")
    if image.width > THUMB_WIDTH:
        image = image.resize((THUMB_WIDTH, max(1, round(image.height * THUMB_WIDTH / image.width))))
    image.save(target, format="JPEG", quality=78, optimize=True)


def read_pdf(path: str, thumb: str, ocr: bool, langs: str, max_ocr_pages: int) -> dict:
    import pypdfium2
    from pypdf import PdfReader

    texts: list[str] = []
    try:
        reader = PdfReader(path)
        if reader.is_encrypted:
            reader.decrypt("")
        for page in reader.pages:
            try:
                texts.append(clean(page.extract_text() or ""))
            except Exception:  # noqa: BLE001 - eine kaputte Seite soll die übrigen nicht verlieren
                texts.append("")
    except Exception as exc:  # noqa: BLE001
        if not texts:
            return {"pages": [], "count": 0, "ocr": False, "skipped": f"PDF nicht lesbar ({type(exc).__name__})"}
    used_ocr = False
    try:
        document = pypdfium2.PdfDocument(path)
    except Exception:  # noqa: BLE001
        return {"pages": texts, "count": len(texts), "ocr": False, "skipped": ""}
    try:
        if len(document):
            save_thumb(document[0].render(scale=1.0).to_pil(), thumb)
        if ocr:
            done = 0
            for index in range(min(len(document), len(texts) or len(document))):
                if index < len(texts) and len(texts[index]) >= MIN_TEXT:
                    continue
                if done >= max_ocr_pages:
                    break
                found = clean(ocr_image(document[index].render(scale=OCR_SCALE).to_pil(), langs))
                done += 1
                if found:
                    used_ocr = True
                    if index < len(texts):
                        texts[index] = found
                    else:
                        texts.append(found)
    finally:
        document.close()
    return {"pages": texts, "count": len(texts), "ocr": used_ocr, "skipped": ""}


def read_image(path: str, thumb: str, ocr: bool, langs: str) -> dict:
    from PIL import Image, ImageOps

    with Image.open(path, formats=IMAGE_FORMATS) as image:
        image = ImageOps.exif_transpose(image)
        save_thumb(image, thumb)
        text = clean(ocr_image(image, langs)) if ocr else ""
    return {"pages": [text] if text else [], "count": 1, "ocr": bool(text), "skipped": ""}


def read_docx(path: str) -> dict:
    import docx

    document = docx.Document(path)
    parts = [paragraph.text for paragraph in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            parts.append(" | ".join(cell.text for cell in row.cells))
    return {"pages": [clean("\n".join(part for part in parts if part.strip()))], "count": 1, "ocr": False, "skipped": ""}


def read_xlsx(path: str) -> dict:
    import openpyxl

    with open(path, "rb") as handle:  # als Datei, nicht als Pfad: openpyxl lehnt Pfade ohne die Endung .xlsx ab
        return _xlsx_pages(openpyxl.load_workbook(handle, read_only=True, data_only=True))


def _xlsx_pages(book) -> dict:
    pages, total = [], 0
    for sheet in book.worksheets:
        if total > TOTAL_CHARS or len(pages) >= MAX_PAGES:
            break
        lines = [sheet.title]
        for row in sheet.iter_rows(values_only=True):
            cells = [str(cell) for cell in row if cell is not None and str(cell).strip()]
            if cells:
                lines.append(" | ".join(cells))
            if sum(len(line) for line in lines) > PAGE_CHARS:
                break
        pages.append(clean("\n".join(lines)))
        total += len(pages[-1])
    return {"pages": pages, "count": len(pages), "ocr": False, "skipped": ""}


_ODF = {"text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
        "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0"}


def _odf_text(node) -> str:
    """Der Text eines Absatzes oder einer Zelle; Tabulatoren, Umbrüche und mehrfache Leerzeichen sind eigene Elemente."""
    parts = [node.text or ""]
    for child in node:
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "s":
            parts.append(" " * min(int(child.get(f"{{{_ODF['text']}}}c") or 1), 100))
        elif tag in ("tab", "line-break"):
            parts.append(" ")
        elif tag not in ("note", "annotation", "tracked-changes"):
            parts.append(_odf_text(child))
        parts.append(child.tail or "")
    return "".join(parts)


def read_odf(path: str, ext: str) -> dict:
    """LibreOffice-Dateien (.odt, .ods): ein ZIP mit content.xml. Eine Tabelle je Blatt ist eine „Seite“."""
    import zipfile
    from xml.etree import ElementTree

    with zipfile.ZipFile(path) as archive:
        info = archive.getinfo("content.xml")
        if info.file_size > ODF_MAX_BYTES:
            return {"pages": [], "count": 0, "ocr": False, "skipped": "Inhalt zu groß"}
        root = ElementTree.fromstring(archive.read(info))  # noqa: S314 - eigener Prozess mit Zeitgrenze, expat ohne DTD-Abruf
    text_ns, table_ns = f"{{{_ODF['text']}}}", f"{{{_ODF['table']}}}"
    if ext == "ods":
        pages, total = [], 0
        for sheet in root.iter(f"{table_ns}table"):
            if total > TOTAL_CHARS or len(pages) >= MAX_PAGES:
                break
            lines, size = [sheet.get(f"{table_ns}name") or ""], 0
            for row in sheet.iter(f"{table_ns}table-row"):
                cells = [" ".join(_odf_text(p) for p in cell.iter(f"{text_ns}p")).strip()
                         for cell in row.iter(f"{table_ns}table-cell")]
                cells = [cell for cell in cells if cell]
                if cells:
                    lines.append(" | ".join(cells))
                    size += sum(len(cell) for cell in cells)
                if size > PAGE_CHARS:
                    break
            pages.append(clean("\n".join(lines)))
            total += len(pages[-1])
        return {"pages": pages, "count": len(pages), "ocr": False, "skipped": ""}
    lines = [_odf_text(node) for node in root.iter() if node.tag in (f"{text_ns}p", f"{text_ns}h")]
    return {"pages": [clean("\n".join(line for line in lines if line.strip()))], "count": 1, "ocr": False, "skipped": ""}


def read_text(path: str) -> dict:
    with open(path, "rb") as handle:
        raw = handle.read(PAGE_CHARS * 4)
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return {"pages": [clean(raw.decode(encoding))], "count": 1, "ocr": False, "skipped": ""}
        except UnicodeDecodeError:
            continue
    return {"pages": [clean(raw.decode("latin-1"))], "count": 1, "ocr": False, "skipped": ""}


def extract(path: str, ext: str, thumb: str, ocr: bool, langs: str, max_ocr_pages: int) -> dict:
    ext = ext.lower()
    if ext == "pdf":
        return read_pdf(path, thumb, ocr, langs, max_ocr_pages)
    if ext in IMAGE_EXTS:
        return read_image(path, thumb, ocr, langs)
    if ext == "docx":
        return read_docx(path)
    if ext == "xlsx":
        return read_xlsx(path)
    if ext in ("odt", "ods"):
        return read_odf(path, ext)
    if ext in TEXT_EXTS:
        return read_text(path)
    return {"pages": [], "count": 0, "ocr": False, "skipped": "Dateityp ohne Text"}


def bounded(pages: list[str]) -> list[str]:
    """Die Seiten mit den Grenzen für die ganze Datei: höchstens MAX_PAGES, und Text nur, bis TOTAL_CHARS erreicht
    sind. Die Seiten danach bleiben leer stehen, damit die Nummern der übrigen stimmen."""
    kept, total = [], 0
    for page in pages[:MAX_PAGES]:
        page = page if total < TOTAL_CHARS else ""
        total += len(page)
        kept.append(page)
    return kept


def main(argv: list[str]) -> int:
    path, ext, result_path, thumb, ocr, langs, max_pages = argv
    try:
        result = extract(path, ext, thumb, ocr == "1", langs, int(max_pages))
        result["pages"] = bounded(result.get("pages") or [])
    except Exception as exc:  # noqa: BLE001 - die Meldung steht danach am Dokument
        result = {"pages": [], "count": 0, "ocr": False, "error": f"{type(exc).__name__}: {exc}"[:300]}
    with open(result_path, "w", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
