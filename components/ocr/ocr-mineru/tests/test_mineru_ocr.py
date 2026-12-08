import os
from email import policy
from email.parser import BytesParser

import pytest

from atlas_richie.ocr_core import OcrError
from atlas_richie.ocr_mineru import MineruOcr
from atlas_richie.testing.ocr_sidecars import ocr_sample_png, scripted_ocr_service


@pytest.mark.parametrize("use_image", [False, True])
def test_pdf_upload_and_markdown_task(use_image):
    markdown = "# Heading\n\nbody\n"
    with scripted_ocr_service((200, {"task_id": "m1"}), (200, {"state": "RUNNING"}),
                              (200, {"state": "SUCCEEDED", "markdown": markdown})) as (url, requests):
        provider = MineruOcr(url, api_key="example", poll_interval=.001)
        try:
            data = ocr_sample_png() if use_image else b"%PDF-1.7\nexample"
            result = provider.recognize(data)
            assert result.text() == markdown and result.text(.6) == "" and result.confidence == 0
            assert [(r[0], r[1]) for r in requests] == [
                ("POST", "/upload"), ("GET", "/tasks/m1"), ("GET", "/tasks/m1")]
            assert all(r[2]["Authorization"] == "Bearer example" for r in requests)
            _, _, headers, body = requests[0]
            message = BytesParser(policy=policy.default).parsebytes(
                b"Content-Type: " + headers["Content-Type"].encode() + b"\r\n\r\n" + body)
            doc, = message.iter_parts()
            assert doc.get_filename() == "document.pdf" and doc.get_param("name", header="content-disposition") == "file"
            pdf = doc.get_payload(decode=True)
            if use_image:
                assert pdf.startswith(b"%PDF-")
            else:
                assert pdf == data
        finally:
            provider.close()


def test_deadline_bounds_polling():
    with scripted_ocr_service((200, {"task_id": "m1"}), (200, {"state": "RUNNING"})) as (url, requests):
        provider = MineruOcr(url, api_key="example", timeout=.16, poll_interval=1)
        try:
            with pytest.raises(OcrError, match="deadline"):
                provider.recognize(b"%PDF-1.7")
            assert len(requests) == 2
        finally:
            provider.close()


@pytest.mark.integration
def test_mineru_model_service():
    url = os.getenv("ATLAS_RICHIE_MINERU_URL")
    if not url:
        pytest.skip("ATLAS_RICHIE_MINERU_URL is unset")
    provider = MineruOcr(url, api_key=os.environ["ATLAS_RICHIE_MINERU_API_KEY"])
    try:
        assert "696" in provider.recognize(ocr_sample_png()).text()
    finally:
        provider.close()
