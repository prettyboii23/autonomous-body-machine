"""BrainCortex: Gemini v1beta (free AI Studio tier) + Hops & Learn directive embedding."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time

# Free AI Studio mode; must be set before google-genai is imported.
os.environ.setdefault("GOOGLE_GENAI_USE_VERTEXAI", "FALSE")

import httpx2
from google import genai
from google.genai import types as genai_types

from .config import BodyConfig
from .contracts import WorkerResult
from .memory import BodyMemoryStore

logger = logging.getLogger(__name__)

BRAIN_OFFLINE_PREFIX = "[BRAIN-OFFLINE-HEURISTIC]"

# Values an operator may type into a dashboard field to leave an optional key empty.
_PLACEHOLDER_KEYS = frozenset({"", "none", "offline", "unset", "skip", "disabled"})


class BrainCortex:
    """Central reasoning organ: plans, summarizes, and embeds Hop rules body-wide."""

    def __init__(self, memory: BodyMemoryStore, config: BodyConfig) -> None:
        self.memory = memory
        self.config = config
        self._client: genai.Client | None = None
        self._consecutive_failures = 0
        self._circuit_open_until = 0.0
        self._breaker_threshold = 3
        self._breaker_cooldown_sec = 60.0

        gemini_key = config.gemini_api_key.strip()
        if gemini_key.lower() not in _PLACEHOLDER_KEYS:
            self._client = genai.Client(
                api_key=gemini_key,
                vertexai=False,
                http_options=genai_types.HttpOptions(api_version="v1beta"),
            )

        # Optional OpenAI-compatible provider (OpenRouter, Groq, Cerebras, local Ollama...).
        # It runs only when no Gemini key is set, so the Body can use free AI without Google billing.
        llm_key = config.llm_api_key.strip()
        self._llm_api_key = "" if llm_key.lower() in _PLACEHOLDER_KEYS else llm_key
        self._llm_base_url = config.llm_base_url.strip().rstrip("/")
        self._llm_model = config.llm_model.strip()
        self._llm_ready = bool(self._llm_api_key and self._llm_base_url and self._llm_model)

        if self._client is not None:
            self.backend = "gemini"
            self.model_id = config.gemini_model
        elif self._llm_ready:
            self.backend = "openai_compatible"
            self.model_id = self._llm_model
            logger.info("Brain LLM backend: openai_compatible (model=%s).", self.model_id)
        else:
            self.backend = "offline_heuristic"
            self.model_id = "offline-heuristic"
            logger.warning(
                "No GEMINI_API_KEY or LLM_API_KEY set; Brain runs in offline heuristic mode."
            )

    @property
    def online(self) -> bool:
        return self._client is not None or self._llm_ready

    @property
    def circuit_open(self) -> bool:
        return time.monotonic() < self._circuit_open_until

    async def compose(
        self, system_role: str, prompt: str, temperature: float = 0.3
    ) -> str | None:
        """Call Gemini v1beta. Return None when offline, the circuit is open, or the call fails."""
        if not self.online or self.circuit_open:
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
            if self._client is not None:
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
            else:
                text = await asyncio.wait_for(
                    self._call_openai_compatible(full_system, prompt, temperature),
                    timeout=self.config.brain_timeout_sec,
                )
            if not text:
                raise RuntimeError("LLM returned an empty response")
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

    async def _call_openai_compatible(
        self, system_instruction: str, prompt: str, temperature: float
    ) -> str:
        """Call any OpenAI-compatible /chat/completions endpoint (OpenRouter free models, Groq, ...)."""
        headers = {
            "Authorization": f"Bearer {self._llm_api_key}",
            "Content-Type": "application/json",
            "X-Title": "Autonomous Body Machine",
        }
        payload = {
            "model": self._llm_model,
            "messages": [
                {"role": "system", "content": system_instruction},
                {"role": "user", "content": prompt},
            ],
            "temperature": temperature,
        }
        async with httpx2.AsyncClient(timeout=self.config.brain_timeout_sec) as client:
            response = await client.post(
                f"{self._llm_base_url}/chat/completions",
                headers=headers,
                content=json.dumps(payload),
            )
            response.raise_for_status()
            data = response.json()
        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError(f"LLM response had no choices: {str(data)[:200]}")
        content = (choices[0].get("message") or {}).get("content")
        if isinstance(content, list):
            content = "".join(
                str(part.get("text", "")) for part in content if isinstance(part, dict)
            )
        return str(content or "").strip()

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
