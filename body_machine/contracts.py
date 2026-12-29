"""Strict Pydantic v2 contracts shared by the Brain, Workers, Lil Bots, and Dual Bridge."""

from __future__ import annotations

import secrets
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

WorkerType = Literal["playwright_scout", "hop_navigator", "api_webhook", "synthesizer"]
WORKER_TYPES: tuple[str, ...] = ("playwright_scout", "hop_navigator", "api_webhook", "synthesizer")


class StrictModel(BaseModel):
    """Base contract: strict types and no fields outside the declared schema."""

    model_config = ConfigDict(strict=True, extra="forbid")


class WorkerSkill(StrictModel):
    skill_id: str = Field(min_length=1, max_length=120)
    worker_type: WorkerType
    version: int = Field(default=1, ge=1)
    instructions: str = Field(min_length=1, max_length=4000)
    selectors: list[str] = Field(default_factory=list)
    success_rate: float = Field(default=1.0, ge=0.0, le=1.0)
    total_runs: int = Field(default=0, ge=0)
    reward_multiplier: int = Field(default=1, ge=1)
    updated_at: str


class MissionRequest(StrictModel):
    mission_id: str = Field(default_factory=lambda: f"msn_{secrets.token_hex(6)}")
    worker_type: WorkerType
    target: str
    objective: str
    max_hops: int = Field(default=3, ge=1, le=5)
    metadata: dict[str, Any] = Field(default_factory=dict)


class HopNode(StrictModel):
    hop_depth: int = Field(ge=1)
    source: str
    discovered_target: str
    signal_score: float = Field(ge=0.0, le=1.0)
    extracted_insight: str


class WorkerResult(StrictModel):
    mission_id: str
    worker_type: str
    skill_id: str
    success: bool
    latency_ms: int
    summary: str
    hops: list[HopNode] = Field(default_factory=list)
    raw_signals: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None


class PeerAISyncPayload(StrictModel):
    peer_ai_name: str = Field(min_length=1, max_length=120)
    action: Literal["register_skill", "patch_skill", "enqueue_mission", "inject_learning"]
    payload: dict[str, Any]


class SkillPatch(StrictModel):
    """Partial patch accepted by peer-sync `patch_skill` (version bumps when omitted)."""

    skill_id: str | None = Field(default=None, min_length=1, max_length=120)
    worker_type: WorkerType | None = None
    instructions: str | None = Field(default=None, min_length=1, max_length=4000)
    selectors: list[str] | None = None
    success_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    total_runs: int | None = Field(default=None, ge=0)
    reward_multiplier: int | None = Field(default=None, ge=1)
    version: int | None = Field(default=None, ge=1)


class LearningInjection(StrictModel):
    text: str = Field(min_length=1, max_length=2000)
    key: str | None = Field(default=None, min_length=1, max_length=120)
    confidence: float = Field(default=0.9, ge=0.0, le=1.0)


class SelectorHealth(StrictModel):
    """Outcome of one selector check (original match, runtime heal, or failure).

    repair_kind separates structural repairs (the page kept the element but renamed IDs/classes;
    safe for SelectorHealerBot to persist) from semantic fallbacks (the selector simply does not
    apply on this page; runtime-only, never patched into the skill).
    """

    selector: str
    matched: bool
    healed_selector: str | None = None
    matches: int = Field(default=0, ge=0)
    repair_kind: Literal["structural", "semantic"] | None = None


class SelectorBlock(StrictModel):
    """Text and ARIA snapshot extracted through a working or self-healed selector."""

    selector: str
    original_selector: str
    healed: bool
    text: str
    aria_snapshot: str


class LinkCandidate(StrictModel):
    text: str
    href: str
    score: float = Field(ge=0.0, le=1.0)


class HeartSnapshot(StrictModel):
    beats: int
    started_at: str
    last_beat_at: str
    queued_missions: int
    completed_missions: int
    failed_missions: int
    last_optimization: list[str] = Field(default_factory=list)
    interval_sec: float
    batch_size: int
    optimizer_every_beats: int
