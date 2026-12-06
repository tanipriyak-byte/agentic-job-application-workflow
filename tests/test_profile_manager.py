"""Tests for personal_info.json management and field appending."""

import json
from pathlib import Path

from app.profile_manager import (
    delete_profile_field,
    flatten_profile,
    load_personal_info,
    profile_for_prompt,
    set_profile_field,
    suggest_canonical_key,
)


def test_profile_add_update_delete(tmp_path: Path):
    p = tmp_path / "personal_info.json"
    p.write_text(
        json.dumps(
            {
                "personal": {"first_name": "Alex", "email": "alex@example.com"},
                "custom_fields": {},
            }
        ),
        encoding="utf-8",
    )

    # Append bare key -> goes to custom_fields
    updated = set_profile_field(p, "security_clearance", "None")
    assert updated["custom_fields"]["security_clearance"] == "None"

    # Update existing nested leaf without full path
    updated = set_profile_field(p, "first_name", "Jordan")
    assert updated["personal"]["first_name"] == "Jordan"

    # Explicit dot-path creation
    updated = set_profile_field(p, "links.github_url", "https://github.com/jordan")
    assert updated["links"]["github_url"] == "https://github.com/jordan"

    flat = flatten_profile(load_personal_info(p))
    assert flat["personal.first_name"] == "Jordan"
    assert flat["custom_fields.security_clearance"] == "None"

    prompt_str = profile_for_prompt(updated, max_chars=500)
    assert "personal.first_name: Jordan" in prompt_str

    after_del = delete_profile_field(p, "custom_fields.security_clearance")
    assert "security_clearance" not in after_del["custom_fields"]


def test_suggest_canonical_key():
    key = suggest_canonical_key("Do you currently hold an active security clearance? *")
    assert key.startswith("custom_fields.")
    assert "do_you_currently" in key
