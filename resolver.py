"""
SHA256 cache key generation for hermes-context-cache.

Two-tier key system:
  - Session-level key: stable across turns (for provider prefix caching)
  - Request-level key: exact match (for local response caching)
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
from typing import Any, Dict, List, Optional, Tuple

from config import CacheConfig


class CacheKeyResolver:
    """Generates SHA256 cache keys from request metadata and content."""

    def __init__(self, config: CacheConfig) -> None:
        self.config = config
        self._session_key: Optional[str] = None

    # ── Public API ────────────────────────────────────────────

    def resolve_session_key(
        self,
        session_id: str = "",
        sender_id: str = "",
    ) -> str:
        """
        Resolve a stable session-level key for provider prefix caching.

        Priority:
          1. HERMES_CACHE_SESSION_KEY env var
          2. sender_id (user identifier from platform)
          3. user@host:cwd auto-generated
          4. session_id from Hermes

        Returns SHA256 hex digest.
        """
        if self._session_key:
            return self._session_key

        raw_key = None
        source = None

        # 1. Explicit env override
        env_key = os.environ.get(self.config.session_key_env_var, "").strip()
        if env_key:
            raw_key = env_key
            source = "env_var"

        # 2. Sender ID from platform
        if not raw_key and sender_id:
            raw_key = sender_id
            source = "sender_id"

        # 3. Auto-generated user@host:cwd
        if not raw_key:
            user_host_cwd = self._get_user_host_cwd()
            if user_host_cwd:
                raw_key = user_host_cwd
                source = "user@host:cwd"

        # 4. Session ID fallback
        if not raw_key and session_id:
            raw_key = session_id
            source = "session_id"

        if not raw_key:
            # Last resort: use a fixed key
            raw_key = "hermes-default-session"
            source = "default"

        # Check if already a SHA256 hex digest
        if self._is_sha256_hex(raw_key):
            hashed = raw_key
        else:
            hashed = self._sha256(raw_key)

        self._session_key = hashed
        return hashed

    def compute_request_key(
        self,
        messages: List[Dict[str, Any]],
        model: str,
        provider: str,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
        api_mode: str = "chat_completions",
    ) -> str:
        """
        Compute an exact request-level key for local response caching.

        Includes: model + provider + api_mode + normalized messages + params.
        Excludes: session_id, stream flag, non-deterministic params.

        Returns SHA256 hex digest.
        """
        # Build a canonical representation
        key_parts = {
            "model": model,
            "provider": provider,
            "api_mode": api_mode,
            "messages": self._normalize_messages(messages),
        }

        if temperature is not None:
            key_parts["temperature"] = temperature

        if max_tokens is not None:
            key_parts["max_tokens"] = max_tokens

        if tools:
            key_parts["tools"] = self._normalize_tools(tools)

        # Serialize to canonical JSON
        canonical = json.dumps(key_parts, sort_keys=True, separators=(",", ":"))
        return self._sha256(canonical)

    # ── Internal helpers ──────────────────────────────────────

    def _sha256(self, data: str) -> str:
        """Compute SHA256 hex digest."""
        return hashlib.sha256(data.encode("utf-8")).hexdigest()

    def _is_sha256_hex(self, value: str) -> bool:
        """Check if a string looks like a SHA256 hex digest."""
        if not isinstance(value, str):
            return False
        v = value.strip()
        if len(v) != 64:
            return False
        return all(c in "0123456789abcdefABCDEF" for c in v)

    def _get_user_host_cwd(self) -> Optional[str]:
        """Generate user@host:cwd string."""
        try:
            user = os.environ.get("USER") or os.environ.get("USERNAME") or "unknown"
            host = socket.gethostname()
            cwd = os.getcwd()
            return f"{user}@{host}:{cwd}"
        except Exception:
            return None

    def _normalize_messages(
        self, messages: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """
        Normalize messages for stable hashing.

        Strips transient fields that don't affect the response:
          - tool_call_id (varies per request)
          - name (often auto-generated)
        """
        normalized = []
        for msg in messages:
            if not isinstance(msg, dict):
                continue

            # Skip system messages if configured
            if (
                not self.config.cache_system_messages
                and msg.get("role") == "system"
            ):
                continue

            # Build normalized message
            norm = {}
            for key in ("role", "content"):
                if key in msg:
                    norm[key] = msg[key]

            # Include tool_calls for assistant messages
            if msg.get("role") == "assistant" and "tool_calls" in msg:
                norm["tool_calls"] = self._normalize_tool_calls(msg["tool_calls"])

            # Include tool role with content only
            if msg.get("role") == "tool" and "content" in msg:
                norm["role"] = "tool"
                norm["content"] = msg["content"]

            if norm:
                normalized.append(norm)

        return normalized

    def _normalize_tool_calls(
        self, tool_calls: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """Normalize tool calls for stable hashing."""
        normalized = []
        for tc in tool_calls:
            if not isinstance(tc, dict):
                continue
            norm = {}
            if "function" in tc:
                func = tc["function"]
                norm["function"] = {
                    "name": func.get("name", ""),
                    "arguments": func.get("arguments", ""),
                }
            if norm:
                normalized.append(norm)
        return normalized

    def _normalize_tools(
        self, tools: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """Normalize tool definitions for stable hashing."""
        normalized = []
        for tool in tools:
            if not isinstance(tool, dict):
                continue
            # Only include function name and parameters schema
            if "function" in tool:
                func = tool["function"]
                norm = {
                    "function": {
                        "name": func.get("name", ""),
                        "parameters": func.get("parameters", {}),
                    }
                }
                normalized.append(norm)
        # Sort by function name for stability
        normalized.sort(key=lambda t: t.get("function", {}).get("name", ""))
        return normalized

    def reset(self) -> None:
        """Reset cached session key (for testing or session change)."""
        self._session_key = None
