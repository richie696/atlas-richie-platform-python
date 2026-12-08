"""Structured operations on factories of asyncio work."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from datetime import timedelta
from itertools import batched

type TaskFactory[T] = Callable[[], Awaitable[T]]


async def _invoke[T](factory: TaskFactory[T]) -> T:
    # Invoke inside the child so synchronous factory failures follow task semantics.
    return await factory()


async def gather_all[T](tasks: Iterable[TaskFactory[T]]) -> list[T]:
    """Run all factories concurrently and return values in input order."""
    finished: asyncio.Queue[asyncio.Task[T]] = asyncio.Queue()
    async with asyncio.TaskGroup() as group:
        children = [group.create_task(_invoke(factory)) for factory in tasks]
        for child in children:
            child.add_done_callback(finished.put_nowait)
        # TaskGroup already cancels siblings on ordinary failure. Propagate
        # child cancellation too, even while another child is still running.
        for _ in children:
            child = await finished.get()
            if child.cancelled():
                raise asyncio.CancelledError
    return [child.result() for child in children]


async def race[T](tasks: Iterable[TaskFactory[T]]) -> T:
    """Return the first success, or raise the last completed failure."""
    completed: asyncio.Queue[asyncio.Task[T]] = asyncio.Queue()
    children: list[asyncio.Task[T]] = []
    try:
        for factory in tasks:
            child = asyncio.create_task(_invoke(factory))
            children.append(child)
            child.add_done_callback(completed.put_nowait)
        if not children:
            raise ValueError("race requires at least one task")
        remaining = len(children)
        while True:
            child = await completed.get()
            try:
                return child.result()
            except (Exception, asyncio.CancelledError):
                remaining -= 1
                if not remaining:
                    raise
    finally:
        for child in children:
            if not child.done():
                child.cancel()
        await asyncio.gather(*children, return_exceptions=True)


async def with_deadline[T](task: TaskFactory[T], timeout: timedelta) -> T:
    """Execute one async operation with a relative, cooperative time limit."""
    if timeout <= timedelta(0):
        raise ValueError("timeout must be positive")
    async with asyncio.timeout(timeout.total_seconds()):
        return await task()


async def gather_batched[T](
    tasks: Iterable[TaskFactory[T]], batch_size: int
) -> list[T]:
    """Consume at most one batch at a time, preserving overall input order."""
    results: list[T] = []
    for batch in batched(tasks, batch_size):
        results.extend(await gather_all(batch))
    return results
