"""Page segmentation: recursive XY-cut with gutter-compatible strip grouping.

The page body is cut horizontally into strips at whitespace rows. Consecutive
strips sharing a common vertical whitespace gutter are grouped and split into
columns (recursively); consecutive single-column strips form a leaf. This keeps
paragraph flow intact while handling letter sidebars, multi-column articles and
two-column synopses. A ruled table is cut at its border lines before any
whitespace: first between rows, then between the cells of a row.
"""

from __future__ import annotations

import re
from bisect import bisect
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from statistics import median

from ..model import BBox, Line, Region, RegionKind, Word
from .lines import build_lines, median_size

MAX_DEPTH = 10
ROW_TOLERANCE = 0.3  # of a line height: centres closer than this sit on one printed row
RULE_JOIN = 1.0  # pt; the pieces of a Word table's borders meet at the cell corners
RULE_SLACK = 0.25  # of the body size: loose glyph boxes reach this far over a cell's padding
RUN_ON = 1.0  # of the body size: the lines of one paragraph or cell lie closer than this
# a page-high Word table drawn twice (stroke and fill, Drs. 18/623) has ~1000 border pieces; far more is a
# drawing, like the hatching of a Bebauungsplan map
MAX_RULES = 3000
# of the min gutter: the cells of a borderless Word table lie only their padding apart (BW Tagesordnung 18/14)
TAB_GUTTER = 0.5
TAB_LINES = 3  # lines on the page going on at one x after a wide gap make it a tab stop
TAB_ALIGN = 1.0  # pt; the lines of one table cell start this close to its left edge
_ITEM_RE = re.compile(r"\d{1,3}\.")

Interval = tuple[float, float]


@dataclass
class _Strip:
    words: list[Word]
    free: list[Interval]  # x-intervals not covered by any word (inside page bounds)


@dataclass
class _Group:
    strips: list[_Strip] = field(default_factory=list)
    free: list[Interval] = field(default_factory=list)
    columns: bool = False

    @property
    def words(self) -> list[Word]:
        return [w for s in self.strips for w in s.words]


def _union(intervals: list[Interval]) -> list[Interval]:
    out: list[Interval] = []
    for a, b in sorted(intervals):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def _complement(covered: list[Interval], lo: float, hi: float) -> list[Interval]:
    free: list[Interval] = []
    cur = lo
    for a, b in covered:
        if a > cur:
            free.append((cur, a))
        cur = max(cur, b)
    if cur < hi:
        free.append((cur, hi))
    return free


def _intersect(a: list[Interval], b: list[Interval]) -> list[Interval]:
    out: list[Interval] = []
    i = j = 0
    while i < len(a) and j < len(b):
        lo, hi = max(a[i][0], b[j][0]), min(a[i][1], b[j][1])
        if lo < hi:
            out.append((lo, hi))
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return out


