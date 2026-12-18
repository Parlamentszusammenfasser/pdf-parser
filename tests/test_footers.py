"""Second-pass footer detection (layout.footers) and the furniture/flow steps."""

from dataclasses import replace

import pytest

from conftest import NO_OCR
from pazufa_pdf_parser import BlockKind, parse, render
from pazufa_pdf_parser._pipeline.extract.pdf import plausible_size
from pazufa_pdf_parser._pipeline.layout.footers import footer_score, lexicon_hits, zone_page_number
from pazufa_pdf_parser._pipeline.model import BBox
from pazufa_pdf_parser._pipeline.pipeline import Pipeline
from pdfgen import T, make_pdf, paragraph

PROSE = [
    "Der Ausschuss hat den Gesetzentwurf in seiner Sitzung beraten und",
    "mit großer Mehrheit die Annahme in der vorliegenden Fassung empfohlen.",
    "Die Beratungen werden in der kommenden Woche im Plenum fortgesetzt.",
]


def body(y=100):
    return paragraph(70, y, PROSE, 11)


def footer_lines(doc):
    """(page, first line) of every footer block."""
    return [(b.page, b.text.split("\n")[0]) for b in doc.blocks if b.kind is BlockKind.FOOTER]


def test_single_page_small_footer_note_removed():
    pdf = make_pdf([body() + [T(70, 790, "Drucksachen sind im Internet unter www.landtag.example abrufbar.", 8)]])
    d = parse(pdf, NO_OCR)
    assert footer_lines(d) == [(1, "Drucksachen sind im Internet unter www.landtag.example abrufbar.")]
    assert "abrufbar" not in render(d, "txt")
    assert "abrufbar" in render(d, "raw")


def test_first_page_only_letter_footer_removed():
    p1 = body() + [
        T(70, 780, "Geschäftsführer: Dr. Max Muster · Registergericht München VR 12345", 7),
        T(70, 790, "Bankverbindung: Sparkasse · IBAN DE89 3704 0044 0532 0130 00", 7),
    ]
    p2 = body() + [T(70, 300, "Mit freundlichen Grüßen", 11)]
    d = parse(make_pdf([p1, p2]), NO_OCR)
    assert {n for n, _ in footer_lines(d)} == {1}
    txt = render(d, "txt")
    assert "Registergericht" not in txt and "IBAN" not in txt
    assert "Mit freundlichen Grüßen" in txt


def test_varying_logo_text_is_detected_by_tolerant_repetition():
    logos = ["DAS HANDWERK", "DAS HANZWERK", "DAS"]  # OCR reads the logo differently on every page
    pages = [body() + [T(400, 780, logo, 16, True)] for logo in logos]
    d = parse(make_pdf(pages), NO_OCR)
    # pages 1/2 are similar enough for the repetition pass in `layout`; page 3 ("DAS")
    # is only caught by the token-tolerant second pass
    assert all(any(b.kind is BlockKind.FOOTER for b in p.blocks) for p in d.pages)
    assert (3, "DAS") in footer_lines(d)
    assert "DAS" not in render(d, "txt")


SPEECH = [f"Zeile {i} eines langen Redebeitrags, der bis an den Blattrand reicht und weitergeht." for i in range(50)]


def test_text_running_to_page_bottom_is_kept():
    d = parse(make_pdf([paragraph(70, 60, SPEECH, 11, 1.3)]), NO_OCR)
    assert footer_lines(d) == []
    assert "Zeile 49" in render(d, "txt")


FULL_PAGE = [t for i in range(12) for t in paragraph(70, 60 + 54.5 * i, PROSE, 11)]
FULL_PAGE_FOOT = 60 + 54.5 * 11 + 2 * 14.85 + 11 + 14  # 14 pt below the last paragraph: closer than a clear gap
ONE_PARAGRAPH_PAGE = paragraph(70, 66, SPEECH[:43], 11)  # ends as close above the footer


