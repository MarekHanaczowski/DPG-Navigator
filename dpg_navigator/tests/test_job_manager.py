"""Tests for the bounded JobManager worker pool."""

from __future__ import annotations

import logging
import queue
import threading
import time
from unittest.mock import patch

import pytest

import dpg_navigator._job_manager as jobmod
from dpg_navigator._job_manager import JobManager


@pytest.fixture(autouse=True)
def _reset_pool():
    JobManager.shutdown(wait=True, timeout=2.0)
    yield
    JobManager.shutdown(wait=True, timeout=2.0)


def _join_workers(timeout: float = 2.0) -> None:
    deadline = time.time() + timeout
    for thread in list(threading.enumerate()):
        if thread.name.startswith("dpg_nav_worker") and thread.is_alive():
            remaining = deadline - time.time()
            if remaining <= 0:
                break
            thread.join(remaining)


class TestJobManagerPool:
    def test_submit_returns_result(self):
        future = JobManager.submit(lambda value: value + 1, 3)
        assert future.result(timeout=2) == 4

    def test_submit_propagates_exception(self):
        future = JobManager.submit(lambda: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            future.result(timeout=2)

    def test_failed_job_is_logged_with_traceback(self, caplog):
        """Fire-and-forget callers never read the future; the log must show the error."""

        def boom() -> None:
            raise ValueError("background failure")

        with caplog.at_level(logging.ERROR, logger="dpg_navigator._job_manager"):
            future = JobManager.submit(boom)
            with pytest.raises(ValueError):
                future.result(timeout=2)
            deadline = time.time() + 2
            while not caplog.records and time.time() < deadline:
                time.sleep(0.01)

        records = [r for r in caplog.records if r.name == "dpg_navigator._job_manager"]
        assert records, "worker did not log the failed job"
        assert records[0].levelno == logging.ERROR
        assert records[0].exc_info is not None
        assert records[0].exc_info[0] is ValueError

    def test_worker_count_is_capped(self):
        current: set[int] = set()
        lock = threading.Lock()
        max_seen = [0]
        release = threading.Event()

        def work() -> None:
            ident = threading.get_ident()
            with lock:
                current.add(ident)
                max_seen[0] = max(max_seen[0], len(current))
            release.wait(timeout=2)
            with lock:
                current.discard(ident)

        with patch.object(jobmod, "_MAX_WORKERS", 2):
            JobManager.shutdown(wait=True, timeout=2.0)
            futures = [JobManager.submit(work) for _ in range(6)]
            deadline = time.time() + 1.0
            while time.time() < deadline and max_seen[0] < 2:
                time.sleep(0.01)
            assert 1 <= max_seen[0] <= 2
            release.set()
            for future in futures:
                future.result(timeout=2)

    def test_submit_is_rejected_during_shutdown(self):
        started = threading.Event()
        release = threading.Event()

        def blocker() -> None:
            started.set()
            release.wait(timeout=2)

        with patch.object(jobmod, "_MAX_WORKERS", 1):
            JobManager.shutdown(wait=True, timeout=2.0)
            JobManager.submit(blocker)
            assert started.wait(timeout=2)
            JobManager._shutting_down = True
            rejected = JobManager.submit(lambda: "no")
            assert rejected.cancelled()
            JobManager._shutting_down = False
            release.set()
            _join_workers()

    def test_submit_works_after_shutdown(self):
        JobManager.submit(lambda: None).result(timeout=2)
        JobManager.shutdown(wait=True, timeout=2.0)
        assert JobManager.submit(lambda: "ok").result(timeout=2) == "ok"

    def test_cancelled_queued_job_does_not_run(self):
        started = threading.Event()
        release = threading.Event()
        ran_second = threading.Event()

        def blocker() -> None:
            started.set()
            release.wait(timeout=2)

        def second() -> None:
            ran_second.set()

        with patch.object(jobmod, "_MAX_WORKERS", 1):
            JobManager.shutdown(wait=True, timeout=2.0)
            JobManager.submit(blocker)
            assert started.wait(timeout=2)
            queued = JobManager.submit(second)
            assert queued.cancel()
            release.set()
            deadline = time.time() + 1.0
            while time.time() < deadline and not ran_second.is_set():
                time.sleep(0.01)
            assert queued.cancelled()
            assert not ran_second.is_set()
            _join_workers()

    def test_shutdown_cancels_queued_work(self):
        started = threading.Event()
        release = threading.Event()
        ran_second = threading.Event()

        def blocker() -> None:
            started.set()
            release.wait(timeout=2)

        def second() -> None:
            ran_second.set()

        with patch.object(jobmod, "_MAX_WORKERS", 1):
            JobManager.shutdown(wait=True, timeout=2.0)
            JobManager.submit(blocker)
            assert started.wait(timeout=2)
            queued = JobManager.submit(second)
            JobManager.shutdown(wait=False)
            assert queued.cancelled()
            assert not ran_second.is_set()
            release.set()
            _join_workers()

    def test_shutdown_logs_when_join_times_out(self, caplog):
        started = threading.Event()
        release = threading.Event()

        def blocker() -> None:
            started.set()
            release.wait(timeout=5)

        with patch.object(jobmod, "_MAX_WORKERS", 1):
            JobManager.shutdown(wait=True, timeout=2.0)
            JobManager.submit(blocker)
            assert started.wait(timeout=2)
            with caplog.at_level(logging.WARNING, logger="dpg_navigator._job_manager"):
                JobManager.shutdown(wait=True, timeout=0.05)
            assert any("timed out" in rec.message for rec in caplog.records)
            release.set()
            _join_workers()


def _live_workers() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name.startswith("dpg_nav_worker") and t.is_alive()]


