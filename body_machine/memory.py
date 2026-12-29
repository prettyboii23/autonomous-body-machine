"""Persistent SQLite nervous system (aiosqlite): skills, hops, directives, and telemetry."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiosqlite

from .contracts import SelectorHealth, WorkerResult, WorkerSkill

logger = logging.getLogger(__name__)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


SCHEMA_SQL = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS skills (
    skill_id TEXT PRIMARY KEY,
    worker_type TEXT NOT NULL,
    version INTEGER NOT NULL,
    instructions TEXT NOT NULL,
    selectors_json TEXT NOT NULL,
    success_rate REAL NOT NULL,
    total_runs INTEGER NOT NULL,
    reward_multiplier INTEGER NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS hop_learnings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mission_id TEXT NOT NULL,
    hop_depth INTEGER NOT NULL,
    source TEXT NOT NULL,
    discovered_target TEXT NOT NULL,
    signal_score REAL NOT NULL,
    extracted_insight TEXT NOT NULL,
    embedded_into_brain INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS run_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mission_id TEXT NOT NULL,
    worker_type TEXT NOT NULL,
    skill_id TEXT NOT NULL,
    success INTEGER NOT NULL,
    latency_ms INTEGER NOT NULL,
    summary TEXT NOT NULL,
    error TEXT,
    target TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS brain_directives (
    directive_key TEXT PRIMARY KEY,
    directive_text TEXT NOT NULL,
    confidence REAL NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS selector_health (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mission_id TEXT NOT NULL,
    skill_id TEXT NOT NULL,
    worker_type TEXT NOT NULL,
    target TEXT NOT NULL,
    selector TEXT NOT NULL,
    matched INTEGER NOT NULL,
    healed_selector TEXT,
    matches INTEGER NOT NULL DEFAULT 0,
    repair_kind TEXT,
    created_at TEXT NOT NULL,
    resolved_at TEXT
);

CREATE TABLE IF NOT EXISTS bot_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bot_name TEXT NOT NULL,
    skill_id TEXT NOT NULL,
    from_version INTEGER NOT NULL,
    to_version INTEGER NOT NULL,
    detail TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_selector_health_lookup
    ON selector_health (skill_id, resolved_at, created_at);
CREATE INDEX IF NOT EXISTS idx_run_logs_skill
    ON run_logs (skill_id, id);
"""


def default_skills(now: str) -> list[WorkerSkill]:
    """Core v1 skills plus the three new plug-and-play v2 skills."""
    return [
        WorkerSkill(
            skill_id="playwright_scout_core",
            worker_type="playwright_scout",
            version=1,
            instructions=(
                "Load target URL in headless Chromium, wait for networkidle or DOM "
                "ready, capture ARIA accessibility snapshot and visible links, and "
                "return structured high-signal text without triggering aggressive loops."
            ),
            selectors=["main", "article", "h1, h2", "a[href]"],
            updated_at=now,
        ),
        WorkerSkill(
            skill_id="hop_navigator_3hop",
            worker_type="hop_navigator",
            version=1,
            instructions=(
                "Perform multi-hop discovery (up to 3 hops) starting from a seed URL "
                "or topic, ranking outbound links by topical relevance and novelty."
            ),
            selectors=["a[href]", "nav a[href]", "main a[href]"],
            updated_at=now,
        ),
        WorkerSkill(
            skill_id="api_webhook_fetcher",
            worker_type="api_webhook",
            version=1,
            instructions=(
                "Fetch structured JSON, RSS, or webhook endpoints asynchronously "
                "with strict timeouts and clean error handling."
            ),
            selectors=[],
            updated_at=now,
        ),
        WorkerSkill(
            skill_id="memory_synthesizer_core",
            worker_type="synthesizer",
            version=1,
            instructions=(
                "Compress recent Hop learnings and Worker outputs into concise "
                "system-wide Brain directives that boost future worker precision."
            ),
            selectors=[],
            updated_at=now,
        ),
        WorkerSkill(
            skill_id="aria_deep_scout",
            worker_type="playwright_scout",
            version=2,
            instructions=(
                "Open the target in headless Chromium, capture the full ARIA snapshot, "
                "and extract high-signal blocks through self-healing selectors. Score "
                "every discovered link against the objective keywords and emit the "
                "strongest link as a Hop so the Brain can learn from it. Never click, "
                "submit forms, or loop."
            ),
            selectors=[
                "main",
                "article",
                '[role="main"]',
                "h1",
                "h2",
                "main a[href]",
                "a[href]",
            ],
            updated_at=now,
        ),
        WorkerSkill(
            skill_id="hops_learn_navigator",
            worker_type="hop_navigator",
            version=2,
            instructions=(
                "Walk up to max_hops real pages from the target, choosing each next "
                "link by objective relevance and novelty. Read every page's ARIA "
                "snapshot, self-heal broken selectors, skip visited links, and record "
                "one HopNode per depth so embed_hops_into_body turns the route into a "
                "permanent Brain directive."
            ),
            selectors=[
                "main",
                '[role="main"]',
                "h1",
                "main a[href]",
                "nav a[href]",
                "a[href]",
            ],
            updated_at=now,
        ),
        WorkerSkill(
            skill_id="evidence_synthesizer",
            worker_type="synthesizer",
            version=2,
            instructions=(
                "Read recent Hop learnings, reopen up to three discovered targets in "
                "headless Chromium, extract ARIA snapshots with self-healing "
                "selectors, then compress the live evidence into one concise Brain "
                "directive stored as body_synthesis_latest."
            ),
            selectors=["main", "article", '[role="main"]', "h1", "h2"],
            updated_at=now,
        ),
    ]


