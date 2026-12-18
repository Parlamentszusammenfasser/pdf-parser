"""Layout analysis on synthetic word geometry (no PDF involved)."""

import random
from unittest.mock import Mock

import pytest

from pazufa_pdf_parser._pipeline.extract import SCAN_COVERAGE
from pazufa_pdf_parser._pipeline.layout import drop_hidden, furniture
from pazufa_pdf_parser._pipeline.layout.blocks import classify_headings, fill_leaves, split_blocks, starts_with_marker
from pazufa_pdf_parser._pipeline.layout.furniture import (
    detect_furniture,
    is_page_number,
    normalize_key,
    page_number_value,
)
from pazufa_pdf_parser._pipeline.layout.lines import build_lines
from pazufa_pdf_parser._pipeline.layout.segment import Segmenter, detect_synopsis
from pazufa_pdf_parser._pipeline.model import BBox, BlockKind, Page, RegionKind, TextSource, Word


def words_for(x, y, text, size=10.0, bold=False, char_w=None):
    """Words of a text line starting at (x, y) with a crude width model."""
    char_w = char_w or size * 0.5
    out = []
    cx = x
    for tok in text.split():
        w = len(tok) * char_w
        out.append(Word(tok, BBox(cx, y, cx + w, y + size), size=size, bold=bold))
        cx += w + size * 0.28
    return out


def lines_block(x, y, lines, size=10.0, leading=1.3, **kw):
    out = []
    for i, ln in enumerate(lines):
        out += words_for(x, y + i * size * leading, ln, size, **kw)
    return out


PROSE = [
    "Dies ist ein längerer Absatz mit mehreren Zeilen Text, der",
    "über die ganze Breite der Spalte läuft und daher fortlaufend",
    "gelesen werden muss, ohne dass Spalten erkannt werden.",
]


class TestLines:
    def test_words_grouped_by_baseline(self):
        ws = words_for(50, 100, "erste Zeile hier") + words_for(50, 113, "zweite Zeile")
        lines = build_lines(ws)
        assert [ln.text for ln in lines] == ["erste Zeile hier", "zweite Zeile"]

    def test_superscript_stays_on_line(self):
        ws = words_for(50, 100, "Fußnote im Text")
        ws.append(Word("1", BBox(140, 97, 144, 103), size=6))
        lines = build_lines(ws)
        assert len(lines) == 1
        assert lines[0].text.endswith("1")

    def test_large_gap_becomes_tab(self):
        ws = words_for(50, 100, "Berichterstatter:") + words_for(250, 100, "Christian Hierneis")
        assert build_lines(ws)[0].text == "Berichterstatter:\tChristian Hierneis"

    def test_skewed_scan_line(self):
        ws = [Word(f"w{i}", BBox(50 + i * 40, 100 + i * 0.8, 80 + i * 40, 110 + i * 0.8), size=10) for i in range(10)]
        assert len(build_lines(ws)) == 1