@pytest.mark.parametrize(
    "full_page, last_line, size, others_at, footer",
    [
        (FULL_PAGE, "Seite", 8, FULL_PAGE_FOOT, True),
        (ONE_PARAGRAPH_PAGE, "Seite", 8, FULL_PAGE_FOOT, True),
        (FULL_PAGE, "Seite", 8, 800, False),
        (FULL_PAGE, "10 km", 8, FULL_PAGE_FOOT, False),
        # body text in the band: the figures look like a logo, "1201" like the "1104" of other pages' footers
        (FULL_PAGE, "Kap. 1201: (+1,0) / (-2,5)", 11, FULL_PAGE_FOOT, False),
    ],
    ids=["running-footer", "under-one-paragraph", "repeated-elsewhere", "map-scale", "body-line"],
)
def test_footer_close_under_a_page_set_full(full_page, last_line, size, others_at, footer):
    # 17/1104 p. 105: no clear gap sets the footer OCR reads as "Seite" apart from the body; only small print where
    # other pages print their footers is told from it, and no footnote (BY Staatsvertrag map scale)
    # the full page comes first, before the pages whose footers mark the band
    pages = [full_page + [T(400, FULL_PAGE_FOOT, last_line, size)]]
    pages += [body() + [T(400, others_at, f, 8)] for f in ("Seite l vonl", "Drucksache 17/1104 · Seite 1")]
    d = parse(make_pdf(pages), NO_OCR)
    assert ((1, last_line) in footer_lines(d)) is footer
    assert (last_line in d.text(pages=[1])) is not footer
    assert not [b for b in d.pages[0].blocks if b.kind is BlockKind.FOOTNOTE]


def test_text_close_under_pages_set_full_is_no_page_bottom():
    # BY Tagesordnung: items end in "Im federführenden Ausschuss …" at many page bottoms, mostly close under the
    # body; only text a gap sets apart counts as the bottom another page repeats
    item = "Im federführenden Ausschuss für Bildung und Kultus waren Berichterstatter: {}"
    pages = [body() + [T(70, 700, item.format("Oskar Atzinger"), 10)]]
    # one paragraph shorter, so that the items stay above the band of running footers
    pages += [FULL_PAGE[:-3] + [T(70, FULL_PAGE_FOOT - 54.5, item.format(n), 10)] for n in ("Eva Ott", "Tim Pargent")]
    d = parse(make_pdf(pages), NO_OCR)
    assert item.format("Oskar Atzinger") in d.text(pages=[1])


def test_normal_body_paragraph_after_gap_is_kept():
    pdf = make_pdf(
        [
            body()
            + paragraph(70, 760, ["Wir bitten um Kenntnisnahme und stehen für Rückfragen gerne zur Verfügung."], 11)
        ]
    )
    d = parse(pdf, NO_OCR)
    assert footer_lines(d) == []
    assert "Kenntnisnahme" in render(d, "txt")


def test_footnotes_are_kept_and_do_not_break_the_flow():
    p1 = body() + paragraph(70, 400, ["Die Quote liegt bundesweit am niedrigsten.1 Hinzu kommt, dass die Träger"], 11)
    p1 += [T(70, 780, "1 Bertelsmann Stiftung (Hrsg.) (2026): Die Personalausstattungsquote in Kitas.", 8)]
    p2 = paragraph(70, 60, ["nur bei voller Belegung ausreichend finanziert werden."], 11)
    d = parse(make_pdf([p1, p2]), NO_OCR)
    notes = [b for b in d.blocks if b.kind is BlockKind.FOOTNOTE]
    assert len(notes) == 1 and notes[0].text.startswith("1 Bertelsmann")
    txt = render(d, "txt")
    assert "dass die Träger nur bei voller Belegung" in txt  # joined across the page break
    # each page keeps its own text; the footnote printed between the two halves follows the paragraph
    assert d.text(pages=[2]) == "nur bei voller Belegung ausreichend finanziert werden."
    assert d.text(pages=[1]).endswith(
        "dass die Träger\n\n1 Bertelsmann Stiftung (Hrsg.) (2026): Die Personalausstattungsquote in Kitas."
    )
    assert txt.index("ausreichend finanziert werden.") < txt.index("1 Bertelsmann Stiftung")


