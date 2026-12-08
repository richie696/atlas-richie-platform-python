# 未完成工作清单

> 更新于 2026-12-03。平台现有 100 个登记包，其中 98 个是 uv workspace 成员。各项保留验收结果和剩余范围。
> 优先级：P0 需你决策（阻塞）· P1 高价值缺口 · P2 剩余 provider · P3 未移植组件 · P4 技术债。
> 规模：S（<半天）· M（1–2 天）· L（>2 天，建议单独立项）。
> 原则：纯算法/契约 core 零第三方依赖；驱动隔离在适配器包；非必要不耦合，必要时桥接。

---

## P0 · 需要你决策（阻塞项）

> 四项均已结项（见下）。P0 不再阻塞后续推进。

- [x] **Redis 密码轮换** —— 用户裁决：**不轮换**（2026-11-18；本机 dev 测试口令，无需轮换）。
  保留已完成的部分：Java 平台仓 `e2ecef2f`、AS 仓 `19cebcc9` 已把口令改为
  `REDIS_PASSWORD` 环境变量取值（`${REDIS_PASSWORD:}`），三仓均无硬编码残留，
  本机 `docker-scripts/redis/redis-local/.env`（0600）为唯一真源。
  **已知并接受的风险**：旧口令仍在私有远端历史中，且实例绑定 `0.0.0.0:16379`
  对局域网可达。若该实例日后要暴露到非本机网络、或私有仓库要转公开，需重新评估。
  **遗留缺口**：注入只做了仓库侧，`~/.zshrc` 未接线 `REDIS_PASSWORD`，
  本机跑 Java/AS 依赖 IDE 运行配置提供该变量（配置默认值为空，缺失会 AUTH 失败）。
- [x] **console 13 个 store 归属** —— 用户裁决：**保持独立，不接入**（2026-11-18）。
  console 是刻意独立的应用（自带 59969 行 src、86 个 persistence 文件），按
  `ARCHITECTURE.md` 的分层（"applications own lifecycle, dependency assembly"），
  持久化生命周期归应用自己管；接进 platform 组件层会把 console 绑进组件发布节奏，
  方向是反的。
  代价已知并接受：13 处 `async_sessionmaker(engine, expire_on_commit=False)` 样板继续
  分散（`expire_on_commit=False` 这类语义散落 13 处）。
  保留的可选动作：若 console 出现"写业务表 + 同事务写事件"的场景，可**复制 outbox 的
  写法**（复制模式不产生依赖）。
- [x] **`sentinel-source-redis` 139M 未跟踪目录处置**（S）—— 用户裁决：**删除**（2026-11-18）。
  已删。核查依据：该包在 M6.2 即被取消（`components/sentinel/docs/guide/使用手册.md`
  记「sentinel-source-redis 已删除 (M6.2 取消, 不在 1.0)」），本仓 pyproject /
  versions.toml / uv.lock 均未登记，全仓无代码引用；目录内只剩一个 139M 的 `.venv`
  与一个孤立的 `.pyc`，无任何源码。删除后 `uv sync --frozen` 与三项门禁均正常，
  sentinel 各包测试无连带影响。
- [x] **Java `LocalComposeDefaults.MYSQL_PASSWORD` 硬编码**（S，安全）—— 用户裁决：**暂不处理**（2026-11-19）。
  `wjy123456` 明文在 Java main 代码。同类凭证问题，不在 Python 仓范围，本轮不动 Java 仓代码。
  **决策已结，残余风险仍在**：该口令随 Java 仓源码分发。触发重评的条件——Java 仓
  转为公开、或该口令在非 dev 环境被复用。届时改为环境变量注入 + 随附 `.env.example`。

---

## P1 · 高价值缺口（审计发现，可移植）

### vector（RAG 链已通，缺这些更完整）
- [x] **投影版本 / manifest 与 bulk 批量入库**（M）
  投影状态机、版本→vectorId manifest、延迟清理 outbox 落在
  `atlas-richie-vector-persistence-sqlalchemy`；bulk 管线以可观测事件流驱动写入。
- [x] **topology runtime / bootstrap / registry**（2026-12-01）
  `VectorTopologyRuntime` 支持按名路由、启动期共享连接、必需 Store 失败回收和可选 Store 降级。
  真实 pgvector 验证两个命名 Store 的表、写入与检索互相隔离。
- [x] **rerank 模型绑定**（2026-12-01）
  独立的 `atlas-richie-vector-rerank-cohere` 接入 `SearchOptions.rerank`。
  本地 HTTP 契约测试覆盖请求、重排、非法索引、限流和重定向。Cohere 云端账号调用待接入方验证。
- [x] **diagnostics**（2026-12-01）
  提供 `VectorHealthReport`、Store 健康快照与错误分类。真实 pgvector 验证目标表可读及目标表缺失时的降级报告。

### statemachine
- [x] **定义加载（YAML/JSON）**（2026-12-01）
  `atlas-richie-statemachine-config` 加载定义并校验状态引用。调用方按名称绑定条件与动作，复用现有引擎注册入口。
  YAML 和 JSON 文件均经过状态流转测试。