class TestSegmentation:
    def seg(self, words, w=595, h=842):
        return Segmenter(w, h).segment(words)

    def test_single_column_is_one_leaf(self):
        region = self.seg(lines_block(70, 100, PROSE))
        assert region.kind is RegionKind.LEAF

    def test_two_columns_detected_and_read_left_first(self):
        left = lines_block(
            60,
            100,
            [
                "linke Spalte Zeile eins",
                "linke Spalte Zeile zwei",
                "linke Spalte Zeile drei",
                "linke Spalte Zeile vier",
            ],
        )
        right = lines_block(
            330,
            100,
            [
                "rechte Spalte Zeile eins",
                "rechte Spalte Zeile zwei",
                "rechte Spalte Zeile drei",
                "rechte Spalte Zeile vier",
            ],
        )
        region = self.seg(left + right)
        cols = [r for r in region.iter_regions() if r.kind is RegionKind.COLUMNS]
        assert cols, "columns expected"
        from pazufa_pdf_parser._pipeline.layout.blocks import fill_leaves

        fill_leaves(region, 1)
        text = " ".join(b.raw_text for b in region.iter_blocks())
        assert text.index("linke Spalte Zeile vier") < text.index("rechte Spalte Zeile eins")

    def test_full_width_heading_above_columns(self):
        title = words_for(60, 60, "Eine Überschrift über beide Spalten hinweg reicht weit nach rechts hinaus", 14)
        left = lines_block(
            60, 100, ["linke Spalte mit Text eins", "linke Spalte mit Text zwei", "linke Spalte mit Text drei"]
        )
        right = lines_block(
            330, 100, ["rechte Spalte mit Text eins", "rechte Spalte mit Text zwei", "rechte Spalte mit Text drei"]
        )
        region = self.seg(title + left + right)
        assert region.kind is RegionKind.STACK
        assert region.children[0].kind is RegionKind.LEAF
        assert any(r.kind is RegionKind.COLUMNS for r in region.children)

    def test_key_value_rows_are_not_columns(self):
        ws = []
        for i, (k, v) in enumerate(
            [("Von:", "Thomas Schmid"), ("An:", "Referat B6"), ("Betreff:", "Anhörung"), ("Datum:", "6. März 2025")]
        ):
            ws += words_for(70, 100 + i * 13, k) + words_for(170, 100 + i * 13, v)
        region = self.seg(ws)
        assert not any(r.kind is RegionKind.COLUMNS for r in region.iter_regions())

    def test_list_markers_are_not_a_column(self):
        ws = []
        for i, item in enumerate(["unverändert", "unverändert", "unverändert"]):
            ws += words_for(320, 100 + i * 14, f"{'abc'[i]})") + words_for(420, 100 + i * 14, item)
        region = self.seg(ws)
        assert not any(r.kind is RegionKind.COLUMNS for r in region.iter_regions())

    def test_letter_sidebar_is_aside_read_first(self):
        address = lines_block(
            70,
            150,
            ["Bayerische Staatskanzlei", "Frau Staatsrätin Muster", "Franz-Josef-Strauß-Ring 1", "80539 München"],
            11,
        )
        sidebar = lines_block(
            440,
            140,
            [
                "Verband der Testbetriebe e.V.",
                "Musterweg 5",
                "80331 München",
                "Telefon 089 123456-0",
                "Telefax 089 123456-99",
                "info@testverband.de",
            ],
            8,
        )
        body = lines_block(70, 300, PROSE, 11, char_w=4.2)
        region = self.seg(address + sidebar + body)
        cols = [r for r in region.iter_regions() if r.kind is RegionKind.COLUMNS]
        assert cols and cols[0].aside_first
        from pazufa_pdf_parser._pipeline.layout.blocks import fill_leaves

        fill_leaves(region, 1)
        order = [b.raw_text.split("\n")[0] for b in region.iter_blocks()]
        assert order[0].startswith("Verband")  # sidebar first
        assert order[-1].startswith("Dies ist")  # body last

    @pytest.mark.parametrize(
        "rows,right_size,aside",
        [
            ([("Strobl", "Dr. Bayaz"), ("Dr. Hoffmeister-Kraut", "Olschowski"), ("Gentges", "Lucha")], 14, False),
            (
                [
                    ("Landtag von Bayern", "Ihr Zeichen: AB 12"),
                    ("Herrn Max Mustermann", "Datum: 03.03.2026"),
                    ("Maximilianeum", "Telefon 089 1234"),
                    ("81627 München", "Bearbeiter: Huber"),
                ],
                10,
                True,
            ),
        ],
        ids=["signature-lists", "address-beside-smaller-sidebar"],
    )
    def test_columns_pairing_up_line_for_line(self, rows, right_size, aside):
        # Gesetzblatt ministers sign in two lists read left first; a letter's sidebar aligned with the
        # address field stays a sidebar
        ws = [
            w
            for i, (a, b) in enumerate(rows)
            for w in words_for(100, 190 + 18 * i, a, 14) + words_for(420, 190 + 18 * i, b, right_size)
        ]
        region = self.seg(ws)
        cols = [r for r in region.iter_regions() if r.kind is RegionKind.COLUMNS]
        assert cols and cols[0].aside_first is aside

    @pytest.mark.parametrize(
        "indent,right_x,right_char_w,expected",
        [
            (90, 430, 5.0, ["1.", "Begründung", "2.", "Aussprache"]),
            (70, 430, 5.0, ["Begründung", "Aussprache", "1.", "2."]),
            (90, 300, 11.0, ["1.", "2.", "Begründung", "Aussprache"]),
            (None, 430, 5.0, ["1.", "Begründung", "2.", "Aussprache"]),
        ],
        ids=["agenda-row-by-row", "header-number-sidebar-first", "wide-column-left-first", "one-line-items"],
    )
    def test_column_beside_numbered_items(self, indent, right_x, right_char_w, expected):
        # an agenda prints each item's speaking times beside it (#8); a number with the next line flush under
        # it is a header like "17. Wahlperiode", and a wide right column is a column of its own
        ws = []
        for y, number, title, aside in [
            (100, "1.", "Antrag der Fraktion", "Begründung: 5 Min."),
            (200, "2.", "Fragestunde – Drucksache 18/2", "Aussprache:"),
        ]:
            ws += words_for(70, y, number) + words_for(90, y, title)
            if indent:
                ws += lines_block(indent, y + 13, ["mit einem längeren Titel der Fraktion", "– Drucksache 18/1"])
            ws += lines_block(right_x, y, [aside, "5 Min. je Fraktion"], char_w=right_char_w)
        region = self.seg(ws)
        fill_leaves(region, 1)
        text = " ".join(b.raw_text for b in region.iter_blocks())
        assert [text.index(m) for m in expected] == sorted(text.index(m) for m in expected)

    def test_sidebar_running_on_beside_a_numbered_item(self):
        # a letterhead sidebar may run on beside the first numbered answer; an agenda's times start beside their item
        ws = lines_block(70, 74, ["Bayerischer Landtag", "Maximilianeum", "81627 München"])
        ws += words_for(70, 139, "Zu den Fragen nehme ich wie folgt Stellung:") + words_for(70, 165, "1.")
        ws += lines_block(90, 165, ["Wie viele Stellen sind im Haushalt", "vorgesehen und besetzt?"])
        sidebar = ["Bearbeiter: Huber", "Telefon 089 1234", "Telefax 089 1235", "Datum 12.03.2024", "Az. 1-2345"]
        ws += lines_block(400, 74, [*sidebar, "Ihr Zeichen", "vom 1.3.2024", "Az. 9-8765"], size=8, leading=1.625)
        region = self.seg(ws)
        fill_leaves(region, 1)
        text = " ".join(b.raw_text for b in region.iter_blocks())
        assert text.index("Az. 9-8765") < text.index("Bayerischer")

    @pytest.mark.parametrize(
        "starts,columns",
        [((310, 310, 310), True), ((310, 313, 317), False), ((310, 310), False)],
        ids=["tab-stop", "ragged", "two-lines"],
    )
    def test_gutter_narrower_than_an_em_before_a_tab_stop(self, starts, columns):
        # the cells of a borderless Word table lie only their padding apart (Tagesordnung 18/14); the word after
        # a wide space in justified text starts anywhere, in two lines at the same x by chance (BY e-mail sample)
        ws = []
        for i, (end, start) in enumerate(zip((303, 302, 304), starts)):
            y = 100 + 11 * i  # touching lines: one strip
            ws += [Word("links", BBox(70, y, end, y + 10), size=10)] + words_for(start, y, "rechts Zeile")
        region = self.seg(ws)
        assert any(r.kind is RegionKind.COLUMNS for r in region.iter_regions()) is columns

    def test_synopsis_detection(self):
        txt = [
            "Artikel 1 Änderung des Stiftungsgesetzes",
            "Das Stiftungsgesetz vom 30. Mai 2023",
            "wird wie folgt geändert: In § 6 werden",
            "die Wörter gestrichen und ersetzt.",
        ]
        right = list(txt)
        right[3] = "die Wörter gestrichen. (unverändert)"
        region = self.seg(lines_block(60, 100, txt) + lines_block(320, 100, right))
        from pazufa_pdf_parser._pipeline.layout.blocks import fill_leaves

        fill_leaves(region, 1)
        detect_synopsis(region, lambda r: " ".join(b.raw_text for b in r.iter_blocks()))
        assert any(r.synopsis for r in region.iter_regions())

    def test_different_columns_are_not_synopsis(self):
        left = lines_block(
            60,
            100,
            [
                "Haushalt und Finanzen der Gemeinde",
                "werden jährlich neu beschlossen und",
                "vom Rat in öffentlicher Sitzung beraten",
            ],
        )
        right = lines_block(
            320,
            100,
            [
                "Sportverein meldet neue Mitglieder",
                "Training jeden Dienstag im Freibad",
                "Anmeldung beim Vorstand möglich",
            ],
        )
        region = self.seg(left + right)
        from pazufa_pdf_parser._pipeline.layout.blocks import fill_leaves

        fill_leaves(region, 1)
        detect_synopsis(region, lambda r: " ".join(b.raw_text for b in r.iter_blocks()))
        assert not any(r.synopsis for r in region.iter_regions())

    def test_empty_input(self):
        region = self.seg([])
        assert list(region.iter_blocks()) == []

    @pytest.mark.parametrize("footer_lines", [2, 1], ids=["two-column-footer", "single-tabbed-row"])
    def test_footer_columns_below_a_margin_page_number(self, footer_lines):
        # BW page 1: the masthead date and the page number "1" open a right-margin gap down the whole page
        masthead = words_for(70, 60, "17. Wahlperiode") + words_for(400, 60, "22.6.2021")
        row = words_for(70, 700, "Eingegangen: 22.6.2021 / Ausgegeben: 25.6.2021") + words_for(515, 698, "1", 14)
        left = ["Drucksachen sind im Internet", "abrufbar unter: www.example.de"][:footer_lines]
        right = ["Der Landtag druckt auf Recycling-", "papier mit dem Blauen Engel."][:footer_lines]
        footer = lines_block(70, 716, left, 9, leading=1.0) + lines_block(300, 716, right, 9, leading=1.0)
        region = self.seg(masthead + lines_block(70, 100, PROSE) + row + footer)
        fill_leaves(region, 1)
        columns = [r for r in region.iter_regions() if r.kind is RegionKind.COLUMNS]
        assert len(columns) == footer_lines - 1  # one row with a tab is not a column pair
        if columns:
            assert [b.raw_text.split("\n")[0] for b in columns[0].iter_blocks()] == [left[0], right[0]]


