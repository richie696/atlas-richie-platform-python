"""PaddleX general OCR service and Atlas PaddleOCR subprocess clients."""

import base64
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

import httpx

from atlas_richie.ocr_core import OcrBlock, OcrError, OcrOptions, OcrResult
from atlas_richie.ocr_core.sidecar import recognized_line


def _result(lines, start):
    blocks = tuple(OcrBlock((line,)) for line in lines if line.text.strip())
    score = sum(b.lines[0].confidence for b in blocks) / len(blocks) if blocks else 0.
    return OcrResult(blocks, score, (monotonic() - start) * 1000)


class PaddleOcr:
    """Connect to a PaddleX general OCR pipeline with a deployed recognition model."""

    def __init__(self, endpoint, *, timeout=60, transport=None):
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        self._client = httpx.Client(base_url=endpoint, timeout=timeout, transport=transport)

    def recognize(self, data, options=OcrOptions()):
        start = monotonic()
        payload = {"file": base64.b64encode(data).decode("ascii"), "fileType": 1,
                   "useDocOrientationClassify": options.detect_orientation, "visualize": False}
        try:
            response = self._client.post("ocr", json=payload)
            response.raise_for_status()
            envelope = response.json()
            if envelope.get("errorCode", 0) != 0:
                raise OcrError("PaddleOCR service rejected recognition")
            lines = []
            for page in envelope["result"]["ocrResults"]:
                result = page["prunedResult"]
                texts = result["rec_texts"]
                polygons = result.get("rec_polys")
                if polygons is None:
                    polygons = [None] * len(texts)
                for text, score, polygon in zip(texts, result["rec_scores"], polygons, strict=True):
                    lines.append(recognized_line(text, score, polygon, boxes=options.bounding_boxes))
        except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError) as exc:
            raise OcrError("invalid PaddleOCR service response or connection") from exc
        return _result(lines, start)

    def close(self):
        self._client.close()


class PaddleOcrSubprocess:
    """Run the same --image/--lang/--model-dir wrapper used by the Java provider."""

    def __init__(self, script, *, python=sys.executable, model_dir=None, timeout=60):
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        self.script, self.python, self.model_dir, self.timeout = script, python, model_dir, timeout

    def recognize(self, data, options=OcrOptions()):
        start = monotonic()
        language = {"chi_sim": "ch", "chi_tra": "chinese_cht", "eng": "en", "jpn": "japan", "kor": "korean",
                    "ara": "ar", "rus": "ru", "hin": "hi", "tha": "th", "vie": "vi"}.get(
                        options.languages[0], options.languages[0])
        try:
            with TemporaryDirectory(prefix="atlas-ocr-") as temporary:
                image = Path(temporary) / "image.png"
                image.write_bytes(data)
                args = [self.python, self.script, "--image", image, "--lang", language]
                if self.model_dir is not None:
                    args.extend(["--model-dir", self.model_dir])
                response = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                          timeout=self.timeout, check=True)
            envelope = json.loads(response.stdout)
            if "error" in envelope:
                raise OcrError("PaddleOCR wrapper reported an error")
            lines = [recognized_line(item["text"], item.get("score", 0.), item.get("bbox"),
                                     boxes=options.bounding_boxes) for item in envelope["items"]]
        except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError, AttributeError) as exc:
            raise OcrError("PaddleOCR wrapper failed or returned invalid results") from exc
        return _result(lines, start)
