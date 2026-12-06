"""Tests for secure OpenRouter API key management and LLM provider switching."""

from pathlib import Path

from fastapi.testclient import TestClient

from app.config_manager import AppConfig
from app.llm_client import OpenRouterClient, create_llm_client
from app.main import app
from app.ollama_client import OllamaClient
from app.secrets_manager import (
    clear_openrouter_api_key,
    get_openrouter_api_key,
    mask_api_key,
    redact_secret,
    set_openrouter_api_key,
)


def test_secrets_manager_save_mask_redact_clear(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    sec_file = tmp_path / ".secrets.json"

    assert get_openrouter_api_key(sec_file) == ""

    raw_key = "sk-or-v1-supersecretkey1234567890abcd"
    masked = set_openrouter_api_key(raw_key, sec_file)
    assert masked == "********"
    assert raw_key not in masked
    assert "sk-or-" not in masked
    assert "abcd" not in masked
    assert get_openrouter_api_key(sec_file) == raw_key

    redacted = redact_secret(f"Request failed with Bearer {raw_key}", raw_key)
    assert raw_key not in redacted
    assert "[REDACTED]" in redacted

    clear_openrouter_api_key(sec_file)
    assert get_openrouter_api_key(sec_file) == ""


def test_mask_short_key():
    assert mask_api_key("short") == "********"
    assert mask_api_key("") == ""


def test_llm_client_factory_switching():
    cfg = AppConfig()
    assert isinstance(create_llm_client(cfg), OllamaClient)

    cfg.llm.provider = "openrouter"
    assert isinstance(create_llm_client(cfg), OpenRouterClient)


def test_openrouter_secret_endpoints_never_leak_raw_key(tmp_path: Path, monkeypatch):
    sec_file = tmp_path / ".secrets.json"
    monkeypatch.setattr("app.secrets_manager.SECRETS_PATH", sec_file)
    monkeypatch.setattr("app.main.get_openrouter_api_key", lambda: get_openrouter_api_key(sec_file))
    monkeypatch.setattr("app.main.set_openrouter_api_key", lambda k: set_openrouter_api_key(k, sec_file))
    monkeypatch.setattr("app.main.clear_openrouter_api_key", lambda: clear_openrouter_api_key(sec_file))

    client = TestClient(app)
    secret = "sk-or-v1-testkey9988776655443322"

    save_resp = client.post("/api/secrets/openrouter", json={"api_key": secret})
    assert save_resp.status_code == 200
    assert secret not in save_resp.text
    assert "3322" not in save_resp.text
    assert save_resp.json()["masked_key"] == "********"

    status_resp = client.get("/api/secrets/openrouter")
    assert status_resp.status_code == 200
    assert status_resp.json()["has_key"] is True
    assert secret not in status_resp.text
    assert "3322" not in status_resp.text
    assert status_resp.json()["masked_key"] == "********"

    cfg_resp = client.get("/api/config")
    assert secret not in cfg_resp.text

    health_resp = client.get("/api/health")
    assert secret not in health_resp.text
    assert "3322" not in health_resp.text
    assert health_resp.json()["openrouter"]["masked_key"] == "********"

    del_resp = client.delete("/api/secrets/openrouter")
    assert del_resp.status_code == 200
    assert client.get("/api/secrets/openrouter").json()["has_key"] is False