class TestBlocks:
    def test_paragraph_gap_splits(self):
        lines = build_lines(lines_block(70, 100, PROSE) + lines_block(70, 160, PROSE))
        blocks = split_blocks(lines, 1)
        assert len(blocks) == 2

    def test_heading_under_a_table_stays_apart_from_its_paragraph(self):
        # 17/1104 p. 50: under a table, date, signer and "Begründung" stand apart and outnumber the paragraph's lines
        rows = [(100, "Stuttgart, 10. März 2021"), (126, "Die Ministerin"), (152, "Begründung")]
        rows += [(178, "Mit dem Gesetz wird der Zuschuss"), (191, "an die Träger erhöht."), (231, "Anlage")]
        lines = build_lines([w for y, text in rows for w in words_for(70, y, text)])
        blocks = split_blocks(lines, 1, short_paragraphs=True)
        assert [b.raw_text for b in blocks][2:4] == [
            "Begründung",
            "Mit dem Gesetz wird der Zuschuss\nan die Träger erhöht.",
        ]

    @pytest.mark.parametrize(
        "texts,kinds",
        [
            (["Einleitung zum Thema:", "1. Erster Punkt", "2. Zweiter Punkt", "a) Unterpunkt"], "PLLL"),
            (
                [
                    "Der kinderbezogene Teil des Familienzuschlags erhöht sich für das erste Kind",
                    "- in den Besoldungsgruppen A 7 bis A 10 um 56,82",
                    "- in den Besoldungsgruppen A 11 bis A 13 um 28,41",
                ],
                "PLL",
            ),
            (
                [
                    "Der kinderbezogene Teil des Familienzuschlags erhöht sich für das erste Kind",
                    "– wie im Ausschuss beschlossen – um weitere",
                    "28,41 Euro im Monat.",
                ],
                "P",
            ),
            (
                [
                    "Der kinderbezogene Teil des Familienzuschlags erhöht sich für das erste Kind",
                    "– wie im Ausschuss beschlossen – um 28,41 Euro in den Gruppen:",
                    "1. A 7 bis A 10",
                ],
                "PL",
            ),
            (
                [
                    "Für die Erstattung der Kosten gilt das Verfahren nach den Vorschriften des",
                    "§ 12 Absatz 3 des Landesverwaltungsgesetzes entsprechend,",
                    "§ 13 bleibt unberührt.",
                ],
                "PL",
            ),
            # a sentence wrapped onto two lines that start alike runs to the margin, as no one-line item does
            (
                [
                    "Der kinderbezogene Teil des Familienzuschlags erhöht sich für das erste Kind",
                    "– wie im Ausschuss beschlossen – um weitere 28,41 Euro im Monat und für jedes",
                    "– auch nach dem Stichtag geborene – weitere Kind um 12,50 Euro im Monat.",
                ],
                "PL",
            ),
            (
                [
                    "Für die Erstattung der Kosten gilt das Verfahren nach den Vorschriften des",
                    "§ 12 Absatz 3 des Landesverwaltungsgesetzes, soweit nicht abweichend von",
                    "§ 12 Absatz 4 eine andere Regelung getroffen ist.",
                ],
                "PL",
            ),
        ],
        ids=[
            "numbered",
            "bullets-after-a-running-line",
            "dash-inside-a-sentence",
            "dash-before-a-numbered-item",
            "sections-in-a-sentence",
            "dashes-in-a-sentence",
            "same-section-in-a-sentence",
        ],
    )
    def test_list_items_split(self, texts, kinds):
        blocks = split_blocks(build_lines(lines_block(70, 100, texts)), 1)
        assert "".join(b.kind.name[0] for b in blocks) == kinds

    @pytest.mark.parametrize(
        "lead,blocks",
        [
            (["Sehr geehrter Herr Staatsminister,"], 2),
            (["Sehr geehrter Herr Dr. Lohner,", "sehr geehrte Damen und Herren,"], 2),
            (["Liebe Kolleginnen und Kollegen, uns kann nicht egal sein, dass die Jugendlichen im Netz,"], 1),
        ],
        ids=["salutation", "two-salutations", "speech-line"],
    )
    def test_salutation_stands_alone(self, lead, blocks):
        # the body may follow a letter's salutation at the leading (BY letter-image-letterhead-ocr-merge); a speech
        # runs on past a line that starts like one (Plenarprotokoll 18/10)
        lines = build_lines(lines_block(70, 100, [*lead, *PROSE[:2]]))
        assert len(split_blocks(lines, 1)) == blocks

    def test_wrapped_date_is_not_list_item(self):
        lines = build_lines(
            lines_block(70, 100, ["Der Ausschuss hat in seiner Sitzung am", "17. Juli 2025 beraten und beschlossen."])
        )
        blocks = split_blocks(lines, 1)
        assert len(blocks) == 1

    def test_font_change_splits_heading(self):
        ws = words_for(70, 100, "Überschrift", 16, bold=True) + lines_block(70, 122, PROSE)
        blocks = split_blocks(build_lines(ws), 1)
        assert len(blocks) == 2
        classify_headings(blocks, 10.0)
        assert blocks[0].kind is BlockKind.HEADING and blocks[0].level == 1
        assert blocks[1].kind is BlockKind.PARAGRAPH

    @pytest.mark.parametrize(
        "words,blocks",
        [
            (
                words_for(70, 100, "Information über Staats-", bold=True)
                + words_for(70, 113, "vertragsentwürfe; hier"),
                1,
            ),
            (words_for(70, 100, "Information über Staats-", 13) + words_for(70, 114, "vertragsentwürfe; hier"), 1),
            (
                words_for(70, 100, "Information über Staats\u2010", bold=True) + words_for(70, 113, "vertragsentwürfe"),
                1,
            ),
            (
                words_for(70, 100, "für Digitalisierung und Europa Ma-")
                + words_for(70, 113, "nuel Hagel:", bold=True)
                + words_for(130, 113, "Frau Präsidentin!"),
                1,
            ),
            (words_for(70, 100, "Information über Staats -", bold=True) + words_for(70, 113, "vertragsentwürfe"), 2),
            (words_for(70, 100, "Information über Staats-", bold=True) + words_for(70, 140, "vertragsentwürfe"), 2),
            (words_for(70, 100, "Beantragte Zu-") + words_for(70, 124, "schüsse:"), 1),
            (words_for(300, 100, "Verwaltungs-") + words_for(70, 113, "aufgaben des Landes"), 2),
            (words_for(70, 100, "a) Vor-") + words_for(70, 113, "b) Nachname"), 2),
        ],
        ids=[
            "bold-change",
            "size-change",
            "unicode-hyphen",
            "speaker-label",
            "dash",
            "paragraph-gap",
            "cell-spacing",
            "side-by-side",
            "list-markers",
        ],
    )
    def test_hyphenated_word_keeps_a_style_change_in_one_block(self, words, blocks):
        # a protocol ToC entry switches from its bold title to regular text inside a hyphenated word
        assert len(split_blocks(build_lines(words), 1)) == blocks

    def test_split_blocks_without_lines(self):
        assert split_blocks([], 1) == []

    def test_run_in_speaker_label_starts_block(self):
        ws = words_for(70, 100, "Präsidentin Aigner:", bold=True) + words_for(170, 100, "Das Wort hat Herr Huber.")
        ws += words_for(70, 113, "Martin Huber (CSU):", bold=True) + words_for(175, 113, "Danke schön.")
        blocks = split_blocks(build_lines(ws), 1)
        assert len(blocks) == 2

    def test_marker_detection(self):
        assert starts_with_marker("1. Punkt")
        assert starts_with_marker("aa) Unterpunkt")
        assert starts_with_marker("(2) Absatz")
        assert starts_with_marker("§ 3 Inkrafttreten")
        assert starts_with_marker("• Aufzählung")
        assert not starts_with_marker("17. Juli 2025")
        assert not starts_with_marker("19. Wahlperiode")
        assert not starts_with_marker("Normaler Text")


