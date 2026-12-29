"""HeartPulse: 24/7 async pacemaker, queue drain, Lil Bot scheduling, and ntfy.sh pushes."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from urllib.parse import quote

import httpx2

from .bots import MicroOptimizerBots
from .config import BodyConfig
from .contracts import HeartSnapshot, MissionRequest
from .memory import BodyMemoryStore, utc_now
from .workers import WorkerPool

logger = logging.getLogger(__name__)


@dataclass
class HeartStatus:
    beats: int = 0
    started_at: str = ""
    last_beat_at: str = ""
    queued_missions: int = 0
    completed_missions: int = 0
    failed_missions: int = 0
    last_optimization: list[str] = field(default_factory=list)


class HeartPulse:
    """24/7 heartbeat that keeps the Body alive, dispatches workers, and alerts the iPhone."""

    def __init__(
        self,
        memory: BodyMemoryStore,
        workers: WorkerPool,
        lil_bots: MicroOptimizerBots,
        config: BodyConfig,
    ) -> None:
        self.memory = memory
        self.workers = workers
        self.lil_bots = lil_bots
        self.config = config
        self.queue: asyncio.Queue[MissionRequest] = asyncio.Queue()
        self.status = HeartStatus(started_at=utc_now())
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self.interval_sec = config.heart_interval_sec
        self.batch_size = config.heart_batch_size
        self.optimizer_every_beats = config.optimizer_every_beats
        self.ntfy_topic = config.ntfy_topic
        self.ntfy_base_url = config.ntfy_base_url.rstrip("/")

    def snapshot(self) -> HeartSnapshot:
        self.status.queued_missions = self.queue.qsize()
        return HeartSnapshot(
            beats=self.status.beats,
            started_at=self.status.started_at,
            last_beat_at=self.status.last_beat_at,
            queued_missions=self.status.queued_missions,
            completed_missions=self.status.completed_missions,
            failed_missions=self.status.failed_missions,
            last_optimization=list(self.status.last_optimization),
            interval_sec=float(self.interval_sec),
            batch_size=self.batch_size,
            optimizer_every_beats=self.optimizer_every_beats,
        )

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._pacemaker_loop(), name="heart_pacemaker")
        logger.info(
            "HeartPulse started (interval=%ss, batch=%s, lil_bots_every=%s beats).",
            self.interval_sec,
            self.batch_size,
            self.optimizer_every_beats,
        )

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.warning("HeartPulse stopped with an error: %s", exc)
        self._task = None

    async def enqueue(self, mission: MissionRequest) -> int:
        await self.queue.put(mission)
        self.status.queued_missions = self.queue.qsize()
        return self.status.queued_missions

    async def notify_iphone(self, title: str, message: str, priority: str = "default") -> bool:
        """Free zero-config iOS push notification via ntfy.sh."""
        if not self.ntfy_topic:
            return False
        try:
            async with httpx2.AsyncClient(timeout=8.0) as client:
                response = await client.post(
                    f"{self.ntfy_base_url}/{quote(self.ntfy_topic, safe='')}",
                    headers={"Title": title, "Priority": priority, "Tags": "heart"},
                    content=message.encode("utf-8"),
                )
                response.raise_for_status()
            return True
        except Exception as exc:
            logger.warning("ntfy push skipped: %s", exc)
            return False

    async def _pacemaker_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self._run_beat()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # the pacemaker must survive any single bad beat
                logger.exception("Heart beat failed but the pacemaker continues: %s", exc)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.interval_sec)
            except asyncio.TimeoutError:
                continue

    async def _run_beat(self) -> None:
        self.status.beats += 1
        beat_no = self.status.beats
        self.status.last_beat_at = utc_now()

        # Drain up to batch_size queued missions and run them concurrently.
        batch: list[MissionRequest] = []
        while not self.queue.empty() and len(batch) < self.batch_size:
            try:
                batch.append(self.queue.get_nowait())
            except asyncio.QueueEmpty:
                break
        self.status.queued_missions = self.queue.qsize()

        if batch:
            outcomes = await asyncio.gather(
                *(self.workers.execute(mission) for mission in batch),
                return_exceptions=True,
            )
            ok = 0
            failed = 0
            for mission, outcome in zip(batch, outcomes):
                self.queue.task_done()
                if isinstance(outcome, BaseException):
                    failed += 1
                    logger.error(
                        "Mission %s crashed outside worker guards: %s", mission.mission_id, outcome
                    )
                elif outcome.success:
                    ok += 1
                else:
                    failed += 1
            self.status.completed_missions += ok
            self.status.failed_missions += failed
            await self.notify_iphone(
                f"Body Beat #{beat_no}",
                f"Completed {ok}/{len(batch)} mission(s), {failed} failed. Queue: {self.queue.qsize()}.",
            )

        # Every optimizer_every_beats beats, Lil Bots tune and version-bump worker skills.
        if beat_no % self.optimizer_every_beats == 0:
            upgrades = await self.lil_bots.run_optimization_cycle()
            self.status.last_optimization = upgrades
            if upgrades:
                logger.info("Lil Bots upgraded skills: %s", upgrades)
                await self.notify_iphone(
                    f"Lil Bots upgraded {len(upgrades)} skill(s)",
                    "\n".join(upgrades[:5]),
                )
