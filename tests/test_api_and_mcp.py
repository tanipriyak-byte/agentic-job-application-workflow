"""Tests for FastAPI endpoints and LinkedIn MCP server protocol & URL unwrapping."""

import asyncio
import sys

from fastapi.testclient import TestClient

from app.apply_agent import (
    _find_external_tab_index,
    _find_linkedin_offsite_apply_control,
    _find_tab_by_host,
    _is_linkedin_url,
    _is_security_verification_page,
    _should_attempt_google_sso,
    _try_fast_alias,
)
from app.config_manager import load_mcp_servers
from app.main import app
from app.mcp_wrapper import MCPConnection, _find_matching_option_ref, _resolve_command, _resolve_windows_browser
from app.snapshot_parser import FormField, _classify_button, parse_playwright_snapshot
from mcp_servers.linkedin_mcp import _parse_job_posting_html, unwrap_linkedin_redirect


def test_unwrap_linkedin_redirect_and_easy_apply_detection():
    wrapped = "https://www.linkedin.com/jobs/view/externalApply/12345?url=https%3A%2F%2Fboards.greenhouse.io%2Facme%2Fjobs%2F999"
    assert unwrap_linkedin_redirect(wrapped) == "https://boards.greenhouse.io/acme/jobs/999"

    ext_html = f'<code id="applyUrl"><!--"{wrapped}"--></code><div class="show-more-less-html__markup">Python role</div>'
    ext_parsed = _parse_job_posting_html(ext_html, "https://www.linkedin.com/jobs/view/12345")
    assert ext_parsed["is_easy_apply"] is False
    assert ext_parsed["has_external_portal"] is True
    assert ext_parsed["apply_url"] == "https://boards.greenhouse.io/acme/jobs/999"

    easy_html = '<button class="easy-apply-button">Easy Apply</button><div class="show-more-less-html__markup">Role</div>'
    easy_parsed = _parse_job_posting_html(easy_html, "https://www.linkedin.com/jobs/view/54321")
    assert easy_parsed["is_easy_apply"] is True
    assert easy_parsed["has_external_portal"] is False
    assert easy_parsed["apply_url"] == ""

    # 2026 guest HTML format: offsite tracking marker without embedded applyUrl
    offsite_2026_html = (
        '<a data-tracking-control-name="public_jobs_apply-link-offsite_contextual-sign-in-modal_join-link">Join</a>'
        '<div class="show-more-less-html__markup">Backend role</div>'
    )
    offsite_parsed = _parse_job_posting_html(offsite_2026_html, "https://www.linkedin.com/jobs/view/99999")
    assert offsite_parsed["is_easy_apply"] is False
    assert offsite_parsed["has_external_portal"] is True

    onsite_2026_html = (
        '<a data-tracking-control-name="public_jobs_apply-link-onsite_contextual-sign-in-modal_join-link">Join</a>'
        '<div class="show-more-less-html__markup">Easy role</div>'
    )
    onsite_parsed = _parse_job_posting_html(onsite_2026_html, "https://www.linkedin.com/jobs/view/88888")
    assert onsite_parsed["is_easy_apply"] is True
    assert onsite_parsed["has_external_portal"] is False


def test_linkedin_mcp_stdio_handshake():
    async def _check():
        servers = load_mcp_servers().mcpServers
        async with MCPConnection("linkedin", servers["linkedin"]) as conn:
            assert "search_linkedin_jobs" in conn.tools
            assert "get_linkedin_job_details" in conn.tools
            assert "resolve_external_apply_url" in conn.tools

    asyncio.run(_check())


def test_fastapi_portal_routes():
    client = TestClient(app)
    assert client.get("/").status_code == 200
    assert client.get("/demo-portal").status_code == 200

    cfg_resp = client.get("/api/config")
    assert cfg_resp.status_code == 200
    assert cfg_resp.json()["ollama"]["num_ctx"] == 4096

    prof_resp = client.get("/api/profile")
    assert prof_resp.status_code == 200
    assert "personal.first_name" in prof_resp.json()["flat"]

    # Block Easy Apply URLs at /api/apply/start
    blocked = client.post(
        "/api/apply/start",
        json={
            "job_title": "Eng",
            "company": "Co",
            "apply_url": "https://www.linkedin.com/jobs/view/123",
            "is_easy_apply": True,
        },
    )
    assert blocked.status_code == 400


def test_linkedin_url_host_and_external_tab_detection():
    assert _is_linkedin_url("https://www.linkedin.com/jobs/view/12345") is True
    assert _is_linkedin_url("https://sg.linkedin.com/jobs/view/12345") is True
    assert _is_linkedin_url("https://boards.greenhouse.io/acme/jobs/1?utm_source=linkedin.com") is False

    tabs_output = (
        "### Result\n"
        "- 0: [Software Engineer | LinkedIn](https://www.linkedin.com/jobs/view/12345)\n"
        "- 1: (current) [Apply at Acme](https://boards.greenhouse.io/acme/jobs/99?utm_source=linkedin.com)\n"
    )
    assert _find_external_tab_index(tabs_output) == 1

    snap_with_link = (
        "### Page\n"
        "- Page URL: https://www.linkedin.com/jobs/view/12345\n"
        "- document:\n"
        '  - link "Apply on company website" [ref=e42]\n'
    )
    parsed = parse_playwright_snapshot(snap_with_link)
    ctrl = _find_linkedin_offsite_apply_control(parsed.buttons + parsed.action_links)
    assert ctrl is not None
    assert ctrl.ref == "e42"


