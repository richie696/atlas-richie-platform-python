# atlas-richie-vector-rerank-cohere

Connects the existing `VectorTextSearch` rerank option to the
[Cohere v2 Rerank API](https://docs.cohere.com/reference/rerank).
The adapter owns its HTTP client. Use it as a context manager or call `close()` at shutdown.

```python
import os
from atlas_richie.vector_core import SearchOptions, VectorTextSearch
from atlas_richie.vector_rerank_cohere import CohereReranker

with CohereReranker(
    api_key=os.environ["COHERE_API_KEY"],
    model=os.environ["COHERE_RERANK_MODEL"],
) as reranker:
    search = VectorTextSearch(engine, embeddings, reranker=reranker)
    hits = search.search_by_text("Configure a rate limit", SearchOptions(rerank=True))
```

The provider receives the query and text from the retrieved candidates. Enable
reranking only for collections whose text may be sent to the configured endpoint.
The returned indexes determine the new order. Retrieval scores and metadata remain
on their original candidates. Candidates without text follow the reranked results
in their original order.
