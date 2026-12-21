"""Content-Security-Policy: Skripte nur aus eigenen Dateien, ohne 'unsafe-inline' und 'unsafe-eval'. Damit das trägt,
enthält keine Vorlage ein Skript oder ein on…-Attribut, und Alpine (CSP-Build) bekommt nur Ausdrücke, die ohne eval
auskommen und in denen kein Text vom Server steht."""

import re
from pathlib import Path

import pytest

import app as application
from tests.conftest import add_user, make_client

pytestmark = pytest.mark.anyio

WEB = Path(application.__file__).parent / "web"
TEMPLATES = sorted((WEB / "templates").glob("*.html"))
SCRIPTS = [WEB / "static" / "js" / "app.js", WEB / "static" / "js" / "theme.js"]

# Attribute, die Alpine auswertet: x-…, @ereignis, :attribut (mit Wert in Anführungszeichen)
ALPINE = re.compile(r"""(?<=[\s}])(x-[a-z]+(?:[:.][\w.:-]+)?|@[a-z][\w.:-]*|:[a-z][a-z-]*)=("[^"]*"|'[^']*')""")
SCRIPT_TAG = re.compile(r"<script\b([^>]*)>(.*?)</script\s*>", re.S | re.I)
HANDLER = re.compile(r"""(?<=[\s"'}])on[a-z]+\s*=\s*["'{]""", re.I)
# was der Parser des CSP-Builds nicht kennt oder nicht erreicht: Pfeilfunktionen, Anweisungsfolgen, Zeichenketten mit
# Platzhaltern, ?? und ?., zusammengesetzte Zuweisungen, Anweisungen und die Objekte des Browsers
FOREIGN = re.compile(r"=>|;\s*\S|`|\?\?|\?\.|[-+*/]=|\b(?:function|return|if|for|const|let|var|this|document|window|"
                     r"location|localStorage|fetch|Object|JSON|Math|encodeURIComponent)\b")


def directives(header: str) -> dict[str, list[str]]:
    parts = [part.split() for part in header.split(";") if part.strip()]
    return {part[0]: part[1:] for part in parts}


async def test_kopfzeile_laesst_skripte_nur_aus_dateien_zu(engine, tmp_path):
    await add_user(engine, "leserin")
    async with make_client(engine, tmp_path) as client:
        pages = [await client.get("/anmelden")]
        await client.login("leserin")
        pages.append(await client.get("/"))
        pages.append(await client.get("/gibt-es-nicht"))
        for page in pages:
            policy = page.headers["content-security-policy"]
            rules = directives(policy)
            assert rules["script-src"] == ["'self'"], policy
            assert rules["default-src"] == ["'self'"] and rules["object-src"] == ["'none'"]
            assert rules["base-uri"] == ["'self'"] and rules["form-action"] == ["'self'"]
            assert "unsafe-eval" not in policy
            # 'unsafe-inline' nur für Stile (style-Attribute der Diagramme), nirgends für Skripte
            assert [name for name, values in rules.items() if "'unsafe-inline'" in values] == ["style-src"]
            assert not any(name.startswith("script-src-") for name in rules)
            # die ausgelieferte Seite: jedes Skript ist eine eigene Datei
            tags = SCRIPT_TAG.findall(page.text)
            assert tags or page.status_code == 404
            for attributes, body in tags:
                assert re.search(r'\bsrc="/static/[^"]+"', attributes) and not body.strip(), (attributes, body)
            assert not HANDLER.search(page.text) and "javascript:" not in page.text
        home = pages[1].text
        assert 'src="/static/vendor/alpine-csp-' in home
        # der Farbmodus kommt als Angabe am Skript, nicht als Skript in der Seite
        assert re.search(r'<script src="/static/js/theme\.js\?v=[^"]*" data-theme-pref="[a-z]*" data-side></script>', home)
        assert (await client.get("/static/vendor/alpine-csp-3.17.5.min.js")).status_code == 200


def test_keine_vorlage_mit_skript_oder_ereignisattribut():
    assert len(TEMPLATES) > 30
    for path in TEMPLATES:
        source = path.read_text(encoding="utf-8")
        for attributes, body in SCRIPT_TAG.findall(source):
            assert re.search(r'\bsrc="/static/', attributes), f"{path.name}: Skript ohne Datei"
            assert not body.strip(), f"{path.name}: Skript in der Seite: {body.strip()[:60]}"
        assert source.lower().count("<script") == len(SCRIPT_TAG.findall(source)), f"{path.name}: offenes <script>"
        found = HANDLER.search(source)
        assert not found, f"{path.name}: on…-Attribut bei „{source[max(found.start() - 40, 0):found.end() + 20]}“"
        assert "javascript:" not in source.lower(), f"{path.name}: Adresse mit javascript:"


def test_alpine_ausdruecke_ohne_text_vom_server_und_ohne_eval():
    registered = set(re.findall(r'Alpine\.data\("(\w+)"', SCRIPTS[0].read_text(encoding="utf-8")))
    assert {"icShell", "icNk", "icWork", "icRights"} <= registered
    used, count = set(), 0
    for path in TEMPLATES:
        source = path.read_text(encoding="utf-8")
        # eine Komponente ohne Namen (x-data allein) wäre ein freier Ausdruck
        assert not re.search(r"(?<=[\s}])x-data(?=[\s>])", source), f"{path.name}: x-data ohne Komponente"
        for name, quoted in ALPINE.findall(source):
            value = quoted[1:-1]
            where = f'{path.name}: {name}="{value[:80]}"'
            count += 1
            # Angaben des Servers gehören in data-Attribute: Im Ausdruck würden sie ausgewertet
            assert "{{" not in value and "{%" not in value, f"{where}: Text vom Server im Ausdruck"
            if name == "x-data":
                assert value in registered, f"{where}: keine Komponente aus app.js"
                used.add(value)
            elif name not in ("x-ref", "x-for"):
                assert not FOREIGN.search(value), f"{where}: kennt der CSP-Build nicht"
            if name == "x-for":
                assert not FOREIGN.search(value.split(" in ", 1)[1]), f"{where}: kennt der CSP-Build nicht"
    assert count > 150  # die Suche findet die Ausdrücke noch
    assert used == registered, f"ohne Vorlage: {sorted(registered - used)}"


def test_eigene_skripte_ohne_eval():
    for path in SCRIPTS:
        source = path.read_text(encoding="utf-8")
        assert not re.search(r"\beval\s*\(|new\s+Function\b|setTimeout\s*\(\s*[\"'`]|\.setAttribute\(\s*[\"']on", source), path.name
