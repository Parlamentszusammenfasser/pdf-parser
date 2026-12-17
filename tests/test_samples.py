"""Regression tests against real-world sample PDFs.

``tests/samples/by`` holds one Bavarian PDF per layout case, ``tests/samples/bw`` the
Baden-Württemberg PDFs that broke scraper-bw, ``tests/samples/sh`` a Schleswig-Holstein
synopsis (see their READMEs).
"""

import re
import subprocess
import sys
import textwrap
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from pazufa_pdf_parser import BlockKind, OcrMode, ParseOptions, PdfDocument, parse, render
from pazufa_pdf_parser._pipeline.pipeline import Pipeline

pytestmark = pytest.mark.samples

BY_DIR = Path(__file__).parent / "samples" / "by"
# these have pages the parser OCRs; without tesseract their text is missing or incomplete
BY_OCR = {
    "drs-staatsvertrag-bilingual-rotated-maps.pdf",
    "letter-image-letterhead-ocr-merge.pdf",
    "scan-garbled-font.pdf",
    "scan-letter-continuation-page.pdf",
    "scan-letter.pdf",
    "scan-reading-order.pdf",
    "scan-rotate-270-footer-logo.pdf",
    "scan-rotate-270.pdf",
    "scan-rotate-90.pdf",
    "scan-statement-sidebar.pdf",
    "statement-ti-ligature-mixed-scan.pdf",
}
BW_DIR = Path(__file__).parent / "samples" / "bw"
BW_OCR = {"drs-17-1104-garbled-146p.pdf", "drs-17-1201-ascii-shift.pdf", "drs-17-6014-garbled-annex.pdf"}
BW_SLOW = {"drs-17-1104-garbled-146p.pdf"}  # 131 OCR pages, ~30 s
SH_DIR = Path(__file__).parent / "samples" / "sh"


def _params(directory, ocr, slow=frozenset()):
    return [
        pytest.param(
            p.name,
            marks=[m for m, on in ((pytest.mark.ocr, p.name in ocr), (pytest.mark.slow, p.name in slow)) if on],
            id=p.stem,
        )
        for p in sorted(directory.glob("*.pdf"))
    ]


BY_SAMPLES = _params(BY_DIR, BY_OCR)
BW_SAMPLES = _params(BW_DIR, BW_OCR, BW_SLOW)
SH_SAMPLES = _params(SH_DIR, set())

_cache: dict[str, object] = {}


def _path(name):
    return next(d / name for d in (BY_DIR, BW_DIR, SH_DIR) if (d / name).exists())


def sample(name):
    if name not in _cache:
        _cache[name] = parse(_path(name))
    return _cache[name]


@pytest.mark.parametrize("name", [*BY_SAMPLES, *BW_SAMPLES, *SH_SAMPLES])
def test_renders_and_round_trips(name):
    d = sample(name)
    assert not [i for i in d.report.issues if i.severity == "error"]
    assert all(b.text for b in d.blocks)  # column joins in plpr 18/10 left empty blocks behind
    for fmt in ("raw", "txt", "html", "json"):
        assert render(d, fmt).strip()
    assert PdfDocument.from_json(d.to_json()) == d


def test_clean_drucksache():
    # best case: a born-digital BY Drucksache whose text must come out exactly clean
    txt = render(sample("drs-clean.pdf"), "txt")
    assert "Drucksache 19/9342" not in txt  # masthead of p. 1 and running header of pp. 2-3 removed
    assert "Seite" not in txt
    assert "Drucksachen, Plenarprotokolle" not in txt  # page-1 footer removed
    assert txt.rstrip().endswith("I. Vizepräsident")
    assert "Dieses Gesetz tritt am 1. Januar 2026 in Kraft." in txt
    created = datetime(2025, 12, 11, 12, 48, 19, tzinfo=timezone(timedelta(hours=1)))
    assert sample("drs-clean.pdf").metadata.created == created


_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