class TestWorkerLeftByTimedOutShutdown:
    """A job outlives ``shutdown(timeout)`` (a slow preview while the last
    dialog closes). Its worker must not swallow the next pool's stops."""

    def test_next_pool_shuts_down_fast_and_leaks_no_thread(self):
        started = threading.Event()
        release = threading.Event()

        def slow() -> None:
            started.set()
            release.wait(timeout=5)

        with patch.object(jobmod, "_MAX_WORKERS", 2):
            JobManager.shutdown(wait=True, timeout=2.0)
            before = set(_live_workers())

            def new_workers() -> list[threading.Thread]:
                return [t for t in _live_workers() if t not in before]

            JobManager.submit(slow)
            assert started.wait(timeout=2)
            JobManager.shutdown(wait=True, timeout=0.05)  # times out
            deadline = time.monotonic() + 1.0
            while len(new_workers()) > 1 and time.monotonic() < deadline:
                time.sleep(0.01)  # the idle worker is still leaving
            stale = new_workers()
            assert len(stale) == 1

            # A new dialog starts a new pool. One of its workers takes (and
            # drops) the stop the timed-out shutdown left for the busy one.
            assert JobManager.submit(lambda: "ok").result(timeout=2) == "ok"
            release.set()
            stale[0].join(timeout=1.0)
            assert not stale[0].is_alive(), "the stale worker went back to the queue"

            began = time.monotonic()
            JobManager.shutdown(wait=True, timeout=1.0)
            assert time.monotonic() - began < 0.5
            deadline = time.monotonic() + 0.5
            while new_workers() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert new_workers() == []

    @staticmethod
    def _run_worker(generation: int, timeout: float = 1.0) -> bool:
        """Run one worker loop on a thread; True if it returned in time."""
        worker = threading.Thread(target=JobManager._worker, args=(generation,), daemon=True)
        worker.start()
        worker.join(timeout)
        return not worker.is_alive()

    def test_stale_worker_hands_a_newer_stop_back(self):
        """A worker of an older pool that still reaches the queue leaves and
        puts the newer pool's stop back for its owner."""
        work_queue: queue.Queue[object] = queue.Queue()
        stop = jobmod._Stop(5)
        work_queue.put(stop)
        with patch.object(JobManager, "_work_queue", work_queue), patch.object(JobManager, "_pool_generation", 6):
            exited = self._run_worker(4)
            if not exited:
                work_queue.put(jobmod._Stop(4))  # release the thread
        assert exited
        assert work_queue.get_nowait() is stop

    def test_current_worker_drops_an_older_pools_stop(self):
        work_queue: queue.Queue[object] = queue.Queue()
        work_queue.put(jobmod._Stop(4))
        work_queue.put(jobmod._Stop(5))
        with patch.object(JobManager, "_work_queue", work_queue), patch.object(JobManager, "_pool_generation", 5):
            assert self._run_worker(5)
        assert work_queue.empty()