- [x] **异步批量 DB 落库**（2026-12-02）。BatchStateWriter 提供有界队列、计时/数量触发和关停 flush。SQLite 验证提交回执丢失后重试，PostgreSQL 三个并行写入方投影 300 个不同序号，历史无重复、最终状态取最新序号。生产吞吐量尚无业务负载基准。
- [x] **registry 完整面 + 执行超时监控**（2026-12-01）
  引擎增加 `remove`、`contains`、`get_names` 和 `clear`，注册表操作保留持久化状态。
  `execution_timeout_ms` 对慢规则求值发出告警，转换及持久化继续按既有语义执行。

### persistence
- [x] **数据安全护栏**（2026-12-02）
  SQLAlchemy 的 `GuardedTable` 要求每次写入提供有数量上限的主键，支持整数版本的原子乐观锁。分页排序键显式映射到列。
  SQLite 和 PostgreSQL 均验证了并发写入只有一个成功、写入冲突回滚和批量边界。护栏作用于显式调用的入口。
- [x] **多组件 changelog 聚合**（2026-12-02）
  `ChangeLogRegistry` 支持按通配符发现版本目录。Alembic 启动预演可列出待执行版本、生成 revision 的离线 SQL。
  两种数据库均验证了独立分支部分升级后的续跑和到达全部 heads 后的空预演。

### cache
- [x] **L1 统计 / read-through / write-through**（M）
  CacheDefinition 丢了 statisticsEnabled/storeByValue/readThrough/writeThrough/
  cache2kRefreshAhead 字段，相应能力缺失。
  → 已补齐：`CacheDefinition` 补 7 个字段 + `LocalCacheProperties` 补对应
  `default_*`；`cache-core` 内建统计（命中/未命中/读写/删除，且"过期淘汰"与
  "容量淘汰"分开计数）、按值存储、read-through（同一 key 的并发未命中合并为
  一次回源）、write-through（先改缓存再调写入器，与 JSR-107 同序）、refresh-ahead
  （后台续命，保留原 TTL 时长滑动过期）。
  逐行核对 Java `LocalCacheAutoConfiguration` 后确认这 5 个字段都被真实消费，
  不是死字段，值得移植。
  loader/writer 改为**注册可调用对象**（Python 无"按类路径字符串反射"惯用法），
  Java 的 `cacheLoaderClassName`/`cacheWriterClassName` 因此无对位字段。
  三处**刻意差异**已写进类文档与 README：`store_by_value` 默认 True、
  `refresh_ahead` 去 `cache2k` 前缀、`refresh_ahead_ratio` 为 Python 自定义。
- [x] **审计 / 软删字段自动填充**（M）
  core 出策略、SQLAlchemy 出列默认值；判定只有一份，adapter 全部回调 core。
- [x] **防雪崩 jitter 接线**（S）
  `get_random_extra_millis` 已实现但零调用；Java 在多处 set TTL 时叠加随机抖动。
  → 已接线：`cache-core` 的 `CacheFunction.get_random_extra_millis()` 成为全平台
  唯一抖动实现，`cache-redis` 三个 manager 各自的本地副本删除（分布顺带回归
  Java 的离散整分钟档：`nextInt(1, 11) * 60_000`）。逐行核对 Java 13 处调用点后，
  补齐 Python 侧缺的 5 处：String / Set / Hash 的 `*_with_lock` 回写路径 + 
  `RedisKeyManager.setExpiredTime`。
  两处**刻意不抖动**（都不是缓存条目）：底层 `ValueOps` op（`set_with_ttl` 等）、
  M5.7 负缓存标记（短抑制窗口，必须准点过期）。
- [x] **perf guard 命令复杂度分级表**（S）
  RedisOperationCatalog/ComplexityTier + String payload 形状规则（拒绝整集合塞 String）。
  → 已补齐：新增 `cache-redis.perf` 子包，1:1 对位 Java `redis/perf`——
  `RedisComplexityTier`（5 档）/ `RedisCommandMeta`（分级 + BIGKEY 探测建议）/
  `RedisOperationCatalog`（26 条预设）/ `RedisStringPayloadInspector`（形状判定）。
  `RedisPerfGuard` 补 `check_operation_tier`（白名单 → 非 O(1) 告警 →
  禁用档拦截，顺序同 Java `executeInternal`）与 `check_string_write_payload`。
  分级预设接到 12 个 manager 的 28 个调用点、形状检查接到 4 个 String 写入点
  （对位 Java 34 处）。此前 Python 侧 `check_complexity` 零调用、8 个 manager
  未注入 perf（registrar 里写明"延后到后续里程碑"）——本轮一并补上，
  catalog 没有死预设。
  两处**刻意差异**：Python 侧把策略判定与计时拆开（判定走
  `check_operation_tier`，计时仍由 `time_op` 承担）；形状检查必须拿
  **序列化前**的原始值——Java 的 `guardStringPayload` 拿到的是 `Object value`，
  Python 若沿用"先 `encode_value` 再检查"会丢掉集合形状，只剩弱启发式。
