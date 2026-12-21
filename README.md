# pdf-parser

Turns PDFs of German legal and administrative documents (letters, printed
e-mails, Drucksachen and synopses, plenary protocols, statutes, court
decisions, contracts) into clean text and layout. Works on born-digital PDFs
and scans (OCR via tesseract).

- page headers, footers, page numbers and margin notes removed
- columns and synopses in reading order
- hyphenation fixed, paragraphs re-joined across page and column breaks
- every block kept with its kind (heading, paragraph, footnote, …) and position

## Quick start

```sh
uv add pazufa-pdf-parser
```

```python
from pazufa_pdf_parser import parse, render

doc = parse("drucksache.pdf")      # path, bytes or binary file object
doc.text()                         # clean body text
render(doc, "html")                # or "txt", "raw", "json"
```

```sh
pazufa-pdf-parser drucksache.pdf   # clean text to stdout
```

Requires Python ≥ 3.12. Each
[release](https://github.com/Parlamentszusammenfasser/pdf-parser/releases)
also carries the wheel and sdist with a build-provenance attestation. For
scans, install `tesseract` with German data
(`apt install tesseract-ocr tesseract-ocr-deu`); without it, pages that need
OCR stay empty and the report says why.

## How it works

`parse()` runs these steps:

1. **extract**: characters from the PDF text layer; pages without a usable one are OCRed
2. **hidden**: text a reader cannot see, invisible (except on scans) or below 2 pt, becomes noise
3. **layout**: lines, columns, blocks, headings, lists, footnotes; headers and footers repeated across pages
4. **garbled**: text in broken fonts that OCR did not replace becomes noise (`drop_garbled_text`)
5. **furniture**: footers repetition misses, e.g. on the first page only
6. **page_numbers**: the number printed on each page
7. **sanitize**: hyphenation, whitespace, OCR noise, invisible characters
8. **flow**: paragraphs that continue on the next page or column

If a step other than extract and layout fails, the document is still returned and the failure is
recorded in its report. Details: [docs/architecture.md](https://github.com/Parlamentszusammenfasser/pdf-parser/blob/main/docs/architecture.md).

## Library

### Options

```python
from pazufa_pdf_parser import Ocr, OcrMode, ParseOptions, parse

parse(data, ParseOptions(ocr=OcrMode.NEVER))                   # AUTO (default) | ALWAYS | NEVER
parse(data, ParseOptions(first_page=2, last_page=5, password="…"))
parse(data, ParseOptions(max_ocr_pages=500))                   # more pages to OCR: OCR none, warn
parse(data, ParseOptions(drop_garbled_text=False))             # keep garbled text OCR did not replace in txt/html
parse(data, ParseOptions(strict=True))                         # raise StepError at the first failure or ERROR issue
```

Tesseract settings live in one `Ocr` object per process. Its `max_parallel`
caps the tesseract processes of all `parse()` calls sharing it, also across
threads. The default `Ocr()` is German, 300 dpi, up to 4 processes.

```python
OCR = Ocr(languages=("deu", "eng"), dpi=400, max_parallel=2)   # once per process
parse(data, ParseOptions(ocr_engine=OCR))
```

`parse()` is thread-safe, e.g. under `asyncio.to_thread`, but pdfium runs one
page at a time per process, so threads overlap only in OCR. For CPU
parallelism use a `ProcessPoolExecutor`: options and results pickle, and each
process gets its own `Ocr` limit.

### The result

`parse()` returns an immutable `PdfDocument`:

```
PdfDocument
├── sha256              hash of the PDF
├── metadata            title, author, created, modified, page_count
├── pages[]             number, width, height, source (text | ocr | empty), blocks, text(), furniture_text(),
│                       printed_page, needs_ocr, ocr_reason, ocr_confidence
├── blocks              all blocks: page, kind, text, bbox, level, continues_on
├── text(pages=None)    body text, optionally of some pages, e.g. pages=[2, 3]
└── report              parser_version, issues[]
```

`paragraph`, `heading`, `list_item` and `footnote` blocks make up the text;
`header`, `footer`, `page_number`, `marginal` and `noise` blocks are kept but
left out of it; `page.furniture_text()` joins the header, footer and page-number
blocks. `printed_page` is the number printed on the page ("259", "II"), or `None`
when none was found. `bbox` is in points, origin top left, page rotation applied,
on a page of `width` × `height`. A paragraph that continues on the next page keeps
each half on its own page; the first names the page in `continues_on`; `text()` joins them
(a word divided at the break goes whole to the first page). Block kinds may be
added in later versions: filter with `kind.is_body` and `kind.is_furniture`.

`needs_ocr` marks a page whose text layer is missing or garbled and that OCR did
not replace (`OcrMode.NEVER`, no tesseract, over `max_ocr_pages`, OCR failed):
its text is missing or garbage.

`parse()` does not raise on recoverable problems; it records them as issues:

```python
from pazufa_pdf_parser import Severity

for issue in doc.report.issues:
    if issue.severity >= Severity.WARNING:
        print(issue.page, issue.step, issue.message)
```

`issue.step` (`extract`, `ocr`, `hidden`, `layout`, `garbled`, `furniture`, `page_numbers`, `sanitize`, `flow`),
`issue.code` and `severity` are stable; `message` is for people. Codes:

| code | |
|---|---|
| `page_range_empty` | `first_page` is past the last page |
| `page_unloadable` | a damaged page could not be read |
| `text_layer_failed` | reading a page's text layer failed |
| `ocr_unavailable` | no tesseract; pages that need OCR stay as they are |
| `ocr_limit` | more pages need OCR than `max_ocr_pages`; none were OCRed |
| `ocr_languages_missing` | a requested tesseract language is not installed |
| `ocr_failed` | tesseract failed on a page |
| `ocr_dpi_lowered` | a huge page was OCRed at a lower resolution |
| `ocr_rotated` | a scan was turned upright for OCR |
| `hidden_text` | text a reader cannot see became noise: invisible on a page with visible text that is no scan, or below 2 pt |
| `garbled_dropped` | text in a broken font became noise |
| `step_failed` | a step other than `extract` and `layout` raised; the rest of the document is kept |

### Output formats

| `render(doc, …)` | content |
|---|---|
| `"txt"` | clean running text |
| `"raw"` | every block in reading order, including headers, footers, page numbers, margin notes and noise; pages separated by form feeds |
| `"html"` | headings, paragraphs, lists and footnotes in reading order, one `<section>` per page; a paragraph continued on a later page is split there, its first half marked `data-continues-on="N"` |
| `"json"` | the whole `PdfDocument`: `doc.to_json()` plus a final newline |

### Errors

All subclass `PazufaError`:

- `PdfOpenError`: not a readable PDF (corrupt, wrong password)
- `StepError`: `extract` or `layout` failed, or with `strict=True` any step or ERROR issue; `e.step`,
  `e.cause`, and `e.issue` for an ERROR issue (match on `e.issue.code`)
- `OcrUnavailableError`: `strict=True` and OCR needed, but no tesseract
- `UnknownFormatError`: unknown `render` format
- `SchemaVersionError`: `from_json` got JSON of a schema this version cannot read, older or newer

### Caching

```python
cached = doc.to_json()
doc = PdfDocument.from_json(cached)
```

Key the cache by `doc.sha256` (the hash of the file as given) and the options
that change the output: `ocr`, `max_ocr_pages`, the `Ocr` languages, dpi and
`detect_orientation`, the page range and `drop_garbled_text`. `from_json` reads JSON of the same schema from older and
newer versions; JSON of another schema raises `SchemaVersionError`, so parse
the PDF again. To pick up parser improvements,
drop entries whose `doc.report.parser_version` differs from
`pazufa_pdf_parser.__version__`.

### Untrusted PDFs

pdfium, which reads the PDF, is C++ and runs in your process: a memory bug a
hostile file triggers can crash it, and a hang inside pdfium cannot be
interrupted and blocks the other threads' parses. To parse PDFs you do not
control, run `parse()` in a child process and kill it on timeout:

```python
import multiprocessing as mp

from pazufa_pdf_parser import PdfDocument, parse

def parse_isolated(data: bytes, timeout: float = 120.0) -> PdfDocument:
    # spawn: a forked child could inherit the pdfium lock another thread holds
    with mp.get_context("spawn").Pool(1) as pool:  # leaving the block kills the worker, also a hung one
        return pool.apply_async(parse, (data,)).get(timeout)  # a crash, too, raises mp.TimeoutError, after timeout
```

`last_page` bounds the pages parsed, `max_ocr_pages` the pages OCRed. Hidden
text (step `hidden`) and invisible Unicode characters stay out of the text;
white text on white and text under images do not.

### Stability

The public API is `__all__` plus `__version__`; it is typed (`py.typed`).
Underscored modules such as `pazufa_pdf_parser._pipeline` are internal.
Breaking changes are marked in the release notes.

## Command line

```sh
pazufa-pdf-parser letter.pdf -f json               # pages and blocks with geometry
pazufa-pdf-parser in/ -r -f txt,json -o out/       # a folder, several formats
```

Common options: `--ocr auto|always|never`, `--lang deu+eng`, `--pages 2-5`,
`--password`, `--strict`, `-v` (print issues); all in `pazufa-pdf-parser
extract --help`. The run stops at the first input that fails and exits `1`: it is
unreadable, an output exists or cannot be written, or its parse recorded an
ERROR issue (a page that cannot be loaded, a page OCR failed on, or
`--ocr always` without tesseract). Outputs written before stay.

## Known limitations

- Two signatures side by side on a scan are read as one line.
- Letterheads are only removed when they repeat.
- No handwriting recognition.

## Development

```sh
uv sync
uv run ruff format && uv run ruff check && uv run mypy && uv run pytest
```

See [docs/architecture.md](https://github.com/Parlamentszusammenfasser/pdf-parser/blob/main/docs/architecture.md) and [CLAUDE.md](https://github.com/Parlamentszusammenfasser/pdf-parser/blob/main/CLAUDE.md).
