"""Shared conversion and job handling for OCR sidecar protocols."""

from math import ceil, floor, isfinite
from time import monotonic, sleep
from urllib.parse import quote

from . import OcrError, OcrLine


def recognized_line(text, confidence, polygon, *, boxes):
    if not isinstance(text, str) or not isinstance(confidence, (float, int)) or not 0 <= confidence <= 1:
        raise OcrError("invalid OCR text or confidence")
    bounds = None
    if boxes and polygon:
        try:
            xs, ys = zip(*polygon, strict=True)
            if not all(isfinite(value) for value in (*xs, *ys)):
                raise ValueError
            bounds = floor(min(xs)), floor(min(ys)), ceil(max(xs)), ceil(max(ys))
        except (TypeError, ValueError) as exc:
            raise OcrError("invalid OCR pixel polygon") from exc
    return OcrLine(text, float(confidence), bounds)


def poll_task(submission, fetch, *, deadline, interval):
    """Poll one submitted job; fetch receives a relative path and time remaining."""
    task = submission.get("task_id")
    if not isinstance(task, str) or not task.strip() or task in (".", ".."):
        raise OcrError("sidecar submission did not return a usable task_id")
    path = "tasks/" + quote(task, safe="")
    while (remaining := deadline - monotonic()) > 0:
        result = fetch(path, remaining)
        state = result.get("state")
        if not isinstance(state, str) or not state:
            raise OcrError("sidecar returned a missing task state")
        if monotonic() >= deadline:
            break
        if state.upper() == "SUCCEEDED":
            return result
        if state.upper() in ("FAILED", "CANCELLED", "CANCELED"):
            if result.get("error_code") == "VLM_OOM":
                raise OcrError("sidecar model ran out of GPU memory (VLM_OOM)")
            raise OcrError("sidecar task failed or was cancelled")
        sleep(min(interval, max(0, deadline - monotonic())))
    raise OcrError("OCR job deadline exceeded")
