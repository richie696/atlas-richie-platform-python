# atlas-richie-ocr-parser-adapter

Wrap the document parser event iterator with `enrich_images(events, provider)`.
Enable image emission in the source parser. OCR text becomes normal document
segments with source section and confidence metadata. Skipped and failed images
retain their payload and status. Set `fail_document=True` to terminate the stream
on recognition errors. The final summary includes OCR counts.

To read a scanned PDF through the regular document reader, install the PDF
and Tesseract adapters and supply the installed language model directory.

```python
from pathlib import Path
from atlas_richie.document_parser import DocumentReader, FileSource, Format, ParserRouter
from atlas_richie.document_parser_pdf import PdfParser
from atlas_richie.ocr_core import OcrOptions
from atlas_richie.ocr_parser_adapter import OcrDocumentParser
from atlas_richie.ocr_tesseract import TesseractOcr

pdf = OcrDocumentParser(PdfParser(), TesseractOcr("/path/to/tessdata"),
                        OcrOptions(languages=("eng",), detect_orientation=False))
document = DocumentReader(ParserRouter({Format.PDF: pdf})).read(FileSource(Path("scan.pdf")))
for section in document.sections:
    print(section.metadata["page"], section.text)
```

The wrapper enables extraction of embedded images and preserves page metadata
and the configured segment length. It retains recognized images when
`ParserContext.emit_images` is enabled. Image-only fail-fast detection on
the wrapped PDF parser should stay at its default (disabled).