class Segmenter:
    def __init__(
        self, page_width: float, page_height: float, body_size: float | None = None, rules: Iterable[BBox] = ()
    ):
        self.page_width = page_width
        self.page_height = page_height
        self.body_size = body_size
        self.rules = _table_rules(list(rules))
        self.tab_starts: list[float] = []  # x of the page's words that follow a wide gap in their line

    # ------------------------------------------------------------------ helpers
    def _min_gutter(self, words: list[Word]) -> float:
        size = self.body_size or median_size(words)
        return max(1.0 * size, 7.0)

    def _hsplit(self, words: list[Word]) -> list[list[Word]]:
        size = self.body_size or median_size(words)
        min_gap = max(0.15 * size, 1.0)
        ws = sorted(words, key=lambda w: w.bbox.y0)
        strips: list[list[Word]] = []
        cur: list[Word] = []
        bottom = -1e9
        for w in ws:
            if cur and w.bbox.y0 - bottom > min_gap:
                strips.append(cur)
                cur = []
            cur.append(w)
            bottom = max(bottom, w.bbox.y1) if len(cur) > 1 else w.bbox.y1
        if cur:
            strips.append(cur)
        return strips

    def _strip(self, words: list[Word]) -> _Strip:
        return _Strip(words, _complement(_union([(w.bbox.x0, w.bbox.x1) for w in words]), 0.0, self.page_width))

    def _interior(self, free: list[Interval], words: list[Word], min_w: float) -> list[Interval]:
        """The gaps between the words at least ``min_w`` wide, or half that before a tab stop splitting columns."""
        x0, x1 = min(w.bbox.x0 for w in words), max(w.bbox.x1 for w in words)

        def wide(a: float, b: float) -> bool:
            if b - a >= min_w:
                return True
            if b - a < TAB_GUTTER * min_w or not self._tab_stop(b):
                return False
            return _flush_at(words, b) and self._accept_columns(words, (a, b))

        return [(a, b) for a, b in free if a > x0 and b < x1 and wide(a, b)]

    def _group(self, strips: list[_Strip], min_w: float) -> list[_Group]:
        groups: list[_Group] = []
        for s in strips:
            own = self._interior(s.free, s.words, min_w)
            g = groups[-1] if groups else None
            if g is not None and g.columns:
                free = _intersect(g.free, s.free)
                gutters = self._interior(free, g.words + s.words, min_w)
                if gutters and not self._new_columns(s, own, gutters):
                    g.strips.append(s)
                    g.free = free
                    continue
            elif g is not None and not own:
                g.strips.append(s)
                continue
            groups.append(_Group([s], s.free, bool(own)))
        return groups

    def _new_columns(self, s: _Strip, own: list[Interval], gutters: list[Interval]) -> bool:
        """The strip holds columns of its own that the group's gutters miss. BW page 1 prints its
        number "1" right of the body, so the margin gap left of it would take in the two-column footer."""
        if not own or _intersect(gutters, own):
            return False
        return self._accept_columns(s.words, _widest(own))

    def _tab_stop(self, x: float) -> bool:
        """Lines on the page go on at ``x`` after a wide gap: the right column of a borderless table."""
        return sum(abs(s - x) <= TAB_ALIGN for s in self.tab_starts) >= TAB_LINES

    def _accept_columns(self, words: list[Word], gap: Interval) -> bool:
        lines = build_lines(words)
        if len(lines) < 2:
            return False  # a single tabbed row is kept as one line
        left_words = [w for w in words if w.bbox.cx < gap[0]]
        right_words = [w for w in words if w.bbox.cx >= gap[1]]
        if not left_words or not right_words:
            return False
        lx0 = min(w.bbox.x0 for w in left_words)
        rx1 = max(w.bbox.x1 for w in right_words)
        total = max(rx1 - lx0, 1.0)
        lw = gap[0] - lx0
        rw = rx1 - gap[1]
        # list markers, labels, line numbers next to text: rows of a table, not columns
        if min(lw, rw) < max(0.15 * total, 45.0):
            return False
        left_lines = build_lines(left_words)
        colon = sum(1 for ln in left_lines if ln.text.rstrip().endswith(":"))
        # label column ("Von:", "Berichterstatter:") -> key/value table, keep rows
        if colon / len(left_lines) >= 0.5 and len(left_lines) <= 12:
            return False
        return True

    # ------------------------------------------------------------------ main
    def segment(self, words: list[Word]) -> Region:
        self.tab_starts = _tab_starts(words, TAB_GUTTER * self._min_gutter(words))
        region = self._segment(words, 0)
        _assign_ids(region, "r")
        return region

    def _leaf(self, words: list[Word]) -> Region:
        bbox = BBox.enclosing(w.bbox for w in words)
        return Region(RegionKind.LEAF, bbox, words=words)

    def _segment(self, words: list[Word], depth: int) -> Region:
        if not words:
            return Region(RegionKind.STACK, BBox(0, 0, 0, 0))
        if depth >= MAX_DEPTH or len(words) == 1:
            return self._leaf(words)
        # a ruled table is read row by row, each cell whole (BW Anhörung synopsis, Drs. 18/623)
        if rows := self._row_borders(words):
            return self._rows(words, rows, depth)
        # a row of one-line cells stays one line, like the rows of a Besoldungstabelle
        if len(build_lines(words)) > 1 and (cells := self._cell_borders(words)):
            parts = [self._segment(cell, depth + 1) for cell in _split_at(words, cells, lambda w: w.bbox.cx)]
            return Region(RegionKind.COLUMNS, BBox.enclosing(w.bbox for w in words), children=parts)
        return _stack([self._split_at_gutter(gw, gap, depth) for gw, gap in self._decide_columns(words)])

    def _rows(self, words: list[Word], borders: list[float], depth: int) -> Region:
        bands = [self._segment(band, depth + 1) for band in _split_at(words, borders, lambda w: w.bbox.cy)]
        for band in bands:
            # a column border beside it: a table row, not the text above or below the table
            if any(r.height > r.width and r.y0 < band.bbox.cy < r.y1 for r in self.rules):
                for r in band.iter_regions():
                    r.ruled = True
        return _stack(bands)

    def _row_borders(self, words: list[Word]) -> list[float]:
        """y of the table rules running between the words. Word draws a row border in one piece per cell."""
        area = BBox.enclosing(w.bbox for w in words)
        top, bottom = min(w.bbox.cy for w in words), max(w.bbox.cy for w in words)
        flat = [r for r in self.rules if r.width > r.height and r.x_overlap(area) > 0 and top < r.cy < bottom]
        return sorted(y for y in {r.cy for r in flat} if not self._crossed(y, flat, words))

    def _crossed(self, y: float, flat: list[BBox], words: list[Word]) -> bool:
        """Text runs on across ``y`` where no rule marks it: a cell spanning two sub-rows (BY Gesetzblatt
        Anlage) or running text beside the table."""
        reach = RUN_ON * (self.body_size or median_size(words))
        ruled = [r for r in flat if abs(r.cy - y) <= RULE_JOIN]
        above = [w.bbox for w in words if w.bbox.cy < y < w.bbox.y1 + reach]
        under = [w.bbox for w in words if w.bbox.y0 - reach < y < w.bbox.cy]
        below = [b for b in under if not any(r.x0 <= b.cx <= r.x1 for r in ruled)]  # no rule at y over them
        return any(a.x_overlap(b) > 0 for a in above for b in below)

    def _cell_borders(self, words: list[Word]) -> list[float]:
        """x of the table rules running the words' full height, so a heading over several columns stays whole.
        Word draws a column border in one piece per row, and per sub-row beside a merged cell."""
        area = BBox.enclosing(w.bbox for w in words)
        slack = RULE_SLACK * (self.body_size or median_size(words))
        top, bottom = area.y0 + slack, area.y1 - slack
        left, right = min(w.bbox.cx for w in words), max(w.bbox.cx for w in words)
        tall = [r for r in self.rules if r.height > r.width and left < r.cx < right]

        def joined(x: float) -> list[Interval]:
            return _union([(r.y0 - RULE_JOIN, r.y1 + RULE_JOIN) for r in tall if abs(r.cx - x) <= RULE_JOIN])

        return sorted(x for x in {r.cx for r in tall} if any(a <= top and bottom <= b for a, b in joined(x)))

    def _decide_columns(self, words: list[Word]) -> list[tuple[list[Word], Interval | None]]:
        """Groups of strips with the gutter to split each at; rejected groups merge into neighbouring flow groups."""
        min_w = self._min_gutter(words)
        strips = [self._strip(s) for s in self._hsplit(words)]
        decided: list[tuple[list[Word], Interval | None]] = []
        for g in self._group(strips, min_w):
            gap = None
            if g.columns:
                gaps = self._interior(g.free, g.words, min_w)
                if gaps:
                    cand = _widest(gaps)
                    if self._accept_columns(g.words, cand):
                        gap = cand
            if gap is None and decided and decided[-1][1] is None:
                decided[-1][0].extend(g.words)
            else:
                decided.append((list(g.words), gap))
        return _absorb_one_sided(decided)

    def _split_at_gutter(self, words: list[Word], gap: Interval | None, depth: int) -> Region:
        if gap is None:
            return self._leaf(words)
        mid = (gap[0] + gap[1]) / 2
        left, right = _sides(words, mid)
        if not (left and right):
            return self._leaf(words)
        if not _is_sidebar(left, right):
            return self._columns(left, right, depth)
        if not (items := _items_beside(left, right)):
            return self._columns(left, right, depth, aside_first=True)
        # an agenda's time and speaking-time column belongs to the item it starts beside: read row by row
        rows = _split_at(words, items, lambda w: w.bbox.cy)
        return _stack([self._columns(*_sides(row, mid), depth) for row in rows])

    def _columns(self, left: list[Word], right: list[Word], depth: int, aside_first: bool = False) -> Region:
        if not (left and right):
            return self._segment(left or right, depth + 1)
        return Region(
            RegionKind.COLUMNS,
            BBox.enclosing(w.bbox for w in left + right),
            children=[self._segment(left, depth + 1), self._segment(right, depth + 1)],
            aside_first=aside_first,
        )


