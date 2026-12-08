"""Tencent COS over its S3-compatible HTTPS endpoint."""

import re

import boto3
from botocore.config import Config

from . import S3StorageEngine


def cos_storage_engine(
    region: str,
    *,
    secret_id: str,
    secret_key: str,
    security_token: str | None = None,
) -> S3StorageEngine:
    """Create a virtual-hosted COS client using permanent or STS credentials."""
    if not re.fullmatch(r"[a-z]+(?:-[a-z0-9]+)+", region):
        raise ValueError("invalid COS region")
    if not secret_id or not secret_key:
        raise ValueError("COS credentials required")
    client = boto3.client(
        "s3",
        region_name=region,
        endpoint_url=f"https://cos.{region}.myqcloud.com",
        aws_access_key_id=secret_id,
        aws_secret_access_key=secret_key,
        aws_session_token=security_token,
        config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
    )
    return S3StorageEngine(client=client)
