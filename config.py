"""
Configuration for hermes-context-cache plugin.

Reads from environment variables with sensible defaults.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import List


@dataclass
class CacheConfig:
    """Plugin configuration."""

    # ── Storage ───────────────────────────────────────────────
    cache_dir: Path = field(default_factory=lambda: _default_cache_dir())
    db_name: str = "context-cache.db"

    # ── TTL ───────────────────────────────────────────────────
    default_ttl_seconds: int = 3600  # 1 hour
    max_ttl_seconds: int = 86400  # 24 hours

    # ── Cache behavior ────────────────────────────────────────
    enabled: bool = True
    cache_system_messages: bool = False  # system prompts vary across turns
    max_cacheable_response_chars: int = 50000

    # ── Session key ───────────────────────────────────────────
    session_key_env_var: str = "HERMES_CACHE_SESSION_KEY"
    session_key_pattern: str = "{user}@{host}:{cwd}"

    # ── Provider-level caching headers ────────────────────────
    inject_session_headers: bool = True
    header_names: List[str] = field(
        default_factory=lambda: ["x-session-id", "conversation_id", "session_id"]
    )

    # ── Provider-specific cache headers ───────────────────────
    openrouter_cache_header: str = "X-OpenRouter-Cache"
    xai_cache_key_field: str = "prompt_cache_key"

    # ── Logging ───────────────────────────────────────────────
    log_cache_hits: bool = True
    log_file: str = "context-cache.log"
    debug: bool = False

    # ── Cleanup ───────────────────────────────────────────────
    max_entries: int = 10000
    cleanup_interval_seconds: int = 3600

    @property
    def db_path(self) -> Path:
        return self.cache_dir / self.db_name

    @property
    def log_path(self) -> Path:
        return self.cache_dir / self.log_file


def _default_cache_dir() -> Path:
    """Return default cache directory under HERMES_HOME."""
    try:
        from hermes_constants import get_hermes_home
        return get_hermes_home() / "cache" / "context-cache"
    except ImportError:
        # Fallback for testing
        return Path.home() / ".hermes" / "cache" / "context-cache"


def _env_bool(name: str, default: bool) -> bool:
    """Read a boolean from env var."""
    val = os.environ.get(name, "").strip().lower()
    if not val:
        return default
    return val in ("1", "true", "yes", "on")


def _env_int(name: str, default: int) -> int:
    """Read an integer from env var."""
    val = os.environ.get(name, "").strip()
    if not val:
        return default
    try:
        return int(val)
    except ValueError:
        return default


def load_config() -> CacheConfig:
    """Load configuration from environment variables."""
    config = CacheConfig()

    # Storage
    custom_dir = os.environ.get("HERMES_CACHE_DIR", "").strip()
    if custom_dir:
        config.cache_dir = Path(custom_dir)

    # TTL
    config.default_ttl_seconds = _env_int(
        "HERMES_CACHE_TTL", config.default_ttl_seconds
    )

    # Behavior
    config.enabled = _env_bool("HERMES_CONTEXT_CACHE_ENABLED", True)
    config.debug = _env_bool("HERMES_CONTEXT_CACHE_DEBUG", False)

    # Logging
    config.log_cache_hits = _env_bool("HERMES_CACHE_LOG_HITS", True)

    # Cleanup
    config.max_entries = _env_int("HERMES_CACHE_MAX_ENTRIES", config.max_entries)

    return config


# Singleton
_config: CacheConfig | None = None


def get_config() -> CacheConfig:
    """Return the singleton config, loading it if needed."""
    global _config
    if _config is None:
        _config = load_config()
    return _config


def reset_config() -> None:
    """Reset the singleton (for testing)."""
    global _config
    _config = None
