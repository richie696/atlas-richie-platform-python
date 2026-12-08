"""Shared task plumbing for the Atlas OCR sidecars.

Standard library only: the sidecar runs inside the model virtual environment,
which does not contain the `atlas_richie` packages.
"""

import json
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock
from urllib.parse import unquote
from uuid import uuid4


class SidecarFailure(RuntimeError):
    """An engine error that must surface as a failed task, not a dead poll."""

    def __init__(self, code, message=""):
        super().__init__(message or code)
        self.code = code


class ProtocolError(RuntimeError):
    """A malformed request; answered with an HTTP status instead of a task."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


class TaskStore:
    """In-memory task table. One worker keeps a CPU deployment single-flight."""

    def __init__(self, workers=1):
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="atlas-ocr")
        self._lock = Lock()
        self._tasks = {}

    def submit(self, work):
        task_id = uuid4().hex
        with self._lock:
            self._tasks[task_id] = {"state": "RUNNING"}
        self._pool.submit(self._run, task_id, work)
        return task_id

    def _run(self, task_id, work):
        try:
            payload = {"state": "SUCCEEDED", **work()}
        except SidecarFailure as exc:
            payload = {"state": "FAILED", "error_code": exc.code, "message": str(exc)}
        except Exception as exc:  # an engine crash must not leave the client polling forever
            payload = {"state": "FAILED", "error_code": "ENGINE_ERROR",
                       "message": f"{type(exc).__name__}: {exc}"}
        with self._lock:
            self._tasks[task_id].update(payload)

    def get(self, task_id):
        with self._lock:
            task = self._tasks.get(task_id)
            return dict(task) if task else None


class JsonHandler(BaseHTTPRequestHandler):
    """Request/response plumbing; subclasses implement route_get and route_post."""

    server_version = "AtlasOcrSidecar/1.0"
    max_body = 64 * 1024 * 1024

    def log_message(self, fmt, *args):
        if getattr(self.server, "verbose", False):
            super().log_message(fmt, *args)

    def read_body(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ProtocolError(400, "invalid Content-Length")
        if length < 0:
            raise ProtocolError(400, "invalid Content-Length")
        if length > self.max_body:
            raise ProtocolError(413, "request body exceeds the sidecar limit")
        return self.rfile.read(length) if length else b""

    def send_json(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def path_only(self):
        return self.path.split("?", 1)[0]

    def task_response(self, store):
        prefix = "/tasks/"
        path = self.path_only()
        if not path.startswith(prefix):
            raise ProtocolError(404, "unknown endpoint")
        task = store.get(unquote(path[len(prefix):]))
        if task is None:
            raise ProtocolError(404, "unknown task")
        self.send_json(200, task)

    def do_GET(self):
        self._guard(self.route_get)

    def do_POST(self):
        self._guard(self.route_post)

    def _guard(self, route):
        try:
            route()
        except ProtocolError as exc:
            self.send_json(exc.status, {"error": exc.message})
        except Exception as exc:
            self.send_json(500, {"error": f"{type(exc).__name__}: {exc}"})


def bind(handler_class, **attributes):
    """Return a handler subclass carrying the server's engine and task store."""
    return type(handler_class.__name__, (handler_class,), attributes)


def run(handler_class, *, host, port, verbose):
    server = ThreadingHTTPServer((host, port), handler_class)
    server.verbose = verbose
    address = server.server_address
    print(f"listening http://{address[0]}:{address[1]}", flush=True)
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
