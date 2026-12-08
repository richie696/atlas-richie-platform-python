import io
import os

import pytest
from PIL import Image, ImageDraw, ImageFont

from atlas_richie.ocr_core import OcrOptions
from atlas_richie.ocr_tesseract import TesseractOcr


def test_real_image():
    path = os.getenv("ATLAS_TESSDATA")
    if not path:
        pytest.skip("ATLAS_TESSDATA is unset")
    image = Image.new("RGB", (900, 150), "white")
    ImageDraw.Draw(image).text((30, 30), "PLATFORM TEST 123", font=ImageFont.load_default(size=60), fill="black")
    data = io.BytesIO()
    image.save(data, format="PNG")
    result = TesseractOcr(path).recognize(data.getvalue(), OcrOptions(languages=("eng",), detect_orientation=False))
    assert "PLATFORM TEST 123" in result.text(0.6)
    assert result.blocks[0].lines[0].box and result.latency_ms > 0


def test_blank_scan_has_no_text():
    path = os.getenv("ATLAS_TESSDATA")
    if not path:
        pytest.skip("ATLAS_TESSDATA is unset")
    data = io.BytesIO()
    Image.new("RGB", (900, 150), "white").save(data, format="PNG")
    result = TesseractOcr(path).recognize(data.getvalue(), OcrOptions(languages=("eng",), detect_orientation=False))
    assert result.text() == "" and result.blocks == ()
