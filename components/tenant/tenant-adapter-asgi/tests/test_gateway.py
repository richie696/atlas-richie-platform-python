import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from atlas_richie.tenant_adapter_asgi.gateway import TenantGateway, VerifiedAccessToken


def run(claims, *, extra=(), notify=True, revoke_error=None):
    app = AsyncMock()
    send = AsyncMock()
    revoker = AsyncMock(side_effect=revoke_error)
    notifier = AsyncMock(return_value=notify)
    signer = Mock(return_value="assertion")
    gateway = TenantGateway(app, verify=AsyncMock(return_value=claims), revoke=revoker,
                            notify_expired=notifier, sign_assertion=signer, clock=lambda: 100)
    original = [(b"x-rd-request-apitoken", b"test"), (b"X-Tenant-ID", b"old"),
                (b"x-tenant-assertion", b"old"), (b"x-rd-request-tenantid", b"old"), *extra]
    asyncio.run(gateway({"type": "http", "headers": original}, AsyncMock(), send))
    assert original[1] == (b"X-Tenant-ID", b"old")
    return app, send, notifier, revoker, signer


def test_authoritative_identity_and_assertion_expiry():
    app, _, _, _, signer = run(VerifiedAccessToken(200, 7, 110))
    assert dict(app.await_args.args[0]["headers"]) == {
        b"x-rd-request-apitoken": b"test", b"x-rd-request-tenantid": b"7",
        b"x-tenant-assertion": b"assertion",
    }
    signer.assert_called_once_with(7, 110)


def test_non_tenant_removes_identity():
    app, _, _, _, signer = run(VerifiedAccessToken(200))
    assert app.await_args.args[0]["headers"] == [(b"x-rd-request-apitoken", b"test")]
    signer.assert_not_called()


@pytest.mark.parametrize("claims", [None, VerifiedAccessToken(99)])
def test_invalid_access_token(claims):
    app, send, *_ = run(claims)
    app.assert_not_awaited()
    assert send.await_args_list[0].args[0]["status"] == 401


def test_duplicate_token_denied():
    app, send, *_ = run(VerifiedAccessToken(200), extra=[(b"x-rd-request-apitoken", b"other")])
    app.assert_not_awaited()
    assert send.await_args_list[0].args[0]["status"] == 401


@pytest.mark.parametrize("notify", [True, False])
def test_tenant_expiry_denied_even_when_hooks_fail(notify):
    app, send, notifier, revoker, _ = run(VerifiedAccessToken(200, 7, 100), notify=notify,
                                           revoke_error=RuntimeError())
    app.assert_not_awaited()
    notifier.assert_awaited_once_with(7)
    assert revoker.await_count == int(notify)
    assert send.await_args_list[0].args[0]["status"] == 401
