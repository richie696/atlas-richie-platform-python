import base64
from threading import Lock
from time import monotonic

import requests

from .common import CloudOcrError, CloudProvider, line, rect, response_json, validate_credentials


class BaiduOcr(CloudProvider):
    provider = "baidu"
    _base = "https://aip.baidubce.com"

    def __init__(self, api_key, secret_key, *, timeout=30):
        validate_credentials(api_key, secret_key, timeout)
        self._api_key, self._secret_key = api_key, secret_key
        self.timeout = timeout
        self._access_token, self._expires = None, 0.0
        self._lock = Lock()

    def _token(self, invalid=None):
        with self._lock:
            if self._access_token != invalid and monotonic() < self._expires:
                return self._access_token
            response = requests.post(self._base + "/oauth/2.0/token", allow_redirects=False, timeout=self.timeout,
                                     data={"grant_type": "client_credentials", "client_id": self._api_key,
                                           "client_secret": self._secret_key})
            result = response_json(response, self.provider)
            if response.status_code >= 300 or not result.get("access_token"):
                raise CloudOcrError(self.provider, result.get("error") or f"HTTP{response.status_code}")
            self._access_token = result["access_token"]
            self._expires = monotonic() + max(0, int(result["expires_in"]) - 30)
            return self._access_token

    def _lines(self, data, options):
        languages = {"eng": "ENG", "jpn": "JAP", "kor": "KOR", "fra": "FRE", "deu": "GER", "rus": "RUS",
                     "por": "POR", "spa": "SPA", "ita": "ITA", "chi_sim": "CHN_ENG", "chi_tra": "CHN_ENG"}
        if set(options.languages) <= {"chi_sim", "chi_tra", "eng"} and set(options.languages) != {"eng"}:
            language = "CHN_ENG"
        elif len(options.languages) == 1 and options.languages[0] in languages:
            language = languages[options.languages[0]]
        else:
            raise CloudOcrError(self.provider, "UnsupportedLanguages")
        fields = {"image": base64.b64encode(data).decode("ascii"), "detect_direction": str(options.detect_orientation).lower(),
                  "language_type": language, "probability": "true"}
        action = "general" if options.bounding_boxes else "general_basic"
        url = self._base + "/rest/2.0/ocr/v1/" + action
        token = self._token()
        for attempt in range(2):
            response = requests.post(url, params={"access_token": token}, data=fields,
                                     allow_redirects=False, timeout=self.timeout)
            result = response_json(response, self.provider)
            if attempt == 0 and result.get("error_code") in (110, 111):
                token = self._token(invalid=token)
                continue
            if result.get("error_code") or response.status_code >= 300:
                raise CloudOcrError(self.provider, result.get("error_code") or f"HTTP{response.status_code}")
            break
        for word in result["words_result"]:
            box = word.get("location")
            bounds = rect(box["left"], box["top"], box["width"], box["height"]) if box else None
            yield line(word["words"], word["probability"]["average"], bounds, options)
