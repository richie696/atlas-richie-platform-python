# atlas-richie-ocr-mineru

`MineruOcr(endpoint, api_key=...)` targets the **Atlas self-hosted MinerU
sidecar protocol**. It uploads a `file` multipart named `document.pdf` to
`POST /upload`, then polls `GET /tasks/{task_id}` with Bearer authentication.
A successful task returns `state="SUCCEEDED"` and its Markdown in `markdown`.
Configure a compatible deployment. The default deadline is 180 seconds and
the polling interval is 3 seconds.

```python
import os
from pathlib import Path
from atlas_richie.ocr_mineru import MineruOcr

provider = MineruOcr(os.environ["MINERU_ENDPOINT"], api_key=os.environ["MINERU_KEY"])
try:
    markdown = provider.recognize(Path("scanned.pdf").read_bytes()).text()
finally:
    provider.close()
```

PDF bytes pass through unchanged. Parser-page images are converted to one-page
PDFs at the requested DPI. The service returns Markdown without line locations
or confidence scores. Following the Java mapping, the adapter uses a confidence
of 0.0. Configure `OcrOptions(min_confidence=0)` when using this provider inside
`OcrDocumentParser` to preserve the Markdown.

Run this package's pytest suite to exercise multipart uploads, polling and
deadlines against a loopback HTTP service. Set `ATLAS_RICHIE_MINERU_URL` and
`ATLAS_RICHIE_MINERU_API_KEY` for a recognition test against a deployed model
implementing the Atlas sidecar protocol.
