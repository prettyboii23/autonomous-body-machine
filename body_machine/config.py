"""Runtime configuration and secret resolution (no hardcoded secrets)."""

from __future__ import annotations

import os

from pydantic import Field

from .contracts import StrictModel

# Must be set before google-genai is imported anywhere in the process.
os.environ.setdefault("GOOGLE_GENAI_USE_VERTEXAI", "FALSE")


def resolve_secret(key_name: str, default: str = "") -> str:
    """Resolve a secret from environment variables, then Google Colab userdata."""
    val = os.getenv(key_name)
    if val and val.strip():
        return val.strip()
    colab_val = None
    try:
        from google.colab import userdata  # type: ignore[import-not-found]

        colab_val = userdata.get(key_name)
    except Exception:
        colab_val = None
    if colab_val:
        return str(colab_val).strip()
    return default


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from exc


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError as exc:
        raise ValueError(f"{name} must be a number, got {raw!r}") from exc


class BodyConfig(StrictModel):
    """All tunables for one Body process. Secrets arrive only through resolve_secret()."""

    db_path: str = "body_memory.db"
    gemini_model: str = "gemini-2.5-flash"
    gemini_api_key: str = ""
    bridge_api_key: str = ""
    llm_base_url: str = "https://openrouter.ai/api/v1"
    llm_api_key: str = ""
    llm_model: str = "openrouter/free"
    heart_interval_sec: float = Field(default=60.0, ge=0.5)
    heart_batch_size: int = Field(default=3, ge=1, le=12)
    optimizer_every_beats: int = Field(default=5, ge=1)
    max_concurrent_workers: int = Field(default=3, ge=1, le=16)
    playwright_max_concurrent: int = Field(default=1, ge=1, le=6)
    ntfy_topic: str = ""
    ntfy_base_url: str = "https://ntfy.sh"
    brain_timeout_sec: float = Field(default=30.0, ge=1.0, le=120.0)
    playwright_timeout_ms: int = Field(default=25000, ge=1000, le=120000)
    playwright_settle_ms: int = Field(default=1500, ge=0, le=10000)
    max_snapshot_chars: int = Field(default=6000, ge=500, le=30000)
    max_links: int = Field(default=40, ge=5, le=200)
    bot_lookback_runs: int = Field(default=60, ge=5, le=500)
    bot_selector_lookback_hours: int = Field(default=24, ge=1, le=168)
    bot_max_skills_per_cycle: int = Field(default=3, ge=1, le=10)
    # Zero-key workaround: workflows in these repos authenticate with short-lived GitHub OIDC.
    # Comma-separated list; the second repo runs the hourly Playwright Hops & Learn worker.
    github_oidc_audience: str = "autonomous-body-machine"
    github_oidc_repository: str = (
        "prettyboii23/autonomous-body-machine,prettyboii23/autonomous-body-machine2"
    )
    github_oidc_ref: str = "refs/heads/main"
    # Zero-account persistence workaround: restore learned skills/directives from a public backup file.
    memory_snapshot_url: str = (
        "https://raw.githubusercontent.com/prettyboii23/autonomous-body-machine/"
        "memory/memory_snapshot.json"
    )
    # Zero-account keepalive workaround: Render Free sleeps after 15 min without inbound traffic.
    # When Render sets RENDER_EXTERNAL_URL (or PUBLIC_BASE_URL is given), the Body pings its own /health.
    public_base_url: str = ""
    self_keepalive_sec: float = Field(default=600.0, ge=0.0, le=86400.0)


def load_config() -> BodyConfig:
    """Build a BodyConfig from environment variables, Colab userdata, and free-tier defaults."""
    return BodyConfig(
        db_path=os.getenv("BODY_DB_PATH", "body_memory.db"),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
        gemini_api_key=resolve_secret("GEMINI_API_KEY"),
        bridge_api_key=resolve_secret("DUAL_BRIDGE_API_KEY"),
        llm_base_url=os.getenv("LLM_BASE_URL", "https://openrouter.ai/api/v1"),
        llm_api_key=resolve_secret("LLM_API_KEY") or resolve_secret("OPENROUTER_API_KEY"),
        llm_model=os.getenv("LLM_MODEL", "openrouter/free"),
        heart_interval_sec=_env_float("HEART_INTERVAL_SEC", 60.0),
        heart_batch_size=_env_int("HEART_BATCH_SIZE", 3),
        optimizer_every_beats=_env_int("OPTIMIZER_EVERY_BEATS", 5),
        max_concurrent_workers=_env_int("MAX_CONCURRENT_WORKERS", 3),
        playwright_max_concurrent=_env_int("PLAYWRIGHT_MAX_CONCURRENT", 1),
        ntfy_topic=resolve_secret("NTFY_TOPIC"),
        ntfy_base_url=os.getenv("NTFY_BASE_URL", "https://ntfy.sh"),
        brain_timeout_sec=_env_float("BRAIN_TIMEOUT_SEC", 30.0),
        playwright_timeout_ms=_env_int("PLAYWRIGHT_TIMEOUT_MS", 25000),
        playwright_settle_ms=_env_int("PLAYWRIGHT_SETTLE_MS", 1500),
        max_snapshot_chars=_env_int("MAX_SNAPSHOT_CHARS", 6000),
        max_links=_env_int("MAX_LINKS", 40),
        bot_lookback_runs=_env_int("BOT_LOOKBACK_RUNS", 60),
        bot_selector_lookback_hours=_env_int("BOT_SELECTOR_LOOKBACK_HOURS", 24),
        bot_max_skills_per_cycle=_env_int("BOT_MAX_SKILLS_PER_CYCLE", 3),
        github_oidc_audience=os.getenv("GITHUB_OIDC_AUDIENCE", "autonomous-body-machine"),
        github_oidc_repository=os.getenv(
            "GITHUB_OIDC_REPOSITORY",
            "prettyboii23/autonomous-body-machine,prettyboii23/autonomous-body-machine2",
        ),
        github_oidc_ref=os.getenv("GITHUB_OIDC_REF", "refs/heads/main"),
        memory_snapshot_url=os.getenv(
            "MEMORY_SNAPSHOT_URL",
            "https://raw.githubusercontent.com/prettyboii23/autonomous-body-machine/"
            "memory/memory_snapshot.json",
        ),
        public_base_url=(
            os.getenv("PUBLIC_BASE_URL") or os.getenv("RENDER_EXTERNAL_URL") or ""
        ).strip(),
        self_keepalive_sec=_env_float("SELF_KEEPALIVE_SEC", 600.0),
    )
