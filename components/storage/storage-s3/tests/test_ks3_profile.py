"""Offline KS3 profile checks against the vendor's documented endpoints.

Sources: "Endpoint与Region的对应关系" (https://docs.ksyun.com/documents/6761),
"请求签名V4" (https://docs.ksyun.com/documents/6890) and "AWS S3协议兼容"
(https://docs.ksyun.com/documents/959). No network access is required.
"""

from urllib.parse import parse_qs, urlsplit

import pytest

from atlas_richie.storage_s3.cloud import (
    KS3_ENDPOINTS,
    cloud_storage_engine,
    ks3_endpoint,
)

# Transcribed from the vendor's endpoint table; guards the code table against drift.
DOCUMENTED = {
    "BEIJING": ("ks3-cn-beijing.ksyuncs.com", "ks3-cn-beijing-internal.ksyuncs.com"),
    "SHANGHAI": ("ks3-cn-shanghai.ksyuncs.com", "ks3-cn-shanghai-internal.ksyuncs.com"),
    "GUANGZHOU": ("ks3-cn-guangzhou.ksyuncs.com", "ks3-cn-guangzhou-internal.ksyuncs.com"),
    "QINGHAI": ("ks3-cn-qinghai.ksyuncs.com", "ks3-cn-qinghai-internal.ksyuncs.com"),
    "QINGYANG": ("ks3-cn-qingyang.ksyuncs.com", "ks3-cn-qingyang-internal.ksyuncs.com"),
    "NINGXIA": ("ks3-cn-ningxia.ksyuncs.com", "ks3-cn-ningxia-internal.ksyuncs.com"),
    "SINGAPORE": ("ks3-sgp.ksyuncs.com", "ks3-sgp-internal.ksyuncs.com"),
    "JR_BEIJING": ("ks3-jr-beijing.ksyuncs.com", "ks3-jr-beijing-internal.ksyuncs.com"),
    "JR_SHANGHAI": ("ks3-jr-shanghai.ksyuncs.com", "ks3-jr-shanghai-internal.ksyuncs.com"),
}


def test_documented_endpoint_table():
    assert KS3_ENDPOINTS == DOCUMENTED
    for region, (public, private) in DOCUMENTED.items():
        assert ks3_endpoint(region) == public
        assert ks3_endpoint(region, internal=True) == private


def test_unknown_region_rejected():
    with pytest.raises(ValueError):
        ks3_endpoint("MARS")
    with pytest.raises(ValueError):
        cloud_storage_engine(
            "ks3", "MARS", access_key_id="test", secret_access_key="test"
        )


def test_derived_endpoint_signs_aws_v4():
    engine = cloud_storage_engine(
        "ks3", "SHANGHAI", access_key_id="test", secret_access_key="test"
    )
    parsed = urlsplit(engine.presign_download("sample-bucket", "sample").download_url)
    assert parsed.hostname == "sample-bucket.ks3-cn-shanghai.ksyuncs.com"
    query = parse_qs(parsed.query)
    assert query["X-Amz-Algorithm"] == ["AWS4-HMAC-SHA256"]
    assert "/SHANGHAI/s3/aws4_request" in query["X-Amz-Credential"][0]


def test_internal_endpoint_accepted():
    engine = cloud_storage_engine(
        "ks3",
        "BEIJING",
        access_key_id="test",
        secret_access_key="test",
        ks3_host="ks3-cn-beijing-internal.ksyuncs.com",
    )
    parsed = urlsplit(engine.presign_download("bucket", "key").download_url)
    assert parsed.hostname == "bucket.ks3-cn-beijing-internal.ksyuncs.com"


def test_legacy_domain_accepted():
    engine = cloud_storage_engine(
        "ks3",
        "BEIJING",
        access_key_id="test",
        secret_access_key="test",
        ks3_host="ks3-cn-beijing.ksyun.com",
    )
    parsed = urlsplit(engine.presign_download("bucket", "key").download_url)
    assert parsed.hostname == "bucket.ks3-cn-beijing.ksyun.com"


def test_region_endpoint_mismatch_rejected():
    with pytest.raises(ValueError, match="307"):
        cloud_storage_engine(
            "ks3",
            "BEIJING",
            access_key_id="test",
            secret_access_key="test",
            ks3_host="ks3-cn-shanghai.ksyuncs.com",
        )


@pytest.mark.parametrize(
    "host",
    [
        "example.com",
        "ks3-cn-beijing.example.com",
        "ks3-cn-beijing.ksyuncs.com.evil.com",
        "ks3-cn-beijing.ksyuncs.com:443",
        "ks3-cn-beijing.ksyuncs.com/path",
    ],
)
def test_foreign_host_rejected(host):
    with pytest.raises(ValueError):
        cloud_storage_engine(
            "ks3",
            "BEIJING",
            access_key_id="test",
            secret_access_key="test",
            ks3_host=host,
        )
