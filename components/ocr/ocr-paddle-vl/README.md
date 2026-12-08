# atlas-richie-ocr-paddle-vl

`PaddleVlOcr(endpoint)` speaks the **Atlas PaddleOCR-VL sidecar protocol**
implemented by the Java platform's PaddleVL adapter. Deploy a compatible HTTP
sidecar with its recognition model. The client sends Base64 image bytes,
language, `table_recognition` and `gpu_pool` to `POST /submit`, then reads
`GET /tasks/{task_id}` until completion. The default synchronous image limit is
1 MiB, the deadline is 120 seconds, and the polling interval is 2 seconds.

```python
from pathlib import Path
from atlas_richie.ocr_core import OcrOptions
from atlas_richie.ocr_paddle_vl import PaddleVlOcr

provider = PaddleVlOcr("http://127.0.0.1:50051", table_recognition=True)
try:
    result = provider.recognize(Path("page.png").read_bytes(), OcrOptions(languages=("eng",)))
    print(result.text(.6))
finally:
    provider.close()
```

The first requested language selects the sidecar language. Successful tasks
can supply ordered blocks and lines with confidences and pixel polygons, or a
page-level text and confidence. The client converts polygons to enclosing
pixel rectangles. Failed tasks, GPU memory errors and deadline expiry raise
`OcrError`.

Run this package's pytest suite for loopback HTTP protocol tests. Set
`ATLAS_RICHIE_PADDLE_VL_URL` to run recognition on a generated PNG against a
deployed model implementing the Atlas sidecar endpoints.
