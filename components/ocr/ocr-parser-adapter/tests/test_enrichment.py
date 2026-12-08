from atlas_richie.document_parser import DocumentSummary, Failed, Finished, ImageSegment, ImageStreaming, Streaming
from atlas_richie.ocr_core import OcrBlock, OcrLine, OcrResult
from atlas_richie.ocr_parser_adapter import enrich_images


def test_confidence_counts_and_skip():
    events = [ImageStreaming(ImageSegment(b"scan", section_path="page1"))] * 2 + [Finished(DocumentSummary(), 0, 2)]
    class Provider:
        def recognize(self, data, options):
            return OcrResult((OcrBlock((OcrLine("hello", .95), OcrLine("noise", .2))),), .8, 5.)
    text, skipped, done = enrich_images(events, Provider(), max_images=1, keep_images=False)
    assert isinstance(text, Streaming) and text.segment.text == "hello"
    assert text.segment.section_path == "page1" and skipped.image.metadata["ocr.status"] == "SKIPPED"
    assert (done.segment_count, done.image_count) == (1, 1)
    assert done.summary.metadata["ocr.skippedImages"] == 1


def test_terminal_failure():
    class Broken:
        def recognize(self, data, options):
            raise RuntimeError("unavailable")
    events = [ImageStreaming(ImageSegment(b"scan")), Finished(DocumentSummary(), 0, 1)]
    result = list(enrich_images(events, Broken(), fail_document=True))
    assert len(result) == 1 and isinstance(result[0], Failed)
