"""Nebenkostenabrechnung als PDF im Briefformat (DIN 5008, Fenster links), je Mietverhältnis ein Dokument."""

import io
from datetime import date
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import BaseDocTemplate, Frame, PageBreak, PageTemplate, Paragraph, Spacer, Table, TableStyle

from app import fmt, nk

# Schrift mit vollem Zeichenvorrat (Namen mit ł, ş, ğ …); ohne sie die eingebaute Helvetica
_FONT_DIRS = ("/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/dejavu")
FONT, FONT_BOLD = "Helvetica", "Helvetica-Bold"
for _dir in _FONT_DIRS:
    if (Path(_dir) / "DejaVuSans.ttf").exists():
        pdfmetrics.registerFont(TTFont("DejaVuSans", str(Path(_dir) / "DejaVuSans.ttf")))
        pdfmetrics.registerFont(TTFont("DejaVuSans-Bold", str(Path(_dir) / "DejaVuSans-Bold.ttf")))
        FONT, FONT_BOLD = "DejaVuSans", "DejaVuSans-Bold"
        break

INK = colors.HexColor("#18181b")
MUTED = colors.HexColor("#63636b")
LINE = colors.HexColor("#d4d4d8")
BAND = colors.HexColor("#f4f4f5")

BODY = ParagraphStyle("body", fontName=FONT, fontSize=9.5, leading=13.5, textColor=INK)
SMALL = ParagraphStyle("small", parent=BODY, fontSize=8, leading=11, textColor=MUTED)
BOLD = ParagraphStyle("bold", parent=BODY, fontName=FONT_BOLD)
RIGHT = ParagraphStyle("right", parent=BODY, alignment=TA_RIGHT)
RIGHT_BOLD = ParagraphStyle("right-bold", parent=BOLD, alignment=TA_RIGHT)
TITLE = ParagraphStyle("title", parent=BODY, fontName=FONT_BOLD, fontSize=13, leading=17)
CELL = ParagraphStyle("cell", parent=BODY, fontSize=8.5, leading=11.5)
CELL_RIGHT = ParagraphStyle("cell-right", parent=CELL, alignment=TA_RIGHT)
CELL_HEAD = ParagraphStyle("cell-head", parent=CELL, fontSize=7.5, textColor=MUTED)
CELL_HEAD_RIGHT = ParagraphStyle("cell-head-right", parent=CELL_HEAD, alignment=TA_RIGHT)


def _esc(value) -> str:
    return str(value or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _base(value, key: str) -> str:
    digits = {"flaeche": 2, "verbrauch": 2, "mea": 3, "direkt": 2}.get(key, 0)
    if key == "einheiten":
        digits = 2 if value != value.to_integral_value() else 0
    return fmt.number(value, digits)


def file_name(statement, share: nk.Share) -> str:
    """Name der Datei: lesbar und ohne Zeichen, die auf einer Freigabe stören."""
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in f"{share.unit_label}_{share.tenant}")
    while "__" in safe:
        safe = safe.replace("__", "_")
    period = (str(statement.period_end.year) if statement.period_start.year == statement.period_end.year
              else f"{statement.period_start.year}-{statement.period_end.year}")
    return f"Nebenkostenabrechnung_{period}_{safe.strip('_')}.pdf"


def _iban_short(iban: str) -> str:
    """IBAN im Schreiben nur mit den letzten vier Stellen."""
    plain = "".join(iban.split())
    return f"{plain[:4]} … {plain[-4:]}" if len(plain) > 10 else plain


def _time(share: nk.Share, result: nk.Result) -> str:
    if result.mode == "monate":
        return f"{fmt.number(share.weight, 2).removesuffix(',00')} von {fmt.number(result.weight, 2).removesuffix(',00')} Monaten"
    return f"{share.days} von {result.days} Tagen"


def _key_unit(key: str, result: nk.Result) -> str:
    return "Personenmonate" if key == "personen" and result.mode == "monate" else nk.KEY_UNITS[key]


