import base64
import hashlib
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from requests import Session

from atlas_richie.ocr_cloud import AliyunOcr, BaiduOcr, CloudOcrError, TencentOcr, VolcanoOcr
from atlas_richie.ocr_core import OcrOptions

IMAGE = b"synthetic bytes for protocol verification"
ADAPTERS = {"aliyun": AliyunOcr, "baidu": BaiduOcr, "tencent": TencentOcr, "volcano": VolcanoOcr}
SDKS = {"aliyun": "alibabacloud_ocr_api20210707", "tencent": "tencentcloud.ocr", "volcano": "volcengine"}
POINTS = [(4, 5), (64, 5), (64, 19), (4, 19)]
FIXTURES = {
    "aliyun": {"RequestId": "test", "Data": json.dumps({"prism_wordsInfo": [
        {"word": "SHIPMENT 47", "prob": 96, "pos": [{"x": x, "y": y} for x, y in POINTS]}
    ]})},
    "baidu": {"words_result_num": 1, "words_result": [{"words": "SHIPMENT 47", "probability": {"average": .96},
               "location": {"left": 4, "top": 5, "width": 60, "height": 14}}]},
    "tencent": {"Response": {"RequestId": "test", "TextDetections": [
        {"DetectedText": "SHIPMENT 47", "Confidence": 96, "Polygon": [{"X": x, "Y": y} for x, y in POINTS]}
    ]}},
    "volcano": {"code": 10000, "data": {"line_texts": ["SHIPMENT 47"], "line_probs": [.96],
               "line_rects": [{"x": 4, "y": 5, "width": 60, "height": 14}]}},
}


def provider(name):
    if name in SDKS:
        pytest.importorskip(SDKS[name])
    return ADAPTERS[name]("synthetic-key", "synthetic-secret")


@pytest.fixture
def intercept(monkeypatch):
    """Relay fully prepared SDK requests to a loopback server without contacting the vendor."""
    calls = []
    original_send = Session.send

    class Endpoint(BaseHTTPRequestHandler):
        def do_POST(self):
            data = self.rfile.read(int(self.headers["Content-Length"]))
            content_type = self.headers.get("Content-Type", "")
            if "application/x-www-form-urlencoded" in content_type:
                data = data.decode("ascii")
            received = SimpleNamespace(url="https://" + self.headers["Host"] + self.path, body=data,
                                       headers=self.headers, method=self.command)
            calls.append(received)
            reply = json.dumps(self.server.responder(received)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
        def send(session, request, **kwargs):
            copied = request.copy()
            parts = urlsplit(copied.url)
            copied.headers["Host"] = parts.netloc
            copied.url = parts._replace(scheme="http", netloc="127.0.0.1:" + str(server.server_port)).geturl()
            kwargs.update(proxies={}, allow_redirects=False)
            return original_send(session, copied, **kwargs)

        monkeypatch.setattr(Session, "send", send)
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
        worker.start()
        def setup(responder):
            server.responder = responder
            return calls
        try:
            yield setup
        finally:
            server.shutdown()
            worker.join()


@pytest.mark.parametrize("name", ADAPTERS)
def test_vendor_request_and_result(name, intercept):
    def respond(request):
        if "/oauth/2.0/token" in request.url:
            return {"access_token": "token", "expires_in": 3600}
        return FIXTURES[name]
    calls = intercept(respond)
    result = provider(name).recognize(IMAGE, OcrOptions(languages=("eng",)))
    item, = result.blocks[0].lines
    assert (item.text, item.box, item.confidence) == ("SHIPMENT 47", (4, 5, 64, 19), .96)
    assert result.confidence == .96 and result.latency_ms >= 0
    request = calls[-1]
    assert request.method == "POST"
    host = urlsplit(request.url).hostname
    encoded = base64.b64encode(IMAGE).decode()
    if name == "aliyun":
        assert host == "ocr-api.cn-hangzhou.aliyuncs.com"
        assert request.headers["x-acs-action"] == "RecognizeGeneral"
        assert request.headers["Authorization"] and request.body == IMAGE
    elif name == "baidu":
        assert host == "aip.baidubce.com" and len(calls) == 2
        assert parse_qs(calls[0].body)["grant_type"] == ["client_credentials"]
        assert urlsplit(request.url).path.endswith("/general")
        assert parse_qs(urlsplit(request.url).query)["access_token"] == ["token"]
        form = parse_qs(request.body)
        assert form["image"] == [encoded] and form["language_type"] == ["ENG"]
    elif name == "tencent":
        assert host == "ocr.tencentcloudapi.com" and request.headers["X-TC-Action"] == "GeneralBasicOCR"
        assert request.headers["Authorization"].startswith("TC3-HMAC-SHA256")
        assert json.loads(request.body)["ImageBase64"] == encoded
    else:
        assert host == "visual.volcengineapi.com"
        assert parse_qs(urlsplit(request.url).query) == {"Action": ["OCRNormal"], "Version": ["2020-08-26"]}
        assert parse_qs(request.body)["image_base64"] == [encoded]
        assert request.headers["Authorization"].startswith("HMAC-SHA256 Credential=synthetic-key/")
        assert request.headers["X-Content-Sha256"] == hashlib.sha256(request.body.encode()).hexdigest()


@pytest.mark.parametrize("name,body,code", [
    ("aliyun", {"Code": "noPermission", "Message": "synthetic-secret"}, "noPermission"),
    ("baidu", {"error_code": 17, "error_msg": "synthetic-secret"}, "17"),
    ("tencent", {"Response": {"RequestId": "test", "Error": {"Code": "AuthFailure", "Message": "synthetic-secret"}}},
     "AuthFailure"),
    ("volcano", {"code": 50207, "message": "synthetic-secret"}, "50207"),
])
def test_vendor_errors_expose_only_the_error_code(name, body, code, intercept):
    intercept(lambda req: {"access_token": "token", "expires_in": 3600}
              if "/oauth/2.0/token" in req.url else body)
    with pytest.raises(CloudOcrError) as failure:
        provider(name).recognize(IMAGE)
    assert (failure.value.provider, failure.value.code) == (name, code)
    assert "synthetic-secret" not in str(failure.value)


def test_baidu_refreshes_expired_token_and_reuses_replacement(intercept):
    auths = []
    def respond(req):
        if "/oauth/2.0/token" in req.url:
            auths.append(len(auths) + 1)
            return {"access_token": str(auths[-1]), "expires_in": 3600}
        if "access_token=1" in req.url:
            return {"error_code": 110}
        return FIXTURES["baidu"]
    calls = intercept(respond)
    adapter = provider("baidu")
    for _ in range(2):
        result = adapter.recognize(IMAGE, OcrOptions(bounding_boxes=False))
        assert result.blocks[0].lines[0].box is None
    assert len(auths) == 2 and len(calls) == 5
    assert urlsplit(calls[-1].url).path.endswith("/general_basic")
