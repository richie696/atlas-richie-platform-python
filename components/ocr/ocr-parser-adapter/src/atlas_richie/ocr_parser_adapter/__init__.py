"""Stream OCR text from document parser images with bounded image work."""

from dataclasses import replace

from atlas_richie.document_parser import (
    DocumentParseException, DocumentSegment, Failed, Finished, ImageStreaming, ParserContext, Streaming,
)
from atlas_richie.ocr_core import OcrOptions


class OcrDocumentParser:
    """Register this wrapper in a ParserRouter to recognize embedded page images."""

    def __init__(self, parser, provider, options=OcrOptions(), *, fail_document=False,
                 max_images=100, max_image_bytes=16 * 1024 * 1024):
        self.parser = parser
        self.provider = provider
        self.options = options
        self.fail_document = fail_document
        self.max_images = max_images
        self.max_image_bytes = max_image_bytes

    def parse(self, source, context=None):
        context = context or ParserContext.defaults()
        yield from enrich_images(
            self.parser.parse(source, replace(context, emit_images=True)), self.provider, self.options,
            keep_images=context.emit_images, fail_document=self.fail_document, max_images=self.max_images,
            max_image_bytes=self.max_image_bytes, max_segment_length=context.max_segment_length,
        )


def enrich_images(events, provider, options=OcrOptions(), *, keep_images=True, fail_document=False,
                  max_images=100, max_image_bytes=16 * 1024 * 1024, max_segment_length=None):
    if max_images < 1 or max_image_bytes < 1:
        raise ValueError("OCR limits must be positive")
    if max_segment_length is not None and max_segment_length < 1:
        raise ValueError("max_segment_length must be positive")
    attempted = added = images = skipped = failed = 0
    for event in events:
        if isinstance(event, Finished):
            summary = replace(event.summary, metadata={**event.summary.metadata, "ocr.processedImages": attempted,
                              "ocr.skippedImages": skipped, "ocr.failedImages": failed})
            yield replace(event, summary=summary, segment_count=event.segment_count + added, image_count=images)
        elif isinstance(event, ImageStreaming):
            image = event.image
            meta = dict(image.metadata)
            if attempted >= max_images or len(image.data) > max_image_bytes:
                skipped += 1
                meta["ocr.status"] = "SKIPPED"
            else:
                attempted += 1
                try:
                    result = provider.recognize(image.data, options)
                    text = result.text(options.min_confidence)
                except Exception as error:
                    failed += 1
                    if fail_document:
                        yield Failed(DocumentParseException(f"OCR failed ({type(error).__name__})"))
                        return
                    meta["ocr.status"] = "FAILED"
                else:
                    meta.update({"ocr.status": "RECOGNIZED" if text else "LOW_CONFIDENCE",
                                 "ocr.overallConfidence": result.confidence, "ocr.latencyMs": result.latency_ms})
                    if text:
                        limit = max_segment_length or len(text)
                        for start in range(0, len(text), limit):
                            added += 1
                            yield Streaming(DocumentSegment(text[start:start + limit],
                                                            section_path=image.section_path, metadata=dict(meta)))
                    else:
                        skipped += 1
            if keep_images or meta["ocr.status"] != "RECOGNIZED":
                images += 1
                yield ImageStreaming(replace(image, metadata=meta))
        else:
            yield event
