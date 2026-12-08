# atlas-richie-ocr-paddle

`PaddleOcr` runs the PaddleX general OCR HTTP pipeline through
`POST {endpoint}/ocr`. The endpoint selects the installed recognition language
and model. The client sends the image bytes as Base64, forwards the orientation
option and disables visualization. Returned text, line confidence and pixel
bounds use the platform OCR contract. Use `result.text(min_confidence)` to
select lines by confidence.

```python
from pathlib import Path
from atlas_richie.ocr_paddle import PaddleOcr

provider = PaddleOcr("http://127.0.0.1:8080")
try:
    print(provider.recognize(Path("scan.png").read_bytes()).text(.6))
finally:
    provider.close()
```

`PaddleOcrSubprocess(script, python=..., model_dir=..., timeout=60)` calls an
installed Atlas-compatible wrapper. The Java platform ships this wrapper as
`scripts/paddle_ocr.py`. Its arguments are `--image`, `--lang`, and optional
`--model-dir`. The first requested language selects the recognition language.
The wrapper must return a JSON object with an `items` array of `text`, `score`
and `bbox` entries on stdout. Install the wrapper's matching Paddle runtime
and model in the selected interpreter. Temporary input files are removed on
success, timeout and failure.

Run this package's pytest suite to exercise the HTTP contract on loopback and
the CLI contract through an actual subprocess. Set `ATLAS_RICHIE_PADDLE_OCR_URL`
to run the image-recognition test against a deployed general OCR model.

[PaddleX general OCR service API](https://paddlepaddle.github.io/PaddleX/latest/en/pipeline_usage/tutorials/ocr_pipelines/OCR.html)

For the CLI model test, set `ATLAS_RICHIE_PADDLE_OCR_SCRIPT` to the wrapper
path and optionally `ATLAS_RICHIE_PADDLE_PYTHON` to the interpreter containing
PaddleOCR. The test checks recognized digits, confidence and pixel bounds.

On 2026-12-02 the HTTP adapter recognized the generated `ATLAS 696` PNG on
macOS ARM64 with PaddleX 3.2.1 and PaddlePaddle 3.2.2 on CPU. The general OCR
pipeline used `PP-OCRv4_mobile_det`, `en_PP-OCRv4_mobile_rec` and
`PP-LCNet_x1_0_doc_ori`. It returned confidence 0.99865 and pixel bounds
`(23, 32, 277, 76)`. The subprocess contract also passed using PaddleOCR 2.10
with PP-OCRv4 ONNX weights and ONNX Runtime 1.32.0. The original Java wrapper
using the native PaddlePaddle 2.6.2 macOS ARM64 wheel crashed in CPU matrix
multiplication on this host.
