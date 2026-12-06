"""Configuration management for the Agentic Job Search & Application Portal."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

IS_FROZEN = bool(getattr(sys, "frozen", False))
RESOURCE_DIR = (
    Path(getattr(sys, "_MEIPASS")).resolve()
    if IS_FROZEN and hasattr(sys, "_MEIPASS")
    else Path(__file__).resolve().parent.parent
)
BASE_DIR = (
    (Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "AgenticJobPortal").resolve()
    if IS_FROZEN
    else Path(__file__).resolve().parent.parent
)
CONFIG_PATH = BASE_DIR / "config.json"
MCP_SERVERS_PATH = BASE_DIR / "mcp_servers.json"


def ensure_runtime_files() -> None:
    """Seed writable config and profile data from bundled resources when running frozen."""
    if not IS_FROZEN:
        return
    BASE_DIR.mkdir(parents=True, exist_ok=True)
    (BASE_DIR / "data").mkdir(parents=True, exist_ok=True)
    for rel in ("config.json", "mcp_servers.json", "data/personal_info.json"):
        dest = BASE_DIR / rel
        src = RESOURCE_DIR / rel
        if not dest.exists() and src.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)


class LLMConfig(BaseModel):
    provider: str = "ollama"  # "ollama" | "openrouter"


class OllamaConfig(BaseModel):
    base_url: str = "http://127.0.0.1:11434"
    model: str = "qwen2.5:1.5b"
    fallback_models: list[str] = Field(
        default_factory=lambda: ["qwen3:1.7b", "qwen2.5:3b", "qwen2.5:0.5b", "llama3.2:1b"]
    )
    num_ctx: int = 4096
    temperature: float = 0.1
    num_predict: int = 1024
    keep_alive: str = "5m"
    timeout_seconds: int = 90


class OpenRouterConfig(BaseModel):
    base_url: str = "https://openrouter.ai/api/v1"
    model: str = "qwen/qwen3.8-flash"
    temperature: float = 0.1
    max_tokens: int = 1500
    timeout_seconds: int = 60
    site_url: str = "http://127.0.0.1:8000"
    app_name: str = "Agentic Job Portal"


class SearchConfig(BaseModel):
    default_location: str = "Remote"
    results_limit: int = 15
    exclude_easy_apply: bool = True
    resolve_external_urls: bool = True
    remote_only: bool = False
    hours_old: int = 168
    max_resume_chars: int = 4500


class AgentConfig(BaseModel):
    headless: bool = False
    max_form_pages: int = 10
    fields_per_batch: int = 8
    max_snapshot_chars: int = 6000
    confidence_threshold: float = 0.65
    enable_fast_alias_match: bool = True
    enable_semantic_navigation: bool = True
    auto_google_sso: bool = True
    smart_fill_from_resume: bool = False
    prompt_for_optional_unmatched: bool = True
    auto_advance_pages: bool = True
    pause_before_submit: bool = True
    page_transition_wait_seconds: float = 2.5
    action_delay_ms: int = 250
    capture_screenshot_on_review: bool = True


class PathsConfig(BaseModel):
    personal_info_file: str = "data/personal_info.json"
    applications_log_file: str = "data/applications_log.json"
    smart_resume_file: str = "data/smart_resume.json"
    uploads_dir: str = "data/uploads"


class ServerConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8000


class AppConfig(BaseModel):
    llm: LLMConfig = Field(default_factory=LLMConfig)
    ollama: OllamaConfig = Field(default_factory=OllamaConfig)
    openrouter: OpenRouterConfig = Field(default_factory=OpenRouterConfig)
    search: SearchConfig = Field(default_factory=SearchConfig)
    agent: AgentConfig = Field(default_factory=AgentConfig)
    paths: PathsConfig = Field(default_factory=PathsConfig)
    server: ServerConfig = Field(default_factory=ServerConfig)


class MCPServerEntry(BaseModel):
    enabled: bool = True
    command: str
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: int = 60
    description: str = ""


class MCPServersConfig(BaseModel):
    mcpServers: dict[str, MCPServerEntry] = Field(default_factory=dict)


def load_config(path: Path = CONFIG_PATH) -> AppConfig:
    if not path.exists():
        cfg = AppConfig()
        save_config(cfg, path)
        return cfg
    raw = json.loads(path.read_text(encoding="utf-8"))
    return AppConfig.model_validate(raw)


def save_config(cfg: AppConfig, path: Path = CONFIG_PATH) -> AppConfig:
    path.write_text(json.dumps(cfg.model_dump(), indent=2) + "\n", encoding="utf-8")
    return cfg


def update_config_partial(patch: dict[str, Any], path: Path = CONFIG_PATH) -> AppConfig:
    current = load_config(path).model_dump()
    for section, values in patch.items():
        if isinstance(values, dict) and isinstance(current.get(section), dict):
            current[section].update(values)
        else:
            current[section] = values
    updated = AppConfig.model_validate(current)
    return save_config(updated, path)


def load_mcp_servers(path: Path = MCP_SERVERS_PATH) -> MCPServersConfig:
    if not path.exists():
        return MCPServersConfig()
    raw = json.loads(path.read_text(encoding="utf-8"))
    return MCPServersConfig.model_validate(raw)


def save_mcp_servers(cfg: MCPServersConfig, path: Path = MCP_SERVERS_PATH) -> MCPServersConfig:
    path.write_text(json.dumps(cfg.model_dump(), indent=2) + "\n", encoding="utf-8")
    return cfg


def resolve_project_path(rel_or_abs: str) -> Path:
    p = Path(rel_or_abs)
    return p if p.is_absolute() else (BASE_DIR / p).resolve()
