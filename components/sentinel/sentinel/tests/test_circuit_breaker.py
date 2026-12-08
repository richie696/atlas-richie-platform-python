"""Unit tests for the circuit breaker."""

from __future__ import annotations

import asyncio
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from atlas_richie.sentinel.errors import CircuitOpen
from atlas_richie.sentinel.primitives import (
    CircuitBreaker,
    CircuitBreakerConfig,
    CircuitState,
    ManualClock,
)

from _helpers import CountingCall, FlakyCall


class CircuitBreakerConfigValidationTest(unittest.TestCase):
    def test_rejects_invalid_parameters(self) -> None:
        with self.assertRaises(ValueError):
            CircuitBreakerConfig(failure_threshold=0)
        with self.assertRaises(ValueError):
            CircuitBreakerConfig(failure_rate_threshold=1.5)
        with self.assertRaises(ValueError):
            CircuitBreakerConfig(sliding_window_size=0)
        with self.assertRaises(ValueError):
            CircuitBreakerConfig(minimum_calls=0)
        with self.assertRaises(ValueError):
            CircuitBreakerConfig(open_duration=0)
        with self.assertRaises(ValueError):
            CircuitBreakerConfig(half_open_max_calls=0)


class CircuitBreakerStateTest(unittest.IsolatedAsyncioTestCase):
    async def test_opens_on_consecutive_failures(self) -> None:
        clock = ManualClock()
        breaker = CircuitBreaker(
            CircuitBreakerConfig(
                failure_threshold=3,
                sliding_window_size=10,
                minimum_calls=10,
                open_duration=5.0,
            ),
            clock=clock,
        )
        for _ in range(3):
            with self.assertRaises(RuntimeError):
                await breaker.call(FlakyCall(failures=1, exception=RuntimeError))
        self.assertEqual(CircuitState.OPEN, breaker.state)
        with self.assertRaises(CircuitOpen):
            await breaker.call(CountingCall())

    async def test_opens_on_failure_rate(self) -> None:
        clock = ManualClock()
        breaker = CircuitBreaker(
            CircuitBreakerConfig(
                failure_threshold=100,
                failure_rate_threshold=0.5,
                sliding_window_size=4,
                minimum_calls=4,
                open_duration=5.0,
            ),
            clock=clock,
        )
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                await breaker.call(FlakyCall(failures=1, exception=RuntimeError))
        await breaker.call(CountingCall(value="ok"))
        with self.assertRaises(RuntimeError):
            await breaker.call(FlakyCall(failures=1, exception=RuntimeError))
        self.assertEqual(CircuitState.OPEN, breaker.state)

    async def test_does_not_open_below_minimum_calls(self) -> None:
        clock = ManualClock()
        breaker = CircuitBreaker(
            CircuitBreakerConfig(
                failure_threshold=100,
                failure_rate_threshold=0.5,
                sliding_window_size=10,
                minimum_calls=5,
            ),
            clock=clock,
        )
        for _ in range(3):
            with self.assertRaises(RuntimeError):
                await breaker.call(FlakyCall(failures=1, exception=RuntimeError))
        self.assertEqual(CircuitState.CLOSED, breaker.state)

    async def test_transitions_to_half_open_after_open_duration(self) -> None:
        clock = ManualClock()
        breaker = CircuitBreaker(
            CircuitBreakerConfig(
                failure_threshold=2,
                open_duration=5.0,
                half_open_max_calls=1,
            ),
            clock=clock,
        )
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                await breaker.call(FlakyCall(failures=1, exception=RuntimeError))
        self.assertEqual(CircuitState.OPEN, breaker.state)
        clock.advance(5.0)
        self.assertEqual(CircuitState.HALF_OPEN, breaker.state)

    async def test_half_open_success_closes_circuit(self) -> None:
        clock = ManualClock()
        breaker = CircuitBreaker(
            CircuitBreakerConfig(
                failure_threshold=2,
                open_duration=5.0,
                half_open_max_calls=2,
            ),
            clock=clock,
        )
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                await breaker.call(FlakyCall(failures=1, exception=RuntimeError))
        clock.advance(5.0)
        self.assertEqual("ok", await breaker.call(CountingCall(value="ok")))
        self.assertEqual("ok", await breaker.call(CountingCall(value="ok")))
        self.assertEqual(CircuitState.CLOSED, breaker.state)

    async def test_half_open_failure_reopens(self) -> None:
        clock = ManualClock()
        breaker = CircuitBreaker(
            CircuitBreakerConfig(
                failure_threshold=2,
                open_duration=5.0,
                half_open_max_calls=1,
            ),
            clock=clock,
        )
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                await breaker.call(FlakyCall(failures=1, exception=RuntimeError))
        clock.advance(5.0)
        with self.assertRaises(RuntimeError):
            await breaker.call(FlakyCall(failures=1, exception=RuntimeError))
        self.assertEqual(CircuitState.OPEN, breaker.state)

    async def test_rejects_extra_calls_in_half_open(self) -> None:
        clock = ManualClock()
        breaker = CircuitBreaker(
            CircuitBreakerConfig(
                failure_threshold=2,
                open_duration=5.0,
                half_open_max_calls=1,
            ),
            clock=clock,
        )
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                await breaker.call(FlakyCall(failures=1, exception=RuntimeError))
        clock.advance(5.0)
        # First half-open call goes through; the second is rejected.
        with self.assertRaises(RuntimeError):
            await breaker.call(FlakyCall(failures=1, exception=RuntimeError))

    async def test_reset_drops_history(self) -> None:
        clock = ManualClock()
        breaker = CircuitBreaker(
            CircuitBreakerConfig(failure_threshold=2, open_duration=5.0),
            clock=clock,
        )
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                await breaker.call(FlakyCall(failures=1, exception=RuntimeError))
        self.assertEqual(CircuitState.OPEN, breaker.state)
        breaker.reset()
        self.assertEqual(CircuitState.CLOSED, breaker.state)
        self.assertEqual("ok", await breaker.call(CountingCall(value="ok")))

    async def test_circuit_open_carries_retry_after(self) -> None:
        clock = ManualClock()
        breaker = CircuitBreaker(
            CircuitBreakerConfig(failure_threshold=1, open_duration=10.0),
            clock=clock,
        )
        with self.assertRaises(RuntimeError):
            await breaker.call(FlakyCall(failures=1, exception=RuntimeError))
        with self.assertRaises(CircuitOpen) as ctx:
            await breaker.call(CountingCall())
        self.assertGreater(ctx.exception.retry_after, 0.0)
        self.assertLessEqual(ctx.exception.retry_after, 10.0)


