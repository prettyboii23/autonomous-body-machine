"""Lil Bots: SelectorHealerBot (new) and PromptRefinerBot, orchestrated by MicroOptimizerBots."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from .brain import BrainCortex
from .config import BodyConfig
from .memory import BodyMemoryStore, utc_now
from .selectors import heal_selector, open_browser_page, selector_matches

logger = logging.getLogger(__name__)


def _dedupe(values: list[str]) -> list[str]:
    seen: list[str] = []
    for value in values:
        if value not in seen:
            seen.append(value)
    return seen


def _append_instruction_note(instructions: str, note: str, limit: int = 1500) -> str:
    """Append a short heal note when there is room; never truncate existing instructions."""
    if note in instructions:
        return instructions
    if limit - len(instructions) - 3 < len(note):
        return instructions
    return f"{instructions} | {note}"


class SelectorHealerBot:
    """Detect broken DOM selectors from telemetry and patch them by live-probing the failing page."""

    name = "SelectorHealerBot"

    def __init__(self, memory: BodyMemoryStore, config: BodyConfig) -> None:
        self.memory = memory
        self.config = config

    async def run(self) -> list[tuple[str, str]]:
        since = (
            datetime.now(timezone.utc) - timedelta(hours=self.config.bot_selector_lookback_hours)
        ).isoformat()
        failures = await self.memory.get_unresolved_selector_failures(since_iso=since, limit=200)
        if not failures:
            return []

        # Group unresolved failures by (skill, target), newest first, keeping selector order.
        groups: dict[tuple[str, str], list[str]] = {}
        for row in failures:
            target = str(row["target"])
            if not target.startswith(("http://", "https://")):
                continue
            bucket = groups.setdefault((str(row["skill_id"]), target), [])
            selector = str(row["selector"])
            if selector not in bucket:
                bucket.append(selector)

        results: list[tuple[str, str]] = []
        probed_skills = 0
        for (skill_id, target), failed_selectors in groups.items():
            if probed_skills >= self.config.bot_max_skills_per_cycle:
                break
            try:
                skill = await self.memory.get_skill_by_id(skill_id)
            except KeyError:
                continue
            active_failures = [
                selector for selector in failed_selectors if selector in skill.selectors
            ][:6]
            if not active_failures:
                continue  # already healed/removed by an earlier patch

            probed_skills += 1
            healed_map, already_ok = await self._probe_target(target, active_failures)
            if already_ok:
                # Transient miss: the selector works now, so close those telemetry rows.
                await self.memory.mark_selector_failures_resolved(skill_id, already_ok)

            replacements: dict[str, str] = {
                old: new for old, new in healed_map.items() if isinstance(new, str) and new
            }
            if not replacements:
                continue

            new_selectors = _dedupe(
                [replacements.get(selector, selector) for selector in skill.selectors]
            )
            note = (
                "Self-healed selectors: "
                + "; ".join(f"{old} -> {new}" for old, new in replacements.items())
                + "."
            )
            patched = skill.model_copy(
                update={
                    "version": skill.version + 1,
                    "selectors": new_selectors,
                    "instructions": _append_instruction_note(skill.instructions, note),
                    "updated_at": utc_now(),
                }
            )
            await self.memory.upsert_skill(patched)
            await self.memory.mark_selector_failures_resolved(skill_id, list(replacements.keys()))
            await self.memory.log_bot_action(
                self.name, skill_id, skill.version, patched.version, note
            )
            message = (
                f"{self.name}: {skill_id} v{skill.version} -> v{patched.version} on {target}; {note}"
            )
            logger.info(message)
            results.append((skill_id, message))
        return results

    async def _probe_target(
        self, target: str, selectors: list[str]
    ) -> tuple[dict[str, str | None], list[str]]:
        healed: dict[str, str | None] = {}
        already_ok: list[str] = []
        try:
            async with open_browser_page(self.config) as page:
                try:
                    await page.goto(
                        target,
                        wait_until="domcontentloaded",
                        timeout=self.config.playwright_timeout_ms,
                    )
                except Exception as exc:
                    logger.warning("%s could not open %s: %s", self.name, target, exc)
                    return {}, []
                for selector in selectors:
                    if await selector_matches(page, selector) > 0:
                        already_ok.append(selector)
                        continue
                    # Persist structural repairs only: a selector that simply does not apply
                    # on this page (semantic-only fallback) must never be patched away.
                    candidate, _matches, _kind = await heal_selector(
                        page, selector, allow_semantic=False
                    )
                    healed[selector] = candidate
        except Exception as exc:
            logger.warning("%s browser probe failed for %s: %s", self.name, target, exc)
            return {}, []
        return healed, already_ok


class PromptRefinerBot:
    """Rewrite instructions for skills with fresh failures (only when Gemini is online)."""

    name = "PromptRefinerBot"

    def __init__(self, memory: BodyMemoryStore, brain: BrainCortex, config: BodyConfig) -> None:
        self.memory = memory
        self.brain = brain
        self.config = config

    async def run(self, skip_skill_ids: set[str]) -> list[tuple[str, str]]:
        results: list[tuple[str, str]] = []
        recent_runs = await self.memory.get_recent_runs(limit=self.config.bot_lookback_runs)
        for skill in await self.memory.list_skills():
            if skill.skill_id in skip_skill_ids:
                continue
            skill_runs = [run for run in recent_runs if run["skill_id"] == skill.skill_id]
            failures = [run for run in skill_runs if run["success"] == 0]
            if not failures:
                continue
            latest_failure = max(str(run["created_at"]) for run in failures)
            last_refined = await self.memory.get_last_bot_action_at(self.name, skill.skill_id)
            if last_refined is not None and last_refined >= latest_failure:
                continue  # no new failure evidence since the last refinement

            error_context = "\n".join(
                f"- {(run['error'] or run['summary'])[:220]}" for run in failures[:5]
            )
            upgraded = await self.brain.compose(
                system_role=(
                    "You are a Lil Bot (Skill Optimizer). Rewrite the worker skill instructions "
                    "to fix the observed failures while keeping it concise and actionable. "
                    "Reply with the new instructions only, max 110 words."
                ),
                prompt=(
                    f"Skill ID: {skill.skill_id} (v{skill.version}, worker_type={skill.worker_type}, "
                    f"success_rate={skill.success_rate:.2f})\n"
                    f"Current Instructions: {skill.instructions}\n"
                    f"Recent Failures:\n{error_context}"
                ),
            )
            if not upgraded:
                continue  # Brain offline or circuit open; retry later at zero API cost.

            patched = skill.model_copy(
                update={
                    "version": skill.version + 1,
                    "instructions": upgraded[:1200],
                    "updated_at": utc_now(),
                }
            )
            await self.memory.upsert_skill(patched)
            detail = (
                f"Refined instructions from {len(failures)} recent failure(s); "
                f"success_rate={skill.success_rate:.2f}."
            )
            await self.memory.log_bot_action(
                self.name, skill.skill_id, skill.version, patched.version, detail
            )
            message = (
                f"{self.name}: {skill.skill_id} v{skill.version} -> v{patched.version} ({detail})"
            )
            logger.info(message)
            results.append((skill.skill_id, message))
        return results


class MicroOptimizerBots:
    """Facade that runs every Lil Bot once per optimization cycle, never concurrently."""

    def __init__(self, memory: BodyMemoryStore, brain: BrainCortex, config: BodyConfig) -> None:
        self.memory = memory
        self.brain = brain
        self.config = config
        self.selector_healer = SelectorHealerBot(memory, config)
        self.prompt_refiner = PromptRefinerBot(memory, brain, config)
        self.bot_names: list[str] = [self.selector_healer.name, self.prompt_refiner.name]
        self._lock = asyncio.Lock()

    async def run_optimization_cycle(self) -> list[str]:
        async with self._lock:
            improvements: list[str] = []
            healed: set[str] = set()

            try:
                healer_results = await self.selector_healer.run()
            except Exception as exc:
                logger.warning("SelectorHealerBot cycle failed: %s", exc)
                healer_results = []
            for skill_id, message in healer_results:
                healed.add(skill_id)
                improvements.append(message)

            try:
                refiner_results = await self.prompt_refiner.run(skip_skill_ids=healed)
            except Exception as exc:
                logger.warning("PromptRefinerBot cycle failed: %s", exc)
                refiner_results = []
            improvements.extend(message for _, message in refiner_results)
            return improvements
