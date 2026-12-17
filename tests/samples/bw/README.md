# BW samples (Landtag von Baden-Württemberg)

Real PDFs that broke scraper-bw's text extraction (issue #6, scraper-bw DD-015 and issue #27). All are public Landtag documents. Senders in the annexes are associations and authorities.
"Observed" is what `pazufa-pdf-parser` produces on 9b65f0f (OCR auto, tesseract `deu`). Source = first 8 hex chars of the original file's sha256.

| File | Case | Observed | Source |
|---|---|---|---|
| drs-17-0273-clean.pdf | clean Gesetzentwurf, 4 p (scraper-bw `tests/fixtures/pdf/17_0273_D.pdf`) | all pages text; running header removed; page-1 footer (with the "Ausgegeben" date and page number 1) is furniture, its two columns read one after the other | ed90aa28 |
| drs-17-1201-ascii-shift.pdf | Änderungsanträge, 5 p: p. 1 clean, pp. 2–5 font shifted by ASCII +29 with C1 controls ("6WlGWHWDJ" = "Städtetag") | pp. 2–5 OCR'd; each page's own number "17/1201-N" recovered; the printed page number tesseract drops is kept from the text layer | c91ba7ad |
| drs-17-1104-garbled-146p.pdf | Beschlussempfehlung, 146 p, 131 pages with the ASCII +29 font | 131 pages OCR'd, 15 text, ~27 s; no control characters left | 4d96800f |
| drs-17-6014-garbled-annex.pdf | Gesetzentwurf trimmed to pp. 1, 14, 19 of 24: annexed statements with the ASCII +29 font (p. 14) and Latin-Extended mojibake ("ĞĂŵƚĞŶ", p. 19) | both annex pages OCR'd and readable | 3942fdea |
| plpr-18-10.pdf | Plenarprotokoll 18/10, 49 p, printed page numbers 259–305 | speeches read well; ToC entries keep hyphenated words across their style change (#24) | f5e5aea3 |
| to-18-14-speaking-times.pdf | Tagesordnung 18/14 with a speaking-time column (scraper-bw `tests/fixtures/tagesordnung/`); beside TOP 7 the columns lie 7 pt apart | each item's speaking times read after it (#8); the time slot at the foot of pp. 1–2 is taken for a footer | b8023617 |
| to-17-67-hinweis-box.pdf | Tagesordnung 17/67 (21.6.2023), 2 p: header row "17. LANDTAG …" beside "Stand", "Hinweis" box in the right column | speaking times after their item (#8) | f2cdf7d5 |
| to-17-100-sub-items.pdf | Tagesordnung 17/100 (10.7.2024), 2 p: item 2 with sub-items a)–e), speaking times "Zu a):" | speaking times after their item (#8) | 8fd68e7f |
| to-17-135-29-items.pdf | Tagesordnung 17/135 (13.11.2025), 8 p, 29 items: "Offene Wahl", "ohne Aussprache" | speaking times after their item (#8); the first line of the item atop pp. 4–5 ("16. …", "19. …") is taken for a running header | 24051f15 |
| drs-18-0623-anhoerung-table.pdf | Gesetzentwurf trimmed to pp. 20, 64, 65 of 93: ruled tables (Familienzuschlag, Besoldungstabelle) and the landscape Anhörung synopsis with gutters narrower than one em (#47) | each Anhörung cell read whole, a row's cells in column order; one line per Besoldungstabelle row; printed pages 64–65 read beside the sideways table, the header there is furniture | e673cf78 |
| gbl-2026-12.pdf | Gesetzblatt 2026 Nr. 12, 2 p: law on p. 1, signatures on p. 2 (scraper-bw #27 kept only p. 2) | p. 1 complete; p. 2 one-off header is furniture, signature columns read left first (#23) | e2f199fd |

Considered and left out: Drs. 17/4341 (a third mojibake variant; 91 % garbage, far above the OCR threshold) and 17/1001 (ASCII +29 again).
