"""Run an isolated Tesseract API instance for each image."""

import io
import re
from time import monotonic

from PIL import Image, UnidentifiedImageError
from tesserocr import PSM, RIL, PyTessBaseAPI

from atlas_richie.ocr_core import OcrBlock, OcrError, OcrLine, OcrOptions, OcrResult


class TesseractOcr:
    def __init__(self, tessdata_path, *, max_pixels=40_000_000):
        self.tessdata_path = str(tessdata_path)
        if max_pixels <= 0:
            raise ValueError("max_pixels must be positive")
        self.max_pixels = max_pixels

    def recognize(self, data, options=OcrOptions()):
        if not all(re.fullmatch(r"[A-Za-z0-9_]+", lang) for lang in options.languages):
            raise OcrError("invalid Tesseract language identifier")
        start = monotonic()
        blocks = []
        try:
            with Image.open(io.BytesIO(data)) as image:
                if image.width * image.height > self.max_pixels:
                    raise OcrError("image exceeds the configured pixel limit")
                with PyTessBaseAPI(path=self.tessdata_path, lang="+".join(options.languages),
                                   psm=PSM.AUTO_OSD if options.detect_orientation else PSM.AUTO) as api:
                    api.SetImage(image)
                    api.SetSourceResolution(options.dpi)
                    api.Recognize()
                    iterator = api.GetIterator()
                    lines = []
                    while iterator is not None:
                        if lines and iterator.IsAtBeginningOf(RIL.BLOCK):
                            blocks.append(OcrBlock(tuple(lines)))
                            lines = []
                        text = None if iterator.Empty(RIL.TEXTLINE) else iterator.GetUTF8Text(RIL.TEXTLINE)
                        if text and text.strip():
                            box = iterator.BoundingBox(RIL.TEXTLINE) if options.bounding_boxes else None
                            lines.append(OcrLine(text.strip(), iterator.Confidence(RIL.TEXTLINE) / 100, box))
                        if not iterator.Next(RIL.TEXTLINE):
                            break
                    if lines:
                        blocks.append(OcrBlock(tuple(lines)))
                    confidence = api.MeanTextConf() / 100
        except (OSError, RuntimeError, UnidentifiedImageError) as exc:
            raise OcrError("Tesseract could not recognize this image") from exc
        return OcrResult(tuple(blocks), confidence, (monotonic() - start) * 1000)
