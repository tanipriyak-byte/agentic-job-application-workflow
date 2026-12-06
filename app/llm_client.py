"""Unified LLM client supporting local Ollama and OpenRouter API safely."""

from __future__ import annotations

from typing import Any, Protocol

import httpx

from app.config_manager import AppConfig, OpenRouterConfig
from app.ollama_client import OllamaClient, parse_json_object
from app.secrets_manager import get_openrouter_api_key, mask_api_key, redact_secret


class LLMClient(Protocol):
    async def health(self) -> dict[str, Any]: ...
    async def chat_json(self, system_prompt: str, user_prompt: str, model_override: str | None = None) -> dict[str, Any]: ...
    async def chat_text(self, system_prompt: str, user_prompt: str, model_override: str | None = None) -> str: ...


class OpenRouterClient:
    """Async client for OpenRouter OpenAI-compatible chat completions API."""

    def __init__(self, cfg: OpenRouterConfig) -> None:
        self.cfg = cfg

    @property
    def base_url(self) -> str:
        return self.cfg.base_url.rstrip("/")

    def _headers(self, api_key: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": self.cfg.site_url,
            "X-Title": self.cfg.app_name,
        }

    async def health(self) -> dict[str, Any]:
        api_key = get_openrouter_api_key()
        if not api_key:
            return {
                "provider": "openrouter",
                "connected": False,
                "has_key": False,
                "masked_key": "",
                "configured_model": self.cfg.model,
                "error": "No OpenRouter API key configured.",
            }
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                resp = await client.get(
                    f"{self.base_url}/key",
                    headers={"Authorization": f"Bearer {api_key}"},
                )
                if resp.status_code == 401 or resp.status_code == 403:
                    return {
                        "provider": "openrouter",
                        "connected": False,
                        "has_key": True,
                        "masked_key": mask_api_key(api_key),
                        "configured_model": self.cfg.model,
                        "error": f"OpenRouter rejected key (HTTP {resp.status_code}).",
                    }
                resp.raise_for_status()
                # Also verify that the configured OpenRouter model exists
                model_valid = True
                try:
                    m_resp = await client.get(f"{self.base_url}/models")
                    if m_resp.status_code == 200:
                        ids = {m.get("id") for m in m_resp.json().get("data", [])}
                        model_valid = self.cfg.model in ids
                except Exception:
                    pass
                return {
                    "provider": "openrouter",
                    "connected": model_valid,
                    "has_key": True,
                    "masked_key": mask_api_key(api_key),
                    "configured_model": self.cfg.model,
                    "error": "" if model_valid else f"Key is valid, but model '{self.cfg.model}' was not found on OpenRouter.",
                }
        except Exception as exc:
            return {
                "provider": "openrouter",
                "connected": False,
                "has_key": True,
                "masked_key": mask_api_key(api_key),
                "configured_model": self.cfg.model,
                "error": redact_secret(str(exc), api_key),
            }

    async def chat_json(
        self,
        system_prompt: str,
        user_prompt: str,
        model_override: str | None = None,
    ) -> dict[str, Any]:
        api_key = get_openrouter_api_key()
        if not api_key:
            raise RuntimeError("OpenRouter provider selected, but no OpenRouter API key is set.")

        model = model_override or self.cfg.model
        payload: dict[str, Any] = {
            "model": model,
            "temperature": self.cfg.temperature,
            "max_tokens": self.cfg.max_tokens,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }

        try:
            async with httpx.AsyncClient(timeout=float(self.cfg.timeout_seconds)) as client:
                resp = await client.post(
                    f"{self.base_url}/chat/completions",
                    headers=self._headers(api_key),
                    json=payload,
                )
                # Some OpenRouter models don't support response_format=json_object; retry without it
                if resp.status_code == 400 and "response_format" in resp.text.lower():
                    payload.pop("response_format", None)
                    resp = await client.post(
                        f"{self.base_url}/chat/completions",
                        headers=self._headers(api_key),
                        json=payload,
                    )
                resp.raise_for_status()
                data = resp.json()
        except Exception as exc:
            raise RuntimeError(redact_secret(str(exc), api_key)) from None

        choices = data.get("choices") or []
        content = ((choices[0].get("message") or {}).get("content") or "") if choices else ""
        parsed = parse_json_object(content)
        # Guard against reasoning models truncating JSON when max_tokens is exhausted
        if not parsed and choices and choices[0].get("finish_reason") == "length":
            payload["max_tokens"] = max(2500, int(self.cfg.max_tokens) * 2)
            payload["reasoning"] = {"effort": "low"}
            try:
                async with httpx.AsyncClient(timeout=float(self.cfg.timeout_seconds)) as client:
                    resp = await client.post(
                        f"{self.base_url}/chat/completions",
                        headers=self._headers(api_key),
                        json=payload,
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    choices = data.get("choices") or []
                    content = ((choices[0].get("message") or {}).get("content") or "") if choices else ""
                    parsed = parse_json_object(content)
            except Exception:
                pass
        return parsed

    async def chat_text(
        self,
        system_prompt: str,
        user_prompt: str,
        model_override: str | None = None,
    ) -> str:
        api_key = get_openrouter_api_key()
        if not api_key:
            raise RuntimeError("OpenRouter provider selected, but no OpenRouter API key is set.")

        model = model_override or self.cfg.model
        payload: dict[str, Any] = {
            "model": model,
            "temperature": self.cfg.temperature,
            "max_tokens": self.cfg.max_tokens,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        try:
            async with httpx.AsyncClient(timeout=float(self.cfg.timeout_seconds)) as client:
                resp = await client.post(
                    f"{self.base_url}/chat/completions",
                    headers=self._headers(api_key),
                    json=payload,
                )
                resp.raise_for_status()
                data = resp.json()
        except Exception as exc:
            raise RuntimeError(redact_secret(str(exc), api_key)) from None

        choices = data.get("choices") or []
        content = ((choices[0].get("message") or {}).get("content") or "") if choices else ""
        return content.strip()


def create_llm_client(cfg: AppConfig) -> LLMClient:
    """Instantiate the active LLM backend ('ollama' or 'openrouter') from config."""
    if cfg.llm.provider.lower() == "openrouter":
        return OpenRouterClient(cfg.openrouter)
    return OllamaClient(cfg.ollama)