- [x] **多 Redis 实例前缀路由**（M）
  MultiRedisTemplate 的 prefix→instance 路由。
  → 已补齐：core 出路由契约（``cache_core.routing``：``CacheRouteKey`` 解析 /
  ``CacheRouteRegistry`` 前缀表 / ``CacheRouteError``，零第三方依赖），redis 侧出
  连接与转发（``cache_redis.routing``：``RedisCommandKeySpecTable`` 命令 key 位置表
  130+ 条、``RedisRoutingClient`` 路由 + key 改写、``RedisRoutingPipeline`` 按实例分组、
  ``MultiRedisDistributedCache`` 统一入口）。``RedisCacheProperties.slaves`` 提供配置面
  （对位 Java ``AtlasRedisProperties.slaves``），registrar 按配置装配主实例 + 从实例
  ——16 个 manager **零改动**即享受路由（对位 Java「业务无感」）。
  逐行核对 Java ``MultiRedisTemplate`` + ``RedisBaseAutoConfiguration.createRedisTemplate``
  后确认前缀路由是真实能力（路由表配置期静态装配），值得 1:1 对位。
  四处**刻意差异**：①Java 按第一个 key 选实例后把其余 key 剥前缀一起发过去
  （跨实例 key 会被**静默写错实例**），Python 直接报错；②Java API 面封闭，
  不存在「未知命令」，Python strict 模式下未登记命令**直接拒绝执行**（否则 key
  被静默写进主实例）；③路由表拆成「前缀→实例名」（core）与「实例名→连接」
  （redis）两半，可运行时增删（Java 只能配置期装配）；④派生 key（锁 / meta /
  负缓存标记）经 ``decorate_key()`` 继承路由前缀，保证与原 key 同实例。
  PUBLISH / 订阅一律走主实例（Java 端同样未覆写 publish）。
  98 条新测试，含一条**静态扫描守卫**：仓内 manager 用到的每条 redis-py 命令
  都必须在命令 key 位置表里登记，否则路由会漏掉它。

### web
- [x] **组合请求上下文 / 过滤决策 SPI**（M）
  WebRequestContext/WebFilterDecision/拦截器链——目前 guard 各自为政，缺统一决策事件。
  → 已补齐：新增 `web_protection.spi` 子包（`WebRequestContext` 契约 /
  `WebFilterDecision` 四字段不可变事件 / `WebInterceptor` + `WebInterceptorChain` /
  `DefaultWebInterceptorChain` / `MutableWebRequestContext` / attribute 常量），目录
  结构 1:1 对位 Java `web.core.spi` + `spi/support`；新增 `web_protection.interceptors`
  把 9 个 guard 包成拦截器（对位 Java `protection` 包），ASGI 中间件改**链驱动**
  （装配 ctx → 驱动链 → 短路按 ctx 的 status/headers/body 写回 → 否则调 app）。
  短路语义 1:1：标记 `mark_short_circuit` 且**不**调 `chain.proceed(ctx)`，异常由
  适配层兜底 5xx；「先触发者为准」由链短路天然保证。决策事件**双写**：ctx attribute
  （统一为 `platform.web.filter-decision`）+ 可选 `WebDecisionSink`（Java 走 HookBus，
  属本段「hook bus」那一项）。跨拦截器标志沿用 Java 的 attribute 自查模式，长连接
  旁路从「提前 return」改为「打标志 + 后续拦截器自查跳过」，`platform.web.*` 取值
  与 Java 逐字一致。
  五处**刻意差异**：①决策 attribute 统一（Java 每个拦截器各自一个名字，BACKLOG
  要的正是「统一决策事件」）；②限流 reason 保留 guard 细分粒度（Java 固定
  `rate_limit.exceeded`）；③网关身份可配置（Java 硬编码不可关，默认头名一致）；
  ④熔断拦截器未移植（状态机不属于请求级 guard）；⑤登录结果学习仍在适配层
  （Java 靠 `RequestLifecycleHookInterceptor`）。ASGI 拒绝字节与改造前逐字节一致；
  另修「header 单字符串值被按字符拆开」的静默坑。97 条新测试，web 套件 204 → 301。
- [x] **trace 归一化**（S）
  TraceIdParser：traceparent / X-Request-Id 归一。
  → 已补齐：新增 `web_protection.tracing` 模块，1:1 对位 Java `web.core.tracing`——
  `TraceIdParser`（纯算法：`traceparent` → `X-Request-Id` → 自生成 UUID v4，
  一律归一成 32 位 hex）与 `TraceIdInterceptor`（写 `ctx.trace_id` + 响应头
  `X-Trace-Id`，`ORDER=50` 排链首，对位 Java `OtelTracingInterceptor`）。
  ASGI 中间件默认装配该拦截器（`enable_trace_id=False` 可关），且响应头在
  **正常与短路两条路径**都写回 —— Java 侧只在短路路径写 ctx 响应头、正常路径
  靠容器层 `TraceIdInjectValve` 注入，而 Python 的 ASGI 中间件就是容器层。
  四处**刻意差异**：①类名取 `TraceIdInterceptor`（Java 那个 `Otel...` 前缀名
  不副实，本移植无 OTel 依赖）；②Java README 写的 `tracing.prefer-w3c` 开关在
  Java **源码里并不存在**，本移植对位源码；③`String.trim()`/`isBlank()` 换成
  ASCII 空白裁剪；④同名响应头以平台为准，线上 `X-Trace-Id` 恒等于
  `ctx.trace_id`。另注 Java 的 web trace 拦截器是**旧路径**（有 observability
  starter 时不装配），Python 仓尚无 observability 组件，该互斥规则届时沿用。
  46 条新测试，web 套件 301 → 347。
