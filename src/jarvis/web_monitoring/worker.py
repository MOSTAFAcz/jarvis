"""Background worker for web monitoring checks."""

from __future__ import annotations

import asyncio
import contextlib
import secrets
from dataclasses import dataclass

from jarvis.core.logging import get_logger
from jarvis.database.database import Database
from jarvis.notifications.service import NotificationEngine

from . import repository as repo
from .pipeline import process_monitor
from .robots import RobotsPolicy

logger = get_logger("jarvis.web_monitoring.worker")


@dataclass(frozen=True)
class WebMonitorWorkerConfig:
    poll_seconds: float = 15.0
    lease_seconds: int = 120
    max_concurrency: int = 2
    max_attempts: int = 3
    shutdown_timeout: float = 10.0
    check_timeout_seconds: float = 60.0


class WebMonitorWorker:
    def __init__(
        self,
        database: Database,
        *,
        notifier: NotificationEngine | None = None,
        config: WebMonitorWorkerConfig | None = None,
        worker_id: str | None = None,
        robots_policy: RobotsPolicy | None = None,
    ) -> None:
        self.database = database
        self.notifier = notifier
        self.config = config or WebMonitorWorkerConfig()
        self.worker_id = worker_id or f"web-{secrets.token_hex(4)}"
        self.robots = robots_policy or RobotsPolicy()
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._started = asyncio.Event()
        self._running = False
        self._semaphore = asyncio.Semaphore(max(1, self.config.max_concurrency))
        self._inflight: set[asyncio.Task[None]] = set()

    @property
    def running(self) -> bool:
        return self._running

    async def start(self) -> WebMonitorWorker:
        if self._task is not None and not self._task.done():
            raise RuntimeError("Web monitor worker is already running")
        self._stop.clear()
        self._started.clear()
        self._task = asyncio.create_task(self._run(), name=f"web-monitor-{self.worker_id}")
        await self._started.wait()
        return self

    async def stop(self, timeout: float | None = None) -> None:
        self._stop.set()
        task = self._task
        if task is None:
            return
        limit = self.config.shutdown_timeout if timeout is None else timeout
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=limit)
        except TimeoutError:
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        self._task = None
        self._running = False

    async def _sleep(self) -> None:
        try:
            await asyncio.wait_for(self._stop.wait(), timeout=self.config.poll_seconds)
        except TimeoutError:
            return

    async def _run(self) -> None:
        self._running = True
        self._started.set()
        logger.info("event=web_monitor.worker.started worker_id=%s", self.worker_id)
        try:
            while not self._stop.is_set():
                acquired = False
                try:
                    await self._semaphore.acquire()
                    acquired = True
                    if self._stop.is_set():
                        self._semaphore.release()
                        acquired = False
                        break
                    await asyncio.to_thread(repo.recover_expired_monitor_leases, self.database)
                    claimed = await asyncio.to_thread(
                        repo.claim_due_monitor,
                        self.database,
                        worker_id=self.worker_id,
                        lease_seconds=self.config.lease_seconds,
                    )
                    if claimed is None:
                        self._semaphore.release()
                        acquired = False
                        await self._sleep()
                        continue
                    task = asyncio.create_task(
                        self._handle_claimed(int(claimed.id)),
                        name=f"web-monitor-check-{claimed.id}",
                    )
                    self._inflight.add(task)

                    def _done(t: asyncio.Task[None]) -> None:
                        self._inflight.discard(t)
                        self._semaphore.release()

                    task.add_done_callback(_done)
                    acquired = False
                except asyncio.CancelledError:
                    if acquired:
                        self._semaphore.release()
                    raise
                except Exception:
                    if acquired:
                        self._semaphore.release()
                    logger.exception(
                        "event=web_monitor.worker.loop_error worker_id=%s", self.worker_id
                    )
                    await self._sleep()
        finally:
            self._stop.set()
            if self._inflight:
                for task in list(self._inflight):
                    task.cancel()
                await asyncio.gather(*list(self._inflight), return_exceptions=True)
            self._running = False
            logger.info("event=web_monitor.worker.stopped worker_id=%s", self.worker_id)

    async def _handle_claimed(self, monitor_id: int) -> None:
        heartbeat_stop = asyncio.Event()
        heartbeat = asyncio.create_task(self._heartbeat(monitor_id, heartbeat_stop))
        try:
            await asyncio.wait_for(
                asyncio.to_thread(self._process_one, monitor_id),
                timeout=self.config.check_timeout_seconds,
            )
        except TimeoutError:
            logger.warning(
                "event=web_monitor.worker.check_timeout worker_id=%s monitor_id=%s",
                self.worker_id,
                monitor_id,
            )
            with contextlib.suppress(Exception):
                await asyncio.to_thread(self._reschedule_after_error, monitor_id, reason="timeout")
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception(
                "event=web_monitor.worker.monitor_error worker_id=%s monitor_id=%s",
                self.worker_id,
                monitor_id,
            )
            with contextlib.suppress(Exception):
                await asyncio.to_thread(
                    self._reschedule_after_error, monitor_id, reason="exception"
                )
        finally:
            heartbeat_stop.set()
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat

    async def _heartbeat(self, monitor_id: int, stop_event: asyncio.Event) -> None:
        interval = max(5.0, min(30.0, self.config.lease_seconds / 3))
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval)
                return
            except TimeoutError:
                pass
            try:
                await asyncio.to_thread(
                    repo.renew_monitor_lease,
                    self.database,
                    monitor_id=monitor_id,
                    worker_id=self.worker_id,
                    lease_seconds=self.config.lease_seconds,
                )
            except Exception:
                logger.warning(
                    "event=web_monitor.worker.heartbeat_error worker_id=%s monitor_id=%s",
                    self.worker_id,
                    monitor_id,
                )

    def _reschedule_after_error(self, monitor_id: int, *, reason: str = "worker_error") -> None:
        monitor = repo.load_monitor(self.database, monitor_id)
        if monitor is None:
            return
        if not repo.monitor_lease_owned(
            self.database, monitor_id=monitor_id, worker_id=self.worker_id
        ):
            logger.warning(
                "event=web_monitor.worker.lease_lost_on_error worker_id=%s monitor_id=%s",
                self.worker_id,
                monitor_id,
            )
            return
        from datetime import UTC, datetime, timedelta

        now = repo.utc_now()
        delay = min(max(60, int(monitor.interval_seconds)), 3600)
        next_run = (datetime.now(UTC) + timedelta(seconds=delay)).isoformat(
            timespec="milliseconds"
        )
        repo.insert_audit(
            self.database,
            monitor_id=monitor_id,
            outcome="worker_error_rescheduled",
            detail=f"{reason}; next_run_at={next_run}",
            now=now,
        )
        repo.release_monitor_claim(
            self.database,
            monitor_id=monitor_id,
            next_run_at=next_run,
            now=now,
            last_status=monitor.last_status,
            worker_id=self.worker_id,
        )

    def _process_one(self, monitor_id: int) -> None:
        monitor = repo.load_monitor(self.database, monitor_id)
        if monitor is None:
            return
        process_monitor(
            self.database,
            monitor,
            worker_id=self.worker_id,
            notifier=self.notifier,
            robots_policy=self.robots,
            max_attempts=self.config.max_attempts,
            lease_seconds=self.config.lease_seconds,
        )
