"""Exercise public structured concurrency operations against a real event loop."""

import asyncio
from datetime import timedelta

import pytest
from atlas_richie.concurrency_core import (
    gather_all,
    gather_batched,
    race,
    with_deadline,
)

pytestmark = pytest.mark.unit


def test_gather_runs_concurrently_and_orders_results():
    async def run():
        started = asyncio.Event()

        async def first():
            await started.wait()
            return "first"

        async def second():
            started.set()
            return "second"

        assert await gather_all([]) == []
        assert await gather_all([first, second]) == ["first", "second"]

    asyncio.run(run())


@pytest.mark.parametrize("cancel", [False, True])
def test_gather_joins_siblings_on_failure_or_child_cancellation(cancel):
    async def run():
        cleaned = asyncio.Event()
        started = asyncio.Event()

        async def sibling():
            try:
                started.set()
                await asyncio.Future()
            finally:
                await asyncio.sleep(0)
                cleaned.set()

        async def fail():
            await started.wait()
            if cancel:
                raise asyncio.CancelledError
            raise ValueError("bad input")

        with pytest.raises(asyncio.CancelledError if cancel else ExceptionGroup) as exc:
            await asyncio.wait_for(gather_all([fail, sibling]), 2)
        if not cancel:
            assert len(exc.value.exceptions) == 1
            assert str(exc.value.exceptions[0]) == "bad input"
        assert cleaned.is_set()

    asyncio.run(run())


def test_race_ignores_early_failure_and_joins_loser_before_return():
    async def run():
        cleaned = asyncio.Event()
        started = asyncio.Event()

        def bad_factory():
            raise RuntimeError("failed before returning an awaitable")

        async def winner():
            await started.wait()

        async def loser():
            try:
                started.set()
                await asyncio.Future()
            finally:
                await asyncio.sleep(0)
                cleaned.set()

        assert await race([bad_factory, winner, loser]) is None
        assert cleaned.is_set()

    asyncio.run(run())


def test_race_reports_last_failure_and_rejects_empty_input():
    async def run():
        release = asyncio.Event()
        last = LookupError("last failure")

        async def first():
            release.set()
            raise ValueError("first failure")

        async def second():
            await release.wait()
            raise last

        with pytest.raises(LookupError) as exc:
            await race([second, first])
        assert exc.value is last
        with pytest.raises(ValueError):
            await race([])

    asyncio.run(run())


@pytest.mark.parametrize("operation", [gather_all, race])
def test_caller_cancellation_waits_for_cleanup(operation):
    async def run():
        started = asyncio.Event()
        cleaned = asyncio.Event()

        async def child():
            try:
                started.set()
                await asyncio.Future()
            finally:
                await asyncio.sleep(0)
                cleaned.set()

        parent = asyncio.create_task(operation([child]))
        await started.wait()
        parent.cancel()
        with pytest.raises(asyncio.CancelledError):
            await parent
        assert cleaned.is_set()

    asyncio.run(run())


def test_deadline_expires_after_cleanup_and_propagates_task_errors():
    async def run():
        cleaned = asyncio.Event()

        async def slow():
            try:
                await asyncio.Future()
            finally:
                await asyncio.sleep(0)
                cleaned.set()

        async def broken():
            raise LookupError("backend")

        with pytest.raises(TimeoutError):
            await with_deadline(slow, timedelta(milliseconds=10))
        assert cleaned.is_set()
        with pytest.raises(LookupError):
            await with_deadline(broken, timedelta(seconds=1))
        assert (
            await with_deadline(
                lambda: asyncio.sleep(0, result=42), timedelta(seconds=1)
            )
            == 42
        )
        with pytest.raises(ValueError):
            await with_deadline(slow, timedelta(0))

    asyncio.run(run())


def test_batches_have_a_barrier_and_preserve_input_order():
    async def run():
        completed = []
        gate = asyncio.Event()

        async def task(i):
            if i == 0:
                await gate.wait()
            if i == 1:
                gate.set()
            if i >= 2:
                assert {0, 1}.issubset(completed)
            completed.append(i)
            return i

        factories = (lambda i=i: task(i) for i in range(5))
        assert await gather_batched(factories, 2) == list(range(5))
        assert completed[:2] == [1, 0]
        with pytest.raises(ValueError):
            await gather_batched([], 0)

    asyncio.run(run())


def test_batch_failure_stops_consuming_generator():
    async def run():
        def tasks():
            def fail():
                raise LookupError("first batch")

            yield fail
            pytest.fail("next batch was consumed")

        with pytest.raises(ExceptionGroup) as exc:
            await gather_batched(tasks(), 1)
        assert isinstance(exc.value.exceptions[0], LookupError)

    asyncio.run(run())