- [x] **降级策略 / 看门狗 / hook bus / 热更新注册表**（M）
  degrade/watchdog/hook/reload 四组 SPI，纯算法。
  → 已补齐：新增 `web_protection.degrade` / `.hang` / `.hook` / `.reload`
  四个子包，四组**框架无关** SPI，逐类对位 Java `web.core.degrade` / `.hang` /
  `.hook` / `.reload`。
  **degrade**：`Trigger`（EXCEPTION / HIGH_LATENCY / CUSTOM）/ `DegradeStrategy` /
  `DegradeResult`（状态码必须在 100–599，body 与策略名非空）/ `DegradeStrategyRegistry`
  + 默认实现（按 order 升序、同名按 name）/ `DegradeConfig`（`DegradeProperties`
  的纯 dataclass 版）/ `DegradeEvaluator`（识别触发 → 选策略 → 生成响应）；
  **hang**：`HangEvent`（栈帧上限 50）/ `WatchdogScheduler`（3 守护工作线程 +
  1 守护定时线程，`WatchHandle` 可取消，`shutdown()` 幂等）/
  `HangDetectionInterceptor`（三档 warn / dump / kill_switch，每档每次请求只触发
  一次）；**hook**：`HookEvent` 标记基类 + `RequestCompletedEvent` + `HookBus` /
  `DefaultHookBus`（同步发布、异常隔离、按**精确类型**分发）；**reload**：
  `Reloadable` + `ReloadEvent` + `HotReloadRegistry` / 默认实现（reload 时
  `current_state()` → `accept(state)`，带 bus 时发布 `ReloadEvent`）。
  ASGI 适配层新增三个可选接线：`hook_bus`（请求结束时派发
  `RequestCompletedEvent`，对位 Java `InterceptingFilter` 的 finally 块）、
  `degrade_evaluator`（在下游调用前后求值）、`extra_interceptors`（自建拦截器
  拼进平台链尾，`HangDetectionInterceptor` 的天然位置）。
  七处**刻意差异**：①**降级落点** —— Java 的 `DegradeInterceptor` 是链元素
  （链尾就是业务执行），Python 的链在 app **之前**跑完、链内拦截器看不到业务
  结果，故拆成框架无关的 `DegradeEvaluator` 由适配层在「包住 app 调用的位置」
  驱动；代价是判定期间下游响应被**缓冲**，响应不再流式（SSE / 长轮询不要纳入
  降级范围）；②**降级 body** 形状与 Java 的 `ApiResult.error(code,msg).toJson()`
  一致，但不依赖 `ApiResult` 契约类；③**Bean 反射兜底**（`fallbackBean` /
  `fallbackMethod`）未移植 —— Python 没有「按 bean 名反射」的惯例，改为注册一个
  `DegradeStrategy`；④**全局兜底**在 Java 源码里走不到（没有路由命中时判定器
  提前返回，是死代码），本移植加 `require_route_match=False` 开关让它可用，
  **默认值仍与 Java 一致**；⑤**看门狗 kill 档**的 `Thread.interrupt()` 无对位
  —— CPython 没有安全的线程中断手段，改为可选 `kill_interrupter` 回调（默认关，
  只记录不中断）；⑥**看门狗栈捕获**修正了 Java 差一个线程的问题（Java 拿到的是
  看门狗自己的栈）；⑦**事件总线**默认不创建（Java 的 `InterceptingFilter` 总是
  建一个），空 bus 每个请求也要查一次字典。另补齐 Ant `**` 零段匹配（Java 的
  `/api/**` 能匹配 `/api`，仓内既有的 `ant_pattern_to_regex` 不行）。
  92 条新测试，web 套件 347 → 439。

