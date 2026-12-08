import os

import pytest

from atlas_richie.document_parser import DocumentReader, FileSource, Format, ParserContext, ParserRouter
from atlas_richie.ocr_core import OcrOptions
from atlas_richie.ocr_parser_adapter import OcrDocumentParser


@pytest.mark.e2e
def test_read_image_only_pdf_in_page_order(tmp_path):
    tessdata = os.getenv("ATLAS_TESSDATA")
    if not tessdata:
        pytest.skip("set ATLAS_TESSDATA to test the PDF and Tesseract combination")
    from PIL import Image, ImageDraw, ImageFont
    from atlas_richie.document_parser_pdf import PdfParser
    from atlas_richie.ocr_tesseract import TesseractOcr

    pages = []
    labels = ["INVOICE 123", "INVOICE 456"]
    for label in labels:
        page = Image.new("RGB", (1000, 180), "white")
        ImageDraw.Draw(page).text((35, 35), label, font=ImageFont.load_default(size=64), fill="black")
        pages.append(page)
    path = tmp_path / "scan.pdf"
    pages[0].save(path, save_all=True, append_images=pages[1:])

    native = PdfParser()
    source = FileSource(path)
    assert not DocumentReader(ParserRouter({Format.PDF: native})).read(source).sections
    parser = OcrDocumentParser(native, TesseractOcr(tessdata), OcrOptions(languages=("eng",), detect_orientation=False))
    reader = DocumentReader(ParserRouter({Format.PDF: parser}))
    result = reader.read(source)
    assert [section.text for section in result.sections] == labels
    assert [section.metadata["page"] for section in result.sections] == [1, 2]
    assert all(section.metadata["ocr.status"] == "RECOGNIZED" for section in result.sections)
    assert result.metadata["ocr.processedImages"] == 2 and not result.images
    chunked = reader.read(source, ParserContext(max_segment_length=7, emit_images=True))
    assert [s.text for s in chunked.sections] == ["INVOICE", " 123", "INVOICE", " 456"]
    assert len(chunked.images) == 2
