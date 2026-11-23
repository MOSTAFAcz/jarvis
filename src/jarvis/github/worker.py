"""Background worker for the durable GitHub job queue."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from jarvis.core.config import Settings
from jarvis.core.logging import get_logger
from jarvis.database.database import Database

from .queue import (
    ClaimedJob,
    JobStateError,
    QueueConfig,
    claim_job,
    complete_job,
    fail_job,
    release_worker_jobs,
    renew_lease,
)

logger = get_logger("jarvis.github.worker")

JobHandler = Callable[[ClaimedJob], Awaitable[None] | None]


class WorkerDisabledError(RuntimeError):
    pass


def queue_config_from_settings(settings: Settings) -> QueueConfig:
    return QueueConfig(
        lease_seconds=settings.github_job_lease_seconds,
        poll_seconds=settings.github_queue_poll_seconds,
        retry_base_seconds=settings.github_retry_base_seconds,
        retry_max_seconds=settings.github_retry_max_seconds,
        max_attempts=settings.github_max_attempts,
    )


class GitHubWorker:
    def __init__(
        self,
        database: Database,
        settings: Settings,
        *,
        config: QueueConfig | None = None,
        handler: JobHandler | None = None,
        worker_id: str | None = None,
        shutdown_timeout: float = 5.0,
    ) -> None:
        self.database = database
        self.settings = settings
        self.config = config or queue_config_from_settings(settings)
        self.handler = handler or self._noop_handler
        self.worker_id = worker_id or uuid.uuid4().hex[:16]
        self.shutdown_timeout = shutdown_timeout
        self._task: asyncio.Task[None] | None = None
        self._started = asyncio.Event()
        self._stop_event = asyncio.Event()
        self._claim_tasks: set[asyncio.Task[ClaimedJob | None]] = set()
        self._running = False

    @property
    def running(self) -> bool:
        return self._running

    @property
    def task(self) -> asyncio.Task[None] | None:
        return self._task

    async def _noop_handler(self, job: ClaimedJob) -> None:
        return None

    async def start(self) -> GitHubWorker:
        if not self.settings.github_enabled or not self.settings.github_worker_enabled:
            raise WorkerDisabledError("GitHub worker is disabled by configuration")
        if self._task is not None and not self._task.done():
            raise RuntimeError("GitHub worker is already running")
        self._started.clear()
        self._stop_event.clear()
        self._task = asyncio.create_task(
            self._run(), name=f"github-worker-{self.worker_id}"
        )
        await self._started.wait()
        return self

    async def stop(self, timeout: float | None = None) -> None:
        self._stop_event.set()
        task = self._task
        if task is None:
            return
        limit = self.shutdown_timeout if timeout is None else timeout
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
            await asyncio.wait_for(
                self._stop_event.wait(), timeout=self.config.poll_seconds
            )
        except TimeoutError:
            return

    async def _drain_future(self, future: asyncio.Future[Any]) -> tuple[Any, bool]:
        cancelled = False
        while not future.done():
            try:
                await asyncio.shield(future)
            except asyncio.CancelledError:
                cancelled = True
        return future.result(), cancelled

    async def _claim(self) -> ClaimedJob | None:
        task = asyncio.create_task(
            asyncio.to_thread(
                claim_job,
                self.database,
                config=self.config,
                worker_id=self.worker_id,
            ),
            name=f"github-claim-{self.worker_id}",
        )
        self._claim_tasks.add(task)
        task.add_done_callback(self._claim_tasks.discard)
        return await asyncio.shield(task)

    async def _heartbeat(self, job: ClaimedJob, stop_event: asyncio.Event) -> None:
        interval = max(0.1, self.config.lease_seconds / 3)
        while not stop_event.is_set():
            await asyncio.sleep(interval)
            if stop_event.is_set():
                return
            try:
                renewed = await asyncio.to_thread(
                    renew_lease,
                    self.database,
                    job=job,
                    lease_seconds=self.config.lease_seconds,
                )
            except Exception as exc:
                logger.warning(
                    "event=github.worker.heartbeat_error worker_id=%s job_id=%d "
                    "error=%s",
                    self.worker_id,
                    job.id,
                    type(exc).__name__,
                )
                continue
            if not renewed:
                logger.warning(
                    "event=github.worker.lease_lost worker_id=%s job_id=%d",
                    self.worker_id,
                    job.id,
                )
                return

    async def _run(self) -> None:
        self._running = True
        self._started.set()
        logger.info("event=github.worker.started worker_id=%s", self.worker_id)
        try:
            while not self._stop_event.is_set():
                try:
                    job = await self._claim()
                    if job is None:
                        await self._sleep()
                        continue
                    await self._process(job)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception(
                        "event=github.worker.loop_error worker_id=%s", self.worker_id
                    )
                    await self._sleep()
        finally:
            self._running = False
            self._stop_event.set()
            cancelled = False
            pending_claims = tuple(self._claim_tasks)
            if pending_claims:
                claim_future = asyncio.gather(*pending_claims, return_exceptions=True)
                _, claim_cancelled = await self._drain_future(claim_future)
                cancelled = cancelled or claim_cancelled
            release_task = asyncio.create_task(
                asyncio.to_thread(
                    release_worker_jobs,
                    self.database,
                    config=self.config,
                    worker_id=self.worker_id,
                    reason="worker_shutdown",
                ),
                name=f"github-release-{self.worker_id}",
            )
            try:
                released, release_cancelled = await self._drain_future(release_task)
                cancelled = cancelled or release_cancelled
                if released:
                    logger.warning(
                        "event=github.worker.jobs_released worker_id=%s count=%d",
                        self.worker_id,
                        len(released),
                    )
            except Exception:
                logger.exception(
                    "event=github.worker.release_error worker_id=%s", self.worker_id
                )
            logger.info("event=github.worker.stopped worker_id=%s", self.worker_id)
            if cancelled:
                raise asyncio.CancelledError

    async def _process(self, job: ClaimedJob) -> None:
        heartbeat_stop = asyncio.Event()
        heartbeat = asyncio.create_task(
            self._heartbeat(job, heartbeat_stop), name=f"github-heartbeat-{job.id}"
        )
        try:
            result: Any = self.handler(job)
            if inspect.isawaitable(result):
                await result
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            try:
                outcome = await asyncio.to_thread(
                    fail_job,
                    self.database,
                    config=self.config,
                    job=job,
                    error=exc,
                    retry_after=getattr(exc, "retry_after", None),
                    permanent=not getattr(exc, "retryable", True),
                )
                logger.warning(
                    "event=github.worker.job_failed worker_id=%s job_id=%d "
                    "attempts=%d outcome=%s error=%s",
                    self.worker_id,
                    job.id,
                    job.attempts,
                    outcome,
                    type(exc).__name__,
                )
            except JobStateError:
                logger.warning(
                    "event=github.worker.job_state_lost worker_id=%s job_id=%d",
                    self.worker_id,
                    job.id,
                )
            return
        finally:
            heartbeat_stop.set()
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat

        try:
            await asyncio.to_thread(complete_job, self.database, job=job)
            logger.info(
                "event=github.worker.job_completed worker_id=%s job_id=%d delivery_id=%s",
                self.worker_id,
                job.id,
                job.delivery_id,
            )
        except JobStateError:
            logger.warning(
                "event=github.worker.job_state_lost worker_id=%s job_id=%d",
                self.worker_id,
                job.id,
            )