class CircuitBreakerExecutionTest(unittest.TestCase):
    def test_time_window_includes_boundary_and_discards_older_samples(self) -> None:
        def breaker_and_clock():
            clock = ManualClock()
            breaker = CircuitBreaker(
                CircuitBreakerConfig(
                    failure_threshold=100, minimum_calls=3,
                    sliding_window_size=1, failure_rate_threshold=2 / 3,
                    window_duration=2.0,
                ),
                clock,
            )
            breaker.record_failure()
            breaker.record_success()
            return breaker, clock

        for elapsed, expected in [(2.0, CircuitState.OPEN), (2.001, CircuitState.CLOSED)]:
            with self.subTest(elapsed=elapsed):
                breaker, clock = breaker_and_clock()
                clock.advance(elapsed)
                breaker.record_failure()
                self.assertEqual(breaker.state, expected)

    def test_time_window_does_not_change_consecutive_trip_policy(self) -> None:
        clock = ManualClock()
        breaker = CircuitBreaker(
            CircuitBreakerConfig(failure_threshold=2, minimum_calls=10, window_duration=1),
            clock,
        )
        breaker.record_failure()
        clock.advance(10)
        breaker.record_failure()
        self.assertEqual(breaker.state, CircuitState.OPEN)

    def test_invalid_time_windows(self) -> None:
        for duration in (0, -1, float("nan"), float("inf")):
            with self.subTest(duration=duration), self.assertRaises(ValueError):
                CircuitBreakerConfig(window_duration=duration)

    def test_sync_failure_is_recorded_before_fallback_and_open_skips_task(self) -> None:
        clock = ManualClock()
        breaker = CircuitBreaker(CircuitBreakerConfig(failure_threshold=1), clock)
        error = LookupError("backend")
        calls = []

        def fail():
            calls.append(1)
            raise error

        with self.assertRaises(LookupError) as caught:
            breaker.execute(fail)
        self.assertIs(caught.exception, error)
        self.assertIsNone(breaker.execute(fail, None))
        with self.assertRaises(CircuitOpen) as blocked:
            breaker.execute(fail)
        self.assertEqual(blocked.exception.retry_after, 30)
        self.assertEqual(calls, [1])
        breaker.reset()
        self.assertEqual(breaker.execute(fail, "cached"), "cached")
        self.assertEqual(breaker.state, CircuitState.OPEN)
        breaker.reset()
        self.assertEqual(breaker.execute(lambda: 4, fallback=7), 4)

    def test_process_control_exception_is_never_converted_to_fallback(self) -> None:
        breaker = CircuitBreaker(CircuitBreakerConfig())

        def interrupt():
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            breaker.execute(interrupt, fallback=None)

    def test_force_open_renews_recovery_and_invalidates_old_completion(self) -> None:
        clock = ManualClock()
        breaker = CircuitBreaker(CircuitBreakerConfig(open_duration=5), clock)
        started, release = Event(), Event()

        def slow():
            started.set()
            self.assertTrue(release.wait(3))
            return "completed"

        with ThreadPoolExecutor(max_workers=1) as pool:
            old = pool.submit(breaker.execute, slow)
            try:
                self.assertTrue(started.wait(3))
                breaker.force_open()
                clock.advance(4)
                breaker.force_open()
                clock.advance(1)
                with self.assertRaises(CircuitOpen) as blocked:
                    breaker.execute(lambda: 1)
                self.assertEqual(blocked.exception.retry_after, 4)
                clock.advance(4)
            finally:
                release.set()
            self.assertEqual(old.result(timeout=3), "completed")
        self.assertEqual(breaker.state, CircuitState.HALF_OPEN)
        self.assertEqual(breaker.execute(lambda: "probe"), "probe")
        self.assertEqual(breaker.state, CircuitState.CLOSED)


class SharedBreakerTest(unittest.IsolatedAsyncioTestCase):
    async def test_sync_and_async_contend_for_the_same_half_open_probe(self) -> None:
        clock = ManualClock()
        breaker = CircuitBreaker(CircuitBreakerConfig(open_duration=1), clock)
        breaker.force_open()
        clock.advance(1)
        started, release = asyncio.Event(), asyncio.Event()

        async def slow():
            started.set()
            await release.wait()
            return 42

        probe = asyncio.create_task(breaker.call(slow))
        try:
            await asyncio.wait_for(started.wait(), 3)
            result = await asyncio.to_thread(breaker.execute, lambda: "unexpected", "cached")
            self.assertEqual(result, "cached")
        finally:
            release.set()
        self.assertEqual(await probe, 42)
        self.assertEqual(breaker.state, CircuitState.CLOSED)
