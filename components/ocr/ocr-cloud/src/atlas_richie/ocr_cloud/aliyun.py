import io
import json

from .common import CloudOcrError, CloudProvider, line, polygon, validate_credentials


class AliyunOcr(CloudProvider):
    provider = "aliyun"

    def __init__(self, access_key_id=None, access_key_secret=None, *, region="cn-hangzhou", timeout=30, client=None):
        if client is not None:
            self.client = client
            return
        validate_credentials(access_key_id, access_key_secret, timeout)
        from alibabacloud_ocr_api20210707.client import Client
        from alibabacloud_tea_openapi.models import Config
        self.client = Client(Config(
            access_key_id=access_key_id, access_key_secret=access_key_secret, region_id=region,
            endpoint=f"ocr-api.{region}.aliyuncs.com", read_timeout=int(timeout * 1000),
            connect_timeout=int(timeout * 1000),
        ))

    def _lines(self, data, options):
        from alibabacloud_ocr_api20210707.models import RecognizeGeneralRequest
        response = self.client.recognize_general(RecognizeGeneralRequest(body=io.BytesIO(data))).body
        if response.code:
            raise CloudOcrError(self.provider, response.code)
        result = json.loads(response.data)
        for word in result["prism_wordsInfo"]:
            box = polygon(word.get("pos"), "x", "y")
            yield line(word["word"], float(word["prob"]) / 100, box, options)