def _table_rules(rules: list[BBox]) -> list[BBox]:
    """The rules of ruled tables: rules that meet in a grid with an inner border. An underline, a separator
    line or the frame around a note (BY Tagesordnung) is no table."""
    if len(rules) > MAX_RULES:
        return []
    # shortcut: grids are joined pairwise, ~1 s at MAX_RULES; index rules by position if real tables come near it
    grids: list[list[BBox]] = []
    for r in rules:
        grid, apart = [r], []
        for g in grids:
            if any(_meet(r, o) for o in g):
                grid += g
            else:
                apart.append(g)
        grids = [*apart, grid]
    return [r for g in grids if _has_inner_border(g) for r in g]


def _has_inner_border(grid: list[BBox]) -> bool:
    rows = _union([(r.cy - RULE_JOIN, r.cy + RULE_JOIN) for r in grid if r.width > r.height])
    cols = _union([(r.cx - RULE_JOIN, r.cx + RULE_JOIN) for r in grid if r.height > r.width])
    return len(rows) > 2 or len(cols) > 2


def _meet(a: BBox, b: BBox) -> bool:
    j = RULE_JOIN
    return a.x0 <= b.x1 + j and b.x0 <= a.x1 + j and a.y0 <= b.y1 + j and b.y0 <= a.y1 + j


