"""Run one selected paid provider using its explicit OCR-only test credentials."""

import os
from pathlib import Path

import pytest

from atlas_richie.ocr_cloud import AliyunOcr, BaiduOcr, TencentOcr, VolcanoOcr
from atlas_richie.ocr_core import OcrOptions

PROVIDERS = {
    "aliyun": (AliyunOcr, "ATLAS_OCR_ALIYUN_ACCESS_KEY_ID", "ATLAS_OCR_ALIYUN_ACCESS_KEY_SECRET"),
    "baidu": (BaiduOcr, "ATLAS_OCR_BAIDU_API_KEY", "ATLAS_OCR_BAIDU_SECRET_KEY"),
    "tencent": (TencentOcr, "ATLAS_OCR_TENCENT_SECRET_ID", "ATLAS_OCR_TENCENT_SECRET_KEY"),
    "volcano": (VolcanoOcr, "ATLAS_OCR_VOLCANO_ACCESS_KEY_ID", "ATLAS_OCR_VOLCANO_SECRET_ACCESS_KEY"),
}


@pytest.mark.e2e
@pytest.mark.parametrize("provider", PROVIDERS)
def test_authorized_ocr(provider):
    selected = os.getenv("ATLAS_OCR_LIVE_PROVIDER")
    if selected and selected not in PROVIDERS:
        pytest.fail("ATLAS_OCR_LIVE_PROVIDER must name one documented provider")
    if provider != selected:
        pytest.skip("select an authorized OCR provider with ATLAS_OCR_LIVE_PROVIDER")
    adapter, key_name, secret_name = PROVIDERS[provider]
    required = [key_name, secret_name, "ATLAS_OCR_TEST_IMAGE", "ATLAS_OCR_EXPECTED_TEXT"]
    missing = [name for name in required if not os.getenv(name)]
    if missing:
        pytest.fail("missing selected provider test settings: " + ", ".join(missing))
    data = Path(os.environ["ATLAS_OCR_TEST_IMAGE"]).read_bytes()
    result = adapter(os.environ[key_name], os.environ[secret_name]).recognize(data, OcrOptions(languages=("eng",)))
    assert os.environ["ATLAS_OCR_EXPECTED_TEXT"].casefold() in result.text().casefold()
    assert 0 <= result.confidence <= 1