class TestFurniture:
    def page(self, n, header, footer=None, body="Inhalt der Seite mit Text"):
        p = Page(number=n, width=595, height=842)
        ws = words_for(70, 30, header) + words_for(70, 300, body + f" {n}")
        if footer:
            ws += words_for(280, 810, footer)
        p.words = ws
        p.lines = build_lines(ws)
        return p

    def test_running_header_and_page_numbers(self):
        pages = [self.page(i, f"Drucksache 19/1234 Bayerischer Landtag Seite {i}", str(i)) for i in range(1, 4)]
        furn = detect_furniture(pages)
        kinds = {(pi, k) for (pi, _), k in furn.items()}
        assert (0, BlockKind.HEADER) in kinds and (2, BlockKind.HEADER) in kinds
        assert (1, BlockKind.PAGE_NUMBER) in kinds
        # body lines are never furniture
        for (pi, li), _ in furn.items():
            assert "Inhalt" not in pages[pi].lines[li].text

    def test_alternating_headers(self):
        pages = [
            self.page(1, "Drucksache 20/3769 Landtag – 20. Wahlperiode"),
            self.page(2, "Landtag – 20. Wahlperiode Drucksache 20/3769"),
        ]
        assert len(detect_furniture(pages)) == 2

    @pytest.mark.parametrize(
        "header,repeats",
        [
            ("{}. Beschlussempfehlung und Bericht des Ausschusses für", False),
            ("9:{} bis 10:15 Uhr", False),
            ("17. Wahlperiode – Landtag von Baden-Württemberg", True),
            ("{} Landtag von Bayern – 18. Wahlperiode", True),
        ],
        ids=["agenda-items", "time-slots", "same-number", "page-number"],
    )
    def test_numbered_line_atop_each_page(self, header, repeats):
        # BW Tagesordnung 17/135 starts pp. 4–7 with items 16, 19, 23, 26 of the same wording, 18/14 ends pp. 1–2
        # with a time slot; a running header keeps its number or counts the pages
        pages = [self.page(i, header.format(3 * i + 13)) for i in range(1, 5)]
        headers = [k for k in detect_furniture(pages).values() if k is BlockKind.HEADER]
        assert len(headers) == (4 if repeats else 0)

    def test_single_page_keeps_header(self):
        pages = [self.page(1, "Einmaliger Briefkopf der Firma")]
        assert detect_furniture(pages) == {}

    def test_long_document_compares_nearest_pages(self):
        # left and right pages alternate their running header, each on half of a page's nearest pages, also at
        # the document's ends; a line on every fourth page is text
        pages = [
            self.page(
                i,
                "Landtag von Baden-Württemberg" if i % 2 else "Drucksache 17/1104 17. Wahlperiode",
                "Anlage zum Protokoll" if i % 4 == 0 else None,
            )
            for i in range(1, 101)
        ]
        kinds = detect_furniture(pages)
        assert sorted(pi for (pi, _), k in kinds.items() if k is BlockKind.HEADER) == list(range(100))
        assert BlockKind.FOOTER not in kinds.values()

    def test_band_comparisons_grow_linearly_with_pages(self, monkeypatch):
        # compared with every page, layout time grew with the square of the page count
        spy = Mock(wraps=furniture._similar)
        monkeypatch.setattr(furniture, "_similar", spy)
        vocab = "Antrag Beschluss Landtag Ausschuss Haushalt Gesetz Bericht Anhörung Fraktion Sitzung".split()

        def comparisons(n):
            spy.reset_mock()
            rng = random.Random(n)
            detect_furniture([self.page(i, " ".join(rng.sample(vocab, 6))) for i in range(1, n + 1)])
            return spy.call_count

        assert comparisons(240) < 2.5 * comparisons(120)

    def test_page_number_patterns(self):
        for t in ["3", "- 3 -", "Seite 3", "Seite 3 von 10", "3 / 10", "S. 4", "ii", "XIV"]:
            assert is_page_number(t), t
        for t in ["§ 3", "Seite drei", "Kapitel 3", "ll", "IIII", "C"]:
            assert not is_page_number(t)

    def test_normalize_key(self):
        assert normalize_key("Seite 12 von 30") == normalize_key("Seite 3 von 30")


