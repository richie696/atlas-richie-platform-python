"""MinerU self-hosted upload and task protocol used by Atlas."""

import io
from time import monotonic

import httpx
from PIL import Image

from atlas_richie.ocr_core import OcrBlock, OcrError, OcrLine, OcrOptions, OcrResult
from atlas_richie.ocr_core.sidecar import poll_task


class MineruOcr:
    def __init__(self, endpoint, *, api_key, timeout=180, poll_interval=3, max_pixels=40_000_000, transport=None):
        if not isinstance(api_key, str) or not api_key.strip() or min(timeout, poll_interval, max_pixels) <= 0:
            raise ValueError("MinerU requires an API key and positive resource limits")
        self._client = httpx.Client(base_url=endpoint, headers={"Authorization": "Bearer " + api_key},
                                    transport=transport)
        self.timeout, self.poll_interval, self.max_pixels = timeout, poll_interval, max_pixels

    def _poll(self, path, remaining):
        response = self._client.get(path, timeout=remaining)
        response.raise_for_status()
        return response.json()

    def recognize(self, data, options=OcrOptions()):
        start = monotonic()
        if not data.startswith(b"%PDF-"):
            try:
                with Image.open(io.BytesIO(data)) as image, io.BytesIO() as output:
                    if image.width * image.height > self.max_pixels:
                        raise OcrError("image exceeds the MinerU input pixel limit")
                    image.convert("RGB").save(output, format="PDF", resolution=options.dpi)
                    data = output.getvalue()
            except (OSError, ValueError, Image.DecompressionBombError) as exc:
                raise OcrError("MinerU requires a PDF or a decodable image") from exc
        try:
            response = self._client.post("upload", files={"file": ("document.pdf", data, "application/pdf")},
                                         timeout=self.timeout)
            response.raise_for_status()
            task = poll_task(response.json(), self._poll, deadline=start + self.timeout, interval=self.poll_interval)
            markdown = task.get("markdown")
            if markdown is None:
                markdown = ""
            if not isinstance(markdown, str):
                raise OcrError("MinerU returned invalid Markdown")
        except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError) as exc:
            raise OcrError("invalid MinerU service response or connection") from exc
        blocks = (OcrBlock((OcrLine(markdown, 0.),)),) if markdown else ()
        return OcrResult(blocks, 0., (monotonic() - start) * 1000)

    def close(self):
        self._client.close()
