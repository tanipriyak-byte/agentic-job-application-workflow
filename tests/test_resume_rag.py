"""Tests for Lever radio/checkbox_group grouping, Smart Resume retrieval, and fallback chain."""

import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

from app.apply_agent import _match_fields_with_smart_resume
from app.config_manager import AppConfig
from app.main import app
from app.mcp_wrapper import _parse_multi_values
from app.resume_rag import chunk_resume_text, retrieve_relevant_chunks
from app.snapshot_parser import parse_playwright_snapshot


def test_lever_radio_list_and_multiselect_checkbox_group_parsing():
    snap = """### Page
- Page URL: https://jobs.lever.co/laminarprojects/07cdbd87/apply
- document:
  - heading "AI Engineer" [level=4] [ref=e103]
  - list [ref=e104]:
    - listitem [ref=e105]:
      - generic [ref=e106]:
        - generic [ref=e108]:
          - text: 1. Which best describes your experience building with LLMs?
          - generic [ref=e109]: ✱
        - list [ref=e111]:
          - listitem [ref=e112]:
            - radio "Academic experience" [ref=e114]
            - generic [ref=e115]: Academic experience
          - listitem [ref=e116]:
            - radio "Personal or side projects" [ref=e118]
            - generic [ref=e119]: Personal or side projects
          - listitem [ref=e120]:
            - radio "Features used by real users, 1–2 years" [ref=e126]
            - generic [ref=e127]: Features used by real users, 1–2 years
    - listitem [ref=e132]:
      - generic [ref=e133]:
        - generic [ref=e135]:
          - text: 2. Which of these have you done for an AI or ML feature running in production? (select all that apply)
          - generic [ref=e136]: ✱
        - list [ref=e138]:
          - listitem [ref=e139]:
            - checkbox "Containerised and deployed it (e.g. Docker, Kubernetes)" [ref=e141]
            - generic [ref=e142]: Containerised and deployed it (e.g. Docker, Kubernetes)
          - listitem [ref=e143]:
            - checkbox "Set up monitoring or observability (e.g. latency, errors, cost, Langfuse, Grafana)" [ref=e145]
            - generic [ref=e146]: Set up monitoring or observability (e.g. latency, errors, cost, Langfuse, Grafana)
          - listitem [ref=e147]:
            - checkbox "None of these yet" [ref=e165]
            - generic [ref=e166]: None of these yet
"""
    parsed = parse_playwright_snapshot(snap)
    assert len(parsed.fields) == 2

    q1 = parsed.fields[0]
    assert q1.role == "radio"
    assert q1.label == "1. Which best describes your experience building with LLMs? *"
    assert q1.required is True
    assert [c["label"] for c in q1.radio_choices] == [
        "Academic experience",
        "Personal or side projects",
        "Features used by real users, 1–2 years",
    ]

    q2 = parsed.fields[1]
    assert q2.role == "checkbox_group"
    assert q2.label == "2. Which of these have you done for an AI or ML feature running in production? (select all that apply) *"
    assert q2.required is True
    assert len(q2.checkbox_choices) == 3

    multi = _parse_multi_values(
        "Containerised and deployed it (e.g. Docker, Kubernetes) || Set up monitoring or observability (e.g. latency, errors, cost, Langfuse, Grafana)"
    )
    assert len(multi) == 2
    assert "langfuse" in multi[1]


