# atlas-richie-tenant-adapter-asgi

ASGI 租户身份中间件，对位 Java `TenantIdentityFilter`。纯 scope/receive/send，
不依赖任何 Web 框架。只依赖 `tenant-core`（零第三方依赖）。

流程：解析（`TenantIdentityResolver`）→ 拒绝（带错误码）或绑定
（`TenantContext.bind`，请求结束自动恢复）→ 放行。

```python
from atlas_richie.tenant_core import TenantIdentityResolver
from atlas_richie.tenant_adapter_asgi import TenantASGIMiddleware

resolver = TenantIdentityResolver(provider, jwt_resolver=verify_jwt)
app = TenantASGIMiddleware(app, resolver)
```

非 HTTP scope（lifespan/websocket）直接透传。拒绝响应为
`{"error": code, "message": ...}`，状态码可配（默认 401）。

### 网关入口

在网关组合层使用 `atlas_richie.tenant_adapter_asgi.gateway.TenantGateway`。
`verify(token)` 由应用对接令牌签发方，完成签名与有效性验证后返回
`VerifiedAccessToken`，无效令牌返回 None。时刻均为 UTC epoch 秒。
网关删除入站租户身份头，并从已验证的主体重新写入 `x-rd-request-tenantid`。
下游可独立验签，也可提供 `sign_assertion(tenant_id, expires_at)` 签发内部断言。

租户过期时调用异步 `notify_expired(tenant_id)`；通知成功后调用 `revoke(token)`。
两者任一失败，请求都返回 401。非租户账号只转发清理后的头。
