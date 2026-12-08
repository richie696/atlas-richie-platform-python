import os
from urllib.parse import parse_qs, urlsplit

import pytest
from atlas_richie.storage_core import DirectUploadRequest
from atlas_richie.storage_s3.cloud import cloud_storage_engine


@pytest.mark.parametrize(
    "provider,region,host",
    [
        ("oss", "cn-hangzhou", "oss-cn-hangzhou.aliyuncs.com"),
        ("obs", "cn-north-4", "obs.cn-north-4.myhuaweicloud.com"),
        ("tos", "cn-beijing", "tos-s3-cn-beijing.volces.com"),
        ("ks3", "BEIJING", "ks3-cn-beijing.ksyuncs.com"),
    ],
)
def test_profile_signer(provider, region, host):
    engine = cloud_storage_engine(
        provider,
        region,
        access_key_id="test",
        secret_access_key="test",
        ks3_host=host if provider == "ks3" else None,
    )
    assert not engine.presign_upload(
        "sample-bucket", "sample", expires_seconds=0
    ).success
    parsed = urlsplit(engine.presign_download("sample-bucket", "sample").download_url)
    assert parsed.hostname == "sample-bucket." + host
    query = parse_qs(parsed.query)
    if provider == "oss":
        assert "Signature" in query
    else:
        assert "/" + region + "/s3/aws4_request" in query["X-Amz-Credential"][0]
    assert engine.presign_upload(
        "sample-bucket", "sample", content_type="text/plain"
    ).success
    assert engine.issue_direct_upload_policy(
        "sample-bucket", DirectUploadRequest("sample")
    ).success
    assert not engine.issue_direct_upload_policy(
        "sample-bucket", DirectUploadRequest("key", content_length=1)
    ).success


@pytest.mark.integration
@pytest.mark.parametrize("provider", ["oss", "obs", "tos", "ks3"])
def test_cloud_lifecycle(provider, check_object_lifecycle):
    prefix = "ATLAS_" + provider.upper() + "_"
    bucket = os.environ.get(prefix + "TEST_BUCKET")
    if not bucket:
        pytest.skip(prefix + "TEST_BUCKET is unset")
    engine = cloud_storage_engine(
        provider,
        os.environ[prefix + "REGION"],
        access_key_id=os.environ[prefix + "KEY_ID"],
        secret_access_key=os.environ[prefix + "SECRET_KEY"],
        session_token=os.getenv(prefix + "SESSION_TOKEN"),
        ks3_host=os.getenv(prefix + "HOST"),
    )
    check_object_lifecycle(
        engine, bucket, os.getenv(prefix + "TEST_PREFIX", "atlas-richie-it")
    )