def _split_at(words: list[Word], cuts: list[float], centre: Callable[[Word], float]) -> list[list[Word]]:
    """The words between consecutive cuts, by their centre."""
    parts: list[list[Word]] = [[] for _ in range(len(cuts) + 1)]
    for w in words:
        parts[bisect(cuts, centre(w))].append(w)
    return [p for p in parts if p]


def _widest(gaps: list[Interval]) -> Interval:
    return max(gaps, key=lambda iv: iv[1] - iv[0])


def _sides(words: list[Word], x: float) -> tuple[list[Word], list[Word]]:
    """The words left and right of ``x``, by their centre."""
    return [w for w in words if w.bbox.cx < x], [w for w in words if w.bbox.cx >= x]


def _stack(children: list[Region]) -> Region:
    if len(children) == 1:
        return children[0]
    return Region(RegionKind.STACK, BBox.enclosing(c.bbox for c in children), children=_flatten(children))


def _is_sidebar(left: list[Word], right: list[Word]) -> bool:
    """A narrow right column next to a wide one is a sidebar (letterhead data), unless the two pair
    up line for line in one font size like the two signature lists under a Gesetzblatt law. A letter's
    sidebar may align with the address field, but in smaller print."""
    lw = max(w.bbox.x1 for w in left) - min(w.bbox.x0 for w in left)
    rw = max(w.bbox.x1 for w in right) - min(w.bbox.x0 for w in right)
    if rw >= 0.45 * (lw + rw) or lw < 1.2 * rw:
        return False
    lines, aside = build_lines(left), build_lines(right)
    paired = len(lines) == len(aside) > 1
    return not (paired and all(_same_row(a, b) for a, b in zip(lines, aside)))


def _items_beside(left: list[Word], right: list[Word]) -> list[float]:
    """Tops of the numbered left items a right block starts beside, as an agenda prints the time slot or speaking
    times of an item next to it (BW, BY Tagesordnung); smaller print there, so no size check. A letterhead sidebar
    runs on beside a numbered answer."""
    lines, starts = build_lines(left), _block_starts(build_lines(right))
    return [
        ln.bbox.y0
        for ln, below in zip(lines, [*lines[1:], None])
        if _opens_item(ln, below) and any(_on_row(ln, s) for s in starts)
    ]


def _opens_item(line: Line, below: Line | None) -> bool:
    """``line`` starts with an item number, and the next line is indented past it or starts the next item, unlike
    the line under a header "17. Wahlperiode"."""
    number = line.words[0]
    if not _ITEM_RE.fullmatch(number.text):
        return False
    return below is None or below.bbox.x0 > number.bbox.x1 or bool(_ITEM_RE.fullmatch(below.words[0].text))


