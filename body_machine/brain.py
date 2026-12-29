"""BrainCortex: Gemini v1beta (free AI Studio tier) + Hops & Learn directive embedding."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time

# Free AI Studio mode; must be set before google-genai is imported.
os.environ.setdefault("GOOGLE_GENAI_USE_VERTEXAI", "FALSE")

from google import genai
from google.genai import types as genai_types

from .config import BodyConfig
from .contracts import WorkerResult
from .memory import BodyMemoryStore

logger = logging.getLogger(__name__)

BRAIN_OFFLINE_PREFIX = "[BRAIN-OFFLINE-HEURISTIC]"


class BrainCortex:
    """Central reasoning organ: plans, summarizes, and embeds Hop rules body-wide."""

    def __init__(self, memory: BodyMemoryStore, config: BodyConfig) -> None:
        self.memory = memory
        self.config = config
        self.model_id = config.gemini_model
        self._client: genai.Client | None = None
        self._consecutive_failures = 0
        self._circuit_open_until = 0.0
        self._breaker_threshold = 3
        self._breaker_cooldown_sec = 60.0

        if config.gemini_api_key:
            self._client = genai.Client(
                api_key=config.gemini_api_key,
                vertexai=False,
                http_options=genai_types.HttpOptions(api_version="v1beta"),
            )
        else:
            logger.warning("GEMINI_API_KEY not set; Brain runs in offline heuristic mode.")

    @property
    def online(self) -> bool:
        return self._client is not None

    @property
    def circuit_open(self) -> bool:
        return time.monotonic() < self._circuit_open_until

    async def compose(
        self, system_role: str, prompt: str, temperature: float = 0.3
    ) -> str | None:
        """Call Gemini v1beta. Return None when offline, the circuit is open, or the call fails."""
        if self._client is None or self.circuit_open:
            return None

        directives = await self.memory.get_recent_directives(limit=8)
        embedded_context = "\n".join(
            f"- ({d['directive_key']}, conf={float(d['confidence']):.2f}): {d['directive_text']}"
            for d in directives
        )
        full_system = (
            f"{system_role}\n\n"
            "EMBEDDED BODY DIRECTIVES (learned from prior Hops & Workers):\n"
            f"{embedded_context or 'None yet.'}"
        )

        try:
            response = await asyncio.wait_for(
                self._client.aio.models.generate_content(
                    model=self.model_id,
                    contents=prompt,
                    config=genai_types.GenerateContentConfig(
                        system_instruction=full_system,
                        temperature=temperature,
                    ),
                ),
                timeout=self.config.brain_timeout_sec,
            )
            text = (response.text or "").strip()
            if not text:
                raise RuntimeError("Gemini returned an empty response")
            self._consecutive_failures = 0
            self._circuit_open_until = 0.0
            return text
        except Exception as exc:
            self._consecutive_failures += 1
            if self._consecutive_failures >= self._breaker_threshold:
                self._circuit_open_until = time.monotonic() + self._breaker_cooldown_sec
                logger.warning(
                    "Brain circuit opened for %.0fs after %d failures: %s",
                    self._breaker_cooldown_sec,
                    self._consecutive_failures,
                    exc,
                )
            else:
                logger.warning(
                    "Brain call failed (%d/%d): %s",
                    self._consecutive_failures,
                    self._breaker_threshold,
                    exc,
                )
            return None

    async def think(self, system_role: str, prompt: str) -> str:
        """Compose an answer, or return a clearly marked local heuristic when Gemini is unavailable."""
        text = await self.compose(system_role, prompt)
        if text is not None:
            return text
        compact = " ".join(prompt.split())[:240]
        return f"{BRAIN_OFFLINE_PREFIX} processed objective locally: {compact}"

    @staticmethod
    def _heuristic_directive(result: WorkerResult) -> str:
        best = max(result.hops, key=lambda hop: hop.signal_score)
        rule = (
            f"For {result.worker_type} missions, follow high-signal links such as "
            f"{best.discovered_target} found from {best.source} "
            f"(signal {best.signal_score:.2f}). {best.extracted_insight[:180]}"
        )
        return " ".join(rule.split())[:600]

    async def embed_hops_into_body(self, result: WorkerResult) -> str:
        """Distill Hop discoveries into one permanent directive injected into every future call."""
        if not result.hops:
            return "No hops to embed."

        hop_lines = "\n".join(
            f"Hop {hop.hop_depth} ({hop.signal_score:.2f}): {hop.source} -> "
            f"{hop.discovered_target} | {hop.extracted_insight}"
            for hop in result.hops
        )
        distilled = await self.compose(
            system_role=(
                "You are the Brain Cortex of an autonomous 24/7 agent body. "
                "Distill multi-hop discoveries into ONE concise, reusable operational rule "
                "(max 2 sentences) that improves future Playwright scouts and workers."
            ),
            prompt=f"Mission {result.mission_id} discoveries:\n{hop_lines}",
        )
        if not distilled:
            distilled = self._heuristic_directive(result)

        avg_score = sum(hop.signal_score for hop in result.hops) / len(result.hops)
        digest = hashlib.sha1(hop_lines.encode("utf-8")).hexdigest()[:8]
        directive_key = f"hop_rule_{result.worker_type}_{digest}"
        await self.memory.upsert_directive(
            directive_key, " ".join(distilled.split())[:600], round(float(avg_score), 3)
        )
        return distilled