def render(statement, share: nk.Share, result: nk.Result, sender: dict, *, receipts: list | None = None,
           today: date | None = None) -> bytes:
    """Das PDF für ein Mietverhältnis. sender: Stammdaten aus den Einstellungen (name, street, zip, city, phone,
    email, iban, bank). receipts: Positionen mit Belegnamen für die Anlage, oder None."""
    today = getattr(statement, "issued_on", None) or today or date.today()
    buffer = io.BytesIO()
    document = BaseDocTemplate(buffer, pagesize=A4, leftMargin=25 * mm, rightMargin=20 * mm, topMargin=20 * mm,
                               bottomMargin=20 * mm, title=f"Nebenkostenabrechnung {statement.house_name}",
                               author=sender.get("name") or "ImmobilienCenter")
    width = A4[0] - 45 * mm
    sender_line = " · ".join(part for part in (sender.get("name"), sender.get("street"),
                                               " ".join(p for p in (sender.get("zip"), sender.get("city")) if p)) if part)

    def first_page(canvas, doc):
        canvas.saveState()
        canvas.setFont(FONT, 7)
        canvas.setFillColor(MUTED)
        canvas.drawString(25 * mm, A4[1] - 45 * mm, sender_line[:110])
        canvas.setStrokeColor(LINE)
        canvas.setLineWidth(0.3)
        canvas.line(25 * mm, A4[1] - 46.5 * mm, 105 * mm, A4[1] - 46.5 * mm)
        canvas.line(5 * mm, A4[1] - 105 * mm, 9 * mm, A4[1] - 105 * mm)  # Falzmarke
        _footer(canvas, doc)
        canvas.restoreState()

    def _footer(canvas, doc):
        canvas.setFont(FONT, 7.5)
        canvas.setFillColor(MUTED)
        canvas.drawString(25 * mm, 11 * mm, f"Nebenkostenabrechnung {fmt.day(statement.period_start)} – "
                                            f"{fmt.day(statement.period_end)} · {statement.house_name} · {share.unit_label}")
        canvas.drawRightString(A4[0] - 20 * mm, 11 * mm, f"Seite {doc.page}")

    def later_page(canvas, doc):
        canvas.saveState()
        _footer(canvas, doc)
        canvas.restoreState()

    frame_first = Frame(25 * mm, 20 * mm, width, A4[1] - 68 * mm, id="first", leftPadding=0, rightPadding=0,
                        topPadding=0, bottomPadding=0)
    frame_later = Frame(25 * mm, 20 * mm, width, A4[1] - 40 * mm, id="later", leftPadding=0, rightPadding=0,
                        topPadding=0, bottomPadding=0)
    document.addPageTemplates([PageTemplate(id="first", frames=[frame_first], onPage=first_page, autoNextPageTemplate="later"),
                               PageTemplate(id="later", frames=[frame_later], onPage=later_page)])

    street = statement.street or statement.house_name
    to = share.address or {}
    names = to.get("names") or [share.tenant]
    address = [_esc(name) for name in names[:3]] + ([_esc(line) for line in to["lines"][:4]] if to.get("lines") else
                                                    [_esc(street), _esc(f"{statement.zip} {statement.city}".strip())])
    contact = [_esc(part) for part in (sender.get("name"), sender.get("street"),
                                       " ".join(p for p in (sender.get("zip"), sender.get("city")) if p),
                                       sender.get("phone") and f"Tel. {sender['phone']}", sender.get("email")) if part]
    head = Table([[Paragraph("<br/>".join(address), BODY),
                   Paragraph("<br/>".join(contact + [f"<br/>{fmt.day(today)}"]), ParagraphStyle("c", parent=SMALL, alignment=TA_RIGHT, fontSize=8.5, leading=12))]],
                 colWidths=[85 * mm, width - 85 * mm], rowHeights=[40 * mm])
    head.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                              ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 0)]))
    story = [head, Spacer(1, 8 * mm)]
    story.append(Paragraph(
        f"Nebenkostenabrechnung {fmt.day(statement.period_start)} – {fmt.day(statement.period_end)}", TITLE))
    story.append(Paragraph(_esc(f"{statement.house_name} · {share.unit_label}"), BODY))
    story.append(Spacer(1, 6 * mm))
    story.append(Paragraph(f"Guten Tag {_esc(' und '.join(names[:3]))},", BODY))
    story.append(Spacer(1, 2 * mm))
    partial = share.days < result.days
    story.append(Paragraph(
        "anbei erhalten Sie die Abrechnung der Betriebskosten für den oben genannten Zeitraum. "
        + (f"Ihr Nutzungszeitraum: {fmt.day(share.start)} – {fmt.day(share.end)} ({_time(share, result)}). "
           "Die Kosten sind entsprechend zeitanteilig berechnet." if partial
           else f"Ihr Nutzungszeitraum umfasst den gesamten Abrechnungszeitraum ({result.days} Tage)."), BODY))
    story.append(Spacer(1, 5 * mm))

    rows = [[Paragraph("Kostenart", CELL_HEAD), Paragraph("Gesamtkosten", CELL_HEAD_RIGHT),
             Paragraph("Umlageschlüssel", CELL_HEAD), Paragraph("Gesamt", CELL_HEAD_RIGHT),
             Paragraph("Ihr Anteil", CELL_HEAD_RIGHT), Paragraph("Ihr Betrag", CELL_HEAD_RIGHT)]]
    bold, bold_right = ParagraphStyle("s", parent=CELL, fontName=FONT_BOLD), ParagraphStyle("sr", parent=CELL_RIGHT,
                                                                                            fontName=FONT_BOLD)

    def row(line: nk.Line) -> list:
        direct = line.key == "direkt"
        return [Paragraph(_esc(line.name), CELL), Paragraph(fmt.eur2(line.total), CELL_RIGHT),
                Paragraph(f"{nk.KEYS[line.key]}"
                          + ("" if direct else f" ({_esc(line.unit or _key_unit(line.key, result))})"), CELL),
                Paragraph("–" if direct else _base(line.base_total, line.key), CELL_RIGHT),
                Paragraph("–" if direct else _base(line.base, line.key), CELL_RIGHT),
                Paragraph(fmt.eur2(line.amount), CELL_RIGHT)]

    shown = [line for line in share.lines if line.shown]
    credits = [line for line in shown if line.credit]
    rows += [row(line) for line in shown if not line.credit]
    bands = []
    if credits:  # Gutschriften und Abzüge stehen unter den Kosten, wie in der Abrechnung von Hand
        bands.append(len(rows))
        rows.append([Paragraph("Betriebskosten", bold), "", "", "", "", Paragraph(fmt.eur2(share.gross), bold_right)])
        rows += [row(line) for line in credits]
    bands.append(len(rows))
    rows.append([Paragraph("Summe Ihrer Kosten", bold), "", "", "", "", Paragraph(fmt.eur2(share.costs), bold_right)])
    table = Table(rows, colWidths=[44 * mm, 25 * mm, 35 * mm, 19 * mm, 17 * mm, width - 140 * mm], repeatRows=1)
    table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LINEBELOW", (0, 0), (-1, 0), 0.6, INK),
        ("LINEBELOW", (0, 1), (-1, -2), 0.3, LINE), *[("BACKGROUND", (0, at), (-1, at), BAND) for at in bands],
        ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ("TOPPADDING", (0, 0), (-1, -1), 3.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
    ]))
    story.append(table)
    for note in dict.fromkeys(line.note for line in shown if line.note):
        story += [Spacer(1, 2 * mm), Paragraph(_esc(note), SMALL)]
    story.append(Spacer(1, 6 * mm))

    balance = share.balance
    outcome = "Guthaben zu Ihren Gunsten" if balance >= 0 else "Nachzahlung"
    head_rows = [[Paragraph("Summe Ihrer Kosten", BODY), Paragraph(fmt.eur2(share.costs), RIGHT)]]
    if credits:
        head_rows = [[Paragraph("Ihre Betriebskosten", BODY), Paragraph(fmt.eur2(share.gross), RIGHT)],
                     [Paragraph("abzüglich Gutschriften und Abzüge", BODY), Paragraph(fmt.eur2(-share.credits), RIGHT)]]
    summary = Table([
        *head_rows,
        [Paragraph("abzüglich Ihrer Vorauszahlungen", BODY), Paragraph(fmt.eur2(share.advances), RIGHT)],
        [Paragraph(outcome, BOLD), Paragraph(fmt.eur2(abs(balance)), RIGHT_BOLD)],
    ], colWidths=[width - 40 * mm, 40 * mm])
    summary.setStyle(TableStyle([
        ("LINEABOVE", (0, -1), (-1, -1), 0.6, INK), ("BACKGROUND", (0, -1), (-1, -1), BAND),
        ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story += [summary, Spacer(1, 6 * mm)]

    bank = ", ".join(part for part in (sender.get("iban") and f"IBAN {sender['iban']}", sender.get("bank")) if part)
    if balance > 0:
        closing = ("Das Guthaben überweisen wir Ihnen in den nächsten Tagen auf "
                   + (f"Ihr Konto {_esc(_iban_short(to['iban']))}." if to.get("iban") else "das uns bekannte Konto."))
    elif balance < 0:
        closing = ("Bitte überweisen Sie die Nachzahlung innerhalb von 30 Tagen"
                   + (f" auf das Konto {_esc(bank)}." if bank else "."))
    else:
        closing = "Die Abrechnung ist ausgeglichen; es ist nichts zu zahlen."
    story.append(Paragraph(closing, BODY))
    story.append(Spacer(1, 2 * mm))
    advance_from = getattr(statement, "advance_from", None)
    if advance_from and share.advance_new:
        story.append(Paragraph(
            "Neuberechnung der Vorauszahlung: Aus den Kosten dieser Abrechnung"
            + (f" und einer erwarteten Erhöhung von {fmt.number(statement.advance_pct, 1)} %" if statement.advance_pct else "")
            + f" ergibt sich ab dem {fmt.day(advance_from)} eine monatliche Vorauszahlung von "
              f"<b>{fmt.eur2(share.advance_new)}</b>. Bitte passen Sie Ihre Zahlung entsprechend an.", BODY))
        story.append(Spacer(1, 2 * mm))
    story.append(Paragraph(
        "Die Belege zu dieser Abrechnung können Sie nach Absprache einsehen. Einwendungen gegen die Abrechnung sind "
        "innerhalb von zwölf Monaten nach Zugang mitzuteilen (§ 556 Abs. 3 BGB).", BODY))
    story.append(Spacer(1, 6 * mm))
    story.append(Paragraph("Mit freundlichen Grüßen", BODY))
    story.append(Spacer(1, 8 * mm))
    story.append(Paragraph(_esc(sender.get("name") or ""), BODY))

    if receipts:
        story.append(PageBreak())
        story.append(Paragraph("Anlage: Belegübersicht", TITLE))
        story.append(Paragraph(_esc(f"{statement.house_name} · {fmt.day(statement.period_start)} – "
                                    f"{fmt.day(statement.period_end)}"), BODY))
        story.append(Spacer(1, 5 * mm))
        lines = [[Paragraph("Kostenart", CELL_HEAD), Paragraph("Gesamtkosten", CELL_HEAD_RIGHT),
                  Paragraph("Umlagefähig", CELL_HEAD), Paragraph("Beleg", CELL_HEAD)]]
        for item in receipts:
            lines.append([Paragraph(_esc(item.name), CELL), Paragraph(fmt.eur2(item.amount), CELL_RIGHT),
                          Paragraph("ja" if item.allocable else "nein", CELL),
                          Paragraph(_esc(item.document_name) if item.document_name else "–", CELL)])
        listing = Table(lines, colWidths=[52 * mm, 26 * mm, 22 * mm, width - 100 * mm], repeatRows=1)
        listing.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LINEBELOW", (0, 0), (-1, 0), 0.6, INK),
            ("LINEBELOW", (0, 1), (-1, -1), 0.3, LINE), ("LEFTPADDING", (0, 0), (-1, -1), 3),
            ("RIGHTPADDING", (0, 0), (-1, -1), 3), ("TOPPADDING", (0, 0), (-1, -1), 3.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
        ]))
        story.append(listing)
    document.build(story)
    return buffer.getvalue()
