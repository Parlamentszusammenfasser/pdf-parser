"""Detection of page furniture: running headers, footers and page numbers."""

from __future__ import annotations

import re
from collections import Counter
from difflib import SequenceMatcher

from ..model import BBox, Block, BlockKind, Line, Page
from .lines import make_line, split_cells

BAND = 0.14  # fraction of the page height considered header / footer zone
MAX_BAND_LINES = 5  # association letters print "1 von 3" above a four-line footer
SIMILAR = 0.85  # fuzzy match ratio for repeated header/footer lines
REPEAT_SHARE = 0.4  # below one half: left/right pages carry different running headers
REPEAT_WINDOW = 40  # nearest pages a band line is compared with; all pages made layout time grow quadratically
MIN_KEY_LEN = 3  # keys like "#" (a bare number) would repeat on every page

_PAGE_WORD = r"(?:seite|page|s\.|blatt)"
_ROMAN = r"(?=[ivxl])(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3})"  # up to 89 for front matter; rejects OCR "ll"
_PAGE_NUMBER_RES = [
    re.compile(r"^[-–—]?\s*\d{1,4}\s*[-–—]?$"),
    re.compile(rf"^{_PAGE_WORD}\s*\d{{1,4}}(\s*(von|of|/)\s*\d{{1,4}})?\.?$", re.I),
    re.compile(r"^\d{1,4}\s*(/|von|of)\s*\d{1,4}$", re.I),
    re.compile(rf"^{_ROMAN}$", re.I),
]
_ROMAN_VALUES = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100}
# on squeezed text: "2/5" is also Drucksache 2/5, while "2 von 5" only ever counts pages
_SLASH_TOTAL = re.compile(r"^(\d{1,4})/(\d{1,4})$")
# any squeezed form that confirms one: a letter counts "1/3", then "Seite 2 von 3" ("Seite2von3")
_ANY_TOTAL = re.compile(rf"^(?:{_PAGE_WORD})?(\d{{1,4}})(?:/|von|of)(\d{{1,4}})\.?$", re.I)
_PAGE_WORD_NUMBER = re.compile(rf"\b{_PAGE_WORD}\s*(\d{{1,4}})\b", re.I)  # "… | Seite 1 von 2" in a header
# page 1 masthead ending in the document's own number: "Landtag von Baden-Württemberg<tab>Drucksache 17 / 273"
_MASTHEAD = re.compile(r"(^|\t(\d{1,2}\.\d{1,2}\.\d{4} )?)(Drucksache|Plenarprotokoll) \d+ ?/ ?\d+$")
# an agenda's item numbers and time slots change from page to page where a running header keeps its numbers or
# counts the pages (BW Tagesordnung 17/135 items atop pp. 4-7, 18/14 time slots at the foot of pp. 1-2)
_AGENDA_START = re.compile(r"\d{1,3}\.\s|\d{1,2}:\d{2}\b")
# a two-page Gesetzblatt issue prints its running header once, on page 2
_GAZETTE_HEADER = re.compile(r"^Gesetzblatt für .+, Jahrgang \d{4}, Nr\. \d+ vom \d{1,2}\. \w+ \d{4}$")


def is_page_number(text: str) -> bool:
    t = " ".join(text.split())
    return any(r.match(t) for r in _PAGE_NUMBER_RES)


def page_number_value(text: str) -> int | None:
    """The number a page-number text counts: "- 2 -", "2 / 5" and "Seite 2" give 2, "II" gives 2."""
    if not is_page_number(text):
        return None
    if m := re.search(r"\d+", text):
        return int(m.group())
    values = [_ROMAN_VALUES[c] for c in text.strip().lower()]
    return sum(-v if v < nxt else v for v, nxt in zip(values, [*values[1:], 0], strict=True))


def counts_page(text: str, page: Page) -> bool:
    """A page-number text that counts this page; "N/M" only when ``mark_page_of_total`` found it does, so only
    in the top or bottom band or a sideways page's margin."""
    return is_page_number(text) and (not _SLASH_TOTAL.match(t := _squeeze(text)) or t in page.page_of_total)


