"""Tests for resume extraction, keyword combination, and field matching."""

import asyncio

from app.apply_agent import _match_fields
from app.config_manager import AppConfig
from app.ollama_client import OllamaClient, parse_json_object
from app.resume_parser import combine_search_keywords, extract_keywords_from_resume
from app.snapshot_parser import FormField


def test_parse_json_object_strips_think_and_fences():
    raw = '<think>reasoning</think>\n```json\n{"skills": ["Python", "FastAPI"]}\n```'
    assert parse_json_object(raw) == {"skills": ["Python", "FastAPI"]}


def test_combine_search_keywords():
    merged = combine_search_keywords("Backend Engineer", "Backend Engineer Python FastAPI Docker", [])
    assert "Backend Engineer" in merged
    assert "Python" in merged
    assert merged.lower().count("backend") == 1


def test_resume_extract_falls_back_cleanly_when_ollama_offline():
    cfg = AppConfig()
    cfg.ollama.base_url = "http://127.0.0.1:59999"  # unreachable port
    cfg.ollama.timeout_seconds = 1
    ollama = OllamaClient(cfg.ollama)

    res = asyncio.run(
        extract_keywords_from_resume(
            "Experienced Python and FastAPI Software Engineer with Docker and PostgreSQL skills.",
            ollama=ollama,
            manual_keywords="Remote",
        )
    )
    assert res["llm_used"] is False
    assert "Python" in res["skills"]
    assert "FastAPI" in res["skills"]
    assert "Remote" in res["combined_search_query"]


def test_fast_alias_matching_and_unmatched_detection():
    cfg = AppConfig()
    cfg.ollama.base_url = "http://127.0.0.1:59999"
    cfg.ollama.timeout_seconds = 1
    ollama = OllamaClient(cfg.ollama)

    profile = {
        "personal": {"first_name": "Alex", "email": "alex@example.com"},
        "custom_fields": {},
    }
    fields = [
        FormField(ref="e1", role="textbox", label="First Name *", required=True),
        FormField(ref="e2", role="textbox", label="Email Address *", required=True),
        FormField(ref="e3", role="textbox", label="Security Clearance Level *", required=True),
    ]
    matched, unmatched = asyncio.run(_match_fields(fields, profile, ollama, cfg))
    matched_refs = {m["field"].ref: m["value"] for m in matched}
    assert matched_refs == {"e1": "Alex", "e2": "alex@example.com"}
    assert [f.ref for f in unmatched] == ["e3"]
