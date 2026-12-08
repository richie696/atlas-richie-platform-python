"""Atlas PaddleOCR-VL sidecar: `POST /submit` then `GET /tasks/{task_id}`.

The Atlas client (`atlas_richie.ocr_paddle_vl.PaddleVlOcr`) submits Base64 image
bytes with `lang`, `table_recognition` and `gpu_pool`, then polls the task
until it leaves `RUNNING`. A successful task carries ordered `blocks` whose
lines have `text`, `confidence` and a pixel `bbox` polygon, or a page-level
`text` with `confidence`. A failed task carries `error_code`; `VLM_OOM` is
reported by the client as a GPU memory error.

Standard library only: this file runs inside the model virtual environment.
"""

import argparse
import base64
import binascii
import json
import os
import tempfile

from atlas_sidecar_http import JsonHandler, ProtocolError, SidecarFailure, TaskStore, bind, run


class StubEngine:
    """Deterministic engine for the offline self-check; no weights and no network."""

    name = "stub"

    def recognize(self, image, lang, table_recognition):
        if b"FAIL-OOM" in image:
            raise SidecarFailure("VLM_OOM", "stub engine ran out of GPU memory")
        if b"FAIL" in image:
            raise SidecarFailure("STUB_FAILURE", "stub engine was asked to fail")
        if b"PAGE-LEVEL" in image:
            return {"text": f"stub page text ({lang})", "confidence": 0.5}
        return {
            "confidence": 0.75,
            "text": f"stub heading ({lang})\nstub body",
            "blocks": [
                {"lines": [{"text": f"stub heading ({lang})", "confidence": 0.9,
                            "bbox": [[10, 20], [110, 20], [110, 44], [10, 44]]}]},
                {"lines": [{"text": "stub body", "confidence": 0.8,
                            "bbox": [[12.5, 50], [120, 50], [120, 70], [12.5, 70]]}]},
            ],
        }


class PaddleVlEngine:
    """PaddleOCR-VL pipeline (layout analysis plus VLM) from `paddleocr[doc-parser]`.

    `lang`, `table_recognition` and `gpu_pool` are protocol inputs. This
    deployment always runs the full layout + VLM pipeline on the configured
    device, so they are accepted and do not alter inference.
    """

    name = "paddleocr-vl"

    def __init__(self, device="cpu", pipeline_version="", cpu_threads=0):
        from paddleocr import PaddleOCRVL

        options = {"device": device}
        if pipeline_version:
            options["pipeline_version"] = pipeline_version
        if cpu_threads:
            options["cpu_threads"] = cpu_threads
        self._pipeline = PaddleOCRVL(**options)

    def recognize(self, image, lang, table_recognition):
        with tempfile.TemporaryDirectory(prefix="atlas-paddle-vl-") as workdir:
            page = os.path.join(workdir, "page.png")
            with open(page, "wb") as handle:
                handle.write(image)
            results = list(self._pipeline.predict(page))
        blocks, scores, texts = [], [], []
        for result in results:
            payload = getattr(result, "json", None) or {}
            parsed = payload.get("res", payload)
            for block in parsed.get("parsing_res_list") or []:
                text = block.get("block_content") or ""
                if not text:
                    continue
                score = block.get("score")
                confidence = float(score) if isinstance(score, (int, float)) and 0 <= score <= 1 else 0.0
                line = {"text": text, "confidence": confidence}
                polygon = _polygon(block.get("block_bbox"))
                if polygon:
                    line["bbox"] = polygon
                blocks.append({"lines": [line]})
                texts.append(text)
                if confidence:
                    scores.append(confidence)
        response = {"blocks": blocks, "text": "\n".join(texts)}
        if scores:
            response["confidence"] = sum(scores) / len(scores)
        return response


def _polygon(bbox):
    """Convert a block bounding box into the point pairs the Atlas client expects."""
    if bbox is None:
        return None
    try:
        values = [float(value) for value in bbox]
    except (TypeError, ValueError):
        return None
    if len(values) == 4:
        left, top, right, bottom = values
        return [[left, top], [right, top], [right, bottom], [left, bottom]]
    if len(values) == 8:
        return [[values[index], values[index + 1]] for index in range(0, 8, 2)]
    return None


def _decode_image(encoded):
    if not isinstance(encoded, str) or not encoded:
        raise ProtocolError(400, "submit requires a Base64 'image' string")
    try:
        return base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise ProtocolError(400, "image is not valid Base64")


class PaddleVlHandler(JsonHandler):
    """Routes the two Atlas endpoints plus a sidecar-local health probe."""

    def route_get(self):
        path = self.path_only()
        if path == "/healthz":
            self.send_json(200, {"status": "ok", "engine": self.engine.name, "protocol": "atlas-paddle-vl"})
            return
        self.task_response(self.store)

    def route_post(self):
        if self.path_only() != "/submit":
            raise ProtocolError(404, "unknown endpoint")
        body = self.read_body()
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ProtocolError(400, "submit body must be JSON")
        if not isinstance(payload, dict):
            raise ProtocolError(400, "submit body must be a JSON object")
        image = _decode_image(payload.get("image"))
        lang = payload.get("lang") if isinstance(payload.get("lang"), str) else ""
        table = bool(payload.get("table_recognition"))
        task_id = self.store.submit(
            lambda: {"state": "SUCCEEDED", **self.engine.recognize(image, lang, table)})
        self.send_json(200, {"task_id": task_id})


def main():
    parser = argparse.ArgumentParser(description="Atlas PaddleOCR-VL sidecar")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=50051)
    parser.add_argument("--engine", choices=("stub", "paddleocr-vl"), default="stub")
    parser.add_argument("--device", default=os.getenv("ATLAS_PADDLE_VL_DEVICE", "cpu"))
    parser.add_argument("--pipeline-version", default=os.getenv("ATLAS_PADDLE_VL_PIPELINE_VERSION", ""))
    parser.add_argument("--cpu-threads", type=int, default=int(os.getenv("ATLAS_PADDLE_VL_CPU_THREADS", "0")))
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    engine = StubEngine() if args.engine == "stub" else PaddleVlEngine(
        device=args.device, pipeline_version=args.pipeline_version, cpu_threads=args.cpu_threads)
    handler = bind(PaddleVlHandler, store=TaskStore(), engine=engine)
    run(handler, host=args.host, port=args.port, verbose=args.verbose)


if __name__ == "__main__":
    main()
