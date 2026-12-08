"""Loopback HTTP scripts and generated image for standalone OCR adapter tests."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
from threading import Thread


@contextmanager
def scripted_ocr_service(*replies):
    """Yield a URL and request log; each (HTTP status, JSON) reply serves one request."""
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def respond(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            requests.append((self.command, self.path, dict(self.headers), body))
            index = len(requests) - 1
            status, payload = replies[index] if index < len(replies) else (500, {})
            encoded = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        do_GET = do_POST = respond

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            server.shutdown()
            thread.join()


def ocr_sample_png():
    from PIL import Image, ImageDraw, ImageFont

    with Image.new("RGB", (420, 110), "white") as image, BytesIO() as output:
        ImageDraw.Draw(image).text((20, 20), "ATLAS 696", font=ImageFont.load_default(size=52), fill="black")
        image.save(output, "PNG")
        return output.getvalue()
