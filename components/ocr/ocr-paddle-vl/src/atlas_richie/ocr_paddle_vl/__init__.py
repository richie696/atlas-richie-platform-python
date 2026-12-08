"""Client for the Atlas PaddleOCR-VL asynchronous HTTP sidecar."""

import base64
from time import monotonic

import httpx

from atlas_richie.ocr_core import OcrBlock, OcrError, OcrOptions, OcrResult
from atlas_richie.ocr_core.sidecar import poll_task, recognized_line


class PaddleVlOcr:
    def __init__(self, endpoint, *, gpu_pool=1, table_recognition=False, timeout=120,
                 poll_interval=2, max_bytes=1024 * 1024, transport=None):
        if min(gpu_pool, timeout, poll_interval, max_bytes) <= 0:
            raise ValueError("GPU pool, byte limit and time intervals must be positive")
        self._client = httpx.Client(base_url=endpoint, transport=transport)
        self.gpu_pool, self.table_recognition = gpu_pool, table_recognition
        self.timeout, self.poll_interval, self.max_bytes = timeout, poll_interval, max_bytes

    def _poll(self, path, remaining):
        response = self._client.get(path, timeout=remaining)
        response.raise_for_status()
        return response.json()

    def recognize(self, data, options=OcrOptions()):
        if len(data) > self.max_bytes:
            raise OcrError("image exceeds synchronous PaddleOCR-VL byte limit")
        language = {"chi_sim": "zh", "chi_tra": "zh-Hant", "eng": "en", "jpn": "ja", "kor": "ko",
                    "ara": "ar", "rus": "ru", "hin": "hi", "tha": "th", "vie": "vi"}.get(
                        options.languages[0], options.languages[0])
        payload = {"image": base64.b64encode(data).decode("ascii"), "lang": language,
                   "table_recognition": self.table_recognition, "gpu_pool": self.gpu_pool}
        start = monotonic()
        try:
            response = self._client.post("submit", json=payload, timeout=self.timeout)
            response.raise_for_status()
            result = poll_task(response.json(), self._poll, deadline=start + self.timeout, interval=self.poll_interval)
            overall = result.get("confidence")
            if overall is None:
                overall = 0.
            if not isinstance(overall, (float, int)) or not 0 <= overall <= 1:
                raise OcrError("invalid PaddleOCR-VL overall confidence")
            blocks = []
            for block in result.get("blocks") or []:
                source = block.get("lines") or [block]
                lines = tuple(recognized_line(item.get("text") or "", item.get("confidence") or 0., item.get("bbox"),
                                              boxes=options.bounding_boxes) for item in source)
                if any(line.text for line in lines):
                    blocks.append(OcrBlock(lines))
            if not blocks and result.get("text"):
                blocks.append(OcrBlock((recognized_line(result["text"], overall, None, boxes=False),)))
        except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError) as exc:
            raise OcrError("invalid PaddleOCR-VL service response or connection") from exc
        return OcrResult(tuple(blocks), overall, (monotonic() - start) * 1000)

    def close(self):
        self._client.close()
