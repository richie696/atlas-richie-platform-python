"""OCR contract. Confidence is normalized to [0, 1], coordinates are image pixels."""

from dataclasses import dataclass
from typing import Protocol


class OcrError(RuntimeError):
    pass


@dataclass(frozen=True)
class OcrOptions:
    languages: tuple[str, ...] = ("chi_sim", "eng")
    dpi: int = 300
    detect_orientation: bool = True
    bounding_boxes: bool = True
    min_confidence: float = 0.6

    def __post_init__(self):
        if not self.languages or self.dpi <= 0 or not 0 <= self.min_confidence <= 1:
            raise ValueError("invalid OCR language, resolution or confidence threshold")


@dataclass(frozen=True)
class OcrLine:
    text: str
    confidence: float
    box: tuple[int, int, int, int] | None = None

    def __post_init__(self):
        if not 0 <= self.confidence <= 1:
            raise ValueError("line confidence must be within [0,1]")


@dataclass(frozen=True)
class OcrBlock:
    lines: tuple[OcrLine, ...]


@dataclass(frozen=True)
class OcrResult:
    blocks: tuple[OcrBlock, ...]
    confidence: float
    latency_ms: float

    def text(self, min_confidence=0.0):
        return "\n".join(line.text for block in self.blocks for line in block.lines
                         if line.text and line.confidence >= min_confidence)


class OcrProvider(Protocol):
    def recognize(self, data: bytes, options: OcrOptions) -> OcrResult: ...
