# atlas-richie-ocr-core

An OCR provider accepts image bytes and `OcrOptions` and returns ordered blocks
and lines, normalized confidence, optional pixel bounds and elapsed milliseconds.
Call `result.text(options.min_confidence)` to exclude low-confidence lines.