@pytest.mark.parametrize(
    "text,value",
    [
        ("- 3 -", 3),
        ("3 / 10", 3),
        ("Seite 12 von 30", 12),
        ("II", 2),
        ("xiv", 14),
        ("ll", None),
        ("§ 3", None),
        ("", None),
    ],
    ids=["dashes", "of-total", "seite", "roman", "roman-subtractive", "ocr-ll", "paragraph", "empty"],
)
def test_page_number_value(text, value):
    assert page_number_value(text) == value


@pytest.mark.parametrize(
    "word,dropped",
    [
        (Word("Anweisung", BBox(70, 200, 90, 200.5), size=0.5), True),
        (Word("–", BBox(70, 200, 73, 200.6), size=0.6), False),  # pdfium measures a lone dash this small
        (Word("Anweisung", BBox(70, 200, 90, 200.5), size=0.5, source=TextSource.OCR), False),  # a speck
    ],
    ids=["tiny-word", "lone-dash", "ocr-word"],
)
def test_drop_hidden(word, dropped):
    page = Page(number=1, width=595, height=842, words=[*words_for(70, 100, "Sichtbarer Text"), word])
    assert drop_hidden(page, SCAN_COVERAGE) == dropped
    assert len(page.extras) == dropped and (word not in page.words) is dropped


def test_drop_hidden_on_empty_page():
    page = Page(number=1, width=595, height=842)
    assert drop_hidden(page, SCAN_COVERAGE) == 0 and page.extras == []