def mark_page_of_total(pages: list[Page], page_count: int) -> None:
    """Set ``page_of_total`` from the last cell of each band line and of each margin line found so far (a
    sideways page's). "17/1076" is as much Drucksache 17/1076 as page 17 of 1076: it counts a page when N is
    one of the PDF's pages and it is "1/1", reads its own PDF page, or another "N/M" or "Seite N/M" counts the same
    total on another page; a total beyond the PDF's pages needs most pages counted."""
    # shortcut: a date "03/24" on page 3 and "11/24" on page 11 of a 30-page PDF still count pages; check that
    # N advances with the PDF page once such a document turns up
    cells = [_band_cells(p) for p in pages]
    found = [_plausible(cs, page_count) for cs in cells]
    pages_with = Counter(r for f in found for r in f)
    # a header cell "3/12" over the page number "n/12" on most pages reads no page but its own
    readings = [
        _without_tables({r for r in f if 2 * pages_with[r] <= len(pages) or _own(r, page, page_count)})
        for page, f in zip(pages, found, strict=True)
    ]
    counted: dict[int, set[int]] = {}  # total -> the N pages read of it
    for rs in readings:
        for n, total in rs:
            counted.setdefault(total, set()).add(n)
    for page, cs, rs in zip(pages, cells, readings, strict=True):
        for cell in cs:
            if not (m := _SLASH_TOTAL.match(cell)) or (reading := (int(m[1]), int(m[2]))) not in rs:
                continue
            ns = counted[reading[1]]
            # a scrape missing its last pages numbers most of them; dates "03/2023", "11/2023" number two
            fits = reading[1] <= page_count or 2 * len(ns) > len(pages)
            if _own(reading, page, page_count) or (ns != {reading[0]} and fits):
                page.page_of_total.add(cell)


def _own(reading: tuple[int, int], page: Page, page_count: int) -> bool:
    # a one-page letter attached to a statement counts "1/1" in the middle of the document
    return reading[1] == 1 or reading == (page.number, page_count)


def _plausible(cells: list[str], page_count: int) -> set[tuple[int, int]]:
    """The plausible (N, M) a page's cells count, any form: N is one of the PDF's pages and N <= M; M may
    exceed them, as in a scrape missing its last pages."""
    found: set[tuple[int, int]] = set()
    for cell in cells:
        if r := _ANY_TOTAL.match(cell):
            n, total = int(r[1]), int(r[2])
            if 1 <= n <= min(total, page_count):
                found.add((n, total))
    return found


def _without_tables(readings: set[tuple[int, int]]) -> set[tuple[int, int]]:
    """A page reading two N of one total is a table ("Anlage 1/5", "Anlage 2/5") and counts none of it."""
    totals = Counter(total for _, total in readings)
    return {r for r in readings if totals[r[1]] == 1}


def _band_cells(page: Page) -> list[str]:
    lines = [ln for band in _band_lines(page) for ln in band] + [ln for b in page.furniture for ln in b.lines]
    return [_last_cell(ln) for ln in lines]


def _last_cell(line: Line) -> str:
    return _squeeze(line.text.split("\t")[-1])


def normalize_key(text: str) -> str:
    t = text.lower()
    start = m.group() if (m := _AGENDA_START.match(t)) else ""
    t = re.sub(r"\d+", "#", t[len(start) :])
    t = re.sub(r"[^\w#]+", " ", t)
    return " ".join((start + t).split())


def _band_lines(page: Page) -> tuple[list[Line], list[Line]]:
    top = [ln for ln in page.lines if ln.bbox.y0 <= page.height * BAND][:MAX_BAND_LINES]
    bottom = [ln for ln in page.lines if ln.bbox.y1 >= page.height * (1 - BAND)][-MAX_BAND_LINES:]
    return top, bottom


