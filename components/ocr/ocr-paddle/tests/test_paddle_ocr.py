import base64
import json
import os

import pytest

from atlas_richie.ocr_core import OcrError, OcrOptions
from atlas_richie.ocr_paddle import PaddleOcr, PaddleOcrSubprocess
from atlas_richie.testing.ocr_sidecars import ocr_sample_png, scripted_ocr_service


def test_paddlex_http_contract():
    result = {"rec_texts": ["A", "B"], "rec_scores": [.9, .3],
              "rec_polys": [[[2, 3], [20, 3], [20, 11], [2, 11]], [[1, 4], [9, 5], [8, 8], [1, 8]]]}
    with scripted_ocr_service((200, {"result": {"ocrResults": [{"prunedResult": result}]}})) as (url, requests):
        provider = PaddleOcr(url)
        try:
            raw = ocr_sample_png()
            text = provider.recognize(raw, OcrOptions(detect_orientation=False))
            assert text.text() == "A\nB" and text.text(.6) == "A"
            assert text.blocks[0].lines[0].box == (2, 3, 20, 11)
            assert text.confidence == pytest.approx(.6)
            method, path, _, body = requests[0]
            assert (method, path) == ("POST", "/ocr")
            payload = json.loads(body)
            assert payload["fileType"] == 1 and not payload["useDocOrientationClassify"]
            assert base64.b64decode(payload["file"]) == raw
        finally:
            provider.close()


def test_malformed_parallel_arrays_raise():
    with scripted_ocr_service((200, {"result": {"ocrResults": [{"prunedResult": {
        "rec_texts": ["text"], "rec_scores": []}}]}})) as (url, _):
        provider = PaddleOcr(url)
        try:
            with pytest.raises(OcrError):
                provider.recognize(b"image")
        finally:
            provider.close()


def test_java_cli_protocol(tmp_path):
    script = tmp_path / "model.py"
    script.write_text("""import argparse,json,pathlib
p=argparse.ArgumentParser()
p.add_argument('--image')
p.add_argument('--lang')
p.add_argument('--model-dir')
args=p.parse_args()
assert pathlib.Path(args.image).read_bytes()==b'example'
assert args.lang=='en' and args.model_dir=='models'
print(json.dumps({'items':[{'text':'A','score':.8,'bbox':[[0,0],[3,2]]}]}))
""")
    provider = PaddleOcrSubprocess(script, model_dir="models")
    result = provider.recognize(b"example", OcrOptions(languages=("eng",), bounding_boxes=False))
    assert result.text(.6) == "A" and result.blocks[0].lines[0].box is None


@pytest.mark.integration
def test_paddle_model_service():
    url = os.getenv("ATLAS_RICHIE_PADDLE_OCR_URL")
    if not url:
        pytest.skip("ATLAS_RICHIE_PADDLE_OCR_URL is unset")
    provider = PaddleOcr(url)
    try:
        assert "696" in provider.recognize(ocr_sample_png()).text()
    finally:
        provider.close()


@pytest.mark.integration
def test_paddle_model_wrapper():
    import sys

    script = os.getenv("ATLAS_RICHIE_PADDLE_OCR_SCRIPT")
    if not script:
        pytest.skip("ATLAS_RICHIE_PADDLE_OCR_SCRIPT is unset")
    provider = PaddleOcrSubprocess(script, python=os.getenv("ATLAS_RICHIE_PADDLE_PYTHON", sys.executable),
                                   model_dir=os.getenv("ATLAS_RICHIE_PADDLE_MODEL_DIR"), timeout=120)
    result = provider.recognize(ocr_sample_png(), OcrOptions(languages=("eng",)))
    assert "696" in result.text(.6)
    assert any(line.box for block in result.blocks for line in block.lines)