def test_security_verification_gate_and_apply_start_classification():
    assert _classify_button("Apply") == "apply_start"
    assert _classify_button("Apply Now") == "apply_start"
    assert _classify_button("Submit Application") == "submit"

    cf_snap = (
        "### Page\n"
        "- Page URL: https://applicants.bairesdev.com/job/545/311503/apply\n"
        "- Page Title: Just a moment...\n"
        "- document:\n"
        '  - heading "applicants.bairesdev.com" [level=1]\n'
        '  - text "Performing security verification"\n'
    )
    cf_parsed = parse_playwright_snapshot(cf_snap)
    assert _is_security_verification_page(cf_parsed) is True

    # Real job description page with Apply button is NOT a security gate
    jd_snap = (
        "### Page\n"
        "- Page URL: https://applicants.bairesdev.com/job/545/311503/apply\n"
        "- Page Title: Agentic AI Engineer\n"
        "- document:\n"
        '  - heading "Are you interested in this role?" [level=2]\n'
        '  - button "Apply" [ref=e20]\n'
    )
    jd_parsed = parse_playwright_snapshot(jd_snap)
    assert _is_security_verification_page(jd_parsed) is False
    assert jd_parsed.buttons[0].kind == "apply_start"


def test_easy_apply_prose_not_false_positive_and_google_sso_detection():
    # Job description mentioning "easy apply" in prose must NOT be flagged Easy Apply
    prose_html = (
        '<button class="apply-button apply-button--default top-card-layout__cta">Apply</button>'
        '<div class="show-more-less-html__markup">Please do not use Easy Apply; apply on our portal.</div>'
    )
    parsed_job = _parse_job_posting_html(prose_html, "https://www.linkedin.com/jobs/view/77777")
    assert parsed_job["is_easy_apply"] is False

    # Login screen with Email + Password + Continue with Google should trigger SSO
    login_snap = (
        "### Page\n"
        "- Page URL: https://portal.example.com/login\n"
        "- Page Title: Sign In\n"
        "- document:\n"
        '  - heading "Sign in to your account" [level=1]\n'
        '  - textbox "Email" [ref=e10]\n'
        '  - textbox "Password" [ref=e11]\n'
        '  - button "Continue with Google" [ref=e12]\n'
    )
    login_parsed = parse_playwright_snapshot(login_snap)
    assert _classify_button("Continue with Google") == "sso_google"
    assert _should_attempt_google_sso(login_parsed, login_parsed.buttons + login_parsed.action_links) is True

    tabs = "- 0: [Sign In](https://portal.example.com/login)\n- 1: [Sign in - Google Accounts](https://accounts.google.com/o/oauth2/v2/auth)\n"
    assert _find_tab_by_host(tabs, "accounts.google.com") == 1


def test_bairesdev_style_google_sso_snapshot_variants():
    # Variant 1: unnamed button with child text; Variant 2: generic [cursor=pointer]
    snap_variant1 = (
        "### Page\n"
        "- Page URL: https://applicants.bairesdev.com/login?careerId=545&jobId=294926\n"
        "- Page Title: Applicant Site\n"
        "- document:\n"
        '  - heading "Sign In" [level=2]\n'
        '  - heading "Applicant Site" [level=1]\n'
        '  - button [ref=e12] [cursor=pointer]:\n'
        '    - img [ref=e13]\n'
        '    - generic [ref=e14]: Sign in with Google\n'
        '  - textbox "Username *" [ref=e20]\n'
        '  - textbox "Access Code *" [ref=e21]\n'
    )
    p1 = parse_playwright_snapshot(snap_variant1)
    assert any(b.ref == "e12" and b.kind == "sso_google" for b in p1.buttons)
    assert _should_attempt_google_sso(p1, p1.buttons + p1.action_links) is True

    snap_variant2 = (
        "### Page\n"
        "- Page URL: https://applicants.bairesdev.com/login?careerId=545\n"
        "- document:\n"
        '  - generic [ref=e30] [cursor=pointer]: Sign in with Google\n'
        '  - textbox "Username *" [ref=e31]\n'
        '  - textbox "Access Code *" [ref=e32]\n'
    )
    p2 = parse_playwright_snapshot(snap_variant2)
    assert any(b.ref == "e30" and b.kind == "sso_google" for b in p2.buttons)
    assert _should_attempt_google_sso(p2, p2.buttons + p2.action_links) is True


