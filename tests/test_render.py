import pickle
from html.parser import HTMLParser
from typing import get_args

import pytest

from conftest import NO_OCR
from pazufa_pdf_parser import Format, PdfDocument, UnknownFormatError, parse, render
from pazufa_pdf_parser._pipeline.render import available_formats, register_renderer
from pdfgen import make_pdf, paragraph

ALL_DOCS = ["letter", "bill", "email", "protocol", "judgment", "contract", "synopsis", "two_column", "agenda"]


def test_formats_registered():
    # the public Format type and the renderers that exist must not drift apart
    assert set(get_args(Format)) == set(available_formats()) == {"raw", "txt", "html", "json"}


@pytest.mark.parametrize("fmt", ["pdf", "", "htm"], ids=["other", "empty", "typo"])
def test_unknown_format(parsed, fmt):
    with pytest.raises(UnknownFormatError, match="available: html, json, raw, txt"):
        render(parsed["letter"], fmt)


def test_custom_renderer(parsed):
    register_renderer("upper", lambda d: render(d, "txt").upper(), "up.txt")
    try:
        assert "SEHR GEEHRTE" in render(parsed["letter"], "upper")
    finally:
        from pazufa_pdf_parser._pipeline.render import _REGISTRY

        _REGISTRY.pop("upper", None)


@pytest.mark.parametrize("name", ALL_DOCS)
def test_raw_contains_the_txt(parsed, name):
    assert set(render(parsed[name], "txt").split()) <= set(render(parsed[name], "raw").split())


def test_raw_keeps_furniture_and_page_breaks(parsed):
    raw = render(parsed["letter"], "raw")
    assert "- 2 -" in raw and "Registergericht" in raw
    assert raw.count("\f") == 1


@pytest.mark.parametrize("name", ALL_DOCS)
def test_txt_is_clean(parsed, name):
    txt = render(parsed[name], "txt")
    assert txt.endswith("\n")
    assert "\t" not in txt and "\f" not in txt and "\n\n\n" not in txt
    assert "  " not in txt


@pytest.mark.parametrize("name", ALL_DOCS)
def test_json_and_pickle_roundtrip(parsed, name):
    assert PdfDocument.from_json(render(parsed[name], "json")) == parsed[name]
    assert pickle.loads(pickle.dumps(parsed[name])) == parsed[name]  # noqa: S301 - e.g. from a process pool


class _Checker(HTMLParser):
    VOID = {"meta", "br", "img", "hr", "link", "input"}

    def __init__(self):
        super().__init__()
        self.stack, self.errors, self.tags = [], [], []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        if tag not in self.VOID:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if not self.stack or self.stack[-1] != tag:
            self.errors.append(f"unexpected </{tag}>, open: {self.stack[-3:]}")
        else:
            self.stack.pop()


@pytest.mark.parametrize("name", ALL_DOCS)
def test_html_well_formed(parsed, name):
    html = render(parsed[name], "html")
    c = _Checker()
    c.feed(html)
    assert not c.errors and not c.stack
    assert html.startswith("<!DOCTYPE html>")


def test_html_is_body_in_reading_order(parsed):
    html = render(parsed["two_column"], "html")
    assert html.index("vor der rechten Spalte gelesen werden muss.") < html.index("Völlig anderer Inhalt")
    assert "Registergericht" not in render(parsed["letter"], "html")  # page footer left out


def test_html_ties_a_paragraph_split_by_a_page_break():
    line = "Der Ausschuss empfiehlt nach eingehender Beratung des Entwurfs die Annahme und bittet die Träger"
    pages = [paragraph(70, 100, [line] * 3, 11), paragraph(70, 60, ["nur bei voller Belegung " * 4], 11)]
    html = render(parse(make_pdf(pages), NO_OCR), "html")
    assert html.count('<p data-continues-on="2">') == 1


def test_html_escapes(parsed):
    html = render(parsed["email"], "html")
    assert "&lt;t.schmid@example.org&gt;" in html
