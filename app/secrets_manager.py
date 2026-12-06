"""Secure local storage for sensitive API keys (e.g., OpenRouter) outside config.json."""

from __future__ import annotations

import json
import os
from pathlib import Path

from app.config_manager import BASE_DIR

SECRETS_PATH = BASE_DIR / ".secrets.json"


def _read_secrets_file(path: Path = SECRETS_PATH) -> dict[str, str]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in data.items() if isinstance(v, str)} if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_secrets_file(data: dict[str, str], path: Path = SECRETS_PATH) -> None:
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    # Restrict permissions on POSIX systems where supported
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def get_openrouter_api_key(path: Path = SECRETS_PATH) -> str:
    """Return OpenRouter key from local .secrets.json, falling back to OPENROUTER_API_KEY env var."""
    secrets = _read_secrets_file(path)
    stored = secrets.get("openrouter_api_key", "").strip()
    if stored:
        return stored
    return os.environ.get("OPENROUTER_API_KEY", "").strip()


def set_openrouter_api_key(api_key: str, path: Path = SECRETS_PATH) -> str:
    cleaned = api_key.strip()
    if not cleaned:
        raise ValueError("OpenRouter API key cannot be empty.")
    if any(ch.isspace() for ch in cleaned):
        raise ValueError("OpenRouter API key must not contain whitespace.")
    secrets = _read_secrets_file(path)
    secrets["openrouter_api_key"] = cleaned
    _write_secrets_file(secrets, path)
    return mask_api_key(cleaned)


def clear_openrouter_api_key(path: Path = SECRETS_PATH) -> None:
    secrets = _read_secrets_file(path)
    if "openrouter_api_key" in secrets:
        del secrets["openrouter_api_key"]
        _write_secrets_file(secrets, path)


def mask_api_key(api_key: str) -> str:
    """Fully redact an API key for API responses and UI without leaking characters or length."""
    if not api_key or not api_key.strip():
        return ""
    return "********"


def redact_secret(text: str, secret: str) -> str:
    if not secret or len(secret) < 6:
        return text
    return text.replace(secret, "[REDACTED]")
