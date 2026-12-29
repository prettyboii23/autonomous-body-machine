"""WorkerPool: concurrent async workers with self-healing Playwright + Hops & Learn."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

import httpx2
from playwright.async_api import Page

from .brain import BRAIN_OFFLINE_PREFIX, BrainCortex
from .config import BodyConfig
from .contracts import (
    HopNode,
    LinkCandidate,
    MissionRequest,
    SelectorBlock,
    SelectorHealth,
    WorkerResult,
    WorkerSkill,
)
from .memory import BodyMemoryStore
from .selectors import (
    extract_content_blocks,
    extract_links,
    is_http_url,
    keyword_score,
    normalize_url,
    objective_keywords,
    open_browser_page,
    page_aria_snapshot,
    rank_links,
    signal_from_relevance,
    snapshot_gist,
)

logger = logging.getLogger(__name__)

SkillExecutor = Callable[[MissionRequest, WorkerSkill, float], Awaitable[WorkerResult]]


def _focus_keywords(mission: MissionRequest) -> list[str]:
    raw = mission.metadata.get("focus_keywords")
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, str)]
    return []


class WorkerPool:
    """Executes specialized missions concurrently using live Brain-embedded skills."""

    def __init__(self, memory: BodyMemoryStore, brain: BrainCortex, config: BodyConfig) -> None:
        self.memory = memory
        self.brain = brain
        self.config = config
        self._semaphore = asyncio.Semaphore(config.max_concurrent_workers)
        self._browser_semaphore = asyncio.Semaphore(config.playwright_max_concurrent)
        self._executors: dict[str, SkillExecutor] = {
            "playwright_scout_core": self._run_playwright_scout,
            "aria_deep_scout": self._run_aria_deep_scout,
            "hop_navigator_3hop": self._run_hop_navigator,
            "hops_learn_navigator": self._run_hops_learn_navigator,
            "api_webhook_fetcher": self._run_api_webhook,
            "memory_synthesizer_core": self._run_synthesizer,
            "evidence_synthesizer": self._run_evidence_synthesizer,
        }
        self._fallbacks: dict[str, SkillExecutor] = {
            "playwright_scout": self._run_playwright_scout,
            "hop_navigator": self._run_hop_navigator,
            "api_webhook": self._run_api_webhook,
            "synthesizer": self._run_synthesizer,
        }

    async def execute(self, mission: MissionRequest) -> WorkerResult:
        async with self._semaphore:
            started = time.perf_counter()
            skill: WorkerSkill | None = None
            try:
                skill = await self._resolve_skill(mission)
                executor = self._executors.get(skill.skill_id) or self._fallbacks[mission.worker_type]
                result = await executor(mission, skill, started)
            except Exception as exc:
                logger.warning(
                    "Worker %s failed for mission %s: %s",
                    mission.worker_type,
                    mission.mission_id,
                    exc,
                )
                result = WorkerResult(
                    mission_id=mission.mission_id,
                    worker_type=mission.worker_type,
                    skill_id=skill.skill_id if skill is not None else "unresolved",
                    success=False,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    summary=f"Worker {mission.worker_type} failed on {mission.target}",
                    error=f"{type(exc).__name__}: {exc}",
                )

            result = result.model_copy(
                update={"latency_ms": int((time.perf_counter() - started) * 1000)}
            )
            await self.memory.log_run(result, target=mission.target)
            if skill is not None:
                await self.memory.record_skill_outcome(skill.skill_id, result.success)

            # Hops & Learn: every hop-bearing result injects a directive into the whole Brain.
            if result.hops:
                try:
                    directive = await self.brain.embed_hops_into_body(result)
                    result = result.model_copy(
                        update={"raw_signals": {**result.raw_signals, "brain_directive": directive}}
                    )
                except Exception as exc:
                    logger.warning("Hop embedding failed for %s: %s", mission.mission_id, exc)
            return result

    async def _resolve_skill(self, mission: MissionRequest) -> WorkerSkill:
        requested = mission.metadata.get("skill_id")
        if isinstance(requested, str) and requested.strip():
            skill = await self.memory.get_skill_by_id(requested.strip())
            if skill.worker_type != mission.worker_type:
                raise ValueError(
                    f"skill_id={skill.skill_id} belongs to worker_type={skill.worker_type}, "
                    f"not {mission.worker_type}"
                )
            return skill
        return await self.memory.get_skill(mission.worker_type)

    @asynccontextmanager
    async def _browser_page(self) -> AsyncIterator[Page]:
        async with self._browser_semaphore:
            async with open_browser_page(self.config) as page:
                yield page

    async def _goto(self, page: Page, url: str) -> None:
        await page.goto(
            url, wait_until="domcontentloaded", timeout=self.config.playwright_timeout_ms
        )

    async def _collect_page(
        self, page: Page, mission: MissionRequest, skill: WorkerSkill, page_url: str
    ) -> tuple[str, str, list[SelectorBlock], list[SelectorHealth], list[dict[str, str]]]:
        title = await page.title()
        snapshot = await page_aria_snapshot(page, self.config.max_snapshot_chars)
        blocks, content_checks = await extract_content_blocks(
            page, skill.selectors, settle_ms=self.config.playwright_settle_ms
        )
        links, link_checks = await extract_links(
            page,
            skill.selectors,
            settle_ms=self.config.playwright_settle_ms,
            limit=self.config.max_links,
        )
        checks = [*content_checks, *link_checks]
        await self.memory.log_selector_health(
            mission_id=mission.mission_id,
            skill_id=skill.skill_id,
            worker_type=skill.worker_type,
            target=page_url,
            checks=checks,
        )
        return title, snapshot, blocks, checks, links

    @staticmethod
    def _role(skill: WorkerSkill, label: str) -> str:
        return f"{label} ({skill.skill_id} v{skill.version}): {skill.instructions}"

    @staticmethod
    def _format_blocks(blocks: list[SelectorBlock], limit: int = 4, chars: int = 320) -> str:
        lines: list[str] = []
        for block in blocks[:limit]:
            label = block.selector
            if block.healed:
                label = f"{block.selector} (healed from {block.original_selector})"
            snippet = block.text or block.aria_snapshot
            lines.append(f"[{label}] {snippet[:chars]}")
        return "\n".join(lines) if lines else "No content blocks matched."

    @staticmethod
    def _format_links(links: list[LinkCandidate], limit: int = 8) -> str:
        if not links:
            return "No http(s) links discovered."
        return "\n".join(
            f"- ({link.score:.2f}) {link.text[:90]} -> {link.href}" for link in links[:limit]
        )

    @staticmethod
    def _selector_report(checks: list[SelectorHealth]) -> list[dict[str, Any]]:
        return [check.model_dump() for check in checks]

    def _scout_signals(
        self,
        title: str,
        snapshot: str,
        blocks: list[SelectorBlock],
        checks: list[SelectorHealth],
        links: list[dict[str, str]],
        ranked: list[LinkCandidate],
    ) -> dict[str, Any]:
        return {
            "title": title,
            "aria_snapshot": snapshot[:1500],
            "blocks": [block.model_dump() for block in blocks[:8]],
            "links_found": len(links),
            "top_links": [candidate.model_dump() for candidate in ranked[:8]],
            "selector_report": self._selector_report(checks),
            "healed_selectors": sum(1 for check in checks if check.healed_selector),
            "failed_selectors": sum(
                1 for check in checks if not check.matched and not check.healed_selector
            ),
        }

    @staticmethod
    def _scout_prompt(
        mission: MissionRequest,
        title: str,
        snapshot: str,
        blocks: list[SelectorBlock],
        ranked: list[LinkCandidate],
    ) -> str:
        prompt = (
            f"Objective: {mission.objective}\n"
            f"Target: {mission.target}\n"
            f"Page title: {title}\n"
            f"ARIA SNAPSHOT (first 2400 chars):\n{snapshot[:2400]}\n\n"
            "EXTRACTED BLOCKS (self-healing selectors):\n"
            f"{WorkerPool._format_blocks(blocks)}\n\n"
            "TOP LINKS BY OBJECTIVE RELEVANCE:\n"
            f"{WorkerPool._format_links(ranked)}\n\n"
            "Return a compact, high-signal briefing of what this page offers for the objective."
        )
        return prompt[:7000]

    # ------------------------------------------------------------------
    # playwright_scout handlers
    # ------------------------------------------------------------------

    async def _run_playwright_scout(
        self, mission: MissionRequest, skill: WorkerSkill, t0: float
    ) -> WorkerResult:
        async with self._browser_page() as page:
            await self._goto(page, mission.target)
            title, snapshot, blocks, checks, links = await self._collect_page(
                page, mission, skill, mission.target
            )
        keywords = objective_keywords(mission.objective)
        ranked = rank_links(links, keywords)
        summary = await self.brain.think(
            system_role=self._role(skill, "Playwright Scout Skill"),
            prompt=self._scout_prompt(mission, title, snapshot, blocks, ranked),
        )
        return WorkerResult(
            mission_id=mission.mission_id,
            worker_type=mission.worker_type,
            skill_id=skill.skill_id,
            success=True,
            latency_ms=int((time.perf_counter() - t0) * 1000),
            summary=summary,
            raw_signals=self._scout_signals(title, snapshot, blocks, checks, links, ranked),
        )

    async def _run_aria_deep_scout(
        self, mission: MissionRequest, skill: WorkerSkill, t0: float
    ) -> WorkerResult:
        """New skill: ARIA snapshot + self-healing blocks + best-link Hop for Hops & Learn."""
        async with self._browser_page() as page:
            await self._goto(page, mission.target)
            title, snapshot, blocks, checks, links = await self._collect_page(
                page, mission, skill, mission.target
            )
        keywords = objective_keywords(mission.objective)
        ranked = rank_links(links, keywords)
        hops: list[HopNode] = []
        if ranked:
            best = ranked[0]
            page_text = " ".join([title, *(block.text for block in blocks), snapshot[:2000]])
            page_relevance = keyword_score(page_text, keywords)
            signal = signal_from_relevance(max(best.score, round(page_relevance * 0.8, 3)))
            insight = (
                f"'{title[:80]}' exposed {len(links)} link(s) and {len(blocks)} content block(s); "
                f"best objective match '{best.text[:70]}' "
                f"(link {best.score:.2f}, page {page_relevance:.2f}). "
                f"Gist: {snapshot_gist(snapshot, fallback=blocks[0].text if blocks else title)}"
            )
            hops.append(
                HopNode(
                    hop_depth=1,
                    source=mission.target,
                    discovered_target=best.href,
                    signal_score=signal,
                    extracted_insight=insight[:400],
                )
            )
        summary = await self.brain.think(
            system_role=self._role(skill, "ARIA Deep Scout Skill"),
            prompt=self._scout_prompt(mission, title, snapshot, blocks, ranked),
        )
        signals = self._scout_signals(title, snapshot, blocks, checks, links, ranked)
        signals.update({"objective_keywords": keywords, "emitted_hop": bool(hops)})
        return WorkerResult(
            mission_id=mission.mission_id,
            worker_type=mission.worker_type,
            skill_id=skill.skill_id,
            success=True,
            latency_ms=int((time.perf_counter() - t0) * 1000),
            summary=summary,
            hops=hops,
            raw_signals=signals,
        )

    # ------------------------------------------------------------------
    # hop_navigator handlers
    # ------------------------------------------------------------------

    async def _run_hop_navigator(
        self, mission: MissionRequest, skill: WorkerSkill, t0: float
    ) -> WorkerResult:
        return await self._navigate_hops(mission, skill, t0, label="Hop Navigator Skill")

    async def _run_hops_learn_navigator(
        self, mission: MissionRequest, skill: WorkerSkill, t0: float
    ) -> WorkerResult:
        """New skill: real multi-hop ARIA navigation whose HopNodes feed embed_hops_into_body."""
        return await self._navigate_hops(mission, skill, t0, label="Hops & Learn Navigator Skill")

    async def _navigate_hops(
        self, mission: MissionRequest, skill: WorkerSkill, t0: float, *, label: str
    ) -> WorkerResult:
        current_url = normalize_url(mission.target)
        if not is_http_url(current_url):
            raise ValueError(f"{skill.skill_id} requires an http(s) target, got {mission.target!r}")
        keywords = objective_keywords(mission.objective, extra=_focus_keywords(mission))
        visited: set[str] = set()
        hops: list[HopNode] = []
        pages_scanned = 0
        last_snapshot = ""

        async with self._browser_page() as page:
            for depth in range(1, mission.max_hops + 1):
                if current_url in visited:
                    break
                visited.add(current_url)
                await self._goto(page, current_url)
                title, snapshot, blocks, _checks, links = await self._collect_page(
                    page, mission, skill, current_url
                )
                pages_scanned += 1
                last_snapshot = snapshot
                ranked = rank_links(links, keywords, exclude=visited)
                if not ranked:
                    break
                best = ranked[0]
                gist = snapshot_gist(snapshot, fallback=blocks[0].text if blocks else title)
                insight = (
                    f"Depth {depth} on '{title[:70]}' exposed {len(ranked)} fresh link(s); "
                    f"top match '{best.text[:70]}' (relevance {best.score:.2f}). Gist: {gist}"
                )
                hops.append(
                    HopNode(
                        hop_depth=depth,
                        source=current_url,
                        discovered_target=best.href,
                        signal_score=signal_from_relevance(best.score),
                        extracted_insight=insight[:400],
                    )
                )
                current_url = best.href

        hop_lines = "\n".join(
            f"- Hop {hop.hop_depth}: {hop.source} -> {hop.discovered_target} "
            f"({hop.signal_score:.2f}) {hop.extracted_insight[:180]}"
            for hop in hops
        )
        prompt = (
            f"Objective: {mission.objective}\n"
            f"Target: {mission.target}\n"
            f"Pages scanned: {pages_scanned}; hops recorded: {len(hops)}\n"
            f"{hop_lines or 'No outbound http links were discovered.'}\n\n"
            f"LAST ARIA SNAPSHOT (first 1600 chars):\n{last_snapshot[:1600]}\n\n"
            "Summarize the route and what the next mission should explore."
        )
        summary = await self.brain.think(
            system_role=self._role(skill, label), prompt=prompt[:7000]
        )
        return WorkerResult(
            mission_id=mission.mission_id,
            worker_type=mission.worker_type,
            skill_id=skill.skill_id,
            success=True,
            latency_ms=int((time.perf_counter() - t0) * 1000),
            summary=summary,
            hops=hops,
            raw_signals={
                "pages_scanned": pages_scanned,
                "hops_recorded": len(hops),
                "objective_keywords": keywords,
                "last_aria_snapshot": last_snapshot[:1200],
            },
        )

    # ------------------------------------------------------------------
    # api_webhook handler
    # ------------------------------------------------------------------

    async def _run_api_webhook(
        self, mission: MissionRequest, skill: WorkerSkill, t0: float
    ) -> WorkerResult:
        if not is_http_url(mission.target):
            raise ValueError(f"api_webhook requires an http(s) target, got {mission.target!r}")
        async with httpx2.AsyncClient(timeout=15.0, follow_redirects=True) as client:
            response = await client.get(
                mission.target, headers={"User-Agent": "AutonomousBodyMachine/2026.12"}
            )
            response.raise_for_status()
            body_text = response.text
        snippet = body_text[:1500]
        summary = await self.brain.think(
            system_role=self._role(skill, "API/Webhook Skill"),
            prompt=(
                f"Objective: {mission.objective}\nHTTP {response.status_code} body:\n{snippet}"
            )[:7000],
        )
        return WorkerResult(
            mission_id=mission.mission_id,
            worker_type=mission.worker_type,
            skill_id=skill.skill_id,
            success=True,
            latency_ms=int((time.perf_counter() - t0) * 1000),
            summary=summary,
            raw_signals={
                "status_code": response.status_code,
                "bytes": len(response.content),
                "content_type": response.headers.get("content-type", ""),
            },
        )

    # ------------------------------------------------------------------
    # synthesizer handlers
    # ------------------------------------------------------------------

    async def _run_synthesizer(
        self, mission: MissionRequest, skill: WorkerSkill, t0: float
    ) -> WorkerResult:
        recent_runs = await self.memory.get_recent_runs(limit=10)
        recent_hops = await self.memory.get_recent_hop_learnings(limit=8)
        compact_hops = [
            {
                key: hop[key]
                for key in (
                    "hop_depth",
                    "source",
                    "discovered_target",
                    "signal_score",
                    "extracted_insight",
                )
            }
            for hop in recent_hops
        ]
        summary = await self.brain.think(
            system_role=self._role(skill, "Memory Synthesizer"),
            prompt=(
                f"Objective: {mission.objective}\n"
                f"Recent runs:\n{json.dumps(recent_runs, indent=2)[:2500]}\n"
                f"Recent hop learnings:\n{json.dumps(compact_hops, indent=2)[:2000]}"
            )[:7000],
        )
        directive = summary
        if directive.startswith(BRAIN_OFFLINE_PREFIX):
            ok = sum(1 for run in recent_runs if run["success"])
            targets = ", ".join(sorted({hop["discovered_target"] for hop in recent_hops[:5]}))
            directive = (
                f"Heuristic body digest: {ok}/{len(recent_runs)} recent runs succeeded across "
                f"{len(recent_hops)} stored hops. Revisit high-signal targets: "
                f"{targets[:240] or 'none yet'}."
            )
        await self.memory.upsert_directive("body_synthesis_latest", directive[:600], 0.92)
        return WorkerResult(
            mission_id=mission.mission_id,
            worker_type=mission.worker_type,
            skill_id=skill.skill_id,
            success=True,
            latency_ms=int((time.perf_counter() - t0) * 1000),
            summary=summary,
            raw_signals={
                "directive_key": "body_synthesis_latest",
                "runs_considered": len(recent_runs),
                "hops_considered": len(recent_hops),
            },
        )

    async def _run_evidence_synthesizer(
        self, mission: MissionRequest, skill: WorkerSkill, t0: float
    ) -> WorkerResult:
        """New skill: reopen recent hop targets in Playwright, then synthesize a grounded directive."""
        learnings = await self.memory.get_recent_hop_learnings(limit=12)
        seeds: list[str] = []
        if is_http_url(mission.target):
            seeds.append(normalize_url(mission.target))
        for row in learnings:
            for field in ("discovered_target", "source"):
                url = normalize_url(str(row.get(field) or ""))
                if is_http_url(url) and url not in seeds:
                    seeds.append(url)
                if len(seeds) >= 3:
                    break
            if len(seeds) >= 3:
                break

        evidence: list[dict[str, Any]] = []
        checks_report: list[dict[str, Any]] = []
        if seeds:
            async with self._browser_page() as page:
                for url in seeds:
                    try:
                        await self._goto(page, url)
                        title, snapshot, blocks, checks, _links = await self._collect_page(
                            page, mission, skill, url
                        )
                        evidence.append(
                            {
                                "url": url,
                                "title": title,
                                "aria_excerpt": snapshot[:900],
                                "blocks": [block.text for block in blocks if block.text][:3],
                            }
                        )
                        checks_report.extend(self._selector_report(checks))
                    except Exception as exc:
                        logger.warning("Evidence synthesizer could not open %s: %s", url, exc)
                        evidence.append(
                            {"url": url, "error": f"{type(exc).__name__}: {exc}"[:200]}
                        )

        ok_pages = sum(1 for item in evidence if "error" not in item)
        hop_lines = "\n".join(
            f"- Hop {hop['hop_depth']} ({float(hop['signal_score']):.2f}): "
            f"{hop['source']} -> {hop['discovered_target']} | "
            f"{str(hop['extracted_insight'])[:140]}"
            for hop in learnings[:8]
        )
        evidence_lines = "\n\n".join(
            f"URL: {item['url']}\nTitle: {item.get('title', '')}\n"
            f"ARIA: {item.get('aria_excerpt', '')[:700]}\n"
            f"Blocks: {' | '.join(item.get('blocks', []))[:500]}"
            for item in evidence
            if "error" not in item
        )
        prompt = (
            f"Objective: {mission.objective}\n"
            f"RECENT HOP LEARNINGS:\n{hop_lines or 'None yet.'}\n\n"
            f"LIVE EVIDENCE FROM {ok_pages} PAGE(S):\n"
            f"{evidence_lines or 'No evidence pages could be opened.'}\n\n"
            "Write ONE reusable Brain directive (max 2 sentences) that captures what the body should do next."
        )[:7000]
        summary = await self.brain.think(
            system_role=self._role(skill, "Evidence Synthesizer"), prompt=prompt
        )
        directive = summary
        if directive.startswith(BRAIN_OFFLINE_PREFIX):
            titles = "; ".join(
                str(item.get("title") or item["url"]) for item in evidence if "error" not in item
            )
            directive = (
                f"Heuristic evidence digest: opened {ok_pages}/{len(seeds)} evidence page(s) "
                f"({titles[:240] or 'none'}) over {len(learnings)} stored hops. Keep prioritising "
                "the highest-signal hop targets for the current objective."
            )
        directive = " ".join(directive.split())[:600]
        confidence = round(min(1.0, 0.6 + 0.1 * ok_pages), 3)
        await self.memory.upsert_directive("body_synthesis_latest", directive, confidence)
        return WorkerResult(
            mission_id=mission.mission_id,
            worker_type=mission.worker_type,
            skill_id=skill.skill_id,
            success=True,
            latency_ms=int((time.perf_counter() - t0) * 1000),
            summary=summary,
            raw_signals={
                "directive_key": "body_synthesis_latest",
                "directive_text": directive,
                "confidence": confidence,
                "evidence": evidence,
                "selector_report": checks_report,
                "hops_considered": len(learnings),
                "brain_online": self.brain.online,
            },
        )