@pytest.mark.parametrize(
    "end,start,page1,page2,joined",
    [
        ("bittet die Träger", "nur bei voller Belegung", "die Träger", "nur bei", "die Träger nur bei"),
        ("Entwurfs zur Ände-", "rung des Gesetzes über", "zur Änderung", "des Gesetzes", "zur Änderung des Gesetzes"),
        (
            "die Mittel für die Aus-",
            "und Fortbildung der",
            "für die Aus-",
            "und Fortbildung",
            "die Aus- und Fortbildung",
        ),
    ],
    ids=["continued", "word-divided-at-the-break", "hyphen-kept"],
)
@pytest.mark.parametrize("blank", [0, 1], ids=["next-page", "past-a-blank-page"])
def test_paragraph_across_a_page_break_stays_on_its_pages(end, start, page1, page2, joined, blank):
    # page citations need each half on its page; a word divided at the break goes to the page it starts on
    p1 = body() + paragraph(70, 400, [f"Der Ausschuss empfiehlt nach eingehender Beratung {end}"], 11)
    p2 = paragraph(70, 60, [f"{start} die Finanzierung der Kindertagesstätten im Land."], 11)
    d = parse(make_pdf([p1, *[[]] * blank, p2]), NO_OCR)
    first = [b for b in d.pages[0].blocks if b.kind.is_body][-1]
    assert first.continues_on == 2 + blank and first.text.endswith(page1)
    assert d.pages[-1].text().startswith(page2)
    assert joined in d.text() and d.text(pages=[1]).endswith(page1)


def _bw_first_page(row_end):
    """BW Drucksache page 1: masthead date, body, dates row closed by the page number, two-column footer."""
    footer = [
        T(70, 776, "Drucksachen sind im Internet", 10),
        T(70, 785, "abrufbar: www.landtag.example", 10),
        T(300, 776, "Der Landtag druckt auf Recycling-", 10),
        T(300, 785, "papier mit dem Blauen Engel.", 10),
    ]
    masthead = [T(70, 75, "17. Wahlperiode", 14), T(400, 75, "22.6.2021", 14)]
    return masthead + body(200) + [T(70, 760, "Eingegangen: 22.6.2021 / Ausgegeben: 25.6.2021", 10), row_end] + footer


def test_first_page_footer_with_page_number_removed():
    # the footer text is barely smaller than the body; the page number closing its first row marks it
    d = parse(make_pdf([_bw_first_page(T(515, 757, "1", 14)), body(200) + [T(70, 757, "2", 14)]]), NO_OCR)
    furniture = d.pages[0].furniture_text()
    assert "Ausgegeben: 25.6.2021" in furniture and "Recyclingpapier mit dem Blauen Engel." in furniture
    assert "Ausgegeben" not in d.text() and "Recycling" not in d.text()
    assert [p.printed_page for p in d.pages] == ["1", "2"]


def test_numbered_zone_without_footer_text_is_kept():
    pdf = make_pdf([body() + [T(70, 760, "Die Kosten betragen insgesamt", 11), T(515, 760, "1", 11)]])
    d = parse(pdf, NO_OCR)
    assert footer_lines(d) == []
    assert "Die Kosten betragen insgesamt" in d.text()


def test_small_table_ending_in_numbers_is_kept():
    # statistics tables close the answers to Kleine Anfragen; a count is not the page number
    rows = [("Biberach", "12"), ("Bodenseekreis", "1"), ("Insgesamt", "13")]
    table = [t for i, (a, n) in enumerate(rows) for t in (T(70, 756 + 11 * i, a, 9), T(330, 756 + 11 * i, n, 9))]
    d = parse(make_pdf([body(690) + table]), NO_OCR)  # small print, but too close to the body for a footer
    assert footer_lines(d) == []
    assert "Bodenseekreis" in d.text()


def test_scaled_text_matrix_font_size():
    items = [T(70, 100 + i * 15, f"Zeile {i} mit skalierter Textmatrix", 11, tf_one=True) for i in range(3)]
    d = Pipeline().run(make_pdf([items]), NO_OCR)
    sizes = {round(w.size) for w in d.pages[0].words}
    assert sizes == {11}


def test_plausible_size():
    box = BBox(0, 0, 50, 11.5)
    assert plausible_size(1.0, box, 0) == 10.0
    assert plausible_size(10.5, box, 0) == 10.5
    assert plausible_size(48.0, box, 0) == 10.0


def test_scoring_helpers():
    from pazufa_pdf_parser._pipeline.model import Block, Line, Word

    def blk(text, size):
        w = Word(text, BBox(70, 780, 400, 780 + size), size=size)
        return Block([Line([w], w.bbox, text)], w.bbox, 1)

    assert lexicon_hits("Tel. 089 123 · Fax 089 456 · www.example.de") >= 2
    assert footer_score(blk("Vorstand: A · B · C", 7), 11, 30, False) >= 2.5
    assert footer_score(blk("und damit endet der Satz", 7), 11, 30, False) < 2.5