def test_smart_resume_chunking_retrieval_and_fallback_chain():
    resume_txt = """SUMMARY
Senior AI Engineer with 3 years building LLM features in production.

EXPERIENCE
Northstar Cloud Labs (2023-2026)
- Containerised and deployed LLM RAG microservices using Docker and Kubernetes.
- Set up observability and token cost tracking with Langfuse and Grafana.

EDUCATION
B.S. in Computer Science, UT Austin
"""
    chunks = chunk_resume_text(resume_txt)
    assert len(chunks) >= 2
    top = retrieve_relevant_chunks("Docker Kubernetes Langfuse production observability", chunks, top_k=2)
    assert any("Docker" in c["text"] for c in top)

    class MockLLM:
        def __init__(self):
            self.calls = []

        async def chat_json(self, system_prompt: str, user_prompt: str, model_override=None):
            self.calls.append(system_prompt)
            if "Candidate Resume Excerpts" in user_prompt:
                # Prioritize Smart Resume for First Name & production AI tools; mark e3 & e4 not in resume
                return {
                    "answers": [
                        {"ref": "e1", "found": True, "value": "Tanya", "confidence": 0.96},
                        {"ref": "e2", "found": True, "value": ["Containerised and deployed it"], "confidence": 0.92},
                        {"ref": "e3", "found": False, "value": None, "confidence": 0.0},
                        {"ref": "e4", "found": False, "value": None, "confidence": 0.0},
                    ]
                }
            # Fallback to personal_info.json answers e3 (custom JSON field), leaves e4 unmatched
            return {
                "mappings": [
                    {"ref": "e3", "matched_key": "custom_fields.favorite_ide", "value": "VS Code", "confidence": 0.9},
                    {"ref": "e4", "matched_key": None, "value": None, "confidence": 0.0},
                ]
            }

    cfg = AppConfig()
    cfg.agent.smart_fill_from_resume = True
    profile = {
        "personal": {"first_name": "Alex"},
        "custom_fields": {"favorite_ide": "VS Code"},
    }
    smart_data = {"filename": "my_cv.pdf", "chunks": chunks}
    snap = """- document:
  - textbox "First Name *" [ref=e1]
  - textbox "What production AI tools have you used?" [ref=e2]
  - textbox "Preferred IDE?" [ref=e3]
  - textbox "Favorite color?" [ref=e4]
"""
    fields = parse_playwright_snapshot(snap).fields
    matched, unmatched = asyncio.run(
        _match_fields_with_smart_resume(fields, profile, smart_data, MockLLM(), cfg)
    )
    by_ref = {m["field"].ref: m for m in matched}
    assert by_ref["e1"]["value"] == "Tanya"
    assert "smart_resume" in by_ref["e1"]["matched_key"]
    assert "smart_resume" in by_ref["e2"]["matched_key"]
    assert by_ref["e3"]["matched_key"] == "custom_fields.favorite_ide"
    assert [f.ref for f in unmatched] == ["e4"]


def test_long_question_and_cover_letter_upload_label_not_truncated():
    snap = """### Page
- Page URL: https://jobs.lever.co/laminarprojects/07cdbd87/apply
- document:
  - list [ref=e104]:
    - listitem [ref=e167]:
      - generic [ref=e168]:
        - generic [ref=e170]:
          - text: 3. Tell us about an AI or LLM feature you built that real users relied on. What problem did it solve, how did you know it was working well, and what's one thing you changed after it went live? (150–250 words)
          - generic [ref=e171]: ✱
        - textbox [ref=e173]
    - listitem [ref=e177]:
      - generic [ref=e178]:
        - generic [ref=e180]:
          - text: Please attach your cover letter and let us know why you would like to join us.
          - generic [ref=e181]: ✱
        - link "Upload file Choose File" [ref=e183] [cursor=pointer]:
          - generic [ref=e186]: Upload file
          - button "Choose File" [ref=e187]
"""
    parsed = parse_playwright_snapshot(snap)
    assert len(parsed.fields) == 2
    assert parsed.fields[0].label.startswith("3. Tell us about an AI or LLM feature you built")
    assert parsed.fields[0].required is True
    assert parsed.fields[1].role == "file_upload"
    assert parsed.fields[1].label == "Please attach your cover letter and let us know why you would like to join us. *"


def test_smart_resume_and_attachment_endpoints(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("app.config_manager.CONFIG_PATH", tmp_path / "config.json")
    cfg = AppConfig()
    cfg.paths.uploads_dir = str(tmp_path / "uploads")
    cfg.paths.smart_resume_file = str(tmp_path / "smart_resume.json")
    cfg.paths.personal_info_file = str(tmp_path / "personal_info.json")
    monkeypatch.setattr("app.main.load_config", lambda: cfg)
    monkeypatch.setattr("app.main.update_config_partial", lambda patch: cfg)

    client = TestClient(app)
    up = client.post(
        "/api/smart-resume/upload",
        files={"file": ("cv.txt", b"EXPERIENCE\nBuilt Python FastAPI agents and Docker pipelines.", "text/plain")},
        data={"enable_smart_fill": "true", "save_as_default_resume_file": "true"},
    )
    assert up.status_code == 200
    assert up.json()["has_resume"] is True
    assert up.json()["chunk_count"] >= 1

    att = client.post(
        "/api/uploads/file",
        files={"file": ("cover.txt", b"Cover letter body", "text/plain")},
    )
    assert att.status_code == 200
    assert Path(att.json()["path"]).exists()
