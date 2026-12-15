"""Ruled tables: rows and cells come from the table's border lines (#47)."""

import time

import pypdfium2 as pdfium
import pytest

from conftest import NO_OCR
from pazufa_pdf_parser import OcrMode, ParseOptions, parse
from pazufa_pdf_parser._pipeline.extract.ocr import OcrResult
from pazufa_pdf_parser._pipeline.layout.segment import _table_rules
from pazufa_pdf_parser._pipeline.model import BBox, TextSource, Word
from pdfgen import Lines, Rule, T, make_pdf, paragraph


def grid(xs, ys, w=0.5):
    return [Rule(xs[0], y, xs[-1], y + w) for y in ys] + [Rule(x, ys[0], x + w, ys[-1]) for x in xs]


def stroked_rows(xs, ys, **paint):
    # BW Haushalt tables (17/1104) stroke the borders of each row as one path: its top and its column borders
    rows = [[(xs[0], y0, xs[-1], y0), *[(x, y0, x, y1) for x in xs]] for y0, y1 in zip(ys, ys[1:])]
    rows[-1].append((xs[0], ys[-1], xs[-1], ys[-1]))
    return [Lines(r, **paint) for r in rows]


def texts(items):
    d = parse(make_pdf([items]), NO_OCR)
    assert not d.report.issues
    return [b.text for b in d.pages[0].blocks]


# gutters of 6 pt, narrower than one em, like the BW Anhörung synopsis of Drs. 18/623
XS = [60, 121, 233.6, 376.2, 507.3]


def cell(col, y, lines, bold=False):
    return paragraph(XS[col] + 3, y, lines, 9, bold=bold)