@pytest.mark.parametrize(
    "lines,numbered",
    [
        (["Eingegangen: 22.6.2021 / Ausgegeben: 25.6.2021\t1"], True),
        (["1"], True),
        (["Eingegangen: 22.6.2021 / Ausgegeben: 25.6.2021\t2"], False),
        (["Biberach\t12", "Bodenseekreis\t1"], False),
        (["40\t1"], False),
        (["Ausgegeben: 25.6.2021 1"], False),
        ([""], False),
        (["zu Drucksache\t1/4711"], False),
        (["zu Drucksache\t1 / 4711"], False),  # OCR spaces the slash
        (["Musterverband e.V.\t1/3"], True),
        (["Musterverband e.V.\t1 von 3"], True),
    ],
    ids=[
        "closing-cell",
        "lone",
        "other-page",
        "table",
        "number-row",
        "no-tab",
        "empty",
        "drucksache",
        "drucksache-spaced",
        "of-total",
        "von-total",
    ],
)
def test_zone_page_number(lines, numbered):
    from pazufa_pdf_parser._pipeline.layout.furniture import mark_page_of_total
    from pazufa_pdf_parser._pipeline.model import Block, Line, Page, Word

    words = [Word(t, BBox(70, 780 + 10 * i, 400, 790 + 10 * i), size=10) for i, t in enumerate(lines)]
    block = Block([Line([w], w.bbox, w.text) for w in words], BBox.enclosing(w.bbox for w in words), 1)
    page = Page(number=1, width=595, height=842, lines=list(block.lines))
    # the next page's "2/3" shows that an "N/3" counts pages
    sibling = Word("2/3", BBox(280, 800, 300, 810), size=10)
    mark_page_of_total([page, Page(number=2, width=595, height=842, lines=[Line([sibling], sibling.bbox, "2/3")])], 3)
    assert (zone_page_number([block], page) is block) is numbered


def _pages(*furniture):
    """One page per (header, footer); a newline starts another line, a tab another cell 250 pt to the right.
    The body sits below the header band."""
    return [body(200) + _band(70, 40, head) + _band(280, 790, foot) for head, foot in furniture]


def _band(x, y, text):
    return [
        T(x + 250 * c, y + 12 * k, cell, 9)
        for k, ln in enumerate(text.splitlines())
        for c, cell in enumerate(ln.split("\t"))
    ]


@pytest.mark.parametrize(
    "furniture,printed",
    [
        ([("", "- 1 -"), ("", "- 2 -")], ["1", "2"]),
        ([("", "Seite 1 von 2"), ("", "Seite 2 von 2")], ["1", "2"]),
        ([("", "I"), ("", "II")], ["I", "II"]),
        ([("", "ll"), ("", "ll")], [None, None]),
        ([("Landtag – 19. Wahlperiode 1", ""), ("Landtag – 19. Wahlperiode 2", "")], ["1", "2"]),
        ([("178 Gesetzblatt Nr. 12/2025", ""), ("Gesetzblatt Nr. 12/2025 179", "")], ["178", "179"]),
        ([("178 Gesetzblatt", "Anlage 8"), ("Gesetzblatt 179", "Anlage 9")], ["178", "179"]),
        ([("Stellungnahme | Seite 1 von 2", ""), ("Stellungnahme | Seite 2 von 2", "")], ["1", "2"]),
        ([("2025\nLandtag Seite 1", ""), ("2025\nLandtag Seite 2", "")], ["1", "2"]),
        ([("Landtag Drucksache 17 / 273", "")] * 2, [None, None]),
        ([("Landtag – 19. Wahlperiode 5", ""), ("Landtag – 19. Wahlperiode 9", "")], [None, None]),
        ([("", "Telefon 0711 2063 0\nTelefax 0711 2063 1")] * 3, [None, None, None]),
        ([("", "Quelle: Statistisches Landesamt ²")] * 2, [None, None]),
        ([("", "80333 München"), ("", "80334 München")], [None, None]),
        ([("", "Recyclingpapier\tI"), ("", "II")], ["I", "II"]),
        ([("", ""), ("", "poststelle@lfv.de\t1 / 2"), ("", "2 / 2")], [None, "1", "2"]),
        (
            [("", "Musterverband e.V. · Hauptstraße 1\n1 / 2"), ("", "Musterverband e.V. · Hauptstraße 1\n2 / 2")],
            ["1", "2"],
        ),
        ([("", "1 / 2"), ("", "2 / 2"), ("", "Musterverband e.V. · Hauptstraße 1\n1 / 1")], ["1", "2", "1"]),
        ([("", "Musterverband e.V. · Hauptstraße 1\n2 / 3")], [None]),
        ([("", ""), ("", "2 / 2")], [None, "2"]),
        ([("", "Seite 1/2"), ("", "2/2")], ["1", "2"]),
        ([("", "1 / 3"), ("", "2 / 3"), ("", ""), ("", "3 / 3")], ["1", "2", None, "3"]),
        ([("Bayerisches\t177", ""), ("178\tBayerisches", "")], ["177", "178"]),
        ([("Landtag\t5", ""), ("Landtag\t9", "")], [None, None]),
    ],
    ids=[
        "page-number-line",
        "seite-von",
        "roman",
        "ocr-misread-roman",
        "closing-header",
        "alternating-header",
        "header-before-footer",
        "seite-inside-header",
        "year-beside-seite",
        "constant-number",
        "not-consecutive",
        "phone-and-fax",
        "footnote-mark",
        "five-digit-number",
        "number-cell-beside-footer",
        "fraction-cell-after-cover",
        "page-of-total-under-footer-line",
        "attached-one-page-letter",
        "page-of-total-without-neighbours",
        "page-of-total-after-unnumbered-page",
        "page-of-total-after-seite",
        "page-of-total-across-annex",
        "number-cell-beside-heading",
        "not-consecutive-cells",
    ],
)
def test_printed_page(furniture, printed):
    d = parse(make_pdf(_pages(*furniture)), NO_OCR)
    assert [p.printed_page for p in d.pages] == printed
    assert not d.report.issues


