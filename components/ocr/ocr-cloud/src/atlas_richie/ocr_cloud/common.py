"""Shared result normalization and credential-safe errors."""

import re
from math import isfinite
from time import monotonic

from atlas_richie.ocr_core import OcrBlock, OcrError, OcrLine, OcrOptions, OcrResult


class CloudOcrError(OcrError):
    def __init__(self, provider, code):
        code = str(code)
        self.provider = provider
        self.code = code if re.fullmatch(r"[A-Za-z0-9._-]{1,96}", code) else "ProviderError"
        super().__init__(f"{provider} OCR failed ({self.code})")


class CloudProvider:
    provider: str

    def recognize(self, data: bytes, options=OcrOptions()) -> OcrResult:
        if not isinstance(data, bytes) or not data:
            raise CloudOcrError(self.provider, "InvalidImage")
        started = monotonic()
        try:
            lines = tuple(self._lines(data, options))
        except CloudOcrError:
            raise
        except (KeyError, TypeError, IndexError, ValueError, AttributeError):
            raise CloudOcrError(self.provider, "InvalidResponse") from None
        except Exception as error:
            raise CloudOcrError(self.provider, getattr(error, "code", None) or "RequestFailed") from None
        confidence = sum(line.confidence for line in lines) / len(lines) if lines else 0.0
        return OcrResult((OcrBlock(lines),) if lines else (), confidence, (monotonic() - started) * 1000)


def validate_credentials(key, secret, timeout):
    if not key or not secret or not isfinite(timeout) or timeout <= 0:
        raise ValueError("explicit OCR credentials and a positive timeout are required")


def response_json(response, provider):
    try:
        result = response.json()
    except ValueError:
        code = f"HTTP{response.status_code}" if response.status_code >= 300 else "InvalidResponse"
        raise CloudOcrError(provider, code) from None
    if not isinstance(result, dict):
        raise CloudOcrError(provider, "InvalidResponse")
    return result


def rect(x, y, width, height):
    return int(x), int(y), int(x + width), int(y + height)


def polygon(points, x, y):
    if not points:
        return None
    return (int(min(p[x] for p in points)), int(min(p[y] for p in points)),
            int(max(p[x] for p in points)), int(max(p[y] for p in points)))


def line(text, confidence, box, options):
    if not isinstance(text, str):
        raise ValueError("invalid line text")
    return OcrLine(text, float(confidence), box if options.bounding_boxes else None)
