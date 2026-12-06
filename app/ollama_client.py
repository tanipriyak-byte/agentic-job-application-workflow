"""Lightweight async Ollama client tuned for low-VRAM local models (e.g. 2GB VRAM / 8GB RAM)."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx

from app.config_manager import OllamaConfig


class OllamaClient:
    """Communicates with local Ollama REST API using strict context & temperature knobs."""

    def __init__(self, cfg: OllamaConfig) -> None:
        self.cfg = cfg

    @property
    def base_url(self) -> str:
        return self.cfg.base_url.rstrip("/")

    async def health(self) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(f"{self.base_url}/api/tags")
                resp.raise_for_status()
                data = resp.json()
                models = [m.get("name", "") for m in data.get("models", [])]
                return {
                    "connected": True,
                    "base_url": self.base_url,
                    "configured_model": self.cfg.model,
                    "model_installed": any(
                        m == self.cfg.model or m.startswith(self.cfg.model + ":")
                        for m in models
                    ),
                    "installed_models": models,
                }
        except Exception as exc:
            return {
                "connected": False,
                "base_url": self.base_url,
                "configured_model": self.cfg.model,
                "model_installed": False,
                "installed_models": [],
                "error": str(exc),
            }

    async def chat_json(
        self,
        system_prompt: str,
        user_prompt: str,
        model_override: str | None = None,
    ) -> dict[str, Any]:
        """Call Ollama /api/chat with format='json' and extract a parsed dict safely."""
        model = model_override or self.cfg.model
        payload = {
            "model": model,
            "stream": False,
            "format": "json",
            "keep_alive": self.cfg.keep_alive,
            "options": {
                "num_ctx": self.cfg.num_ctx,
                "temperature": self.cfg.temperature,
                "num_predict": self.cfg.num_predict,
            },
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }

        async with httpx.AsyncClient(timeout=float(self.cfg.timeout_seconds)) as client:
            resp = await client.post(f"{self.base_url}/api/chat", json=payload)
            resp.raise_for_status()
            data = resp.json()

        content = (data.get("message") or {}).get("content", "")
        return parse_json_object(content)

    async def chat_text(
        self,
        system_prompt: str,
        user_prompt: str,
        model_override: str | None = None,
    ) -> str:
        model = model_override or self.cfg.model
        payload = {
            "model": model,
            "stream": False,
            "keep_alive": self.cfg.keep_alive,
            "options": {
                "num_ctx": self.cfg.num_ctx,
                "temperature": self.cfg.temperature,
                "num_predict": self.cfg.num_predict,
            },
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        async with httpx.AsyncClient(timeout=float(self.cfg.timeout_seconds)) as client:
            resp = await client.post(f"{self.base_url}/api/chat", json=payload)
            resp.raise_for_status()
            data = resp.json()
        return ((data.get("message") or {}).get("content") or "").strip()


def parse_json_object(text: str) -> dict[str, Any]:
    """Robustly parse JSON returned by small local LLMs (strips markdown fences/thinking tags)."""
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else {"data": parsed}
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        if m:
            try:
                parsed = json.loads(m.group(0))
                return parsed if isinstance(parsed, dict) else {"data": parsed}
            except json.JSONDecodeError:
                pass
    return {}
