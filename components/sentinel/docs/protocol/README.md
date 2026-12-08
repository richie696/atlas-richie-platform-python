# Sentinel 协议与 Console API 索引

本目录保留早期已冻结的协议、Console HTTP API 机器合同，以及后续设计决策。
`protocols/` 是现有独立运行时协议的另一个历史目录；通过下表找到对应权威文件，
新增索引不移动协议、不改变 wire，也不把提案视为已冻结实现。

| 边界 | 规范与决策 | 生产合同或验证入口 |
| --- | --- | --- |
| 浏览器 → Console | [Console API 契约](../contract/Console-API-契约.md)、[当前 OpenAPI](console-api.openapi.json) | React feature DTO 生成；`npm run contract:check` 与 Console HTTP 运行时测试 |
| Agent Reporting Envelope V1 | [Envelope](reporting-protocol-01-envelope-v1.md)、[Transport](reporting-protocol-02-transport-v1.md)、[冻结记录](reporting-protocol-03-freeze-record-v1.md) | `foundation/contracts/.../reporting/v1/` |
| Metrics Reporting V2 | [已接受的冻结 ADR](ADR-SEN-020-metrics-v2-freeze.md)；[早期提案](reporting-protocol-04-metrics-v2-proposal.md)仅供设计溯源 | [生产错误码](../../../../foundation/contracts/src/atlas_richie/contracts/reporting/v2/error_codes.py)、[跨语言夹具验证](../../../../foundation/contracts/tools/test_metrics_v2_conformance.sh) |
| Cluster Token V1 | [英文协议](cluster-token-protocol-v1.md)、[中文协议](集群令牌协议-v1.md) | `foundation/contracts/.../cluster/v1/` |
| 规则目录与运行时 profile | [规则目录读取](RULE_CATALOG_READ_V1.md)、[Flow profile](SENTINEL-FLOW-RUNTIME-PROFILE-V1.md) | Console 只读配置中心；Runtime profile 决定支持的规则语义 |
| 规则发布与运行时事实 | [独立运行时协议索引](../protocols/README.md) | Managed Publication、加载观察、发布回执和故障事件分别版本化 |

Agent Reporting Envelope 与 Managed Rule Publication Envelope 是两种不同的封装。
前者属于上报链路；后者沿 Console → Nacos/Consul → Runtime 传递规则和发布身份。
浏览器只调用 Console API，不直接连接配置中心。Managed envelope 的生产读路径要求
`binding_id`、`rule_kind`、`profile_id` 均与目标 binding 一致，否则拒绝快照。

## OpenAPI 归档与兼容门禁

现有归档版本：0.8.0、0.9.0、0.10.0、0.11.0、0.12.0、0.13.0、0.14.0、0.15.0、0.16.0、0.17.0、0.18.0。
0.19.0 的当前文件是 `console-api.openapi.json`，由源码生成。

2026-12-01 从本地 Git 对象库恢复了三个冻结版本。下表记录原目录树及其中
`console-api.openapi.json` 的 blob ID。使用 `git hash-object <归档文件>` 可核对原始字节。

| 版本 | 原目录树 | 文件 blob |
| --- | --- | --- |
| 0.9.0 | `d8149ea63a8a5de14c30a01062d51f336cc21419` | `df92edd96ca2306b49164f9bac88fe044bfc0052` |
| 0.15.0 | `77a5bf55b42ee5ee3219dd6587b16bd06964c5b3` | `ca23f23882c009f763baa519db41fb725bd55f25` |
| 0.16.0 | `5ab3e538ea255cdd96a4b1b4f2a4bdeb4f6215e5` | `548e9b53bfee848d46e39b0f189ebd2b0d717741` |

`test_historical_contract_compatibility.py` 按本目录声明的归档清单逐个检查，而不是扫描
"当前碰巧存在"的文件：清单里的归档在磁盘缺失、或磁盘多出未声明的快照，门禁都立即失败，
不会因为可检查的文件变少而静默降低兼容保证。旧字段、响应状态、请求变体、参数、枚举项、
语义规则和约束必须保留；缺失时立即失败。已批准的例外由 operation ID + 精确 schema 路径 +
精确值白名单限定：§23 的新口令边界和账号生命周期、已存在的审计动作扩展，以及 §22 的
`source_in_use`。不能把所有新增内容一律投影掉。

恢复的版本还保留了两处可核验的文档演进：0.10.0 为两个规则观察读取补充匿名 401 样例，0.17.0 为历史加载观察补充同类样例，并明确关联命令的幂等键分别取自 header 和 body。兼容门禁逐字段检查这些具体差异。