class BodyMemoryStore:
    """Single SQLite connection shared by the Heart, Workers, Lil Bots, and Bridges."""

    def __init__(self, db_path: str = "body_memory.db") -> None:
        self.db_path = db_path
        self._db: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()

    @property
    def db(self) -> aiosqlite.Connection:
        if self._db is None:
            raise RuntimeError("BodyMemoryStore.init() must be called before use")
        return self._db

    async def init(self) -> None:
        if self.db_path != ":memory:":
            Path(self.db_path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        self._db = await aiosqlite.connect(self.db_path)
        self._db.row_factory = aiosqlite.Row
        await self._db.executescript(SCHEMA_SQL)
        await self._migrate()
        await self._db.commit()
        await self._seed_default_skills()

    async def _migrate(self) -> None:
        """Add newer columns when opening a body_memory.db created by the v1 draft or an older build."""
        migrations = (
            ("run_logs", "target", "ALTER TABLE run_logs ADD COLUMN target TEXT NOT NULL DEFAULT ''"),
            ("selector_health", "repair_kind", "ALTER TABLE selector_health ADD COLUMN repair_kind TEXT"),
        )
        for table, column, ddl in migrations:
            async with self._db.execute(f"PRAGMA table_info({table})") as cur:
                columns = {row["name"] for row in await cur.fetchall()}
            if column not in columns:
                await self._db.execute(ddl)

    async def close(self) -> None:
        if self._db is not None:
            await self._db.close()
            self._db = None

    async def _seed_default_skills(self) -> None:
        now = utc_now()
        for skill in default_skills(now):
            await self.db.execute(
                """
                INSERT OR IGNORE INTO skills
                (skill_id, worker_type, version, instructions, selectors_json,
                 success_rate, total_runs, reward_multiplier, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    skill.skill_id,
                    skill.worker_type,
                    skill.version,
                    skill.instructions,
                    json.dumps(skill.selectors),
                    skill.success_rate,
                    skill.total_runs,
                    skill.reward_multiplier,
                    skill.updated_at,
                ),
            )
        await self.db.commit()

    @staticmethod
    def _row_to_skill(row: aiosqlite.Row) -> WorkerSkill:
        return WorkerSkill(
            skill_id=row["skill_id"],
            worker_type=row["worker_type"],
            version=row["version"],
            instructions=row["instructions"],
            selectors=json.loads(row["selectors_json"]),
            success_rate=float(row["success_rate"]),
            total_runs=row["total_runs"],
            reward_multiplier=row["reward_multiplier"],
            updated_at=row["updated_at"],
        )

    async def get_skill(self, worker_type: str) -> WorkerSkill:
        async with self.db.execute(
            """
            SELECT * FROM skills WHERE worker_type = ?
            ORDER BY version DESC, updated_at DESC, rowid DESC LIMIT 1
            """,
            (worker_type,),
        ) as cur:
            row = await cur.fetchone()
        if not row:
            raise KeyError(f"No skill registered for worker_type={worker_type}")
        return self._row_to_skill(row)

    async def get_skill_by_id(self, skill_id: str) -> WorkerSkill:
        async with self.db.execute("SELECT * FROM skills WHERE skill_id = ?", (skill_id,)) as cur:
            row = await cur.fetchone()
        if not row:
            raise KeyError(f"No skill registered with skill_id={skill_id}")
        return self._row_to_skill(row)

    async def list_skills(self, worker_type: str | None = None) -> list[WorkerSkill]:
        if worker_type is None:
            sql = "SELECT * FROM skills ORDER BY worker_type ASC, version DESC, updated_at DESC"
            params: tuple[Any, ...] = ()
        else:
            sql = (
                "SELECT * FROM skills WHERE worker_type = ? "
                "ORDER BY version DESC, updated_at DESC, rowid DESC"
            )
            params = (worker_type,)
        async with self.db.execute(sql, params) as cur:
            rows = await cur.fetchall()
        return [self._row_to_skill(row) for row in rows]

    async def upsert_skill(self, skill: WorkerSkill) -> None:
        async with self._write_lock:
            await self.db.execute(
                """
                INSERT INTO skills
                (skill_id, worker_type, version, instructions, selectors_json,
                 success_rate, total_runs, reward_multiplier, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(skill_id) DO UPDATE SET
                    worker_type=excluded.worker_type,
                    version=excluded.version,
                    instructions=excluded.instructions,
                    selectors_json=excluded.selectors_json,
                    success_rate=excluded.success_rate,
                    total_runs=excluded.total_runs,
                    reward_multiplier=excluded.reward_multiplier,
                    updated_at=excluded.updated_at
                """,
                (
                    skill.skill_id,
                    skill.worker_type,
                    skill.version,
                    skill.instructions,
                    json.dumps(skill.selectors),
                    skill.success_rate,
                    skill.total_runs,
                    skill.reward_multiplier,
                    skill.updated_at,
                ),
            )
            await self.db.commit()

    async def record_skill_outcome(self, skill_id: str, success: bool) -> None:
        """Update run stats with SQL arithmetic so concurrent bot patches are never overwritten."""
        async with self._write_lock:
            await self.db.execute(
                """
                UPDATE skills SET
                    success_rate = ROUND(((success_rate * total_runs) + ?) / (total_runs + 1), 4),
                    total_runs = total_runs + 1,
                    reward_multiplier = CASE
                        WHEN ? = 1 THEN MIN(reward_multiplier * 2, 1048576)
                        ELSE MAX(1, reward_multiplier / 2)
                    END,
                    updated_at = ?
                WHERE skill_id = ?
                """,
                (1.0 if success else 0.0, 1 if success else 0, utc_now(), skill_id),
            )
            await self.db.commit()

    async def log_run(self, res: WorkerResult, target: str = "") -> None:
        now = utc_now()
        async with self._write_lock:
            await self.db.execute(
                """
                INSERT INTO run_logs
                (mission_id, worker_type, skill_id, success, latency_ms, summary, error,
                 target, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    res.mission_id,
                    res.worker_type,
                    res.skill_id,
                    1 if res.success else 0,
                    res.latency_ms,
                    res.summary,
                    res.error,
                    target,
                    now,
                ),
            )
            if res.hops:
                await self.db.executemany(
                    """
                    INSERT INTO hop_learnings
                    (mission_id, hop_depth, source, discovered_target, signal_score,
                     extracted_insight, embedded_into_brain, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, 1, ?)
                    """,
                    [
                        (
                            res.mission_id,
                            hop.hop_depth,
                            hop.source,
                            hop.discovered_target,
                            hop.signal_score,
                            hop.extracted_insight,
                            now,
                        )
                        for hop in res.hops
                    ],
                )
            await self.db.commit()

    async def upsert_directive(self, key: str, text: str, confidence: float) -> None:
        async with self._write_lock:
            await self.db.execute(
                """
                INSERT INTO brain_directives (directive_key, directive_text, confidence, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(directive_key) DO UPDATE SET
                    directive_text=excluded.directive_text,
                    confidence=excluded.confidence,
                    updated_at=excluded.updated_at
                """,
                (key, text, float(confidence), utc_now()),
            )
            await self.db.commit()

    async def get_recent_directives(self, limit: int = 8) -> list[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM brain_directives ORDER BY updated_at DESC LIMIT ?", (limit,)
        ) as cur:
            rows = await cur.fetchall()
        return [dict(row) for row in rows]

    async def get_recent_runs(self, limit: int = 15) -> list[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM run_logs ORDER BY id DESC LIMIT ?", (limit,)
        ) as cur:
            rows = await cur.fetchall()
        return [dict(row) for row in rows]

    async def get_recent_hop_learnings(self, limit: int = 12) -> list[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM hop_learnings ORDER BY id DESC LIMIT ?", (limit,)
        ) as cur:
            rows = await cur.fetchall()
        return [dict(row) for row in rows]

    async def log_selector_health(
        self,
        *,
        mission_id: str,
        skill_id: str,
        worker_type: str,
        target: str,
        checks: list[SelectorHealth],
    ) -> None:
        if not checks:
            return
        now = utc_now()
        async with self._write_lock:
            await self.db.executemany(
                """
                INSERT INTO selector_health
                (mission_id, skill_id, worker_type, target, selector, matched,
                 healed_selector, matches, repair_kind, created_at, resolved_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                [
                    (
                        mission_id,
                        skill_id,
                        worker_type,
                        target,
                        check.selector,
                        1 if check.matched else 0,
                        check.healed_selector,
                        check.matches,
                        check.repair_kind,
                        now,
                    )
                    for check in checks
                ],
            )
            await self.db.commit()

    async def get_unresolved_selector_failures(
        self, since_iso: str, limit: int = 200
    ) -> list[dict[str, Any]]:
        async with self.db.execute(
            """
            SELECT * FROM selector_health
            WHERE matched = 0 AND resolved_at IS NULL AND created_at >= ?
              AND (repair_kind IS NULL OR repair_kind = 'structural')
            ORDER BY created_at DESC, id DESC LIMIT ?
            """,
            (since_iso, limit),
        ) as cur:
            rows = await cur.fetchall()
        return [dict(row) for row in rows]

    async def mark_selector_failures_resolved(self, skill_id: str, selectors: list[str]) -> None:
        if not selectors:
            return
        placeholders = ",".join("?" for _ in selectors)
        async with self._write_lock:
            await self.db.execute(
                f"""
                UPDATE selector_health SET resolved_at = ?
                WHERE skill_id = ? AND matched = 0 AND resolved_at IS NULL
                  AND selector IN ({placeholders})
                """,
                (utc_now(), skill_id, *selectors),
            )
            await self.db.commit()

    async def log_bot_action(
        self, bot_name: str, skill_id: str, from_version: int, to_version: int, detail: str
    ) -> None:
        async with self._write_lock:
            await self.db.execute(
                """
                INSERT INTO bot_actions
                (bot_name, skill_id, from_version, to_version, detail, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (bot_name, skill_id, from_version, to_version, detail, utc_now()),
            )
            await self.db.commit()

    async def get_last_bot_action_at(self, bot_name: str, skill_id: str) -> str | None:
        async with self.db.execute(
            """
            SELECT created_at FROM bot_actions
            WHERE bot_name = ? AND skill_id = ? ORDER BY id DESC LIMIT 1
            """,
            (bot_name, skill_id),
        ) as cur:
            row = await cur.fetchone()
        return str(row["created_at"]) if row else None

    async def get_recent_bot_actions(self, limit: int = 10) -> list[dict[str, Any]]:
        async with self.db.execute(
            "SELECT * FROM bot_actions ORDER BY id DESC LIMIT ?", (limit,)
        ) as cur:
            rows = await cur.fetchall()
        return [dict(row) for row in rows]