@pytest.mark.parametrize(
    "name,sources,anchors",
    [
        ("drs-17-0273-clean.pdf", {"text": 4}, ["A. Zielsetzung"]),
        pytest.param(
            "drs-17-1201-ascii-shift.pdf",
            {"text": 1, "ocr": 4},
            ["Änderungsantrag"],
            marks=pytest.mark.ocr,
        ),
        pytest.param(
            "drs-17-1104-garbled-146p.pdf",
            {"text": 15, "ocr": 131},
            ["Empfehlung und Bericht"],
            marks=[pytest.mark.ocr, pytest.mark.slow],
        ),
        pytest.param(
            "drs-17-6014-garbled-annex.pdf",
            {"text": 1, "ocr": 2},
            ["Städtetag Baden-Württemberg", "Beamtenbund"],
            marks=pytest.mark.ocr,
        ),
    ],
    ids=["clean", "ascii-shift", "garbled-146p", "garbled-annex"],
)
def test_bw_drucksache_text(name, sources, anchors):
    # BW annexes embed fonts with broken ToUnicode maps (ASCII +29 shift, Latin-Extended mojibake)
    d = sample(name)
    assert Counter(p.source.value for p in d.pages) == sources
    txt = render(d, "txt")
    assert all(a in txt for a in anchors)
    assert not _CONTROL.search(txt)
    assert not re.search(r"[\u0100-\u024f]{3}", txt)
    assert "Landtag von Baden-Württemberg Drucksache" not in txt  # running header


@pytest.mark.ocr
def test_bw_ascii_shift_pages_keep_their_number():
    # each Änderungsantrag carries its own number "17/1201-N" in the shifted font
    d = sample("drs-17-1201-ascii-shift.pdf")
    assert d.pages[0].source.value == "text"
    for p in d.pages[1:]:
        assert p.source.value == "ocr"
        assert set(re.findall(r"17/1201-\d+", d.text(pages=[p.number]))) == {f"17/1201-{p.number - 1}"}


@pytest.mark.parametrize("drop", [True, False], ids=["dropped", "kept"])
@pytest.mark.parametrize(
    "name", ["drs-17-1201-ascii-shift.pdf", "drs-17-6014-garbled-annex.pdf"], ids=["shift", "annex"]
)
def test_garbled_text_left_without_ocr(name, drop):
    # "%DGHQ" is "Baden" in the fonts shifted by ASCII +29; the Landtag's own header is set in a clean font
    d = parse(_path(name), ParseOptions(ocr=OcrMode.NEVER, drop_garbled_text=drop))
    assert ("%DGHQ" in render(d, "txt")) is not drop
    assert "%DGHQ" in render(d, "raw")
    assert any(p.needs_ocr for p in d.pages) and not d.pages[0].needs_ocr  # page 1 is clean
    assert all("Landtag von Baden-Württemberg" in p.furniture_text() for p in d.pages)
    if name == "drs-17-1201-ascii-shift.pdf":
        assert ("6HLWH" in d.pages[1].furniture_text()) is not drop  # the running "Seite" header, shifted too


@pytest.mark.parametrize(
    "name,issued",
    [
        ("drs-17-0273-clean.pdf", "Eingegangen: 22.6.2021 / Ausgegeben: 25.6.2021"),
        pytest.param("drs-17-1201-ascii-shift.pdf", "Ausgegeben: 7.1.2022", marks=pytest.mark.ocr),
        pytest.param("drs-17-6014-garbled-annex.pdf", "Ausgegeben: 4.1.2024", marks=pytest.mark.ocr),
    ],
    ids=["clean", "ascii-shift", "garbled-annex"],
)
def test_bw_drucksache_footer(name, issued):
    # scraper-bw reads the issue date from the page-1 footer, which is furniture with its two columns intact
    page = sample(name).pages[0]
    assert issued in page.furniture_text()
    assert "Der Landtag druckt auf Recyclingpapier, ausgezeichnet mit dem Umweltzeichen" in page.furniture_text()
    assert "Ausgegeben" not in page.text() and "Recyclingpapier" not in page.text()


