"""Durable-learning snapshot helpers: export and merge skills + Brain directives.

Used by the bridge's ``/bridge/snapshot`` route and the boot-time restore from
the public ``memory`` branch. Kept separate from BodyMemoryStore so the SQLite
store stays unchanged.
"""

from __future__ import annotations

import logging
from typing import Any

from .contracts import WorkerSkill
from .memory import BodyMemoryStore, utc_now

logger = logging.getLogger(__name__)

SNAPSHOT_SCHEMA = "abm-memory-snapshot/1"


async def export_snapshot(memory: BodyMemoryStore) -> dict[str, Any]:
    """Export durable learning (skills + Brain directives) for backup off the ephemeral disk."""
    skills = [skill.model_dump() for skill in await memory.list_skills()]
    async with memory.db.execute(
        "SELECT directive_key, directive_text, confidence, updated_at "
        "FROM brain_directives ORDER BY updated_at DESC LIMIT 200"
    ) as cur:
        directives = [dict(row) for row in await cur.fetchall()]
    return {
        "schema": SNAPSHOT_SCHEMA,
        "exported_at": utc_now(),
        "skills": skills,
        "directives": directives,
    }


async def import_snapshot(memory: BodyMemoryStore, snapshot: dict[str, Any]) -> dict[str, int]:
    """Merge a snapshot into this database. Newer skills and directives win; nothing is deleted."""
    restored_skills = 0
    restored_directives = 0
    known_skills: dict[str, WorkerSkill] = {s.skill_id: s for s in await memory.list_skills()}
    raw_skills = snapshot.get("skills", [])
    if not isinstance(raw_skills, list):
        raw_skills = []
    for raw in raw_skills:
        try:
            skill = WorkerSkill(**raw)
        except Exception as exc:
            logger.warning("Snapshot: skipped invalid skill entry: %s", exc)
            continue
        current = known_skills.get(skill.skill_id)
        if current is not None:
            snapshot_rank = (skill.version, skill.total_runs, skill.updated_at)
            current_rank = (current.version, current.total_runs, current.updated_at)
            if snapshot_rank <= current_rank:
                continue
        await memory.upsert_skill(skill)
        known_skills[skill.skill_id] = skill
        restored_skills += 1

    known_directives = {
        str(row["directive_key"]): str(row.get("updated_at", ""))
        for row in await memory.get_recent_directives(limit=500)
    }
    raw_directives = snapshot.get("directives", [])
    if not isinstance(raw_directives, list):
        raw_directives = []
    for raw in raw_directives:
        if not isinstance(raw, dict):
            continue
        key = str(raw.get("directive_key", "")).strip()[:120]
        text = str(raw.get("directive_text", "")).strip()[:2000]
        if not key or not text:
            continue
        updated_at = str(raw.get("updated_at", "")).strip() or utc_now()
        if key in known_directives and known_directives[key] >= updated_at:
            continue
        try:
            confidence = float(raw.get("confidence", 0.6))
        except (TypeError, ValueError):
            confidence = 0.6
        confidence = max(0.0, min(1.0, confidence))
        await memory.upsert_directive(key, text, confidence)
        known_directives[key] = updated_at
        restored_directives += 1
    return {"skills": restored_skills, "directives": restored_directives}