def test_page_number_cell_leaves_its_line():
    # PlPr 18/10 prints "I" in the gap of its two-column page-1 footer
    page = parse(make_pdf(_pages(("", "Recyclingpapier\tI"), ("", "II"))), NO_OCR).pages[0]
    assert [(b.kind, b.text) for b in page.blocks if b.kind.is_furniture] == [
        (BlockKind.FOOTER, "Recyclingpapier"),
        (BlockKind.PAGE_NUMBER, "I"),
    ]


_WRAPS = [  # a debate cites the same Drucksache again pages later
    [*PROSE[:2], "Gesetzes über die Grundsteuer (ÄndGLGrStG) – Drucksache", "17/1076"],
    [
        *PROSE[2:],
        "Der Landtag stimmt dem Gesetzentwurf zu und folgt der",
        "Beschlussempfehlung zu Drucksache",
        "17/1076",
    ],
]


@pytest.mark.parametrize(
    "footers,wrapped,printed",
    [(["909", "910", "911"], [1], "910"), (["1 / 3", "2 / 3", "3 / 3"], [1], "2"), ([None] * 10, [1, 8], None)],
    ids=["beside-page-numbers", "beside-slash-page-numbers", "on-distant-pages"],
)
def test_wrapped_drucksache_number_stays_body(footers, wrapped, printed):
    # PlPr 17/19 p. 31: an agenda item's "– Drucksache" wraps its number "17/1076" into the bottom band (#45)
    wraps = {i: paragraph(70, 690, lines, 11, leading=1.0) for i, lines in zip(wrapped, _WRAPS)}
    pages = [body(200) + wraps.get(i, []) + ([T(280, 790, f, 9)] if f else []) for i, f in enumerate(footers)]
    d = parse(make_pdf(pages), NO_OCR)
    assert d.pages[1].printed_page == printed
    assert all("17/1076" in d.pages[i].text() for i in wrapped)


def _stacked(n):
    return [T(450, 30, "Landtag", 9), T(450, 40, "Drucksache", 9), T(450, 50, n, 9)]


def test_stacked_running_header_number_stays_furniture():
    # "Landtag" / "Drucksache" over "17/273" on every page is a running header, not a reference wrapped once;
    # OCR reads it as "17/ 273" on some pages
    pages = [
        body(200) + _stacked(n) + [T(290, 790, str(i), 9)] for i, n in enumerate(["17/273", "17/ 273", "17/273"], 1)
    ]
    d = parse(make_pdf(pages), NO_OCR)
    assert [p.printed_page for p in d.pages] == ["1", "2", "3"]
    assert not any("273" in p.text() for p in d.pages)


