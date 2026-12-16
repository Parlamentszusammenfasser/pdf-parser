# Security

## Reporting

Open an issue with the **Security report** template; it adds the `security`
label. Issues are public.

## Scope

The parser is meant for PDFs from anyone: parliaments publish letters and
statements third parties wrote, and the text often goes on to a language model.
Security bugs are:

- text a reader of the PDF cannot see that reaches `PdfDocument.text()` or the
  `txt` or `html` output, as it could carry instructions to a language model
  (`raw` and `json` keep it on purpose, as noise);
- a PDF that makes `parse()` raise an exception other than `PazufaError`, or
  take far longer than its page count explains, in this package's own code.

Not in scope:

- crashes and hangs inside pdfium, which reads the PDF: report them to pdfium.
  Parse PDFs you do not control in a child process, as the README's
  [Untrusted PDFs](README.md#untrusted-pdfs) section shows;
- text hidden in ways the parser does not detect yet, listed in that section:
  white on white, or under an image.

## Supported versions

Fixes go into the next release only.