def _block_starts(lines: list[Line]) -> list[Line]:
    """The lines set apart from the line above by more than the leading."""
    return [b for a, b in zip([None, *lines], lines) if a is None or b.bbox.y0 - a.bbox.y1 > RUN_ON * b.size]


def _flush_at(words: list[Word], x: float) -> bool:
    """Every line right of ``x`` starts there, as in a table cell; in justified text the word after a wide
    space starts anywhere (Synopse Drs. 20/3769)."""
    starts = [ln.bbox.x0 for ln in build_lines([w for w in words if w.bbox.x0 >= x - TAB_ALIGN])]
    return len(starts) > 1 and all(abs(s - x) <= TAB_ALIGN for s in starts)


def _tab_starts(words: list[Word], gap: float) -> list[float]:
    """x of the words that follow a gap of at least ``gap`` in their line."""
    return [
        w.bbox.x0 for ln in build_lines(words) for v, w in zip(ln.words, ln.words[1:]) if w.bbox.x0 - v.bbox.x1 >= gap
    ]


def _same_row(a: Line, b: Line) -> bool:
    return _on_row(a, b) and abs(a.size - b.size) < 0.15 * a.size


def _on_row(a: Line, b: Line) -> bool:
    return abs(a.bbox.cy - b.bbox.cy) < ROW_TOLERANCE * a.bbox.height


def _fits(words: list[Word], gap: Interval) -> bool:
    return all(w.bbox.x1 <= gap[0] + 0.5 for w in words) or all(w.bbox.x0 >= gap[1] - 0.5 for w in words)


def _absorb_one_sided(decided: list[tuple[list[Word], Interval | None]]) -> list[tuple[list[Word], Interval | None]]:
    """Merge flow groups lying entirely on one side of an adjacent column gutter into it
    (e.g. a column that continues alone at the top of the next page)."""
    out = list(decided)
    i = 0
    while i < len(out):
        words, gap = out[i]
        if gap is None:
            nxt = out[i + 1] if i + 1 < len(out) else None
            prv = out[i - 1] if i > 0 else None
            if nxt is not None and nxt[1] is not None and _fits(words, nxt[1]):
                out[i + 1] = (words + nxt[0], nxt[1])
                del out[i]
                continue
            if prv is not None and prv[1] is not None and _fits(words, prv[1]):
                out[i - 1] = (prv[0] + words, prv[1])
                del out[i]
                continue
        i += 1
    return out


def _flatten(children: list[Region]) -> list[Region]:
    out: list[Region] = []
    for c in children:
        if c.kind is RegionKind.STACK:
            out.extend(c.children)
        else:
            out.append(c)
    return out


def _assign_ids(region: Region, prefix: str) -> None:
    region.id = prefix
    for i, c in enumerate(region.children):
        _assign_ids(c, f"{prefix}.{i}")


def detect_synopsis(region: Region, text_of) -> None:
    """Mark two-column regions whose columns are parallel versions of one text."""
    for r in region.iter_regions():
        if r.kind is not RegionKind.COLUMNS or len(r.children) != 2:
            continue
        left, right = r.children
        if min(left.bbox.width, right.bbox.width) < 0.3 * r.bbox.width:
            continue
        lt, rt = text_of(left), text_of(right)
        if len(lt) < 80 or len(rt) < 20:
            continue
        lw = {t for t in lt.lower().split() if len(t) > 3}
        rw = {t for t in rt.lower().split() if len(t) > 3}
        if not lw or not rw:
            continue
        overlap = len(lw & rw) / min(len(lw), len(rw))
        markers = (
            "unverändert",
            "ausschussvorschlag",
            "geltende fassung",
            "neue fassung",
            "synopse",
            "beschlüsse des",
            "entwurf",
            "gesetzentwurf",
        )
        has_marker = any(m in (lt + rt).lower() for m in markers)
        if overlap >= 0.45 or (has_marker and overlap >= 0.2):
            r.synopsis = True


def page_body_size(words: list[Word]) -> float:
    """Character-weighted median font size."""
    sizes: list[float] = []
    for w in words:
        sizes.extend([w.size or w.bbox.height] * max(1, len(w.text)))
    return median(sizes) if sizes else 10.0