### desensitize
- [x] **MDC / 日志记录拦截**（S）
  JSON 消息脱敏已交付（#52）；MDC 上下文字段脱敏（SensitiveMdcTurboFilter 等价）未做。
  → 已补齐：新增包 `atlas-richie-desensitize-logging`，1:1 对位 Java
  `cn.richie696.component.desensitize.logging`（Java 侧是独立于 core 的第三个
  Maven 模块，Python 侧同样是独立包，依赖 desensitize-core、零第三方依赖）。
  落地：`MdcContext`（MDC 上下文）、`LoggingMaskingService` /
  `DefaultLoggingMaskingService`（脱敏 SPI）、`SensitiveMdcFilter` /
  `SensitiveLogArgFilter`（两个拦截点）、`MdcFormatter` + `mdc_of()`。
  Python 侧补齐了 Java 由 Logback 提供的三块地基：MDC（ThreadLocal →
  `contextvars.ContextVar`，asyncio 任务共用线程，ThreadLocal 会串味）、拦截点
  （TurboFilter → 标准库 `logging.Filter`，同样在 `Formatter.format()` 之前）、
  MDC 渲染（`includeMdc` → `MdcFormatter`）。
  六处**刻意差异**：①默认**不改写上下文**（Java 把脱敏值写回 MDC 且不还原，同线程
  后续日志永远是脱敏值），本移植默认只把脱敏快照挂到 `record.mdc`，
  `in_place=True` 可复刻 Java 行为；②脱敏服务**注入**（Java 是静态全局 +
  未初始化抛 `IllegalStateException`，Python 的 core 没有全局运行时）；
  ③`maskMdc` 失败捕获范围更宽（捕获任何异常并回退原值，脱敏不得打断日志链路）；
  ④`toMaskedMessage` 入参从 `ILoggingEvent` 换成 `logging.LogRecord`；
  ⑤无自动装配（Java 有 `LoggingDesensitizeAutoConfiguration`）；
  ⑥`SensitiveLogArgFilter` 是双保险（`SensitiveLogArg.__str__` 本身已脱敏），
  其价值在于让 `record.args` 不再持有敏感对象。
  38 条新测试，desensitize 套件 127 → 165。
- [x] **清理过期 docstring**（S）
  service.py / registry.py 头部声称未移植但实际已存在的功能。
  → 已补齐：清掉 4 处过期声明——`desensitize-core/service.py` 的模块 docstring
  说 `ObjectMaskingService` / `SafeLogSerializer` 未移植（两者都在
  `serializer.py` 且已从包导出）；`desensitize-core/registry.py` 的模块
  docstring 与 `resolve_field_type` docstring 说「注解驱动的字段解析未移植」
  （实际以 dataclass field metadata 形态落在 `support.py` + `serializer.py`，
  registry 只负责 `properties.fields` 显式映射那条路径）；
  `desensitize-core/README.md` 的 Scope 段仍把 logging 适配模块列为未移植
  （本轮已交付 `atlas-richie-desensitize-logging`）。真正仍未移植的只剩
  静态 `DesensitizeUtils` 全局绑定与 log/exception 的正则兜底——文档里保留
  了这条声明。

### document-parser
- [x] **ParserProperties 配置面**（2026-12-02）。路由支持分段上限（默认 16,384 字符）、超时（默认两分钟）、图片事件和启用开关。单文档可覆盖。
- [x] **Read* 流式 API 对齐**（2026-12-02）。DocumentReader 提供惰性事件、监听器、批量读取和聚合结果。已验证非 seekable 输入、提前结束、图片事件与单文件失败后继续。

### storage-core
- [x] **checksum / storage-class 面**（2026-12-02）。本地存储提供 CRC32/SHA256；S3 映射服务端返回的校验值和存储类。RustFS 真机 PUT 验证了预签名 MIME、长度、SHA256 签名、损坏内容拒绝和校验值回读。

### tenant
- [x] **SQL 自动 ORM 拦截**（2026-12-02）。TenantRow 将租户列纳入 ORM 主键，TenantSession 自动给 ORM 查询添加租户条件并校验工作单元写入。SQLite 和 PostgreSQL 均通过同主键跨租户隔离、别名、修改和删除验证。
- [x] **tenant-gateway 模块**（2026-12-02）。ASGI TenantGateway 接收签发方已验证的身份，重建下游租户头并限制断言期限。过期通知、吊销及其故障路径通过 ASGI 测试，签发方实现由部署应用注入。
- [x] **租户开通 / 迁移管理**（2026-12-02）。持久化开通、迁移与分阶段 reconcile。使用真实 PostgreSQL 与 Vault KV 验证 COLUMN → TABLE → SCHEMA → DATABASE，切换前逐行核对目标数据。

### concurrency
- [x] **StructuredConcurrency 形态的 async facade**（2026-12-01）
  `concurrency-core` 提供 `gather_all`、`race`、`with_deadline`、`gather_batched`。真实事件循环用例验证了按序汇总、首个成功、失败与取消后的清理、超时和批次边界。
- [x] **CircuitBreaker 增量**（2026-12-01）
  Sentinel 现有原语已提供按完成时间统计的滑动窗口、`force_open()` 与同步 `execute(task, fallback)`。同步与异步入口共享半开探测配额，定向测试覆盖窗口边界、线程竞争以及强制打开后的迟到结果。

---

## P2 · 剩余 provider（按真实需求逐个接，每个 S–M）