def test_stacked_header_number_repeats_a_closing_cell():
    # the neighbour prints the number in a cell beside its label: "Landtag Drucksache<tab>17/273"
    pages = [body(200) + [T(70, 50, "Landtag Drucksache", 9), T(450, 50, "17/273", 9)], body(200) + _stacked("17/273")]
    assert "273" not in parse(make_pdf(pages), NO_OCR).pages[1].text()


def _row(y, *cells):
    return [T(70 + 250 * c, y, cell, 11) for c, cell in enumerate(cells)]


def _numbered(count, rows):
    """``count`` pages with footers 1, 2, …; ``rows`` maps a page number to a (text, number) row in its bottom band."""
    return [body(200) + [T(280, 790, str(n), 9)] + _row(745, *rows.get(n, ())) for n in range(1, count + 1)]


@pytest.mark.parametrize(
    "pages,row,printed,first_page",
    [
        ([body(200) + _row(450, "Biberach", "1"), body(200) + [T(280, 790, "2", 9)]], "Biberach 1", [None, "2"], 1),
        (
            [
                body(200)
                + [T(70, 40, "Landtag – 18. Wahlperiode – Juli 2022", 9)]
                + (_row(745, "Haushaltsjahr", "2023") if i == 1 else [])
                for i in range(3)
            ],
            "Haushaltsjahr 2023",
            [None] * 3,
            1,
        ),
        (
            _numbered(20, {19: ("Bericht des Ausschusses zu Drucksache", "19/4711")}),
            "Drucksache 19/4711",
            ["18", "19", "20"],
            18,
        ),
        (
            _numbered(20, {3: ("Stand der Anlage", "03/2023"), 11: ("Fassung des Entwurfs", "11/2023")}),
            "Anlage 03/2023",
            [str(n) for n in range(1, 21)],
            1,
        ),
        (_numbered(20, {19: ("Bericht", "19/3")}), "Bericht 19/3", ["18", "19", "20"], 18),
    ],
    ids=[
        "table-row-mid-page",
        "year-beside-a-year-header",
        "drucksache-beside-its-page-number",
        "dates-sharing-a-year",
        "drucksache-reading-its-pdf-page",
    ],
)
def test_number_cell_in_the_body_is_no_page_number(pages, row, printed, first_page):
    # the next page's number or a header year would continue the row's number; an "N/M" counts no page of a total
    # larger than the PDF unless most pages read it (#49)
    d = parse(make_pdf(pages), replace(NO_OCR, first_page=first_page))
    assert [p.printed_page for p in d.pages] == printed
    assert any(row in p.text() for p in d.pages)


def test_printed_page_of_an_empty_page():
    assert parse(make_pdf([[]]), NO_OCR).pages[0].printed_page is None


def test_printed_page_in_a_page_range():
    pdf = make_pdf(_pages(*[(f"Landtag – 19. Wahlperiode {n}", "") for n in (1, 2, 3)]))
    assert [p.printed_page for p in parse(pdf, replace(NO_OCR, first_page=2)).pages] == ["2", "3"]
    # one page alone: nothing shows the number counting up
    assert parse(pdf, replace(NO_OCR, last_page=1)).pages[0].printed_page is None


def _sideways_table(paper, angle=90):
    """A table set sideways on portrait paper (y 570-760), plus ``paper`` text upright on the paper."""
    y = 760 if angle == 90 else 570  # turned left the text runs up from its origin, turned right down
    return [T(100 + i * 16, y, f"Zeile {i} der quer gesetzten Tabelle", 11, angle=angle) for i in range(8)] + paper


@pytest.mark.parametrize("angle", [90, 270], ids=["turned-left", "turned-right"])
def test_sideways_page_number_in_the_margin(angle):
    # BW Drs. 18/623 pp. 56-90: the page is read turned, its header and number print upright on the paper (#47)
    header = [T(70, 40, "Landtag von Baden-Württemberg", 9), T(400, 40, "Drucksache 18 / 623", 9)]
    d = parse(make_pdf([_sideways_table([*header, T(290, 800, n, 9)], angle) for n in ("64", "65")]), NO_OCR)
    assert [p.printed_page for p in d.pages] == ["64", "65"]
    page = d.pages[0]
    assert page.furniture_text().splitlines() == ["Landtag von Baden-Württemberg Drucksache 18 / 623", "64"]
    assert all(b.bbox[2] < 100 or b.bbox[0] > 700 for b in page.blocks if b.kind.is_furniture)  # turned page's side


