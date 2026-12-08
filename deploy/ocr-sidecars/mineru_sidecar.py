"""Atlas self-hosted MinerU sidecar: `POST /upload` then `GET /tasks/{task_id}`.

The Atlas client (`atlas_richie.ocr_mineru.MineruOcr`) uploads one PDF as the
multipart field `file` named `document.pdf`, sends `Authorization: Bearer`
on every request, and polls the task until `state` leaves `RUNNING`. A
successful task returns its Markdown in `markdown`; the client maps it to a
single line with confidence 0.0.

Standard library only: this file runs inside the model virtual environment.
"""

import argparse
import hashlib
import hmac
import os
import tempfile
from email import policy
from email.parser import BytesParser

from atlas_sidecar_http import JsonHandler, ProtocolError, SidecarFailure, TaskStore, bind, run


class StubEngine:
    """Deterministic engine for the offline self-check; no weights and no network."""

    name = "stub"

    def parse(self, pdf):
        if b"FAIL" in pdf:
            raise SidecarFailure("STUB_FAILURE", "stub engine was asked to fail")
        digest = hashlib.sha256(pdf).hexdigest()[:16]
        magic = pdf[:5].decode("ascii", "replace")
        return f"# stub markdown\n\nsha256:{digest}\nmagic:{magic}\n"


class MineruEngine:
    """MinerU 4.x stateless parser (`mineru.parser.parse`)."""

    name = "mineru"

    def __init__(self, tier="standard", ocr_mode=""):
        from mineru.parser import parse

        self._parse = parse
        self._tier = tier
        self._ocr_mode = ocr_mode

    def parse(self, pdf):
        with tempfile.TemporaryDirectory(prefix="atlas-mineru-") as workdir:
            document = os.path.join(workdir, "document.pdf")
            with open(document, "wb") as handle:
                handle.write(pdf)
            options = {"tier": self._tier}
            if self._ocr_mode:
                options["ocr_mode"] = self._ocr_mode
            result = self._parse(document, **options)
        markdown = result.markdown()
        if not isinstance(markdown, str):
            raise SidecarFailure("ENGINE_ERROR", "MinerU returned no Markdown text")
        return markdown


def _multipart_file(content_type, body):
    if not content_type.startswith("multipart/form-data"):
        raise ProtocolError(400, "upload must be multipart/form-data")
    message = BytesParser(policy=policy.default).parsebytes(
        b"Content-Type: " + content_type.encode("utf-8") + b"\r\n\r\n" + body)
    for part in message.iter_parts():
        if part.get_param("name", header="content-disposition") == "file":
            payload = part.get_payload(decode=True)
            if not payload:
                raise ProtocolError(400, "uploaded file is empty")
            return payload
    raise ProtocolError(400, "multipart field 'file' is required")


class MineruHandler(JsonHandler):
    """Routes the two Atlas endpoints plus a sidecar-local health probe."""

    def _authorize(self):
        header = self.headers.get("Authorization", "")
        token = header[len("Bearer "):] if header.startswith("Bearer ") else ""
        if not hmac.compare_digest(token, self.api_key):
            raise ProtocolError(401, "missing or invalid bearer token")

    def route_get(self):
        path = self.path_only()
        if path == "/healthz":
            self.send_json(200, {"status": "ok", "engine": self.engine.name, "protocol": "atlas-mineru"})
            return
        self._authorize()
        self.task_response(self.store)

    def route_post(self):
        if self.path_only() != "/upload":
            raise ProtocolError(404, "unknown endpoint")
        body = self.read_body()
        self._authorize()
        pdf = _multipart_file(self.headers.get("Content-Type", ""), body)
        task_id = self.store.submit(lambda: {"state": "SUCCEEDED", "markdown": self.engine.parse(pdf)})
        self.send_json(200, {"task_id": task_id})


def main():
    parser = argparse.ArgumentParser(description="Atlas self-hosted MinerU sidecar")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=50052)
    parser.add_argument("--engine", choices=("stub", "mineru"), default="stub")
    parser.add_argument("--api-key", default=os.getenv("ATLAS_MINERU_API_KEY", ""))
    parser.add_argument("--tier", default=os.getenv("ATLAS_MINERU_TIER", "standard"))
    parser.add_argument("--ocr-mode", default=os.getenv("ATLAS_MINERU_OCR_MODE", ""))
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    if not args.api_key.strip():
        parser.error("the Atlas MinerU protocol requires a bearer key: pass --api-key or set ATLAS_MINERU_API_KEY")
    engine = StubEngine() if args.engine == "stub" else MineruEngine(tier=args.tier, ocr_mode=args.ocr_mode)
    handler = bind(MineruHandler, store=TaskStore(), engine=engine, api_key=args.api_key)
    run(handler, host=args.host, port=args.port, verbose=args.verbose)


if __name__ == "__main__":
    main()