### storage（云端验收已结项）
- [x] MinIO（2026-12-02）。复用 S3StorageEngine 的路径寻址，真实 MinIO RELEASE.2025-09-07T16-13-09Z 通过 17 项对象生命周期和签名测试。
- [x] OSS（阿里云，2026-12-02，杭州临时私有桶完成对象读写、元数据、分页、预签名 PUT/GET，验收后已确认删桶）· [x] cos（腾讯，2026-12-02，真实桶完成读写、元数据、分页、预签名 PUT/GET 与删除）· [x] OBS（华为，2026-12-02，北京四区真实桶完成对象生命周期、分页、预签名与清理验收）· [x] tos（火山，2026-12-03，上海 cn-shanghai 真实桶 peets-rydeen-ai-poc 完成对象读写、元数据、分页、预签名 PUT/GET、删除与前缀清理验收）· [x] ks3（金山，2026-12-08，按官方文档实现完成：region/endpoint 对应表与一致性校验、AWS V4 签名、虚拟主机寻址、离线用例 11 条；因需企业认证不做真实桶验证，完成标准为代码完成）
  KS3 按金山云官方文档实现（Endpoint 与 Region 对应关系、AWS V4 签名、虚拟主机寻址），补齐 endpoint 推导与一致性校验及 11 条离线用例；该服务需企业认证，个人账号无法开通，故不做真实桶验证，完成标准为代码完成。TOS 已于 2026-12-03 在上海地域真实桶通过验收，测试只写入 `atlas-richie-it/<随机 uuid>/`，结束后确认该前缀下无残留对象。
- [x] Azure Blob —— 按用户裁决移除（2026-12-03）：Azure 相关组件全部删除，不再开发与测试。已移除 `atlas-richie-storage-azure`（未跟踪的在途实现）与 `atlas-richie-secret-azure-keyvault`（11 个已跟踪文件），并清掉 workspace 成员、uv sources、`versions.toml` 与平台聚合包登记；此前 Azurite 3.35.0 的验收记录随组件作废；同时移除 secret-core 的 `SecretBackend.AZURE` 枚举值与各包文档中的 Azure 表述。
- [x] FTP · [x] SFTP · [x] SMB（2026-12-02）。真实 FTP、OpenSSH 与 Samba 服务分别通过覆盖写、读取、分页、删除与签名回退验证，SFTP 校验主机密钥，SMB 验证了加密会话。

### vector（剩 3 项后端验收）
- [x] Redis Search · [x] Milvus · [x] Qdrant · [x] Weaviate（2026-12-02）。四个独立服务各自验证写入、更新、删除、分数阈值与权限过滤。同租户可见记录排在错误租户记录之后时，topK=1 仍能返回可见记录。
- [x] Neo4j（5.26 Community，Bolt 实测通过 ACL、分数、候选向量、覆盖写和删除）· [x] MongoDB Atlas（官方 Atlas Local 8.0，真实 mongot 与 $vectorSearch 验收通过；未连接托管集群） · [ ] dashvector · [ ] vikingdb · [ ] tencent-vectordb

> 每个 provider 需：能力声明 + 分数语义 + ACL 下推 + 真实后端集成测试（干净 skip 门禁）。
> DashVector、VikingDB、腾讯 VectorDB 已接入。云端验收要求预先指定可写测试集合。

---

## P3 · 平台组件移植（建议按需求立项，L）

- [ ] **OCR**。Tesseract 已识别双页扫描 PDF，并验证分段及空白页处理。PaddleOCR 通过本机 PP-OCRv4 子进程和官方 PaddleX HTTP 服务两条路径，均从图片识别出 `ATLAS 696`。PaddleOCR-VL 与 MinerU 已通过 [Atlas sidecar](deploy/ocr-sidecars/README.md) 部署真实模型完成识别验收（PaddleOCR-VL 走 CPU 推理；MinerU 走 basic 档，standard 档的 llama.cpp VLM 在本机加载崩溃）。阿里、百度、腾讯、火山四家云 OCR 已通过 9 个鉴权、响应与错误处理用例，仍待云端识别验收。
  跨组件验收使用双页扫描 PDF。经 Tesseract 识别和带页码分段后，llama.cpp 生成 64 维向量；Qdrant 中存在另一租户的同文记录时，按租户检索仍命中原件第 2 页。