def test_page_of_total_cell_beside_sideways_pages():
    # the sideways pages' margin numbers "2/3" and "3/3" show that the cell "1/3" counts pages
    pages = [body(200), body(200) + _band(280, 790, "poststelle@lfv.de\t1/3")]
    pages += [_sideways_table([T(290, 800, n, 9)]) for n in ("2/3", "3/3")]
    d = parse(make_pdf(pages), NO_OCR)
    assert [p.printed_page for p in d.pages] == [None, "1", "2", "3"]
    assert "1/3" not in d.pages[1].text()


def test_drucksache_in_a_sideways_margin_is_no_page_number():
    d = parse(make_pdf([_sideways_table([T(290, 800, n, 9)]) for n in ("19/4711", "19/4712")]), NO_OCR)
    assert not any(b.kind is BlockKind.PAGE_NUMBER for p in d.pages for b in p.blocks)


def _letter(sep, word="Seite", end=""):
    """A letter in the middle of a statement: "1/3", then "Seite 2 von 3", "Seite 3 von 3"."""
    return [body(200)] + [body(200) + _band(280, 790, f"{word} {n}{sep}3{end}" if n > 1 else "1/3") for n in (1, 2, 3)]


@pytest.mark.parametrize(
    "pages,first_page,printed",
    [
        (_letter(" von "), 1, [None, "1", "2", "3"]),
        (_letter("/"), 1, [None, "1", "2", "3"]),
        (_letter(" of ", "Page"), 1, [None, "1", "2", "3"]),
        (_letter(" von ", end="."), 1, [None, "1", "2", "3"]),
        # parsing the end of a longer PDF: the total is the PDF's, not the parsed pages'
        ([body(200) + _band(280, 790, f"{n}/20") for n in range(1, 21)], 18, ["18", "19", "20"]),
        # an excerpt of a longer document counts pages the PDF lacks
        ([body(200) + _band(280, 790, f"{n}/12") for n in (4, 5, 6)], 1, [None] * 3),
        # "9/5" counts no page, so it confirms no "2/5" either
        ([body(200) + _band(280, 790, {3: "2/5", 4: "9/5"}.get(n, "")) for n in range(1, 6)], 1, [None] * 5),
        # two table rows on one page confirm each other no more than a row confirms itself
        ([body(200) + _band(280, 778, "1/5\n2/5" if n == 3 else "") for n in range(1, 6)], 1, [None] * 5),
        # nor through a third page repeating one row: a page reading two N of a total is a table
        ([body(200) + _band(280, 778, {3: "2/5\n3/5", 4: "3/5"}.get(n, "")) for n in range(1, 6)], 1, [None] * 5),
        # "0/5" counts no page, so it confirms no "2/5" either
        ([body(200) + _band(280, 790, {3: "2/5", 4: "0/5"}.get(n, "")) for n in range(1, 6)], 1, [None] * 5),
        # a repeated "Anlage 3/12" cell counts no pages: both read the same N
        ([body(200) + _band(280, 790, "3/12" if n in (5, 9) else "") for n in range(1, 13)], 1, [None] * 12),
        # parsing one page of a letter: no other page confirms it, it reads its own PDF page
        ([body(200) + _band(280, 790, f"{n}/5") for n in range(1, 6)], 5, ["5"]),
        # a letter appended to a bundle, its unnumbered first page counted: "N von M" is never a Drucksache
        ([body(200)] * 4 + [body(200) + _band(280, 790, "2 von 2")], 1, [None] * 4 + ["2"]),
        # a "3/12" header cell over the page number on every page reads only its own page
        (
            [body(200) + _band(280, 30, "3/12") + _band(280, 790, f"{n}/12") for n in range(1, 13)],
            1,
            [str(n) for n in range(1, 13)],
        ),
        # a scrape missing its last page still counts the pages it has
        ([body(200) + _band(280, 790, f"{n}/10") for n in range(1, 10)], 1, [str(n) for n in range(1, 10)]),
    ],
    ids=[
        "letter-von",
        "letter-slash",
        "letter-of",
        "letter-von-with-a-dot",
        "range-of-a-longer-pdf",
        "excerpt",
        "implausible-reading",
        "same-page-rows",
        "table-via-third-page",
        "zero-reading",
        "same-n-on-two-pages",
        "one-page-range",
        "lone-von",
        "header-cell-of-the-same-total",
        "pdf-missing-its-last-page",
    ],
)
def test_page_of_total(pages, first_page, printed):
    d = parse(make_pdf(pages), replace(NO_OCR, first_page=first_page))
    assert [p.printed_page for p in d.pages] == printed


