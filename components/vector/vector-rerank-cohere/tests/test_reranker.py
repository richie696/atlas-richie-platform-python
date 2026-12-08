import json
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import httpx
import pytest
from atlas_richie.vector_core import (
    SearchOptions,
    VectorProviderUnavailableError,
    VectorScoreSemantics,
    VectorSearchResult,
    VectorStoreError,
    VectorTextSearch,
)
from atlas_richie.vector_rerank_cohere import CohereReranker


@pytest.fixture
def rerank_endpoint() -> Iterator[tuple[str, list]]:
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append((self.path, self.headers["Authorization"], data))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                b'{"results":[{"index":1,"relevance_score":0.9},{"index":0,"relevance_score":0.1}]}'
            )

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = Thread(target=server.serve_forever)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v2/rerank", received
    finally:
        server.shutdown()
        worker.join()
        server.server_close()


def test_search_option_runs_reranking_over_http(rerank_endpoint):
    endpoint, received = rerank_endpoint
    first = VectorSearchResult(id="one", content="original winner", score=0.9)
    second = VectorSearchResult(id="two", content="relevant text", score=0.4)
    missing = VectorSearchResult(id="missing", content=None)

    class Engine:
        def score_semantics(self):
            return VectorScoreSemantics.final_score("test", 0, 1, True, "identity")

        def search(self, vector, resolved):
            return [first, missing, second]

    class Embeddings:
        def embed(self, modality, value):
            return (1.0,)

    with CohereReranker(
        api_key="test-key",
        model="test-model",
        endpoint=endpoint,
        timeout=3,
    ) as reranker:
        search = VectorTextSearch(Engine(), Embeddings(), reranker=reranker)
        results = search.search_by_text("query", SearchOptions(rerank=True))
    assert results == [second, first, missing]
    assert results[0] is second
    assert received == [
        (
            "/v2/rerank",
            "Bearer test-key",
            {
                "model": "test-model",
                "query": "query",
                "documents": [first.content, second.content],
                "top_n": 2,
            },
        )
    ]


@pytest.fixture
def use_mock_transport(monkeypatch):
    client_type = httpx.Client

    def install(handler):
        monkeypatch.setattr(
            httpx,
            "Client",
            lambda **kwargs: client_type(
                transport=httpx.MockTransport(handler), **kwargs
            ),
        )

    return install


@pytest.mark.parametrize("indexes", [[0, 0], [0, 2], [True, 0], [1], None])
def test_rejects_malformed_candidate_indexes(indexes, use_mock_transport):
    payload = (
        {"results": [{"index": index} for index in indexes]}
        if indexes is not None
        else {}
    )
    use_mock_transport(lambda request: httpx.Response(200, json=payload))
    with (
        CohereReranker(api_key="key", model="model") as reranker,
        pytest.raises(VectorStoreError, match="invalid"),
    ):
        reranker.rerank(
            "query",
            [VectorSearchResult(content="one"), VectorSearchResult(content="two")],
        )


def test_never_follows_redirect_and_redacts_remote_error_body(use_mock_transport):
    requests = []

    def transport(request):
        requests.append(request)
        return httpx.Response(
            307, headers={"location": "https://other.example/rerank"}, text="private"
        )

    use_mock_transport(transport)
    with (
        CohereReranker(api_key="key", model="model") as reranker,
        pytest.raises(
            VectorStoreError, match=r"^Cohere rerank rejected the request \(HTTP 307\)$"
        ),
    ):
        reranker.rerank("query", [VectorSearchResult(content="one")])
    assert len(requests) == 1


def test_rate_limit_becomes_provider_unavailable_and_empty_input_skips_network(
    use_mock_transport,
):
    requests = []

    def transport(request):
        requests.append(request)
        return httpx.Response(429)

    use_mock_transport(transport)
    with CohereReranker(api_key="key", model="model") as reranker:
        assert reranker.rerank("query", []) == []
        assert not requests
        with pytest.raises(VectorProviderUnavailableError, match="HTTP 429"):
            reranker.rerank("query", [VectorSearchResult(content="one")])
