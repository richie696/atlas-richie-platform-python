"""Opt-in lifecycle against an existing COS bucket, limited to a unique prefix."""

import os
from urllib.parse import urlsplit

import pytest

from atlas_richie.storage_s3.cos import cos_storage_engine


def test_cos_virtual_host_and_region_validation():
    engine = cos_storage_engine("ap-nanjing", secret_id="test", secret_key="test")
    policy = engine.presign_download("example-1234567890", "key")
    assert (
        urlsplit(policy.download_url).hostname
        == "example-1234567890.cos.ap-nanjing.myqcloud.com"
    )
    with pytest.raises(ValueError):
        cos_storage_engine("example.com/path", secret_id="test", secret_key="test")


@pytest.mark.integration
def test_cos_lifecycle(check_object_lifecycle):
    bucket = os.getenv("ATLAS_COS_TEST_BUCKET")
    if not bucket:
        pytest.skip("set ATLAS_COS_TEST_BUCKET to run real COS integration")
    engine = cos_storage_engine(
        os.environ["ATLAS_COS_REGION"],
        secret_id=os.environ["ATLAS_COS_SECRET_ID"],
        secret_key=os.environ["ATLAS_COS_SECRET_KEY"],
        security_token=os.getenv("ATLAS_COS_SECURITY_TOKEN"),
    )
    check_object_lifecycle(engine, bucket)
