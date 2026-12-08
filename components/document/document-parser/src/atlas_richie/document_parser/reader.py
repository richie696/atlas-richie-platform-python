"""Consumer-facing reader with lazy, listener and aggregate entry points."""

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import Any, Protocol

from .model import (
    BytesSource, DocumentParseException, DocumentSegment, DocumentSummary, Failed, Finished,
    ImageSegment, ImageStreaming, ParserContext, ParserSource, Streaming, UrlSource,
)
from .router import ParserRouter

ReadSummary = DocumentSummary


@dataclass(frozen=True, slots=True)
class ReadSection:
    section: DocumentSegment
    file_name: str


@dataclass(frozen=True, slots=True)
class ReadImage:
    image: ImageSegment
    file_name: str


@dataclass(frozen=True, slots=True)
class ReadFinished:
    summary: ReadSummary
    total_sections: int
    total_images: int


@dataclass(frozen=True, slots=True)
class ReadFailed:
    error: DocumentParseException


ReadEvent = ReadSection | ReadImage | ReadFinished | ReadFailed


class ReadListener(Protocol):
    def on_event(self, event: ReadEvent) -> None: ...


@dataclass(frozen=True, slots=True)
class ReadResult:
    title: str | None
    author: str | None
    sections: tuple[DocumentSegment, ...]
    images: tuple[ImageSegment, ...]
    metadata: dict[str, Any]


class DocumentReader:
    def __init__(
        self, router: ParserRouter | None = None, *,
        fetch_source: Callable[[str], BytesSource] | None = None,
    ) -> None:
        self.router = router or ParserRouter()
        self.fetch_source = fetch_source

    def read_events(
        self, source: ParserSource, context: ParserContext | None = None,
    ) -> Iterator[ReadEvent]:
        """Pull one event at a time. Every completed read has one terminal event."""
        try:
            if isinstance(source, UrlSource) and self.fetch_source is not None:
                source = self.fetch_source(source.url)
            for event in self.router.parse(source, context):
                if isinstance(event, Streaming):
                    yield ReadSection(event.segment, source.name_hint)
                elif isinstance(event, ImageStreaming):
                    yield ReadImage(event.image, source.name_hint)
                elif isinstance(event, Finished):
                    yield ReadFinished(event.summary, event.segment_count, event.image_count)
                    return
                elif isinstance(event, Failed):
                    yield ReadFailed(event.error)
                    return
                else:
                    raise DocumentParseException("unrecognized parser event")
            raise DocumentParseException("parser ended without a terminal event")
        except DocumentParseException as error:
            yield ReadFailed(error)
        except Exception as error:
            failure = DocumentParseException(f"could not read document: {source.name_hint}")
            failure.__cause__ = error
            yield ReadFailed(failure)

    def read_streaming(
        self, source: ParserSource, listener: ReadListener, context: ParserContext | None = None,
    ) -> None:
        for event in self.read_events(source, context):
            listener.on_event(event)

    def read_streaming_all(
        self, sources: Iterable[ParserSource], listener: ReadListener, context: ParserContext | None = None,
    ) -> None:
        for source in sources:
            self.read_streaming(source, listener, context)

    def read(self, source: ParserSource, context: ParserContext | None = None) -> ReadResult:
        sections = []
        images = []
        for event in self.read_events(source, context):
            if isinstance(event, ReadFailed):
                raise event.error
            if isinstance(event, ReadSection):
                sections.append(event.section)
            elif isinstance(event, ReadImage):
                images.append(event.image)
            else:
                summary = event.summary
                return ReadResult(summary.title, summary.author, tuple(sections), tuple(images),
                                  {"format": "unknown", **summary.metadata})
        raise DocumentParseException("reader ended without a result")