def _numbers(first, last):
    return [str(n) for n in range(first, last + 1)]


@pytest.mark.parametrize(
    "name,printed",
    [
        ("plpr-18-10.pdf", ["II", *_numbers(259, 305)]),  # page-number lines
        ("protokollauszug-24p.pdf", _numbers(1, 23)),  # "… 19. Wahlperiode 1"
        ("gvbl-landscape-tables.pdf", _numbers(178, 204)),  # "178 Bayerisches …", "… 179", also beside a sideways table
        ("plenum-tagesordnung.pdf", _numbers(2, 23)),  # "Bayerischer Landtag Seite 2"
        ("drs-clean.pdf", _numbers(2, 3)),  # "Drucksache 19/9342 … Seite 2"
        ("drs-17-0273-clean.pdf", _numbers(2, 4)),  # constant "Drucksache 17 / 273" is no page number
        ("drs-20-3769-synopsis.pdf", _numbers(2, 6)),
        ("gbl-2026-12.pdf", ["2"]),  # "Seite 2 von 2"
        ("to-18-14-speaking-times.pdf", _numbers(2, 3)),
        ("letter-sidebar.pdf", _numbers(2, 4)),
        ("statement-toc-dot-leaders.pdf", _numbers(2, 10)),
        ("statement-page-break.pdf", ["2"]),  # "… | Seite 2 von 2" in the header
        ("email-forwarded-with-statement.pdf", ["2", "1", "2", "3"]),  # the attached statement counts from 1
        pytest.param(
            "drs-17-1201-ascii-shift.pdf",
            _numbers(2, 5),
            marks=pytest.mark.ocr,
        ),
        pytest.param("drs-17-6014-garbled-annex.pdf", ["14", "19"], marks=pytest.mark.ocr),  # pages of an annex
        ("drs-18-0623-anhoerung-table.pdf", ["64", "65"]),  # beside a sideways table
    ],
    ids=[
        "page-number-line",
        "closing-header",
        "alternating-header",
        "seite",
        "seite-in-header",
        "constant-number",
        "synopsis",
        "seite-von",
        "agenda",
        "letter",
        "statement",
        "seite-von-in-header",
        "attachment",
        "ascii-shift",
        "annex",
        "sideways-page",
    ],
)
def test_printed_pages(name, printed):
    # scraper-bw maps protocol agenda items to PDF pages by the printed page number; page 1 has its own test
    pages = sample(name).pages
    assert [p.printed_page for p in pages[1:]] == printed
    assert all(len([b for b in p.blocks if b.kind is BlockKind.PAGE_NUMBER]) <= 1 for p in pages)


@pytest.mark.parametrize(
    "name,printed",
    [
        ("drs-clean.pdf", None),  # mastheads carry no number
        ("protokollauszug-24p.pdf", None),  # unnumbered cover sheet
        ("plenum-tagesordnung.pdf", None),
        ("drs-20-3769-synopsis.pdf", None),
        ("gbl-2026-12.pdf", None),
        ("statement-page-break.pdf", "1"),
        ("email-forwarded-with-statement.pdf", "1"),
        ("plpr-18-10.pdf", "I"),
        ("drs-17-0273-clean.pdf", "1"),  # closes the "Ausgegeben: …" footer row
        ("letter-sidebar.pdf", "1"),
        ("gvbl-landscape-tables.pdf", "177"),
    ],
    ids=[
        "masthead",
        "cover",
        "agenda",
        "synopsis",
        "gesetzblatt",
        "seite-von-in-header",
        "e-mail",
        "protocol",
        "bw-drucksache",
        "letter",
        "gvbl",
    ],
)
def test_first_printed_page(name, printed):
    assert sample(name).pages[0].printed_page == printed


def test_bw_protocol_speech_stays_in_body():
    assert "Präsident Thomas Strobl: Guten Morgen" in _txt("plpr-18-10.pdf")