- [x] **messaging-core**。Python 与 Java Jackson 双向往返、Redis 跨客户端认领通过。Apache Pulsar 4.0.7 实测延迟投递、业务失败负确认、同 ID 重投、完成后去重与 ACK。
- [x] **i18n**。请求级语言隔离、回退、消息参数、嵌套注入以及两个独立客户端访问真实 Redis 字典均已验收。
- [x] **logging**。同步与异步操作审计、ASGI、脱敏、JSON 与 SQLite 已验证。批量持久化覆盖容量限制、并发 flush、关闭、事务回滚以及提交回执丢失后的安全重放。
- [x] **observability**。W3C 传播、ASGI 和日志关联、无采样 HTTP 5xx 计数通过。使用 OTLP/HTTP 向独立 Collector 0.166.0 实际发送 trace 与指标，并在接收端匹配 trace ID、操作次数和耗时。
- [x] **mongodb**。真实 MongoDB 7 副本集验证了租户隔离、审计、事务提交和回滚、批量更新、分页、删除、TTL 与对象缓存；另验证 Sentinel 熔断时零写入、慢查询告警、错误 span 与计数。Python 通过仓储配置传入策略。
- [x] **nats**。真实 JetStream 验证 durable 恢复、W3C 跨连接传播、消费端租约、ACK 丢失与 Redis 竞争。实测配置漂移拒绝和服务端 MAX_DELIVERIES 事件持久化：死信目标暂不可用时保留 advisory，恢复后读取原消息并投递。
- [x] **mqtt**。EMQX 5.8.8 验证了 MQTT 3.1.1/5 的 QoS、遗嘱、断线重订阅及过期 ACK 拒绝。真实服务验证了应用心跳、PUBACK 延迟和失败率、Redis 跨客户端过滤，以及持久会话恢复和 v5 消息属性。
- [x] **grpc**。已验证四种 RPC、请求身份、服务端指标、限流、优雅退出和双节点发现轮转；长连接池复用、摘除后排空、流式完成回调与客户端/服务端父子 span 均已通过真实 RPC。
- [ ] **ai**。真实 llama.cpp 已验证文本对话、SSE 和批量嵌入。回环 HTTP/WebSocket 测试覆盖租户和账户密钥隔离、429 冷却、图像和音频调用、DashScope 与智谱语音会话，以及 DashScope 短期令牌交换。腾讯 TC3 签名与 Java 测试向量一致。厂商多模态、语音及短期令牌的云端验收仍待完成；实测入口已就绪（`components/ai/tests/test_vendor_live.py`，按 `ATLAS_AI_LIVE_CAPABILITY` 逐项选择对话与流式、图像生成、语音合成、音频转写、实时语音会话与 DashScope 临时令牌）。其中对话与流式已于 2026-12-08 在火山方舟（`https://ark.cn-beijing.volces.com/api/v3`，模型 `doubao-seed-2-0-lite-260428`）通过真实调用验收：同步返回文本，SSE 以 `[DONE]` 收尾；其余能力本机无对应厂商凭据，尚未验收。
  对话支持按模型熔断与按请求选择工具。测试验证了半开恢复、取消流、执行回调前校验整批参数，以及回调启动后限制回退，避免重复执行带副作用的操作。
- [x] **microservice**。真实同步与异步 HTTP 客户端验证入站请求 ID 透传、可信目标白名单、显式 ID 优先以及请求上下文隔离。
- [x] **dao / liquibase 编排**（2026-12-02）：本项剩余的多组件聚合已随 P1 persistence 交付。

---

## P4 · 技术债 / 已知限制

- [x] **cache keyspace 通知稳定性**（2026-12-02）。等待 Redis PSUBSCRIBE 确认，回调按完整物理键判定。真实 Redis 上六个进程并行、十二轮共 61 次用例通过，覆盖过期、删除、重复订阅清理、监听器抛错后继续消费。
- [x] **StreamMQ Java 线格式**（2026-12-02）。可选 Java 生产模式，消费者自动识别两种格式。Jackson DTO 与 Python 通过真实 Redis 双向验证 StateSyncMessage 的 syncKey，Redis 套件 49 项通过。
- [x] **StreamMQ metrics / health / admin / tracing**（2026-12-02）。可读发布计数与耗时、Redis 健康和消费组 lag/pending。真实 Redis 与 OpenTelemetry SDK 验证了生产和消费 span 的父子关系，Redis 套件 50 项通过。
- [x] **document-fetcher 逐跳 DNS 与连接目标绑定**（2026-12-01）
  每一跳先校验全部解析地址，传输层只向通过校验的 IP 直连，保留原域名的 HTTP Host、TLS SNI 与证书校验。
  回归用例覆盖真实 HTTP 重定向、环境代理隔离，以及同一 IP 上跨域重定向的 TLS 证书拒绝。
- [x] **desensitize CUSTOM/customStrategy 死字段**（S）
  2026-11-21 结项：逐行核对 Java 源码后确认**不是死字段**——Java 的
  `MaskRule.customStrategy` 同样只承载参数（Java 自己的查找链也标注 planned in V2），
  两侧都是**按类型索引派发**：注册一个 `supports(MaskType.CUSTOM)` 为真的
  `MaskingStrategy`，它就接管所有 CUSTOM 规则，并在 `mask(raw, rule)` 里读到
  `rule.custom_strategy`。此前真正缺的是 Python 侧既没写也没测这个扩展点。已补：
  `MaskRule` 字段语义说明、一条证明扩展策略接管 CUSTOM 的用例、中英 README 的扩展
  配方（示例代码实跑验证）。**未**按 Java V2 的计划去实现「按名字查找」——那是 Java
  侧尚未落地的能力，不做超前实现。
- [x] **若干过期 docstring**（S）
  2026-11-21 结项：`ExpiryPolicy` 枚举的模块文档仍在描述 JSR-107 之前的近似实现
  （「CREATED / MODIFIED / TOUCHED 退化为 ACCESSED 语义」），`ACCESSED` 成员注释也写着
  「read or write 刷新」；而 `LocalCacheManager` 早已按 JSR-107 全量实现（写操作在
  CREATED / ACCESSED 下保留原期限，只有读刷新）。两处已改为实际语义。
  `statemachine-redis` README 的「Relational persistence would need a platform
  persistence component, which does not exist yet」同样过期——平台已有
  `atlas-richie-persistence-core` 与 `atlas-richie-persistence-sqlalchemy`，真正的阻塞
  已变成「该包尚未接入」（状态仍只在 Redis）。另修正根 `conftest.py` 的 Usage 段落：
  它原本教用户在仓库根跑 `pytest -m unit`，而那正是会炸的调用。
