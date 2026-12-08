"""Parser routing by detected format.

The Java router hard-wires Tika and Fesod parsers. Here the router is a registry:
the zero-dependency text/Markdown fast path is built in, and PDF/Office/HTML
parsers are registered by adapter packages (optional extras), so the core never
depends on a heavy parsing library.
"""

from __future__ import annotations

import io
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO, Protocol

from .detection import SNIFF_BUFFER_SIZE, detect_format
from .model import (
    BytesSource,
    FileSource,
    DocumentParseException,
    StreamSource,
    ParserProperties,
    Format,
    FormatNotSupportedException,
    ParseEvent,
    ParserContext,
    ParserSource,
)
from .text import TextFastPathParser


class DocumentParser(Protocol):
    def parse(self, source: ParserSource, context: ParserContext | None = None) -> Iterator[ParseEvent]:
        ...


class ParserRouter:
    def __init__(self, parsers: dict[Format, DocumentParser] | None = None, *,
                 properties: ParserProperties | None = None) -> None:
        self.properties = properties or ParserProperties()
        self._parsers: dict[Format, DocumentParser] = {
            Format.TXT: TextFastPathParser(),
            Format.MD: TextFastPathParser(),
        }
        if parsers:
            self._parsers.update(parsers)

    def register(self, fmt: Format, parser: DocumentParser) -> None:
        self._parsers[fmt] = parser

    def registered_formats(self) -> tuple[Format, ...]:
        return tuple(sorted(self._parsers, key=lambda fmt: fmt.value))

    def route(self, fmt: Format | None) -> DocumentParser:
        if not self.properties.enabled:
            raise DocumentParseException("document parsing is disabled")
        if fmt is None:
            raise FormatNotSupportedException("null", "Format is null")
        parser = self._parsers.get(fmt)
        if parser is None:
            if fmt is Format.UNKNOWN:
                raise FormatNotSupportedException(
                    "unknown",
                    "Document format could not be detected. Provide a file with a "
                    "recognized extension or content type.",
                )
            raise FormatNotSupportedException(
                fmt.value,
                "no parser registered for this format; install the matching adapter extra",
            )
        return parser

    def parse(self, source: ParserSource, context: ParserContext | None = None) -> Iterator[ParseEvent]:
        """Detect the format from content (extension as fallback) and route."""
        head, source = _sniff_source(source)
        fmt = detect_format(head, source.name_hint)
        parser = self.route(fmt)
        effective = context or self.properties.context()
        if isinstance(source, StreamSource) and not source.stream.seekable() and fmt not in (Format.TXT, Format.MD):
            return _parse_seekable(parser, source, effective)
        return parser.parse(source, effective)

    def parse_file(self, path: str | Path, context: ParserContext | None = None) -> Iterator[ParseEvent]:
        return self.parse(FileSource(Path(path)), context)


def _parse_seekable(parser: DocumentParser, source: StreamSource, context: ParserContext) -> Iterator[ParseEvent]:
    # PDF and ZIP-based formats use random access. Large streams spill to disk.
    with tempfile.SpooledTemporaryFile(max_size=1024 * 1024) as spool:
        shutil.copyfileobj(source.stream, spool)
        spool.seek(0)
        yield from parser.parse(StreamSource(spool, source.name), context)


class _ReplayStream(io.RawIOBase):
    """Replay bytes consumed by detection, then continue on the borrowed stream."""

    def __init__(self, head: bytes, stream: BinaryIO) -> None:
        self.prefix = io.BytesIO(head)
        self.stream = stream

    def readable(self) -> bool:
        return True

    def readinto(self, target) -> int:
        data = self.prefix.read(len(target)) or self.stream.read(len(target))
        target[:len(data)] = data
        return len(data)


def _sniff_source(source: ParserSource) -> tuple[bytes, ParserSource]:
    if isinstance(source, BytesSource):
        return source.data[:SNIFF_BUFFER_SIZE], source
    if isinstance(source, FileSource):
        with open(source.path, "rb") as handle:
            return handle.read(SNIFF_BUFFER_SIZE), source
    if isinstance(source, StreamSource):
        stream = source.stream
        position = stream.tell() if stream.seekable() else None
        head = stream.read(SNIFF_BUFFER_SIZE)
        if position is not None:
            stream.seek(position)
            return head, source
        return head, StreamSource(io.BufferedReader(_ReplayStream(head, stream)), source.name)
    raise FormatNotSupportedException(
        "url", "a URL source must be downloaded into a stream or bytes before parsing"
    )


__all__ = ["DocumentParser", "ParserRouter"]