@pytest.mark.parametrize(
    "name,page,line,last_page",
    [
        ("drs-17-0273-clean.pdf", 1, "Landtag von Baden-Württemberg Drucksache 17 / 273", None),
        ("drs-17-0273-clean.pdf", 1, "Landtag von Baden-Württemberg Drucksache 17 / 273", 1),  # nothing repeats it
        ("drs-clean.pdf", 1, "19. Wahlperiode 10.12.2025 Drucksache 19/9342", None),
        ("drs-clean.pdf", 2, "Drucksache 19/9342 Bayerischer Landtag 19. Wahlperiode", None),
        (
            "plpr-18-10.pdf",
            3,
            "Landtag von Baden-Württemberg – 18. Wahlperiode – 10. Sitzung – Donnerstag, 23. Juli 2026",
            None,
        ),
        ("drs-20-3769-synopsis.pdf", 2, "Drucksache 20/3769 Schleswig-Holsteinischer Landtag – 20.Wahlperiode", None),
        ("protokollauszug-24p.pdf", 2, "41. Plenum, 04.02.2025 Bayerischer Landtag – 19. Wahlperiode", None),
        ("gbl-2026-12.pdf", 2, "Seite 2 von 2", None),
        ("email-forwarded-with-statement.pdf", 3, "1 von 3", None),  # above a four-line footer
        ("drs-18-0623-anhoerung-table.pdf", 2, "Landtag von Baden-Württemberg Drucksache 18 / 623", None),
    ],
    ids=[
        "bw-masthead",
        "bw-masthead-first-page-only",
        "by-masthead",
        "by-running-header",
        "protocol-header",
        "synopsis-header",
        "header-beside-number",
        "seite-von",
        "page-number-above-footer",
        "beside-sideways-table",
    ],
)
def test_furniture_text(name, page, line, last_page):
    # scraper-bw trusts the printed "Ausgegeben" date only below the Drucksache's own header
    d = sample(name) if last_page is None else parse(_path(name), ParseOptions(ocr=OcrMode.NEVER, last_page=last_page))
    p = d.pages[page - 1]
    assert line in p.furniture_text().splitlines()
    assert line not in p.text()


def test_bw_protocol_toc_entries_joined():
    txt = _txt("plpr-18-10.pdf")
    toc = txt[: txt.index("Präsident Thomas Strobl: Guten Morgen")]
    # "Staats-" / "vertragsentwürfe" ends one paragraph and starts the next
    assert not re.search(r"[a-zäöüß]-\n\n[a-zäöüß]", toc)


def test_bw_agenda_order():
    txt = _txt("to-18-14-speaking-times.pdf")
    first_item = txt.index("1. Antrag der Fraktion der AfD")
    assert "Begründung:" not in txt[:first_item] and "Aussprache:" not in txt[:first_item]
    # the 7 pt gutter beside TOP 7 and the two-line speaking times of TOP 5 still split the columns
    assert "geschlechtsspezifischer und häuslicher Gewalt" in txt
    assert "dem Land Rheinland-Pfalz und dem Saarland" in txt


@pytest.mark.parametrize(
    "name,item,times,next_item",
    [
        ("to-18-14-speaking-times.pdf", "1. Antrag der Fraktion", "Begründung: 5 Min.", "2. Aktuelle Debatte"),
        ("to-18-14-speaking-times.pdf", "5. Zweite Beratung", "Allgemeine Aussprache:", "6. Erste Beratung"),
        ("to-17-67-hinweis-box.pdf", "1. Große Anfrage", "Schlusswort: 5 Min.", "2. Zweite Beratung"),
        ("to-17-100-sub-items.pdf", "2. a) Bericht", "Zu a):", "3. Antrag"),
        ("to-17-135-29-items.pdf", "6. Wahl von Mitgliedern", "Offene Wahl", "7. Wahl der"),
        ("to-17-135-29-items.pdf", "10. Erste Beratung", "Begründung durch die", "11. Erste Beratung"),
        ("plenum-tagesordnung.pdf", "1. Aktuelle Stunde", "Beginn 9:00 Uhr", "2. Abstimmung"),
    ],
    ids=[
        "bw-18-14-top-1",
        "bw-18-14-top-5",
        "bw-17-67",
        "bw-17-100-sub-items",
        "bw-17-135-wahl",
        "bw-17-135-top-10",
        "by",
    ],
)
def test_agenda_times_follow_their_item(name, item, times, next_item):
    # #8: an agenda's time and speaking-time column belongs to the item it starts beside
    txt = _txt(name)
    start = txt.index(item)
    assert start < txt.index(times, start) < txt.index(next_item, start)


