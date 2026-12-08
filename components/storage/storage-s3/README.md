# atlas-richie-storage-s3

S3-compatible `ObjectStorageEngine` adapter: AWS S3, MinIO, RustFS and peers.
Depends on `boto3` and `storage-core`.

## Usage

```python
from atlas_richie.storage_s3 import S3StorageEngine

# AWS S3
engine = S3StorageEngine(region_name="ap-northeast-1")

# MinIO / RustFS: explicit endpoint + path-style addressing
engine = S3StorageEngine(
    endpoint_url="http://127.0.0.1:9000",
    aws_access_key_id="minioadmin",
    aws_secret_access_key="minioadmin",
    force_path_style=True,
)

engine.put_object("bucket", "a.txt", b"hello", content_type="text/plain")
result = engine.get_object("bucket", "a.txt")
policy = engine.presign_upload("bucket", "upload.bin", expires_seconds=600)
```

Credentials may be omitted to use the standard boto3 provider chain.

## Behaviour

- SigV4 presigning is delegated to boto3; no signing logic is reimplemented.
- `delete_object` reports whether the object existed beforehand (S3 delete is
  idempotent, so a HEAD precedes it).
- Provider error codes are translated: `NoSuchKey`/`404` → `ObjectNotFoundError`,
  `NoSuchBucket` → `BucketNotFoundError`, anything else → `StorageError`.
- `list_objects` exposes continuation tokens for pagination.
- Presign failures return a policy with `success=False` and `error_message`,
  matching the Java contract, rather than raising.

## Tests

Core contract tests run offline against an in-memory engine. Adapter tests run
against a **real S3-compatible endpoint** and skip cleanly when none is reachable;
point `ATLAS_RICHIE_STORAGE_S3_URL` / `_ACCESS_KEY` / `_SECRET_KEY` at yours.
Presigned URLs are exercised end-to-end with an actual HTTP PUT and GET, not just
asserted to be non-empty strings.

### 腾讯云 COS

通过 `atlas_richie.storage_s3.cos.cos_storage_engine(region, secret_id=..., secret_key=...)`
创建引擎。使用临时凭证时同时传入 `security_token`。桶名包含 APPID，写作
`example-1234567890`。客户端使用 HTTPS、虚拟主机寻址和 SigV4。

真实验收使用已有开发桶。设置 `ATLAS_COS_TEST_BUCKET`、`ATLAS_COS_REGION`、
`ATLAS_COS_SECRET_ID`、`ATLAS_COS_SECRET_KEY` 后运行本包的 `tests/test_cos.py`。
测试检查桶的版本控制状态，只操作本次生成的 `atlas-richie-it/<uuid>/` 对象。

### 金山云 KS3

通过 `atlas_richie.storage_s3.cloud.cloud_storage_engine("ks3", region, ...)` 创建引擎。
`region` 用金山云的大写 Region ID（`BEIJING` / `SHANGHAI` / `GUANGZHOU` / `QINGHAI` /
`QINGYANG` / `NINGXIA` / `SINGAPORE` / `JR_BEIJING` / `JR_SHANGHAI`），`ks3_host` 可省略，
缺省取该 region 的官方外网域名；显式传入时必须是该 region 的官方外网或内网域名（旧
`ksyun.com` 域名同样可用），与 `region` 不匹配会直接报错——官方文档说明 endpoint 与 bucket
所在 region 不一致会返回 307 跳转。`ks3_endpoint(region, internal=True)` 取内网域名。

签名与寻址按官方文档：KS3 同时支持 KS3 V4 与 AWS V4，本适配器用 boto3 的 `s3v4`
（`AWS4-HMAC-SHA256` / 服务名 `s3` / `aws4_request`），并使用虚拟主机寻址
（`BucketName.Endpoint`）。

官方「AWS S3协议兼容」表标记为不支持、因此本适配器不使用的接口：`GET Bucket versioning`、
`Delete Multiple Objects`、Bucket tagging、Bucket requestPayment、`OPTIONS Object`、
`GET Object torrent`。对象删除走单对象 `DELETE Object`，列举走 V1 `ListObjects`。共享生命周期
夹具在版本控制查询返回「不支持」时按未开启版本控制处理。

实现依据：Endpoint 与 Region 的对应关系（https://docs.ksyun.com/documents/6761）、请求签名 V4
（https://docs.ksyun.com/documents/6890）、AWS S3 协议兼容（https://docs.ksyun.com/documents/959）。
离线用例见 `tests/test_ks3_profile.py`。KS3 需企业认证，本仓未做真实桶验证，完成标准为代码完成。

### S3 直传约束

使用 `issue_direct_upload_policy(bucket, DirectUploadRequest(...))` 约束直传的
`content_length`、`content_type` 和 Base64 编码的 `checksum_crc32` 或
`checksum_sha256`。上传方随 PUT 提交策略返回的签名头。可用的校验算法取决于后端；
RustFS 集成测试覆盖 SHA256 校验及错误载荷拒绝。需要回读摘要时使用
`stat_object(bucket, key, include_checksums=True)`。服务端提供的字段出现在
`ObjectStat.checksums` 和 `storage_class`，缺失字段分别返回空字典和 None。

### Cloud endpoints

Use `atlas_richie.storage_s3.cloud.cloud_storage_engine` with `oss`, `obs`,
`tos` or `ks3`, a signing region, the provider's key pair and optionally
a session token. For KS3 pass the vendor's uppercase Region ID; `ks3_host`
is optional and defaults to that region's documented endpoint.
Signed requests use virtual-host addressing. The OSS boto3 profile selects
SigV2 per Alibaba's SDK guide. The other profiles use SigV4. Upload grants
requiring binding to content length, MIME or a checksum return a fallback.

For remote acceptance, set `ATLAS_<PROVIDER>_TEST_BUCKET`, `REGION`, `KEY_ID`
and `SECRET_KEY` under the same prefix (`HOST` is optional for KS3 and
defaults to the documented endpoint). The test checks bucket versioning before
writing and removes all versions it creates; backends that do not implement
`GET Bucket versioning` — KS3 among them — are treated as unversioned.
Use a dedicated test prefix via `ATLAS_<PROVIDER>_TEST_PREFIX` when the service
account has prefix-scoped access. The lifecycle case uses an existing bucket.

| Profile | Region / endpoint example | Object lifecycle and signed PUT/GET |
|---|---|---|
| OSS | `cn-hangzhou` | Passed against a temporary private bucket |
| OBS | `cn-north-4` | Passed against an existing bucket |
| TOS | `cn-shanghai` | Live bucket lifecycle verified 2026-12-03 (S3 endpoint `tos-s3-cn-shanghai.volces.com`) |
| KS3 | `BEIJING`, `ks3-cn-beijing.ksyuncs.com` | Code complete per vendor docs (2026-12-08); no live bucket run — KS3 requires enterprise verification |
| COS | 桶名含 APPID（`example-1234567890`），配置见上方「腾讯云 COS」章节 | Passed against an existing bucket (2026-12-02) |
