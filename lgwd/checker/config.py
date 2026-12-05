"""Configuration loader for the availability checker."""

from __future__ import annotations

import json
import os
import stat

DEFAULT_CONFIG_PATH = "/etc/llmgateway/checker.json"
DEFAULT_SOCKET_PATH = "/run/llmgateway/availability.sock"
DEFAULT_LOCK_PATH = "/run/llmgateway-checker/checker.lock"

MAX_CONFIG_BYTES = 65536

KNOWN_NON_ZEN_SUBSCRIPTIONS = (
    "claude-personal",
    "claude-company",
    "opencode-go",
    "groq",
    "openrouter",
    "ollama-cloud",
    "antigravity-gemini",
    "antigravity-claude-oss",
    "chatgpt-personal",
)

SUBSCRIPTION_SOURCES = {
    "ollama-cloud": "api",
    "opencode-go": "api",
    "openrouter": "api",
    "groq": "api",
    "claude-personal": "probe",
    "claude-company": "probe",
    "antigravity-gemini": "probe",
    "antigravity-claude-oss": "probe",
    "chatgpt-personal": "probe",
}


def load_checker_config(path: str) -> dict[str, dict] | None:
    """Load and validate ``checker.json``; return ``None`` if missing or invalid."""
    try:
        info = os.stat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_CONFIG_BYTES:
            return None
        with open(path, "rb") as fh:
            raw = fh.read(MAX_CONFIG_BYTES + 1)
        if len(raw) > MAX_CONFIG_BYTES:
            return None
        data = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    subs = data.get("subscriptions")
    if not isinstance(subs, dict):
        return None
    return subs
