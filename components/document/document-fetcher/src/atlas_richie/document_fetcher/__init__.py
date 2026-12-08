"""执行 UrlFetchPolicy 的下载器。每一跳仅连接当次校验过的 IP，TLS 使用原域名。"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpx
from atlas_richie.document_parser import (
    BytesSource,
    DocumentParseException,
    UrlFetchPolicy,
)

DEFAULT_MAX_REDIRECTS = 5
_CHUNK = 65_536


class UrlFetchError(DocumentParseException):
    """下载失败（网络、状态码、大小超限、重定向过多）。"""


class UrlPolicyError(UrlFetchError):
    """URL 被 SSRF 策略拒绝。"""


@dataclass(frozen=True, slots=True)
class FetchResult:
    url: str
    data: bytes
    content_type: str | None
    status_code: int

    @property
    def size(self) -> int:
        return len(self.data)


def _default_resolver(host: str) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as error:
        raise UrlFetchError(f"DNS resolution failed for {host!r}: {error}") from error
    return sorted({info[4][0] for info in infos})


class _PinnedTransport(httpx.HTTPTransport):
    """Dial approved IPs while preserving the logical HTTP and TLS origin."""

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        addresses = request.extensions["approved_addresses"]
        for index, address in enumerate(addresses):
            pinned = httpx.Request(
                request.method,
                request.url.copy_with(host=address),
                headers=request.headers,
                stream=request.stream,
                extensions={
                    **request.extensions,
                    "sni_hostname": request.url.raw_host.decode("ascii"),
                },
            )
            try:
                return super().handle_request(pinned)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if index + 1 == len(addresses):
                    raise
        raise UrlPolicyError("no approved connection address")


class DocumentFetcher:
    def __init__(
        self,
        policy: UrlFetchPolicy | None = None,
        *,
        resolver: Callable[[str], Sequence[str]] | None = None,
        client_factory: Callable[..., httpx.Client] | None = None,
        max_redirects: int = DEFAULT_MAX_REDIRECTS,
    ) -> None:
        if max_redirects < 0:
            raise ValueError("max_redirects must be >= 0")
        self._policy = policy if policy is not None else UrlFetchPolicy.defaults()
        self._resolver = resolver or _default_resolver
        self._client_factory = client_factory or httpx.Client
        self._max_redirects = int(max_redirects)

    @property
    def policy(self) -> UrlFetchPolicy:
        return self._policy

    def fetch_source(self, url: str) -> BytesSource:
        result = self.fetch(url)
        name = urlsplit(result.url).path.rsplit("/", 1)[-1] or "download"
        return BytesSource(result.data, name=name)

    def fetch(self, url: str) -> FetchResult:
        client = self._client_factory(
            # The underlying pool keys on IP. Two virtual hosts on a shared IP
            # must establish separate TLS connections and verify their own name.
            transport=_PinnedTransport(limits=httpx.Limits(max_keepalive_connections=0)),
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(
                self._policy.read_timeout, connect=self._policy.connect_timeout
            ),
        )
        try:
            current = url
            for _ in range(self._max_redirects + 1):
                target = httpx.URL(current)
                addresses = self._approved_addresses(target)
                with client.stream(
                    "GET", current, extensions={"approved_addresses": addresses}
                ) as response:
                    if response.is_redirect:
                        if not self._policy.follow_redirects:
                            raise UrlPolicyError("redirects are disabled by policy")
                        location = response.headers.get("location")
                        if not location:
                            raise UrlFetchError(
                                f"redirect without Location header from {current}"
                            )
                        current = urljoin(current, location)
                        continue
                    if response.status_code >= 400:
                        raise UrlFetchError(
                            f"HTTP {response.status_code} for {current}"
                        )
                    data = self._read_capped(response, current)
                    return FetchResult(
                        url=current,
                        data=data,
                        content_type=response.headers.get("content-type"),
                        status_code=response.status_code,
                    )
            raise UrlFetchError(
                f"too many redirects (limit {self._max_redirects}) from {url}"
            )
        except (httpx.HTTPError, httpx.InvalidURL) as error:
            raise UrlFetchError(f"fetch failed for {url}: {error}") from error
        finally:
            client.close()

    def _approved_addresses(self, url: httpx.URL) -> tuple[str, ...]:
        scheme = url.scheme
        host = url.raw_host.decode("ascii")
        if scheme not in ("http", "https"):
            raise UrlPolicyError(f"scheme not permitted: {scheme or '(none)'}")
        if not host:
            raise UrlPolicyError(f"URL has no host: {url}")
        if scheme == "http" and not self._policy.allow_http:
            raise UrlPolicyError(f"plain HTTP is not permitted: {url}")
        addresses = list(self._resolver(host))
        if not addresses:
            raise UrlFetchError(f"DNS returned no addresses for {host!r}")
        approved = []
        for address in addresses:
            try:
                address = str(ipaddress.ip_address(address))
            except ValueError as error:
                raise UrlPolicyError("resolver returned a non-IP address") from error
            if not self._policy.permits(scheme, address):
                raise UrlPolicyError(
                    f"host {host!r} resolves to a disallowed address {address}"
                )
            approved.append(address)
        return tuple(approved)

    def _read_capped(self, response: httpx.Response, url: str) -> bytes:
        limit = self._policy.max_bytes
        chunks: list[bytes] = []
        total = 0
        for chunk in response.iter_bytes(_CHUNK):
            total += len(chunk)
            if total > limit:
                raise UrlFetchError(
                    f"download exceeds max_bytes {limit} for {url}"
                )
            chunks.append(chunk)
        return b"".join(chunks)


__all__ = [
    "DEFAULT_MAX_REDIRECTS",
    "DocumentFetcher",
    "FetchResult",
    "UrlFetchError",
    "UrlPolicyError",
]