@pytest.mark.parametrize(
    "paper",
    [
        [T(300, 740, "7", 9)],
        [T(300, 820, "12", 11, angle=90)],
        [T(70, 150, "Die Übersicht ergänzt die Angaben auf Seite 12 der Begründung.", 11)],
    ],
    ids=["label-in-the-table", "sidebar-nothing-on-the-paper", "intro-above-the-table"],
)
def test_sideways_page_text_is_no_furniture(paper):
    # upright on the paper within the table's extent, though in the paper's bottom band: a label; in the table's
    # direction beside it: a sidebar; above the table, though beyond it: an intro
    page = parse(make_pdf([_sideways_table(paper)]), NO_OCR).pages[0]
    assert page.printed_page is None and page.furniture_text() == ""


@pytest.mark.parametrize(
    "first_line,is_header",
    [
        ([T(70, 40, "Landtag von Baden-Württemberg", 9), T(400, 40, "Drucksache 17 / 273", 9)], True),
        ([T(70, 40, "19. Wahlperiode", 9), T(400, 40, "17.06.2026 Drucksache 17 / 273", 9)], True),
        ([T(70, 40, "Plenarprotokoll 17 / 273", 12)], True),
        ([T(70, 40, "Betreff:", 9), T(150, 40, "Drucksache 17 / 273", 9)], False),
        ([T(70, 40, "Bezug", 9), T(150, 40, "Antrag zu Drucksache 17 / 273", 9)], False),
        ([T(70, 40, "Landtag", 9), T(400, 40, "Drucksache 17 / 273 (neu)", 9)], False),
        ([T(70, 40, "Der Ausschuss empfiehlt die Annahme der Drucksache 17 / 273", 9)], False),
    ],
    ids=[
        "masthead",
        "masthead-with-date",
        "protocol-masthead",
        "email-field",
        "label-and-value",
        "number-with-suffix",
        "prose",
    ],
)
def test_single_page_masthead_is_furniture(first_line, is_header):
    # one page has no running header to repeat it; the document's own number still marks it
    page = parse(make_pdf([first_line + body(200)]), NO_OCR).pages[0]
    assert ("17 / 273" in page.furniture_text()) is is_header
    assert ("17 / 273" in page.text()) is not is_header


_GAZETTE = "Gesetzblatt für Baden-Württemberg, Jahrgang 2026, Nr. 12 vom 27. Februar 2026"


@pytest.mark.parametrize(
    "top,is_header",
    [
        ([T(98, 40, _GAZETTE, 13)], True),
        ([T(70, 40, f"{_GAZETTE} verkündet und wie folgt geändert:", 9)], False),  # fits the page width
        ([T(70, 40, "Anlage", 13), T(98, 58, _GAZETTE, 13)], False),
    ],
    ids=["running-header", "citation", "below-the-first-line"],
)
def test_gazette_header_printed_once_is_furniture(top, is_header):
    # a two-page Gesetzblatt issue prints its running header on page 2 only, so nothing repeats it
    page = parse(make_pdf([body(200), top + body(200)]), NO_OCR).pages[1]
    header = top[-1].text
    assert (header in page.furniture_text()) is is_header
    assert (header in page.text()) is not is_header


def test_masthead_only_on_the_first_page():
    # an agenda item at the top of a later page cites its Drucksache the same way
    item = [T(70, 40, "Gesetzentwurf der Staatsregierung", 9), T(400, 40, "Drucksache 17 / 273", 9)]
    d = parse(make_pdf([body(200), item + body(200)]), NO_OCR)
    assert "17 / 273" in d.text() and d.pages[1].furniture_text() == ""


def test_step_order():
    assert Pipeline().names() == [
        "extract",
        "hidden",
        "layout",
        "garbled",
        "furniture",
        "page_numbers",
        "sanitize",
        "flow",
    ]
