# atlas-richie-concurrency-core

纯并发算法，零第三方依赖。对位 Java `atlas-richie-concurrency` 中可移植的
高价值子集（sentinel primitives 已覆盖熔断/异步重试/令牌桶，这里补其缺口）。

| 组件 | 说明 |
|---|---|
| `Retryer` | **同步**重试：指数退避封顶 + 可选 jitter + retryOn 类型过滤 + fallback |
| `Debouncer` | 去抖：trigger 重置计时、flush 立即执行、cancel 丢弃、is_pending 查询 |
| `gather_all` / `race` / `with_deadline` / `gather_batched` | 用 asyncio 执行有共同生命周期的异步任务 |
| `NamedRegistry` | 命名注册表：get_or_create/find/remove/keys/size/clear，使熔断器/限流器可按资源复用 |

**不移植**（JVM 特有，CPython 无等价物）：`DynamicExecutor` 的
corePoolSize/maximumPoolSize/有界队列/拒绝策略与运行时 resize、
`VirtualThreadFactory`、`ThreadPoolConfigRefresher`（Spring 环境绑定）。`Stopwatch` 用 `perf_counter`
即可，无需包装。

同步任务的熔断与兜底使用 `atlas-richie-sentinel` 中的 `CircuitBreaker.execute`。同一实例也可通过 `await breaker.call(...)` 保护异步调用。[使用示例](../../sentinel/sentinel/README.md#circuit-breaker)

## 异步任务

四个函数接受无参任务工厂，例如异步函数本身或 `lambda: fetch(key)`。这样批次失败时，尚未用到的协程不会被创建。下面的函数同时查询最多四个键，结果顺序与输入一致。

```python
from datetime import timedelta
from atlas_richie.concurrency_core import gather_batched, with_deadline

async def fetch_many(keys, fetch):
    return await with_deadline(
        lambda: gather_batched((lambda key=key: fetch(key) for key in keys), 4),
        timedelta(seconds=3),
    )
```

| 函数 | 完成与失败行为 |
|---|---|
| `gather_all(tasks)` | 全部成功后按输入顺序返回列表。子任务失败时取消其余任务并等待清理，通过 Python 的 `ExceptionGroup` 报告异常。单个子任务取消也会结束整组。空输入返回空列表。 |
| `race(tasks)` | 首个成功结果胜出，随后取消并等待其余任务。全部失败时抛出最后完成的失败。空输入抛出 `ValueError`。 |
| `with_deadline(task, timeout)` | 接受正的 `timedelta`。到期后通过 asyncio 取消任务，任务配合取消并完成清理后抛出 `TimeoutError`。阻塞事件循环的同步代码无法被抢占。 |
| `gather_batched(tasks, batch_size)` | 每批最多启动 `batch_size` 个任务。当前批全部成功后才读取下一批。失败时沿用 `gather_all` 的清理与异常语义。 |

## Retryer

```python
from datetime import timedelta
from atlas_richie.concurrency_core import Retryer

result = (
    Retryer.of(timedelta(milliseconds=100))
    .max_attempts(5)
    .max_backoff(timedelta(seconds=2))
    .jitter(True)
    .retry_on(ConnectionError, TimeoutError)
    .execute(call_backend)
)
# 或带兜底：
result = Retryer.of(timedelta(milliseconds=50)).execute_with_fallback(call, default)
```

退避 = `min(initial × 2^(attempt-1), max_backoff)`，溢出取 max；jitter 在
`[backoff/2, backoff]` 均匀取值。不匹配 retryOn 的异常**立即原样上抛**，
不消耗重试次数。耗尽抛 `RetryExhaustedError`（携带最后一次异常）。

## Debouncer

```python
debouncer = Debouncer.of(timedelta(milliseconds=300), refresh)
debouncer.trigger()   # 300ms 内再次 trigger 会重置计时
debouncer.flush()     # 取消计时并立即执行
debouncer.cancel()    # 丢弃待执行动作
```

动作异常被吞掉（对位 Java）——去抖是尽力而为的旁路，不应把异常抛给触发方。
