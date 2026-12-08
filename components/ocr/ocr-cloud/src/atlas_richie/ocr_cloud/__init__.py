"""Synchronous cloud OCR providers. Vendor SDKs load only for their selected adapter."""

from .aliyun import AliyunOcr
from .baidu import BaiduOcr
from .common import CloudOcrError
from .tencent import TencentOcr
from .volcano import VolcanoOcr

__all__ = ["AliyunOcr", "BaiduOcr", "TencentOcr", "VolcanoOcr", "CloudOcrError"]
