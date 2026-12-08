"""S3-compatible service profiles for OSS, OBS, TOS and KS3."""

import re

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from atlas_richie.storage_core import (
    BucketNotFoundError,
    DirectUploadPolicy,
    DirectUploadRequest,
    ObjectListing,
    StorageError,
)
from . import S3StorageEngine


class _CloudEngine(S3StorageEngine):
    def list_objects(self, bucket, *, prefix="", limit=1000, token=None):
        if not 1 <= limit <= 1000:
            raise ValueError("listing limit must be between 1 and 1000")
        args = {"Bucket": bucket, "Prefix": prefix, "MaxKeys": limit}
        if token:
            args["Marker"] = token
        try:
            response = self.client.list_objects(**args)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "NoSuchBucket":
                raise BucketNotFoundError(bucket) from exc
            raise StorageError("cloud object listing failed") from exc
        keys = tuple(row["Key"] for row in response.get("Contents", ()))
        more = bool(response.get("IsTruncated"))
        marker = response.get("NextMarker") or (keys[-1] if keys else None)
        if more and (not marker or marker == token):
            raise StorageError("cloud object listing did not advance its marker")
        return ObjectListing(bucket, keys, more, marker if more else None)

    def presign_upload(self, bucket, key, *, expires_seconds=900, content_type=None):
        try:
            request = DirectUploadRequest(
                key, expires_seconds, content_type=content_type
            )
        except ValueError as error:
            return DirectUploadPolicy.failure(str(error))
        return super().issue_direct_upload_policy(bucket, request)

    def issue_direct_upload_policy(self, bucket, request):
        if any(
            value is not None
            for value in (
                request.content_type,
                request.content_length,
                request.checksum_crc32,
                request.checksum_sha256,
            )
        ):
            return DirectUploadPolicy.failure(
                "constrained direct uploads require verified provider support"
            )
        return super().issue_direct_upload_policy(bucket, request)


# KS3 region/endpoint table transcribed from the vendor's
# "Endpoint与Region的对应关系" (https://docs.ksyun.com/documents/6761). The signing
# region is the uppercase Region ID, and KS3 answers HTTP 307 when a bucket is
# reached through another region's endpoint.
KS3_ENDPOINTS: dict[str, tuple[str, str]] = {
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

# The vendor keeps the legacy ksyun.com domain working next to ksyuncs.com.
_KS3_HOST = re.compile(r"ks3-[a-z0-9-]+\.(?:ksyuncs|ksyun)\.com")


def _ks3_host_regions() -> dict[str, str]:
    table: dict[str, str] = {}
    for name, (public, private) in KS3_ENDPOINTS.items():
        for host in (public, private):
            table[host] = name
            table[host.replace(".ksyuncs.com", ".ksyun.com")] = name
    return table


_KS3_HOST_REGIONS = _ks3_host_regions()


def ks3_endpoint(region: str, *, internal: bool = False) -> str:
    """Return the documented KS3 hostname for a signing region."""
    try:
        public, private = KS3_ENDPOINTS[region]
    except KeyError:
        raise ValueError(
            "unknown KS3 region; documented regions are " + ", ".join(KS3_ENDPOINTS)
        ) from None
    return private if internal else public


def _ks3_host(region: str, ks3_host: str | None) -> str:
    if ks3_host is None:
        return ks3_endpoint(region)
    if not _KS3_HOST.fullmatch(ks3_host):
        raise ValueError("expected the KS3 regional endpoint hostname")
    owner = _KS3_HOST_REGIONS.get(ks3_host)
    if owner is not None and owner != region:
        raise ValueError(
            f"KS3 endpoint {ks3_host} serves region {owner}; pass {owner} as the "
            f"signing region instead of {region} (KS3 redirects a mismatched "
            "endpoint with HTTP 307)"
        )
    return ks3_host


def cloud_storage_engine(
    provider,
    region,
    *,
    access_key_id,
    secret_access_key,
    session_token=None,
    ks3_host=None,
):
    """For KS3 pass the vendor's signing region; `ks3_host` defaults to the
    documented regional endpoint and must match the region when supplied."""
    if (
        not re.fullmatch(r"[a-zA-Z0-9_-]+", region)
        or not access_key_id
        or not secret_access_key
    ):
        raise ValueError("expected a signing region and explicit provider credentials")
    hosts = {
        "oss": f"oss-{region}.aliyuncs.com",
        "obs": f"obs.{region}.myhuaweicloud.com",
        "tos": f"tos-s3-{region}.volces.com",
    }
    if provider == "ks3":
        host = _ks3_host(region, ks3_host)
    elif provider in hosts:
        host = hosts[provider]
    else:
        raise ValueError("unknown cloud storage provider")
    # KS3 accepts AWS Signature V4 (AWS4-HMAC-SHA256, service "s3",
    # aws4_request) and requires virtual-host addressing; checksum headers stay
    # opt-in because the vendor's S3 compatibility table does not promise them.
    config = Config(
        signature_version="s3" if provider == "oss" else "s3v4",
        s3={"addressing_style": "virtual"},
        request_checksum_calculation="when_required",
        response_checksum_validation="when_required",
    )
    client = boto3.client(
        "s3",
        endpoint_url="https://" + host,
        region_name=region,
        config=config,
        aws_access_key_id=access_key_id,
        aws_secret_access_key=secret_access_key,
        aws_session_token=session_token,
    )
    return _CloudEngine(client=client)
