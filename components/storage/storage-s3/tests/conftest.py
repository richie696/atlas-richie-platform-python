"""S3 endpoint gate so adapter tests skip cleanly without a backend."""

from __future__ import annotations

import os

import pytest
from botocore.exceptions import ClientError

from atlas_richie.testing.pytest_support import skip_unless_reachable

S3_URL = os.environ.get("ATLAS_RICHIE_STORAGE_S3_URL", "http://127.0.0.1:9100")
ACCESS_KEY = os.environ.get("ATLAS_RICHIE_STORAGE_S3_ACCESS_KEY", "minioadmin")
SECRET_KEY = os.environ.get("ATLAS_RICHIE_STORAGE_S3_SECRET_KEY", "minioadmin")

# Responses that mean "this backend does not implement the call".
_UNSUPPORTED_OPERATION = {"NotImplemented", "MethodNotAllowed", "UnsupportedOperation"}


@pytest.fixture(scope="session")
def s3_url() -> str:
    return S3_URL


@pytest.fixture(scope="session")
def requires_s3(s3_url: str) -> None:
    skip_unless_reachable(
        s3_url, "S3 endpoint", default_port=9000, env_hint="ATLAS_RICHIE_STORAGE_S3_URL"
    )


@pytest.fixture
def engine(requires_s3: None, s3_url: str):
    from atlas_richie.storage_s3 import S3StorageEngine

    return S3StorageEngine(
        endpoint_url=s3_url,
        aws_access_key_id=ACCESS_KEY,
        aws_secret_access_key=SECRET_KEY,
        force_path_style=True,
        region_name="us-east-1",
    )


@pytest.fixture
def check_object_lifecycle():
    return _check_object_lifecycle


def _check_object_lifecycle(engine, bucket, root="atlas-richie-it"):
    import time
    import uuid
    from contextlib import closing
    from urllib.request import Request, urlopen
    from atlas_richie.storage_core import ObjectNotFoundError

    prefix = f"{root.rstrip(chr(47))}/{uuid.uuid4().hex}/"
    first, second = prefix + "a.txt", prefix + "b.txt"
    # A plain delete on a versioned bucket leaves both data and a delete marker.
    # KS3 does not implement GET Bucket versioning (vendor "AWS S3协议兼容"
    # table), so an unsupported-operation response means "not versioned".
    try:
        versioning = engine.client.get_bucket_versioning(Bucket=bucket)
    except ClientError as error:
        code = error.response.get("Error", {}).get("Code", "")
        status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        if code not in _UNSUPPORTED_OPERATION and status not in (405, 501):
            raise
        versioning = {}
    versioned = versioning.get("Status") in {"Enabled", "Suspended"}
    try:
        result = engine.put_object(
            bucket,
            first,
            b"first",
            content_type="text/plain",
            metadata={"suite": "storage"},
        )
        assert result.etag
        stat = engine.stat_object(bucket, first)
        assert (stat.size, stat.content_type, stat.metadata.get("suite")) == (
            5,
            "text/plain",
            "storage",
        )
        with closing(engine.get_object(bucket, first).stream) as stream:
            assert stream.read() == b"first"
        upload = engine.presign_upload(bucket, second, content_type="text/plain")
        assert upload.success
        request = Request(
            upload.upload_url, method="PUT", data=b"second", headers=upload.headers
        )
        with urlopen(request, timeout=15) as response:
            assert response.status == 200
        download = engine.presign_download(bucket, second)
        assert download.success
        with urlopen(download.download_url, timeout=15) as response:
            assert response.read() == b"second"
        page = engine.list_objects(bucket, prefix=prefix, limit=1)
        assert page.keys == (first,) and page.truncated and page.next_token
        assert engine.list_objects(
            bucket, prefix=prefix, token=page.next_token
        ).keys == (second,)
        assert engine.delete_object(bucket, first)
        with pytest.raises(ObjectNotFoundError):
            engine.stat_object(bucket, first)
    finally:
        if versioned:
            pages = engine.client.get_paginator("list_object_versions").paginate(
                Bucket=bucket, Prefix=prefix
            )
            versions = [
                v
                for page in pages
                for group in ("Versions", "DeleteMarkers")
                for v in page.get(group, ())
                if v["Key"] in (first, second)
            ]
            for version in versions:
                engine.client.delete_object(
                    Bucket=bucket, Key=version["Key"], VersionId=version["VersionId"]
                )
        else:
            for key in (first, second):
                engine.client.delete_object(Bucket=bucket, Key=key)
        for _ in range(20):
            if not engine.list_objects(bucket, prefix=prefix).keys:
                break
            time.sleep(0.25)
        assert engine.list_objects(bucket, prefix=prefix).keys == ()
