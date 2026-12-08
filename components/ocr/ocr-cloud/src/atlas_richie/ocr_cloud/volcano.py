import base64
from urllib.parse import urlencode

import requests

from .common import CloudOcrError, CloudProvider, line, rect, response_json, validate_credentials


class VolcanoOcr(CloudProvider):
    provider = "volcano"

    def __init__(self, access_key_id, secret_access_key, *, region="cn-north-1", timeout=30):
        validate_credentials(access_key_id, secret_access_key, timeout)
        from volcengine.Credentials import Credentials
        self._credentials = Credentials(access_key_id, secret_access_key, "cv", region)
        self.timeout = timeout

    def _lines(self, data, options):
        from volcengine.auth.SignerV4 import SignerV4
        from volcengine.base.Request import Request
        request = Request()
        request.schema, request.host = "https", "visual.volcengineapi.com"
        request.method, request.path = "POST", "/"
        request.query = {"Action": "OCRNormal", "Version": "2020-08-26"}
        request.body = urlencode({"image_base64": base64.b64encode(data).decode("ascii"), "filter_thresh": "0"})
        request.headers = {"Host": request.host, "Content-Type": "application/x-www-form-urlencoded"}
        SignerV4.sign(request, self._credentials)
        response = requests.post(request.build(), data=request.body, headers=request.headers,
                                 allow_redirects=False, timeout=self.timeout)
        result = response_json(response, self.provider)
        if response.status_code >= 300 or result.get("code") != 10000:
            metadata = result.get("ResponseMetadata") or {}
            code = (metadata.get("Error") or {}).get("Code") or result.get("code") or f"HTTP{response.status_code}"
            raise CloudOcrError(self.provider, code)
        payload = result["data"]
        rects = payload.get("line_rects")
        for i, (text, score) in enumerate(zip(payload["line_texts"], payload["line_probs"], strict=True)):
            box = rects[i] if options.bounding_boxes and rects else None
            bounds = rect(box["x"], box["y"], box["width"], box["height"]) if box else None
            yield line(text, score, bounds, options)
