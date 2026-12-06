"""Manage personal_info.json: read, flatten for LLM prompts, and append/update fields."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


def load_personal_info(path: Path) -> dict[str, Any]:
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        default: dict[str, Any] = {"personal": {}, "custom_fields": {}}
        path.write_text(json.dumps(default, indent=2) + "\n", encoding="utf-8")
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def save_personal_info(path: Path, data: dict[str, Any]) -> dict[str, Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return data


def flatten_profile(data: dict[str, Any], prefix: str = "") -> dict[str, str]:
    """Flatten nested personal_info.json into dot-notation key -> string value pairs."""
    flat: dict[str, str] = {}
    for key, val in data.items():
        full_key = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(val, dict):
            flat.update(flatten_profile(val, full_key))
        elif isinstance(val, list):
            flat[full_key] = ", ".join(str(x) for x in val)
        elif val is not None and str(val).strip() != "":
            flat[full_key] = str(val)
    return flat


def set_profile_field(path: Path, key_path: str, value: Any) -> dict[str, Any]:
    """Set or append a field by dot-path (e.g., 'custom_fields.desired_start_date' or 'salary').

    If no section dot is given and the key doesn't already exist at root, stores under
    'custom_fields.<sanitized_key>' unless an existing top-level/nested match exists.
    """
    data = load_personal_info(path)
    clean_path = key_path.strip()
    if not clean_path:
        raise ValueError("Field key cannot be empty.")

    parts = [p.strip() for p in clean_path.split(".") if p.strip()]
    if len(parts) == 1 and parts[0] not in data:
        # Check if key exists inside one of the known sections first
        existing_parent = _find_existing_key_path(data, parts[0])
        if existing_parent:
            parts = existing_parent.split(".")
        else:
            if "custom_fields" not in data or not isinstance(data["custom_fields"], dict):
                data["custom_fields"] = {}
            parts = ["custom_fields", parts[0]]

    cursor: dict[str, Any] = data
    for segment in parts[:-1]:
        if segment not in cursor or not isinstance(cursor[segment], dict):
            cursor[segment] = {}
        cursor = cursor[segment]

    cursor[parts[-1]] = value
    return save_personal_info(path, data)


def delete_profile_field(path: Path, key_path: str) -> dict[str, Any]:
    data = load_personal_info(path)
    parts = [p.strip() for p in key_path.strip().split(".") if p.strip()]
    if not parts:
        return data
    cursor: Any = data
    for segment in parts[:-1]:
        if not isinstance(cursor, dict) or segment not in cursor:
            return data
        cursor = cursor[segment]
    if isinstance(cursor, dict) and parts[-1] in cursor:
        del cursor[parts[-1]]
    return save_personal_info(path, data)


def _find_existing_key_path(data: dict[str, Any], leaf: str, prefix: str = "") -> str | None:
    for k, v in data.items():
        p = f"{prefix}.{k}" if prefix else k
        if k == leaf and not isinstance(v, dict):
            return p
        if isinstance(v, dict):
            found = _find_existing_key_path(v, leaf, p)
            if found:
                return found
    return None


def suggest_canonical_key(label: str) -> str:
    """Turn a form label like 'Are you willing to relocate?' into a clean snake_case key."""
    cleaned = re.sub(r"[^a-zA-Z0-9\s]+", " ", label.lower()).strip()
    tokens = [t for t in cleaned.split() if t]
    # Trim overly long question prefixes while preserving uniqueness
    if len(tokens) > 6:
        tokens = tokens[:6]
    key = "_".join(tokens) or "custom_field"
    return f"custom_fields.{key}"


def profile_for_prompt(data: dict[str, Any], max_chars: int = 2200) -> str:
    """Serialize flattened profile compactly so small local LLMs fit comfortably in 4096 ctx."""
    flat = flatten_profile(data)
    lines: list[str] = []
    total = 0
    for k, v in flat.items():
        # Truncate very long paragraphs like cover letter in mapping prompt
        val_display = v if len(v) <= 220 else (v[:217] + "...")
        line = f"- {k}: {val_display}"
        if total + len(line) + 1 > max_chars:
            break
        lines.append(line)
        total += len(line) + 1
    return "\n".join(lines)
