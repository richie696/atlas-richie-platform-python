import base64
import hashlib
from urllib.parse import parse_qs, urlsplit

import pytest

from atlas_richie.storage_core import DirectUploadRequest
from atlas_richie.storage_s3 import S3StorageEngine


def test_constrained_grant_signs_every_header():
    engine = S3StorageEngine(region_name="us-east-1", aws_access_key_id="test",
                             aws_secret_access_key="test")
    digest = base64.b64encode(hashlib.sha256(b"").digest()).decode()
    request = DirectUploadRequest("empty", content_length=0, content_type="text/plain",
                                  checksum_sha256=digest)
    policy = engine.issue_direct_upload_policy("contract-test", request)
    assert policy.headers == {"Content-Length": "0", "Content-Type": "text/plain",
                              "x-amz-checksum-sha256": digest}
    query = parse_qs(urlsplit(policy.upload_url).query)
    assert set(query["X-Amz-SignedHeaders"][0].split(";")) == {
        "host", *(key.lower() for key in policy.headers)
    }


@pytest.mark.parametrize("kwargs", [{"checksum_sha256": "bad"}, {"checksum_crc32": "YQ=="},
                                     {"content_length": -1}, {"expires_seconds": 0}])
def test_invalid_grant(kwargs):
    with pytest.raises(ValueError):
        DirectUploadRequest("key", **kwargs)
