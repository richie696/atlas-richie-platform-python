import base64
import json

from .common import CloudProvider, line, polygon, validate_credentials


class TencentOcr(CloudProvider):
    provider = "tencent"

    def __init__(self, secret_id=None, secret_key=None, *, region="ap-guangzhou", timeout=30, client=None):
        if client is not None:
            self.client = client
            return
        validate_credentials(secret_id, secret_key, timeout)
        from tencentcloud.common.credential import Credential
        from tencentcloud.common.profile.client_profile import ClientProfile
        from tencentcloud.common.profile.http_profile import HttpProfile
        from tencentcloud.ocr.v20181119.ocr_client import OcrClient
        self.client = OcrClient(Credential(secret_id, secret_key), region,
                                ClientProfile(httpProfile=HttpProfile(reqTimeout=timeout)))

    def _lines(self, data, options):
        from tencentcloud.ocr.v20181119.models import GeneralBasicOCRRequest
        request = GeneralBasicOCRRequest()
        request.ImageBase64 = base64.b64encode(data).decode("ascii")
        languages = set(options.languages)
        request.LanguageType = "zh" if languages <= {"chi_sim", "eng"} else "mix"
        result = json.loads(self.client.GeneralBasicOCR(request).to_json_string())
        for word in result["TextDetections"]:
            box = polygon(word.get("Polygon"), "X", "Y")
            yield line(word["DetectedText"], float(word["Confidence"]) / 100, box, options)