def test_fast_alias_section_isolation_and_autocomplete_option_match():
    flat = {
        "personal.email": "alex@example.com",
        "links.linkedin_url": "https://linkedin.com/in/alex",
    }
    # Section header mentioning "Email" must NOT override "LinkedIn Profile"
    li_field = FormField(ref="e1", role="textbox", label="LinkedIn Profile", section="Contact Email & Social")
    hit = _try_fast_alias(li_field, flat)
    assert hit is not None
    assert hit["matched_key"] == "links.linkedin_url"

    # Negative/boolean checkbox must NOT be fast-matched to email or linkedin_url
    chk_field = FormField(ref="e2", role="checkbox", label="I don't have a LinkedIn Profile", section="Contact Email")
    assert _try_fast_alias(chk_field, flat) is None

    # Autocomplete option matching
    popup_snap = '- listbox:\n  - option "Canada" [ref=e80]\n  - option "United States" [ref=e81]\n'
    assert _find_matching_option_ref(popup_snap, "United States") == "e81"


def test_mat_select_preselected_value_and_contact_number_alias():
    snap = (
        "### Page\n"
        "- document:\n"
        '  - text "Phone type"\n'
        '  - combobox "Phone type Mobile" [ref=e55]\n'
        '  - textbox "Contact number *" [ref=e56]\n'
    )
    parsed = parse_playwright_snapshot(snap)
    combo = parsed.fields[0]
    assert combo.label == "Phone type"
    assert combo.value == "Mobile"

    contact = parsed.fields[1]
    hit = _try_fast_alias(contact, {"personal.phone": "+1-415-555-0194"})
    assert hit is not None
    assert hit["matched_key"] == "personal.phone"


def test_lever_heavy_asterisk_and_generic_placeholder_labels():
    lever_snap = """### Page
- Page URL: https://jobs.lever.co/laminarprojects/07cdbd87/apply
- document:
  - heading "Submit your application" [level=4] [ref=e28]
  - list [ref=e29]:
    - listitem [ref=e30]:
      - generic [ref=e31]:
        - text: Which location are you applying for?
        - generic [ref=e32]: ✱
      - combobox [ref=e35]:
        - option "Select..." [selected]
        - option "Portugal"
        - option "Poland"
    - listitem [ref=e43]:
      - generic [ref=e44]:
        - generic [ref=e45]:
          - text: Resume/CV
          - generic [ref=e46]: ✱
        - link [ref=e48] [cursor=pointer]:
          - /url: "#"
          - generic [ref=e51]: ATTACH RESUME/CV
          - button "Resume/CV ✱ ATTACH RESUME/CV" [ref=e52]
    - listitem [ref=e95]:
      - generic [ref=e96]:
        - generic [ref=e98]:
          - text: What is your annual salary expectation? (Include currency)
          - generic [ref=e99]: ✱
        - textbox "Type your response" [ref=e101]
"""
    parsed = parse_playwright_snapshot(lever_snap)
    assert len(parsed.fields) == 3

    loc = parsed.fields[0]
    assert loc.role == "combobox"
    assert loc.label == "Which location are you applying for? *"
    assert loc.required is True
    assert loc.options == ["Select...", "Portugal", "Poland"]

    resume = parsed.fields[1]
    assert resume.role == "file_upload"
    assert "Resume/CV" in resume.label
    assert resume.required is True

    salary = parsed.fields[2]
    assert salary.role == "textbox"
    assert salary.label == "What is your annual salary expectation? (Include currency) *"
    assert salary.required is True


def test_resolve_command_uses_active_python_for_default_aliases():
    for alias in (".venv/Scripts/python.exe", "./.venv/Scripts/python.exe", ".venv/bin/python", "python", "python3"):
        cmd, args = _resolve_command(alias, ["mcp_servers/linkedin_mcp.py"])
        assert cmd == sys.executable
        assert args[0].endswith("linkedin_mcp.py")

    custom_cmd, _ = _resolve_command("C:/custom/python.exe", [])
    assert custom_cmd == "C:/custom/python.exe"

    npx_cmd, _ = _resolve_command("npx", ["-y", "@playwright/mcp@latest"])
    assert "npx" in npx_cmd.lower()


def test_resolve_windows_browser_falls_back_to_msedge(monkeypatch):
    import app.mcp_wrapper as mw

    monkeypatch.setattr(mw.os, "name", "nt")
    monkeypatch.setattr(
        mw,
        "_has_windows_browser",
        lambda paths: any("msedge.exe" in str(p).lower() for p in paths),
    )
    out = _resolve_windows_browser(["-y", "@playwright/mcp@latest", "--browser", "chrome"])
    assert out == ["-y", "@playwright/mcp@latest", "--browser", "msedge"]


def test_resolve_command_frozen_dispatches_linkedin_mcp(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    cmd, args = _resolve_command(".venv/Scripts/python.exe", ["mcp_servers/linkedin_mcp.py"])
    assert cmd == sys.executable
    assert args == ["--mcp-linkedin"]
