import io

import pytest

from atlas_richie.document_parser import (
    BytesSource, DocumentParseException, DocumentReader, DocumentSummary, FileSource,
    Finished, Format, ImageSegment, ImageStreaming, ParserContext, ParserProperties,
    ParserRouter, ReadFailed, ReadFinished, ReadImage, ReadSection, StreamSource, UrlSource,
)


def test_default_limit_and_configured_override():
    data = BytesSource(b"x" * 16400, "one.txt")
    assert [len(s.text) for s in DocumentReader().read(data).sections] == [16384, 16]
    reader = DocumentReader(ParserRouter(properties=ParserProperties(max_segment_characters=3)))
    data = BytesSource(b"abcdef", "two.txt")
    assert [s.text for s in reader.read(data).sections] == ["abc", "def"]
    assert reader.read(data, ParserContext(max_segment_length=None)).sections[0].text == "abcdef"
    with pytest.raises(DocumentParseException, match="disabled"):
        DocumentReader(ParserRouter(properties=ParserProperties(enabled=False))).read(data)


def test_non_seekable_input_and_early_close():
    class Pipe(io.BytesIO):
        def seekable(self):
            return False

    data = b"first\n\n" + b"a" * 100000
    stream = Pipe(data)
    events = DocumentReader().read_events(StreamSource(stream, "test.txt"))
    first = next(events)
    assert isinstance(first, ReadSection) and first.section.text == "first"
    assert first.file_name == "test.txt" and stream.tell() < len(data)
    events.close()
    assert not stream.closed
    result = DocumentReader().read(StreamSource(Pipe(data), "test.txt"))
    assert "".join(s.text for s in result.sections) == "first" + "a" * 100000


def test_batch_listener_continues_after_failed_file(tmp_path):
    class Listener:
        def __init__(self):
            self.events = []

        def on_event(self, event):
            self.events.append(event)
    listener = Listener()
    DocumentReader().read_streaming_all(
        [FileSource(tmp_path / "missing.txt"), BytesSource(b"done", "ok.txt")], listener)
    assert [type(e) for e in listener.events] == [ReadFailed, ReadSection, ReadFinished]
    with pytest.raises(DocumentParseException):
        DocumentReader().read(FileSource(tmp_path / "missing.txt"))


def test_reader_with_fetcher_and_image_adapter():
    class Images:
        def parse(self, source, context):
            yield ImageStreaming(ImageSegment(b"png", "image/png"))
            yield Finished(DocumentSummary("example", "author", {"format": "pdf"}), 0, 1)
    reader = DocumentReader(ParserRouter({Format.PDF: Images()}),
                            fetch_source=lambda url: BytesSource(b"%PDF-1.7", "test.pdf"))
    source = UrlSource("https://example.test/test.pdf")
    image, finished = reader.read_events(source)
    assert isinstance(image, ReadImage) and image.file_name == "test.pdf"
    assert finished.total_images == 1
    result = reader.read(source)
    assert result.author == "author" and result.images == (image.image,)