- [x] **console 的 read_json_object 靠 json 递归深度上限拒绝超深嵌套（3.14 阈值上移）**（S）
  2026-11-21 结项：选了「加显式深度上限」这条（比版本感知更稳，行为不随解释器漂移）。
  `read_json_object` 现在在解析前先按字节扫描嵌套深度，超过 `_MAX_JSON_DEPTH = 64` 直接
  拒绝——不再依赖 `json` 的递归天花板，字符串里的花括号与转义引号不计入深度。原来的
  12000 层用例保留，另加两条版本无关用例（64 层放行、65 层拒绝）。
- [x] **console 套件在 CI 上曾连续红 6 轮，且失败详情不可见**（S）
  2026-11-21 结项：自 run 44703731871 起 console 步骤转绿，此后连续三轮全绿
  （44703731871 → 44705579982 → 44861696357）；#78（`ccaf7993`）总时长 22m33s，
  `sentinel-contracts` 5m20s、verify 3.12/3.13/3.14/3.15 全绿——**这是该 job 自
  2026-11-17 引入以来的首次成功**，此后未再变红。
  根因没有在日志里被直接读到，但三层候选根因已逐层剥离（console 锁过期 → anycorn
  守卫位置 → `/private/tmp` 硬编码），且失败诊断通道已就位：console 步骤现在把 pytest
  的 `FAILED`/`ERROR` 清单用 `::error::` 写进 annotation，匿名可读。结项口径是
  **不再作为开放技术债**，转为例行观察——若该步骤再红，annotation 会直接给出失败
  用例名，据此判定是环境性 flake 还是真实回归，不必再回到「日志不可见」的死路。
  观察通道（匿名）：REST API 配额 60 次/小时、job 日志需登录，但
  `commit/<sha>/checks` 与 `actions/runs/<run_id>/job/<job_id>` 两个 HTML 页面在
  匿名下可读，其 `check-step` 标签直接给出每一步的结论与起止时间——3.15 卡在哪一步
  就是这么定位的。
  顺带记一条 CI 耗时事实（免得下次误判成回归）：3.15 是预发布探针，没有预编译 wheel，
  `prepare_wheelhouse.py` 要现场从源码构建 72 个包，单步 17m03s，整个 job 22m30s；
  3.12/3.13/3.14 只需 5–6 分钟。
- [x] **仓库根不支持一次性 pytest 收集（196 个收集错误）**（S）
  2026-11-21 结项（取「根目录加收集守卫」这条）：根 `conftest.py` 现在拒绝整仓收集，
  仓库根运行从 exit 2 + 196 个看不懂的收集错误，变成 exit 4 + 一条指明逐包命令的提示。
  守卫只在「收集目标就是仓库根」时触发，逐包运行不受影响——`pytest components/cache`
  这类 rootdir 落在仓库根的调用照常工作，根 conftest 的 marker 注册仍是它的生效配置。
  结构原因仍在（console 是独立工程、未装进 workspace；各包测试目录同名，prepend 导入
  模式会撞名），所以「一次跑完整仓」依旧不可行——变的只是失败方式。
  2026-11-20 更正：此前记为「sentinel-contracts 的全仓 pytest 恒失败」有误。CI 从不在
  仓库根跑 pytest——verify job 逐包调用（各包各自 rootdir），sentinel-contracts job 跑的是
  sentinel-console 独立工程自己的套件；那个 job 真正的失败原因是 sentinel-console 的
  uv.lock 过期（`components/http` 后来新增了 httpx-env 依赖与 test extra），`uv run
  --locked` 在跑任何测试前就中止，已修复（见 CHANGELOG）。
  但在仓库根跑 `pytest -q` 确实会失败：196 个收集错误、0 个断言失败——175 个在
  sentinel-console（独立工程，未装进平台 workspace；其中 174 个是
  `atlas_richie.sentinel_console` 未安装、1 个是 anycorn 缺依赖），7 个是跨包同名测试
  文件的 import file mismatch，14 个是各 sentinel 包的 tests 子包相对导入被别的包的
  同名 tests 顶掉。根因是各包测试目录都叫 `tests`，pytest 的 prepend 导入模式按顶层
  包名解析。可选修法：根目录加收集守卫（直接提示「按包跑」）、给各包测试目录改唯一
  包名、或把 sentinel-console 纳入 workspace（改动最大，且与 console「保持独立」的
  裁决冲突）。

---

## 后续验收

1. P2 的三项向量库验收需要对应厂商的测试集合。各适配器 README 列出了连接配置、测试入口与资源清理范围。
2. P3 的 OCR 和 AI 按引擎记录验收证据。自托管引擎需要对应模型服务，付费云接口需要该产品的测试授权。
