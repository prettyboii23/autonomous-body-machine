"""Dual Bridge: FastAPI REST (Bridge A) + FastMCP Streamable HTTP at /mcp (Bridge B)."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

import httpx2
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import ValidationError

from . import __version__
from .bots import MicroOptimizerBots
from .brain import BrainCortex
from .config import BodyConfig, load_config
from .contracts import (
    WORKER_TYPES,
    LearningInjection,
    MissionRequest,
    PeerAISyncPayload,
    SkillPatch,
    WorkerResult,
    WorkerSkill,
    WorkerType,
)
from .heart import HeartPulse
from .memory import BodyMemoryStore, utc_now
from .oidc import GitHubOidcGuard
from .snapshots import export_snapshot, import_snapshot
from .workers import WorkerPool

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("body_machine.bridge")

PEER_NAME = "Buffy (Freebuff Co-Architect)"


class BridgeAuthGuard:
    """Stores only the SHA-256 hash of the bridge key and verifies it in constant time."""

    def __init__(self, raw_key: str) -> None:
        if not raw_key:
            raw_key = secrets.token_urlsafe(32)
            # Printed once so a local/first-boot operator can call the bridge.
            # Set DUAL_BRIDGE_API_KEY in production so the key is stable and never printed.
            logger.warning(
                "DUAL_BRIDGE_API_KEY not set. Generated ephemeral session key: %s", raw_key
            )
        self._key_hash = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()

    def verify(self, provided_key: str | None) -> bool:
        if not provided_key:
            return False
        candidate_hash = hashlib.sha256(provided_key.encode("utf-8")).hexdigest()
        return hmac.compare_digest(self._key_hash, candidate_hash)


class ApiKeyASGIMiddleware:
    """Pure ASGI guard for /mcp: every request needs x-api-key or a GitHub OIDC bearer token."""

    def __init__(
        self,
        app: Any,
        auth_guard: BridgeAuthGuard,
        oidc_guard: GitHubOidcGuard | None = None,
    ) -> None:
        self.app = app
        self.auth_guard = auth_guard
        self.oidc_guard = oidc_guard

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            provided: str | None = None
            authorization: str | None = None
            for key, value in scope.get("headers", []):
                lower = key.lower()
                if lower == b"x-api-key":
                    provided = value.decode("latin-1")
                elif lower == b"authorization":
                    authorization = value.decode("latin-1")
            authorized = self.auth_guard.verify(provided)
            if not authorized and self.oidc_guard is not None:
                authorized = self.oidc_guard.verify_authorization(authorization)
            if not authorized:
                payload = json.dumps(
                    {"detail": "Invalid or missing x-api-key or GitHub OIDC token for /mcp"}
                ).encode("utf-8")
                await send(
                    {
                        "type": "http.response.start",
                        "status": 401,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"content-length", str(len(payload)).encode("ascii")),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": payload})
                return
        await self.app(scope, receive, send)


def _validation_detail(exc: ValidationError, context: str) -> str:
    parts: list[str] = []
    for error in exc.errors()[:6]:
        location = ".".join(str(item) for item in error.get("loc", ())) or "payload"
        parts.append(f"{location}: {error.get('msg', 'invalid value')}")
    return f"{context}: " + "; ".join(parts)


def create_app(config: BodyConfig | None = None) -> FastAPI:
    """Build one complete Body (Brain, Heart, Workers, Lil Bots, Dual Bridge) as a FastAPI app."""
    config = config or load_config()

    memory = BodyMemoryStore(db_path=config.db_path)
    brain = BrainCortex(memory, config)
    workers = WorkerPool(memory, brain, config)
    lil_bots = MicroOptimizerBots(memory, brain, config)
    heart = HeartPulse(memory, workers, lil_bots, config)
    auth_guard = BridgeAuthGuard(config.bridge_api_key)
    oidc_guard = GitHubOidcGuard(
        config.github_oidc_audience, config.github_oidc_repository, config.github_oidc_ref
    )

    # ------------------------------------------------------------------
    # Bridge B: FastMCP 4.2.x server (Streamable HTTP, mounted at /mcp)
    # ------------------------------------------------------------------
    mcp_bridge = FastMCP(
        name="AutonomousBodyDualBridge",
        instructions=(
            "Dual Bridge MCP surface of the Autonomous Body Machine. Tools: inspect_body_state, "
            "dispatch_worker, upgrade_worker_skill, trigger_lil_bots. Every request needs the "
            "x-api-key header."
        ),
    )

    @mcp_bridge.tool()
    async def inspect_body_state() -> dict[str, Any]:
        """Return live Heart status, active Worker skills, Brain directives, and recent Lil Bot actions."""
        return {
            "heart": heart.snapshot().model_dump(),
            "brain": {
                "online": brain.online,
                "circuit_open": brain.circuit_open,
                "backend": brain.backend,
                "model": brain.model_id,
            },
            "skills": [skill.model_dump() for skill in await memory.list_skills()],
            "brain_directives": await memory.get_recent_directives(limit=10),
            "recent_bot_actions": await memory.get_recent_bot_actions(limit=5),
        }

    @mcp_bridge.tool()
    async def dispatch_worker(
        worker_type: WorkerType,
        target: str,
        objective: str,
        max_hops: int = 3,
        skill_id: str | None = None,
    ) -> dict[str, Any]:
        """Execute a Worker immediately, embed any Hop learnings into the Brain, and return the WorkerResult."""
        metadata: dict[str, Any] = {"skill_id": skill_id} if skill_id else {}
        try:
            mission = MissionRequest(
                worker_type=worker_type,
                target=target,
                objective=objective,
                max_hops=max_hops,
                metadata=metadata,
            )
        except ValidationError as exc:
            raise ToolError(_validation_detail(exc, "Invalid mission")) from exc
        result = await workers.execute(mission)
        return result.model_dump()

    @mcp_bridge.tool()
    async def upgrade_worker_skill(
        skill_id: str,
        worker_type: WorkerType,
        new_instructions: str,
        selectors: list[str] | None = None,
    ) -> dict[str, Any]:
        """Upgrade a Worker skill's instructions and selectors live, bumping its version in SQLite."""
        target_skill_id = skill_id.strip()
        try:
            active = await memory.get_skill(worker_type)
        except KeyError as exc:
            raise ToolError(f"No active skill for worker_type={worker_type}") from exc
        current = active
        if target_skill_id:
            try:
                current = await memory.get_skill_by_id(target_skill_id)
            except KeyError:
                current = active
        if current.worker_type != worker_type:
            raise ToolError(
                f"skill_id={current.skill_id} belongs to worker_type={current.worker_type}, "
                f"not {worker_type}"
            )
        try:
            upgraded = WorkerSkill(
                skill_id=target_skill_id or active.skill_id,
                worker_type=worker_type,
                version=current.version + 1,
                instructions=new_instructions,
                selectors=selectors if selectors is not None else current.selectors,
                success_rate=current.success_rate,
                total_runs=current.total_runs,
                reward_multiplier=current.reward_multiplier,
                updated_at=utc_now(),
            )
        except ValidationError as exc:
            raise ToolError(_validation_detail(exc, "Invalid skill upgrade")) from exc
        await memory.upsert_skill(upgraded)
        return {"status": "upgraded", "skill": upgraded.model_dump()}

    @mcp_bridge.tool()
    async def trigger_lil_bots() -> dict[str, Any]:
        """Force an immediate Lil Bot optimization pass (SelectorHealerBot, then PromptRefinerBot)."""
        upgrades = await lil_bots.run_optimization_cycle()
        return {"upgrades": upgrades, "bots": list(lil_bots.bot_names)}

    mcp_http_app = mcp_bridge.http_app(path="/mcp")
    guarded_mcp_app = ApiKeyASGIMiddleware(mcp_http_app, auth_guard, oidc_guard)

    async def restore_memory_snapshot() -> None:
        """Merge learned skills/directives from the public backup file after a fresh deploy."""
        url = (config.memory_snapshot_url or "").strip()
        if not url or url.lower() in {"off", "none", "disabled", "false"}:
            return
        try:
            async with httpx2.AsyncClient(timeout=10.0, follow_redirects=True) as client:
                response = await client.get(url)
            if response.status_code == 404:
                logger.info("Memory snapshot not available yet at %s; starting fresh.", url)
                return
            response.raise_for_status()
            counts = await import_snapshot(memory, response.json())
            logger.info(
                "Memory snapshot merged (skills=%s, directives=%s).",
                counts["skills"],
                counts["directives"],
            )
        except Exception as exc:
            logger.warning("Memory snapshot restore skipped: %s", exc)

    keepalive_state: dict[str, Any] = {"enabled": False, "pings": 0}

    async def self_keepalive_loop() -> None:
        """Ping our own public /health so Render Free stays awake even if GitHub cron is late."""
        base = (config.public_base_url or "").strip().rstrip("/")
        interval = float(config.self_keepalive_sec)
        if not base or interval <= 0:
            return
        keepalive_state["enabled"] = True
        url = f"{base}/health"
        logger.info("Self keepalive enabled: GET %s every %ss.", url, int(interval))
        async with httpx2.AsyncClient(timeout=15.0, follow_redirects=True) as client:
            while True:
                try:
                    await asyncio.sleep(interval)
                    response = await client.get(url)
                    keepalive_state["pings"] += 1
                    if response.status_code != 200:
                        logger.warning("Self keepalive got HTTP %s", response.status_code)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("Self keepalive ping skipped: %s", exc)

    @asynccontextmanager
    async def body_lifespan(_: FastAPI):
        await memory.init()
        await restore_memory_snapshot()
        await heart.start()
        keepalive_task = asyncio.create_task(self_keepalive_loop(), name="self_keepalive")
        try:
            async with mcp_http_app.lifespan(_):
                yield
        finally:
            keepalive_task.cancel()
            try:
                await keepalive_task
            except asyncio.CancelledError:
                pass
            await heart.stop()
            await memory.close()

    # ------------------------------------------------------------------
    # Bridge A: FastAPI REST (iPhone 16 Shortcuts, cron jobs, Peer AIs)
    # ------------------------------------------------------------------
    app = FastAPI(
        title="Autonomous Body Machine — Dual Bridge (2026)",
        version=__version__,
        lifespan=body_lifespan,
    )
    app.state.config = config
    app.state.memory = memory
    app.state.brain = brain
    app.state.workers = workers
    app.state.lil_bots = lil_bots
    app.state.heart = heart

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def require_bridge_key(
        x_api_key: str | None = Header(default=None),
        authorization: str | None = Header(default=None),
    ) -> None:
        if auth_guard.verify(x_api_key):
            return
        if oidc_guard.verify_authorization(authorization):
            return
        raise HTTPException(status_code=401, detail="Invalid or missing x-api-key")

    @app.get("/health")
    async def health() -> dict[str, Any]:
        """Public liveness and heartbeat check (safe for keepalive pings)."""
        snapshot = heart.snapshot()
        return {
            "status": "alive",
            "version": __version__,
            "beats": snapshot.beats,
            "queued": snapshot.queued_missions,
            "processed": snapshot.completed_missions + snapshot.failed_missions,
            "brain_online": brain.online,
            "ntfy_configured": bool(config.ntfy_topic),
            "github_oidc": oidc_guard.enabled,
            "self_keepalive": bool(keepalive_state["enabled"]),
            "self_keepalive_pings": int(keepalive_state["pings"]),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    @app.get("/bridge/handshake", dependencies=[Depends(require_bridge_key)])
    async def bridge_handshake() -> dict[str, Any]:
        """Peer-AI discovery endpoint: live skills, Brain directives, and protocol map."""
        skills = await memory.list_skills()
        return {
            "machine": "Autonomous Body Machine (2026.12)",
            "version": __version__,
            "peer": PEER_NAME,
            "protocols": {
                "rest_bridge": {
                    "GET /health": "Public liveness and heartbeat check.",
                    "GET /bridge/handshake": "This discovery document. Header: x-api-key.",
                    "POST /dispatch": "Run one MissionRequest now and return WorkerResult. Header: x-api-key.",
                    "POST /enqueue": "Queue one MissionRequest for HeartPulse. Header: x-api-key.",
                    "POST /bridge/peer-sync": (
                        "Actions: register_skill, patch_skill, enqueue_mission, inject_learning. "
                        "Header: x-api-key."
                    ),
                    "GET /bridge/snapshot": (
                        "Durable skills + Brain directives snapshot for memory backup. Header: "
                        "x-api-key or Authorization: Bearer <GitHub Actions OIDC token>."
                    ),
                },
                "mcp_bridge": {
                    "url": "/mcp",
                    "transport": "FastMCP 4.2.11 Streamable HTTP",
                    "auth_header": "x-api-key or GitHub OIDC bearer token",
                    "tools": [
                        "inspect_body_state",
                        "dispatch_worker",
                        "upgrade_worker_skill",
                        "trigger_lil_bots",
                    ],
                },
            },
            "worker_types": list(WORKER_TYPES),
            "peer_sync_actions": [
                "register_skill",
                "patch_skill",
                "enqueue_mission",
                "inject_learning",
            ],
            "active_skills": [skill.model_dump() for skill in skills],
            "brain_directives": await memory.get_recent_directives(limit=8),
            "heart": heart.snapshot().model_dump(),
            "brain": {
                "online": brain.online,
                "circuit_open": brain.circuit_open,
                "backend": brain.backend,
                "model": brain.model_id,
            },
        }

    @app.get("/bridge/snapshot", dependencies=[Depends(require_bridge_key)])
    async def bridge_snapshot() -> dict[str, Any]:
        """Export durable learning (skills + Brain directives) for the memory backup workflow."""
        return await export_snapshot(memory)

    @app.post("/dispatch", dependencies=[Depends(require_bridge_key)])
    async def dispatch_now(mission: MissionRequest) -> WorkerResult:
        """Run a worker immediately (great for iPhone 16 Apple Shortcut triggers)."""
        return await workers.execute(mission)

    @app.post("/enqueue", dependencies=[Depends(require_bridge_key)])
    async def enqueue_mission(mission: MissionRequest) -> dict[str, Any]:
        """Queue a mission for the 24/7 HeartPulse loop."""
        size = await heart.enqueue(mission)
        return {"queued": True, "mission_id": mission.mission_id, "queue_size": size}

    @app.post("/bridge/peer-sync", dependencies=[Depends(require_bridge_key)])
    async def peer_ai_sync(sync: PeerAISyncPayload) -> dict[str, Any]:
        """Dual Bridge sync endpoint: register/patch skills, enqueue missions, inject learnings."""
        peer = sync.peer_ai_name
        payload = sync.payload

        if sync.action == "enqueue_mission":
            try:
                mission = MissionRequest(**payload)
            except ValidationError as exc:
                raise HTTPException(
                    status_code=422, detail=_validation_detail(exc, "Invalid MissionRequest")
                ) from exc
            size = await heart.enqueue(mission)
            return {
                "peer": peer,
                "status": "mission_enqueued",
                "mission_id": mission.mission_id,
                "queue_size": size,
            }

        if sync.action == "inject_learning":
            try:
                learning = LearningInjection(**payload)
            except ValidationError as exc:
                raise HTTPException(
                    status_code=422, detail=_validation_detail(exc, "Invalid learning payload")
                ) from exc
            slug = re.sub(r"[^a-z0-9]+", "_", peer.lower()).strip("_")[:24] or "peer"
            key = learning.key or f"peer_{slug}_{int(time.time())}"
            await memory.upsert_directive(key, learning.text, learning.confidence)
            return {
                "peer": peer,
                "status": "learning_embedded",
                "directive_key": key,
                "confidence": learning.confidence,
            }

        if sync.action == "register_skill":
            try:
                skill = WorkerSkill(**{**payload, "updated_at": utc_now()})
            except ValidationError as exc:
                raise HTTPException(
                    status_code=422, detail=_validation_detail(exc, "Invalid WorkerSkill")
                ) from exc
            await memory.upsert_skill(skill)
            active = await memory.get_skill(skill.worker_type)
            return {
                "peer": peer,
                "status": "skill_saved",
                "skill_id": skill.skill_id,
                "worker_type": skill.worker_type,
                "version": skill.version,
                "is_active": active.skill_id == skill.skill_id,
            }

        # patch_skill: accept either a full WorkerSkill or a partial SkillPatch.
        full: WorkerSkill | None = None
        try:
            full = WorkerSkill(**{**payload, "updated_at": utc_now()})
        except ValidationError:
            full = None
        if full is not None:
            await memory.upsert_skill(full)
            return {
                "peer": peer,
                "status": "skill_patched",
                "skill_id": full.skill_id,
                "worker_type": full.worker_type,
                "version": full.version,
            }

        try:
            patch = SkillPatch(**payload)
        except ValidationError as exc:
            raise HTTPException(
                status_code=422, detail=_validation_detail(exc, "Invalid SkillPatch")
            ) from exc
        try:
            if patch.skill_id:
                existing = await memory.get_skill_by_id(patch.skill_id)
                if patch.worker_type is not None and existing.worker_type != patch.worker_type:
                    raise HTTPException(
                        status_code=422,
                        detail=(
                            f"skill_id={patch.skill_id} belongs to "
                            f"worker_type={existing.worker_type}"
                        ),
                    )
            elif patch.worker_type:
                existing = await memory.get_skill(patch.worker_type)
            else:
                raise HTTPException(
                    status_code=422, detail="patch_skill needs payload.skill_id or payload.worker_type"
                )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        changes: dict[str, Any] = {"updated_at": utc_now()}
        if patch.instructions is not None:
            changes["instructions"] = patch.instructions
        if patch.selectors is not None:
            changes["selectors"] = patch.selectors
        if patch.success_rate is not None:
            changes["success_rate"] = patch.success_rate
        if patch.total_runs is not None:
            changes["total_runs"] = patch.total_runs
        if patch.reward_multiplier is not None:
            changes["reward_multiplier"] = patch.reward_multiplier
        changes["version"] = patch.version if patch.version is not None else existing.version + 1
        patched = existing.model_copy(update=changes)
        await memory.upsert_skill(patched)
        return {
            "peer": peer,
            "status": "skill_patched",
            "skill_id": patched.skill_id,
            "worker_type": patched.worker_type,
            "version": patched.version,
            "skill": patched.model_dump(),
        }

    # Mount Bridge B under the same server. The MCP app owns /mcp; FastAPI routes stay first.
    app.mount("/", guarded_mcp_app)
    return app


app = create_app()