def _similar(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    if a[0].isdigit() and b[0].isdigit() and a.split()[0] != b.split()[0]:
        return False  # two agenda items or time slots
    # order-insensitive comparison handles alternating (even/odd) header layouts
    ta, tb = sorted(a.split()), sorted(b.split())
    if ta == tb:
        return True
    return _close(a, b) or _close(" ".join(ta), " ".join(tb))


def _close(a: str, b: str) -> bool:
    # the cheap upper bounds reject most pairs; full ratio() made a 49-page protocol take ~10 s
    m = SequenceMatcher(None, a, b, autojunk=False)
    return m.real_quick_ratio() >= SIMILAR and m.quick_ratio() >= SIMILAR and m.ratio() >= SIMILAR


def detect_furniture(pages: list[Page]) -> dict[tuple[int, int], BlockKind]:
    """Return ``{(page_index, line_index): kind}`` for furniture lines.

    A line in the top/bottom band is furniture if it is a page number or if a
    similar line (digits normalised, fuzzy) appears in the same band on enough
    of the ``REPEAT_WINDOW`` nearest other pages. The first line of the first
    page is a header also without repetition when it is a Drucksache or
    Plenarprotokoll masthead, the first line of any page when it is a
    Gesetzblatt running header. An "N/M" line is a page number when
    ``mark_page_of_total`` says so, a running header when a neighbour repeats
    it ("Drucksache" / "17/273" stacked on every page), else body text: a
    wrapped "Drucksache 17/1076".
    """
    result: dict[tuple[int, int], BlockKind] = {}
    bands = [_band_lines(p) for p in pages]
    keys = [[[normalize_key(ln.text) for ln in band] for band in page_bands] for page_bands in bands]
    # a page number may close a line: "poststelle@lfv.de<tab>1 / 2"
    cells = [[[_last_cell(ln) for ln in p[which]] for p in bands] for which in (0, 1)]
    need = max(1, round(REPEAT_SHARE * min(len(pages) - 1, REPEAT_WINDOW)))
    for pi, page in enumerate(pages):
        index = {id(ln): li for li, ln in enumerate(page.lines)}
        for which, kind in ((0, BlockKind.HEADER), (1, BlockKind.FOOTER)):
            others = [keys[pj][which] for pj in _window(pi, len(pages)) if pj != pi]
            for ln, key in zip(bands[pi][which], keys[pi][which], strict=True):
                li = index[id(ln)]
                if _SLASH_TOTAL.match(text := _squeeze(ln.text)):
                    if text in page.page_of_total:
                        found = BlockKind.PAGE_NUMBER
                    elif any(text in cells[which][pj] for pj in _near(pi, pages)):
                        found = kind
                    else:
                        found = None
                elif is_page_number(ln.text):
                    found = BlockKind.PAGE_NUMBER
                elif li == which == 0 and _is_one_off_header(pi, ln.text):
                    found = kind
                else:  # digits are normalised: "… Wahlperiode 12" repeats as "… Wahlperiode 13"
                    found = kind if _repeats(key, others, need) else None
                if found is not None:
                    result[(pi, li)] = found
    return result


def _window(pi: int, n: int) -> range:
    """The pages around page ``pi``, shifted inside the document, so a document of up to ``REPEAT_WINDOW`` + 1
    pages still compares every page, as before the window."""
    lo = max(0, min(pi - REPEAT_WINDOW // 2, n - REPEAT_WINDOW - 1))
    return range(lo, min(n, lo + REPEAT_WINDOW + 1))


def _squeeze(text: str) -> str:
    return "".join(text.split())  # OCR reads "17/273" as "17/ 273" on some pages


def _repeats(key: str, others: list[list[str]], need: int) -> bool:
    """A similar key appears in the band of at least ``need`` other pages."""
    if len(key) < MIN_KEY_LEN:
        return False
    hits = 0
    for i, keys in enumerate(others, 1):
        hits += any(_similar(key, other) for other in keys)
        if hits >= need:  # stop early: _similar is the slow part
            return True
        if hits + len(others) - i < need:  # the pages left cannot reach it
            return False
    return False


def _is_one_off_header(page_index: int, text: str) -> bool:
    if _GAZETTE_HEADER.match(text):
        return True
    # a colon marks an e-mail field instead ("Betreff:<tab>Drucksache 18/123")
    return page_index == 0 and ":" not in text and bool(_MASTHEAD.search(text))


def assign_printed_pages(pages: list[Page]) -> None:
    """Set ``printed_page``: a page-number line, else "Seite N" in a header or footer, else a number
    opening or closing a header or footer line that the next or previous page continues (N±1).

    A page number closing a band line beside other text ("Bayerisches<tab>177") becomes a page-number
    block of its own when the next or previous page continues it."""
    _split_number_cells(pages)
    own = [_own_numbers(p) for p in pages]
    edges = [_edge_numbers(p) for p in pages]
    for i, page in enumerate(pages):
        # a number the next page repeats is a year, a phone number or a document number
        steady = [n for n in own[i] if not any(n in own[j] for j in _near(i, pages))]
        counted = [
            str(n) for n in edges[i] if any(n + j - i in edges[j] and n not in edges[j] for j in _near(i, pages))
        ]
        page.printed_page = next(iter(steady + counted), None)


def _near(i: int, pages: list[Page]) -> list[int]:
    return [j for j in (i - 1, i + 1) if 0 <= j < len(pages)]  # parsed pages are a contiguous range


def _split_number_cells(pages: list[Page]) -> None:
    own = [{v for t in _own_numbers(p) if (v := page_number_value(t)) is not None} for p in pages]
    edges = [set(_edge_numbers(p)) for p in pages]
    # a year or document number the neighbour repeats counts no page; "1 / 2" and "2 / 2" share only their total
    known = [_unrepeated(own, i, pages) | _unrepeated(edges, i, pages) for i in range(len(pages))]
    for i, page in enumerate(pages):
        found = [
            (block, k, cells)
            for block in [*page.furniture, *page.blocks]
            for k, ln in enumerate(block.lines)
            if _in_band(ln, page)
            and len(cells := split_cells(ln.words)) > 1
            and (n := page_number_value(text := " ".join(w.text for w in cells[-1]))) is not None
            and counts_page(text, page)
            and any(n + j - i in known[j] for j in _near(i, pages))
        ]
        for block, k, cells in found:
            number = make_line(cells[-1])
            block.lines[k] = make_line([w for cell in cells[:-1] for w in cell])
            block.bbox = BBox.enclosing(ln.bbox for ln in block.lines)
            page.furniture.append(Block(lines=[number], bbox=number.bbox, page=page.number, kind=BlockKind.PAGE_NUMBER))


def _unrepeated(numbers: list[set[int]], i: int, pages: list[Page]) -> set[int]:
    return {n for n in numbers[i] if not any(n in numbers[j] for j in _near(i, pages))}


def _in_band(line: Line, page: Page) -> bool:
    return line.bbox.y0 <= page.height * BAND or line.bbox.y1 >= page.height * (1 - BAND)


def _own_numbers(page: Page) -> list[str]:
    """Page-number lines first ("- 2 -", "2 / 5", "II"), then "Seite N" inside headers and footers."""
    lines = [" ".join(b.raw_text.split()) for b in page.furniture if b.kind is BlockKind.PAGE_NUMBER]
    found = [m.group() if (m := re.search(r"\d+", t)) else t for t in lines]
    others = [b.raw_text for b in page.furniture if b.kind is not BlockKind.PAGE_NUMBER]
    return found + [m.group(1) for t in others for m in _PAGE_WORD_NUMBER.finditer(t)]


def _edge_numbers(page: Page) -> list[int]:
    """Numbers opening or closing a header or footer line, top-down: "178 Bayerisches …", "… Wahlperiode 1"."""
    tokens = [ln.text.split() for b in page.furniture for ln in b.lines]
    # isdecimal: a footnote mark "²" is a digit to isdigit() but not a number to int()
    return [int(t) for ts in tokens for t in ts[:1] + ts[-1:] if t.isdecimal() and len(t) <= 4]
