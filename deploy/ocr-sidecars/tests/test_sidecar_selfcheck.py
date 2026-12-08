"""Offline self-check: the real Atlas OCR clients against the sidecars' stub engines.

The sidecars run as separate processes so the check also proves they need no
`atlas_richie` package and no model weights.
"""

import hashlib
import json
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from atlas_richie.ocr_core import OcrError, OcrOptions
from atlas_richie.ocr_mineru import MineruOcr
from atlas_richie.ocr_paddle_vl import PaddleVlOcr
from atlas_richie.testing.ocr_sidecars import ocr_sample_png

SIDECARS = Path(__file__).resolve().parents[1]
KEY = "self-check-key"


class Sidecar:
    """Start a sidecar on an ephemeral port and wait for its listening line."""

    def __init__(self, script, *arguments, python=None):
        self._process = subprocess.Popen(
            [python or sys.executable, str(SIDECARS / script), *arguments],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        line = self._process.stdout.readline().strip()
        if not line.startswith("listening "):
            errors = self._process.stderr.read()
            self.close()
            raise RuntimeError(f"{script} did not start: {line!r} {errors}")
        self.url = line.split(" ", 1)[1]

    def close(self):
        self._process.terminate()
        try:
            self._process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self._process.kill()
        self._process.stdout.close()
        self._process.stderr.close()


def get(url, headers=None):
    request = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


def post(url, body, content_type="application/json"):
    request = urllib.request.Request(url, data=body, headers={"Content-Type": content_type}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


@pytest.fixture
def paddle_vl():
    sidecar = Sidecar("paddle_vl_sidecar.py", "--engine", "stub", "--port", "0")
    try:
        yield sidecar
    finally:
        sidecar.close()


@pytest.fixture
def mineru():
    sidecar = Sidecar("mineru_sidecar.py", "--engine", "stub", "--port", "0", "--api-key", KEY)
    try:
        yield sidecar
    finally:
        sidecar.close()


def test_vl_ordered_blocks_and_pixel_boxes(paddle_vl):
    provider = PaddleVlOcr(paddle_vl.url, poll_interval=.01)
    try:
        result = provider.recognize(b"stub-image", OcrOptions(languages=("eng",)))
    finally:
        provider.close()
    assert result.text() == "stub heading (en)\nstub body"
    assert result.confidence == .75
    assert [line.box for block in result.blocks for line in block.lines] == [(10, 20, 110, 44), (12, 50, 120, 70)]


def test_vl_maps_the_first_requested_language(paddle_vl):
    provider = PaddleVlOcr(paddle_vl.url, poll_interval=.01)
    try:
        result = provider.recognize(b"stub-image", OcrOptions(languages=("chi_sim",)))
    finally:
        provider.close()
    assert result.text().startswith("stub heading (zh)")


def test_vl_page_level_fallback(paddle_vl):
    provider = PaddleVlOcr(paddle_vl.url, poll_interval=.01)
    try:
        result = provider.recognize(b"PAGE-LEVEL stub image")
    finally:
        provider.close()
    assert result.text() == "stub page text (zh)"
    assert result.confidence == .5
    assert len(result.blocks) == 1 and result.blocks[0].lines[0].box is None


@pytest.mark.parametrize("marker, message", [(b"FAIL-OOM", "VLM_OOM"), (b"FAIL", "failed or was cancelled")])
def test_vl_failed_tasks_raise(paddle_vl, marker, message):
    provider = PaddleVlOcr(paddle_vl.url, poll_interval=.01)
    try:
        with pytest.raises(OcrError, match=message):
            provider.recognize(marker)
    finally:
        provider.close()


def test_vl_rejects_malformed_requests(paddle_vl):
    assert post(paddle_vl.url + "/submit", b"not json")[0] == 400
    assert post(paddle_vl.url + "/submit", json.dumps({"lang": "en"}).encode())[0] == 400
    assert get(paddle_vl.url + "/tasks/unknown")[0] == 404
    assert get(paddle_vl.url + "/healthz")[1]["protocol"] == "atlas-paddle-vl"


def test_mineru_returns_markdown_for_an_uploaded_pdf(mineru):
    pdf = b"%PDF-1.7\nself-check"
    provider = MineruOcr(mineru.url, api_key=KEY, poll_interval=.01)
    try:
        result = provider.recognize(pdf)
    finally:
        provider.close()
    digest = hashlib.sha256(pdf).hexdigest()[:16]
    assert result.text() == f"# stub markdown\n\nsha256:{digest}\nmagic:%PDF-\n"
    assert result.confidence == 0


def test_mineru_receives_a_pdf_for_an_image_input(mineru):
    provider = MineruOcr(mineru.url, api_key=KEY, poll_interval=.01)
    try:
        result = provider.recognize(ocr_sample_png())
    finally:
        provider.close()
    assert "magic:%PDF-" in result.text()


def test_mineru_requires_the_bearer_key(mineru):
    provider = MineruOcr(mineru.url, api_key="wrong-key", poll_interval=.01)
    try:
        with pytest.raises(OcrError):
            provider.recognize(b"%PDF-1.7")
    finally:
        provider.close()
    assert get(mineru.url + "/tasks/unknown")[0] == 401
    assert get(mineru.url + "/tasks/unknown", {"Authorization": "Bearer " + KEY})[0] == 404
    assert get(mineru.url + "/healthz")[1]["protocol"] == "atlas-mineru"


@pytest.mark.parametrize("script, protocol", [("paddle_vl_sidecar.py", "atlas-paddle-vl"),
                                              ("mineru_sidecar.py", "atlas-mineru")])
def test_sidecars_run_on_a_bare_interpreter(script, protocol):
    """The model environment has no atlas_richie packages; a system interpreter proves it."""
    interpreter = "/usr/bin/python3"
    if not Path(interpreter).exists():
        pytest.skip(f"{interpreter} is unavailable")
    arguments = ["--engine", "stub", "--port", "0"]
    if protocol == "atlas-mineru":
        arguments += ["--api-key", KEY]
    sidecar = Sidecar(script, *arguments, python=interpreter)
    try:
        assert get(sidecar.url + "/healthz")[1]["protocol"] == protocol
    finally:
        sidecar.close()