@pytest.mark.parametrize(
    "name,line",
    [
        ("to-17-135-29-items.pdf", "16. Beschlussempfehlung und Bericht des Ausschusses für"),
        ("to-18-14-speaking-times.pdf", "11:05 bis 12:05 Uhr"),
        ("to-18-14-speaking-times.pdf", "15:20 bis 15:50 Uhr"),
    ],
    ids=["item-atop-page", "time-slot-page-1", "time-slot-page-2"],
)
def test_bw_agenda_lines_at_page_edges_kept(name, line):
    # pp. 4–7 of 17/135 start with items of the same wording; pp. 1–2 of 18/14 end with a time slot
    assert line in _txt(name).splitlines()


def test_bw_gesetzblatt_law_text():
    # scraper-bw #27 kept only the signature page; the law is on page 1
    txt = _txt("gbl-2026-12.pdf")
    assert "Gesetz zur Änderung des Juristenausbildungsgesetzes" in txt
    assert "Dieses Gesetz tritt am Tag nach seiner Verkündung in Kraft." in txt
    assert "Seite 2 von 2" not in txt


def test_bw_gesetzblatt_page_2():
    txt = _txt("gbl-2026-12.pdf")
    assert "Jahrgang 2026" not in txt
    assert txt.index("Strobl") < txt.index("Dr. Bayaz")


def test_bw_anhoerung_table_read_cell_by_cell():
    # #47: the landscape Anhörung synopsis has gutters narrower than one em; its rules give rows and cells
    txt = _txt("drs-18-0623-anhoerung-table.pdf")
    assert "vom 14. Februar 2026 vereinbarte Mindestbetrag in Höhe von 100 Euro müsse" in txt
    row = [
        "Lfd. Nr.",
        "Gewerkschaft/ Verband",  # a cell's padding is no gap between its border and the words
        "BBW Beamtenbund",
        "Zu Artikel 1",
        "Der in der Tarifeinigung",
        "Im Gesetzentwurf nicht",
        "Der Gesetzentwurf hat",
    ]
    assert sorted(row, key=txt.index) == row
    assert "A 7 511,38 493,74 476,13" in txt  # a Besoldungstabelle row stays one line


@pytest.mark.ocr
@pytest.mark.slow
def test_bw_haushalt_table_amount_follows_its_row():
    # 17/1104 p. 92: the Änderungsantrag table strokes the borders of each row as one path; the amount reads after
    # the title it changes, and the date of the motion stays below the table
    page = sample("drs-17-1104-garbled-146p.pdf").pages[91]
    txt = "\n".join(b.text for b in page.blocks)
    row = ["Zweckbestimmung", "Zuschüsse für den Erhalt", "zu setzen 3.000,0", "22.11.2021"]
    assert sorted(row, key=txt.index) == row


@pytest.mark.ocr
def test_letter_signatures_side_by_side_read_left_first():
    # the two signatories pair up line for line in one size, so neither is a sidebar
    txt = _txt("scan-rotate-270-footer-logo.pdf")
    assert txt.index("Franz Xaver") < txt.index("Frank Hüpers")


def test_bavarian_report():
    txt = _txt("drs-beschlussempfehlung-ablehnung.pdf")
    assert "Ablehnung empfohlen." in txt  # letter-spaced "A b l e h n u n g" collapsed
    assert "Parlamentsfragen" in txt  # soft hyphen at line end