ANHOERUNG = [
    *paragraph(
        60, 60, ["Übersicht über die von den Verbänden im Anhörungsverfahren vorgetragenen Anliegen"], 11, bold=True
    ),
    *[t for i, h in enumerate(["Verband", "Anliegen", "Begründung", "Votum"]) for t in cell(i, 100, [h], True)],
    *cell(0, 117, ["Beamtenbund"]),
    *cell(1, 117, ["Lineare Erhöhung um 3,19", "Prozent ab 1. April 2026."]),
    *cell(
        2,
        117,
        ["Der in der Tarifeinigung vom", "14. Februar 2026 vereinbarte Min-", "destbetrag müsse übertragen", "werden."],
    ),
    *cell(3, 117, ["Der Gesetzentwurf hat aus-", "schließlich den Tarifübertrag", "zum Gegenstand."]),
    *[t for i, c in enumerate(["Städtetag", "Stellen", "im Haushalt 2026", "12"]) for t in cell(i, 170, [c])],
    *[t for i, c in enumerate(["für Kreise", "Stellen", "im Haushalt 2027", "4"]) for t in cell(i, 187, [c])],
]
ROW_YS = [96, 113, 166, 183, 200]
# a vector map strokes a parcel border as one path of thousands of short, leaning lines
ZIGZAG = [(60 + 3 * (i % 150), 400 + 20 * (i // 150) + i % 2 / 2) for i in range(3200)]
MAP_OUTLINE = Lines([(*a, *b) for a, b in zip(ZIGZAG, ZIGZAG[1:])])


@pytest.mark.parametrize(
    "borders, placed",
    [
        (grid(XS, ROW_YS), {}),
        (grid(XS, ROW_YS), {"rotate": 90}),
        (grid(XS, ROW_YS), {"form": (0.9, 0, 0, 0.9, 20, 40)}),
        (stroked_rows(XS, ROW_YS), {}),
        (stroked_rows(XS, ROW_YS, width=5, scale=0.1), {}),
        ([*stroked_rows(XS, ROW_YS), MAP_OUTLINE], {}),
    ],
    ids=["upright", "rotated", "form-xobject", "stroked-rows", "stroked-rows-ghostscript", "stroked-rows-above-a-map"],
)
def test_table_read_row_by_row_each_cell_whole(borders, placed):
    # a row of one-line cells stays one line, and rows never join as one paragraph ("12" / "für Kreise")
    d = parse(make_pdf([ANHOERUNG + borders], **placed), NO_OCR)
    assert [b.text for b in d.pages[0].blocks] == [
        "Übersicht über die von den Verbänden im Anhörungsverfahren vorgetragenen Anliegen",
        "Verband Anliegen Begründung Votum",
        "Beamtenbund",
        "Lineare Erhöhung um 3,19 Prozent ab 1. April 2026.",
        "Der in der Tarifeinigung vom 14. Februar 2026 vereinbarte Mindestbetrag müsse übertragen werden.",
        "Der Gesetzentwurf hat ausschließlich den Tarifübertrag zum Gegenstand.",
        "Städtetag Stellen im Haushalt 2026 12",
        "für Kreise Stellen im Haushalt 2027 4",
    ]


def test_cell_merged_over_sub_rows_stays_whole():
    # BY Gesetzblatt Anlage: the sub-row border runs only under the second column, which Word draws
    # with a column border in one piece per sub-row
    items = [
        *paragraph(63, 105, ["Anatomie und", "Physiologie"], 9),
        *paragraph(163, 103, ["240"], 9),
        *paragraph(163, 120, ["60"], 9),
        Rule(60, 100, 260, 100.5),
        Rule(160, 115.5, 260, 116),
        Rule(60, 140, 260, 140.5),
        Rule(60, 100, 60.5, 140.5),
        Rule(160, 100, 160.5, 115.5),
        Rule(160, 116, 160.5, 140.5),
        Rule(260, 100, 260.5, 140.5),
    ]
    assert texts(items) == ["Anatomie und\nPhysiologie", "240", "60"]


# every line ends a sentence, so the flow step cannot join a wrongly cut paragraph again
PROSE = [
    "Die Landesregierung legt den Entwurf eines Gesetzes vor.",
    "Er passt die Besoldung an die Tarifeinigung an.",
    "Er setzt die Vorgaben des Verfassungsgerichts um.",
    "Die Alimentation bleibt damit amtsangemessen.",
]
LINE_TOP = [100 + i * 11 * 1.35 for i in range(4)]
BETWEEN_2_AND_3 = (LINE_TOP[1] + 11 + LINE_TOP[2]) / 2


@pytest.mark.parametrize(
    "rules",
    [
        # BY Tagesordnung frames a note ("Sitzungsablauf auf Seite 5")
        grid([55, 400], [BETWEEN_2_AND_3, LINE_TOP[3] + 14]),
        [Rule(60, LINE_TOP[0] + 11.5, 330, LINE_TOP[0] + 12)],
        [
            *grid([420, 480, 540], [LINE_TOP[0] - 3, BETWEEN_2_AND_3, LINE_TOP[3] + 14]),
            *[t for x, y, v in [(423, 100, "12"), (483, 100, "34"), (423, 135, "56")] for t in paragraph(x, y, [v])],
        ],
        # the column borders of a table under the paragraph run nowhere beside it (Drs. 18/623 p. 20)
        [
            *grid([60, 150, 250, 330], [LINE_TOP[3] + 20, LINE_TOP[3] + 36, LINE_TOP[3] + 52]),
            *[
                t
                for x, v in [(63, "A 7"), (153, "511,38"), (253, "493,74")]
                for t in paragraph(x, LINE_TOP[3] + 23, [v])
            ],
        ],
        # a filled path (a logo, outlined glyphs) draws areas, not lines
        stroked_rows([55, 200, 400], [LINE_TOP[0] - 3, BETWEEN_2_AND_3, LINE_TOP[3] + 14], stroke=False),
        # a band stroked as a 6 pt line (a letterhead bar, shading) is no border
        stroked_rows([55, 200, 400], [LINE_TOP[0] - 3, BETWEEN_2_AND_3, LINE_TOP[3] + 14], width=6),
    ],
    ids=["frame", "underline", "table-beside", "table-below", "filled-path", "thick-stroke"],
)
def test_rules_that_are_no_row_border_keep_a_paragraph_whole(rules):
    assert " ".join(PROSE) in texts(paragraph(60, 100, PROSE) + rules)


def test_table_closing_the_page_is_no_footer():
    # 17/1104 p. 36 ends on a small table of budget figures, whose one-line rows score like footer lines
    rows = [("2021", "2022"), ("3.000,0", "3.000,0")]
    table = [
        t for i, row in enumerate(rows) for x, v in zip((70, 150), row) for t in paragraph(x, 758 + 14 * i, [v], 7)
    ]
    d = parse(make_pdf([paragraph(60, 670, PROSE) + table + grid([65, 140, 220], [755, 769, 783])]), NO_OCR)
    assert "2021 2022" in d.text()
    assert "3.000,0 3.000,0" in d.text()


def test_footer_below_a_table_stays_a_footer():
    # only the rows beside a column border are table rows: the letterhead footer under a table is no table row
    table = [t for x, v in [(63, "Beamtenbund"), (153, "12 Stellen")] for t in paragraph(x, 663, [v], 9)]
    footer = paragraph(
        60, 790, ["Haus des Landtags · Konrad-Adenauer-Straße 3 · Telefon 0711 2063-0 · www.landtag-bw.de"], 7
    )
    d = parse(make_pdf([paragraph(60, 560, PROSE) + table + grid([60, 150, 250], [660, 676]) + footer]), NO_OCR)
    assert "Beamtenbund 12 Stellen" in d.text()
    assert "Telefon" not in d.text()


def test_text_between_tables_keeps_its_paragraphs():
    # 17/1104 p. 36: a title over items that each end in a small table; cut off by the tables, the title's own
    # spaced-out lines would pass for the leading and run on into one paragraph
    items = [
        *paragraph(250, 100, ["Übersicht"], 10, bold=True),
        *paragraph(210, 125, ["über die Förderung des Schulhausbaus"], 9, bold=True),
        *paragraph(110, 150, ["Beratungen des Finanzausschusses", "über den Einzelplan 04"], 9, bold=True),
        *paragraph(110, 190, ["Kap. 0402", "Allgemeine Bewilligungen", "Tit. Gr. 91"], 9),
    ]
    for y in (240, 340):
        items += paragraph(110, y, ["Tit. 883 91A Zuweisungen an kommunale Träger"], 9, bold=True)
        items += paragraph(125, y + 22, ["Planansätze in Tsd. EUR:"], 9)
        items += [
            T(x, y + dy, v, 7)
            for x, dy, v in [(330, 30, "2021"), (410, 30, "2022"), (330, 42, "1,0"), (410, 42, "2,0")]
        ]
        items += grid([300, 380, 460], [y + 28, y + 40, y + 52])
    assert texts(items)[:4] == [
        "Übersicht",
        "über die Förderung des Schulhausbaus",
        "Beratungen des Finanzausschusses\nüber den Einzelplan 04",
        "Kap. 0402\nAllgemeine Bewilligungen\nTit. Gr. 91",
    ]


def test_prose_set_wider_than_a_table_keeps_its_paragraph():
    # the area's leading is the table's when its small cells outnumber the prose lines; prose set at its own,
    # wider leading must not be cut at every line
    cell = ["Zeile eins der Zelle", "Zeile zwei der Zelle", "Zeile drei der Zelle"]
    ys = [200 + 32 * i for i in range(7)]
    table = [t for y in ys[:-1] for x in (63, 203, 343) for t in paragraph(x, y + 3, cell, 7, leading=1.2)]
    assert " ".join(PROSE) in texts(paragraph(60, 100, PROSE, leading=1.5) + table + grid([60, 200, 340, 480], ys))


def test_map_hatching_is_no_table():
    # a Bebauungsplan map hatched in thousands of separate strokes; joining them pairwise takes seconds
    strokes = [BBox(x, y, x + 3, y + 0.3) for x in range(0, 600, 6) for y in range(0, 800, 20)]
    start = time.perf_counter()
    assert _table_rules(strokes) == []
    assert time.perf_counter() - start < 0.5


@pytest.mark.ocr
def test_rules_dropped_when_ocr_turns_the_page(monkeypatch):
    # the rules lie in the frame of the page as printed, the OCR words in that of the turned scan
    words = []
    for ln, y in zip(PROSE, LINE_TOP):
        x = 60.0
        for t in ln.split():
            words.append(Word(t, BBox(x, y, x + 6 * len(t), y + 11), 11, source=TextSource.OCR, confidence=95))
            x += 6 * (len(t) + 1)
    turned = OcrResult(words=words, width=842.0, height=595.0, rotation=90, mean_confidence=95)
    monkeypatch.setattr("pazufa_pdf_parser._pipeline.extract.ocr_image", lambda *a, **k: turned)
    d = parse(make_pdf([ANHOERUNG + grid(XS, ROW_YS)]), ParseOptions(ocr=OcrMode.ALWAYS))
    assert " ".join(PROSE) in d.text()


@pytest.mark.ocr
def test_low_confidence_amount_in_a_table_cell_is_kept(monkeypatch):
    # tesseract reads the amounts of a BW Haushalt table (17/1104) at a confidence of ~30: in a cell of its own an
    # amount is still data, the same read beside the table is noise, and so is a cell border read as "|"
    def ocr_word(t, x, y, conf):
        return Word(t, BBox(x, y, x + 6 * len(t), y + 9), 9, source=TextSource.OCR, confidence=conf)

    words = [ocr_word("8,5", 400, 300, 30), ocr_word("|", 63, 184, 30)]
    for y, title, change in [(104, "Zuschüsse", "(+1,0)"), (144, "Geräte", "(+4.395,2)")]:
        words += [ocr_word(title, 63, y, 95), ocr_word("an", 63, y + 12, 95), ocr_word("Träger", 81, y + 12, 95)]
        words += [ocr_word("zu", 203, y, 95), ocr_word("setzen", 221, y, 95), ocr_word("94,5", 263, y, 95)]
        words.append(ocr_word(change, 300, y + 12, 30))  # set right, under the amount
    read = OcrResult(words=words, width=595.0, height=842.0, rotation=0, mean_confidence=80)
    monkeypatch.setattr("pazufa_pdf_parser._pipeline.extract.ocr_image", lambda *a, **k: read)
    text = parse(make_pdf([grid([60, 200, 360], [100, 140, 180, 200])]), ParseOptions(ocr=OcrMode.ALWAYS)).text()
    assert "(+1,0)" in text and "(+4.395,2)" in text
    assert "8,5" not in text and "|" not in text


def test_unreadable_page_objects_leave_the_text(monkeypatch):
    # a damaged content stream: pdfium cannot list the paths, so the page is cut by whitespace alone
    def broken(*args, **kwargs):
        raise pdfium.PdfiumError("Failed to get pageobject.")

    monkeypatch.setattr(pdfium.PdfPage, "get_objects", broken)
    assert " ".join(PROSE) in texts(paragraph(60, 100, PROSE) + grid([60, 150, 250, 330], [90, 170]))


def test_table_without_text():
    assert texts(grid([60, 200, 340], [100, 120, 140])) == []
