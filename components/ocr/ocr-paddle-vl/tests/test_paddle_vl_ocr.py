import base64
import json
import os

import pytest

from atlas_richie.ocr_core import OcrError, OcrOptions
from atlas_richie.ocr_paddle_vl import PaddleVlOcr
from atlas_richie.testing.ocr_sidecars import ocr_sample_png, scripted_ocr_service


def test_vl_submit_poll_and_ordered_blocks():
    completed = {"state": "SUCCEEDED", "text": "Heading\nBody", "confidence": .85, "blocks": [
        {"text": "Heading", "confidence": .9, "bbox": [[1, 2], [20, 8]]},
        {"lines": [{"text": "Body", "confidence": .8, "bbox": [[2, 5], [15, 17]]}]}]}
    with scripted_ocr_service((200, {"task_id": "job/1"}), (200, {"state": "RUNNING"}),
                              (200, completed)) as (url, requests):
        provider = PaddleVlOcr(url, table_recognition=True, poll_interval=.001)
        try:
            raw = ocr_sample_png()
            result = provider.recognize(raw, OcrOptions(languages=("eng",)))
            assert result.text() == "Heading\nBody" and result.confidence == .85
            assert result.blocks[1].lines[0].box == (2, 5, 15, 17)
            assert [(row[0], row[1]) for row in requests] == [
                ("POST", "/submit"), ("GET", "/tasks/job%2F1"), ("GET", "/tasks/job%2F1")]
            assert json.loads(requests[0][3]) == {
                "image": base64.b64encode(raw).decode(), "lang": "en", "gpu_pool": 1, "table_recognition": True}
        finally:
            provider.close()


def test_vl_failed_task_and_byte_limit():
    with scripted_ocr_service((200, {"task_id": "j"}), (200, {"state": "FAILED", "error_code": "VLM_OOM"})) as (url, log):
        provider = PaddleVlOcr(url, max_bytes=1)
        try:
            with pytest.raises(OcrError, match="byte limit"):
                provider.recognize(b"too large")
            assert log == []
            with pytest.raises(OcrError, match="VLM_OOM"):
                provider.recognize(b"a")
        finally:
            provider.close()


@pytest.mark.integration
def test_vl_model_service():
    url = os.getenv("ATLAS_RICHIE_PADDLE_VL_URL")
    if not url:
        pytest.skip("ATLAS_RICHIE_PADDLE_VL_URL is unset")
    provider = PaddleVlOcr(url)
    try:
        assert "696" in provider.recognize(ocr_sample_png()).text()
    finally:
        provider.close()