def test_synopsis_report():
    d = Pipeline().run(SH_DIR / "drs-20-3769-synopsis.pdf")
    assert any(r.synopsis for p in d.pages if p.layout for r in p.layout.iter_regions())
    txt = _txt("drs-20-3769-synopsis.pdf")
    assert "Schleswig-Holsteinischer Landtag – 20.Wahlperiode" not in txt  # running header removed


def test_protocol_header_removed():
    assert "Protokollauszug" not in _txt("protokollauszug-24p.pdf")


def test_email_ligatures_kept():
    txt = _txt("email-attached-letter-ligatures.pdf")
    assert "künftig" in txt and "Schritte" in txt  # ligature components kept


def _txt(name):
    return render(sample(name), "txt")


@pytest.mark.ocr  # four of the five are scans; without OCR their text is empty and the test proves nothing
def test_footers_removed_from_samples():
    assert "WIRTSCHAFTSMACHT" not in _txt("scan-rotate-270-footer-logo.pdf")
    assert "WIRTSCHAFTSMACHT" not in _txt("scan-letter-continuation-page.pdf")
    assert "Landesvorstand" not in _txt("scan-reading-order.pdf")
    assert "Tagesordnungen der Vollversammlung" not in _txt("drs-beschlussempfehlung-ablehnung.pdf")
    assert "www.freie-wohlfahrtspflege-bayern.de" not in _txt("scan-statement-sidebar.pdf")


def test_bottom_of_page_content_kept():
    assert "Pfad der Vernunft" in _txt("protokollauszug-24p.pdf")
    assert "Sie streuen den Leuten Sand in die Augen" in _txt("protokollauszug-24p.pdf")
    assert "cc) Nummer 3 wird gestrichen." in _txt("drs-20-3769-synopsis.pdf")
    assert "Sehr geehrte Damen und Herren," in _txt("email-outlook-forwarded.pdf")
    d = sample("email-attached-letter-ligatures.pdf")
    assert sum(1 for b in d.blocks if b.kind.value == "footnote") >= 2


@pytest.mark.parametrize(
    "name,line",
    [
        ("letter-sidebar.pdf", "Portalen (bspw. UVP Portal, UVP- Verbund)"),
        ("email-forwarded-with-statement.pdf", "auch auf weitere grundsätzliche Herausforderungen"),
        ("drs-20-3769-synopsis.pdf", "c) Der bisherige Absatz 2 wird zu Absatz 3."),
    ],
    ids=["below-sidebar-gutter", "justified-email", "synopsis-cell"],
)
def test_justified_line_stays_in_its_paragraph(name, line):
    # a wide word gap is no gutter, even where the words after it happen to line up with a column or tab stop
    assert line in _txt(name)


@pytest.mark.slow
def test_mutated_samples_neither_crash_nor_hang():
    # pdfium runs in the caller's process: a memory bug on a hostile file would take it down, a hang block it
    script = textwrap.dedent("""
        import random, sys
        from pathlib import Path
        from pazufa_pdf_parser import OcrMode, ParseOptions, PazufaError, parse

        rng = random.Random(52)
        for path in sys.argv[1:]:
            data = Path(path).read_bytes()
            for n in range(8):
                mutant = bytearray(data)
                for _ in range(rng.randint(1, 16)):
                    mutant[rng.randrange(len(mutant))] = rng.randrange(256)
                print(path, n, flush=True)
                try:
                    parse(bytes(mutant), ParseOptions(ocr=OcrMode.NEVER))
                except PazufaError:
                    pass
    """)
    slow = {"drs-17-1104-garbled-146p.pdf", "plpr-18-10.pdf"}  # 146 and 49 pages, seconds per mutant
    paths = [str(p) for p in sorted(Path(__file__).parent.glob("samples/*/*.pdf")) if p.name not in slow]
    r = subprocess.run([sys.executable, "-c", script, *paths], capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, f"last mutant: {r.stdout.splitlines()[-1:]}\n{r.stderr[-2000:]}"
