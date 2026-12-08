# atlas-richie-ocr-cloud

These synchronous adapters take image bytes and return the ordered lines,
normalized confidence and optional pixel bounds used by the platform OCR
parser. Each provider instance requires explicit OCR credentials. Install
the SDK for the chosen provider in its application environment.

| Provider | Constructor | Additional SDK tested | API |
|---|---|---|---|
| Alibaba Cloud | `AliyunOcr(access_key_id, access_key_secret)` | `alibabacloud-ocr-api20210707==3.1.3` | [RecognizeGeneral](https://help.aliyun.com/zh/ocr/developer-reference/api-ocr-api-2021-07-07-recognizegeneral) |
| Baidu | `BaiduOcr(api_key, secret_key)` | Built-in REST client | [General OCR and positional OCR](https://ai.baidu.com/ai-doc/OCR/Nkibizxlf) |
| Tencent Cloud | `TencentOcr(secret_id, secret_key)` | `tencentcloud-sdk-python-ocr==3.1.219` | [GeneralBasicOCR](https://intl.cloud.tencent.com/ko/document/product/1005/37315) |
| Volcengine | `VolcanoOcr(access_key_id, secret_access_key)` | `volcengine==1.0.231` | [OCRNormal](https://docs.volcengine.com/docs/large-model-of-image-generation/calling-method?lang=zh) |

Alibaba uses the official OCR OpenAPI access-key contract; deployments using
a Marketplace APPCODE must provision OCR OpenAPI access. Volcengine signs
the documented form request for `OCRNormal` using the vendor's HMAC-SHA256
signer. Both providers use the service's default language and orientation
detection. Tencent uses its mixed Chinese/English model for English and
Simplified Chinese, and its multilingual model for other language selections.
Baidu maps the supported language to the API parameter and selects the
positional API when bounding boxes are requested. The DPI hint applies to
local engines; these cloud APIs receive the original image bytes.
All adapters accept a `timeout` in seconds. Alibaba and Tencent also accept
`region`. Applications that own their SDK credential and timeout lifecycle
can inject an initialized Alibaba or Tencent SDK using `client=`. Provider
failures raise `CloudOcrError` with a vendor name and code.

```python
from atlas_richie.ocr_cloud import BaiduOcr
from atlas_richie.ocr_core import OcrOptions

provider = BaiduOcr(api_key, secret_key)
result = provider.recognize(image_bytes, OcrOptions(languages=("eng",)))
text = result.text(min_confidence=0.6)
```

## Validation

`tests/test_cloud_protocol.py` uses synthetic credentials and routes fully
prepared SDK/REST requests to a loopback HTTP server to check the wire
parameters, authentication headers and response handling. Install the SDK for
each provider you want to verify; SDK-specific tests skip when that SDK is
absent. The package imports a vendor's SDK when that adapter is constructed.

`tests/test_cloud_live.py` requires a separately authorized paid OCR account.
Select exactly one vendor by setting `ATLAS_OCR_LIVE_PROVIDER` to `aliyun`,
`baidu`, `tencent` or `volcano`. Set `ATLAS_OCR_TEST_IMAGE` to an authorized
English test image and `ATLAS_OCR_EXPECTED_TEXT` to a known line from it.
Provide the selected vendor's credentials in the calling process.

| Selection | Required environment variables |
|---|---|
| `aliyun` | `ATLAS_OCR_ALIYUN_ACCESS_KEY_ID`, `ATLAS_OCR_ALIYUN_ACCESS_KEY_SECRET` |
| `baidu` | `ATLAS_OCR_BAIDU_API_KEY`, `ATLAS_OCR_BAIDU_SECRET_KEY` |
| `tencent` | `ATLAS_OCR_TENCENT_SECRET_ID`, `ATLAS_OCR_TENCENT_SECRET_KEY` |
| `volcano` | `ATLAS_OCR_VOLCANO_ACCESS_KEY_ID`, `ATLAS_OCR_VOLCANO_SECRET_ACCESS_KEY` |

Run `python -m pytest components/ocr/ocr-cloud/tests/test_cloud_live.py` with
this package and the selected SDK installed. Without an explicit selection
all four live cases skip before reading credentials.
