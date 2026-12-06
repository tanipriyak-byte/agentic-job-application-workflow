"""Tests for Playwright MCP accessibility snapshot parsing."""

from app.snapshot_parser import parse_playwright_snapshot

SAMPLE_SNAPSHOT = """
Page URL: http://127.0.0.1:8000/demo-portal
Page Title: Acme Robotics Career Portal
- document:
  - heading "Step 1: Contact & Links" [level=1]
  - generic:
    - text "First Name *"
    - textbox "First Name *" [ref=e14]
    - textbox "Email Address *" [ref=e15]: alex@example.com
    - combobox "Are you legally authorized to work in the United States? *" [ref=e18]:
      - option "Select..." [selected]
      - option "Yes"
      - option "No"
    - radiogroup "Willing to relocate? *":
      - radio "Yes" [ref=e21]
      - radio "No" [ref=e22]
    - checkbox "I certify that all information is true *" [ref=e25]
    - button "Choose File" [ref=e27]
    - button "Next Step" [ref=e30]
    - button "Submit Application" [ref=e31]
"""


def test_parse_snapshot_extracts_fields_and_buttons():
    parsed = parse_playwright_snapshot(SAMPLE_SNAPSHOT)
    assert parsed.url == "http://127.0.0.1:8000/demo-portal"
    assert parsed.title == "Acme Robotics Career Portal"
    assert len(parsed.fields) == 6

    first_name = parsed.fields[0]
    assert first_name.ref == "e14"
    assert first_name.role == "textbox"
    assert first_name.required is True

    email = parsed.fields[1]
    assert email.ref == "e15"
    assert email.value == "alex@example.com"

    combo = parsed.fields[2]
    assert combo.role == "combobox"
    assert combo.options == ["Select...", "Yes", "No"]
    assert combo.value == "Select..."

    radio = parsed.fields[3]
    assert radio.role == "radio"
    assert radio.label == "Willing to relocate? *"
    assert [c["label"] for c in radio.radio_choices] == ["Yes", "No"]

    chk = parsed.fields[4]
    assert chk.role == "checkbox"
    assert chk.checked is False

    upload = parsed.fields[5]
    assert upload.role == "file_upload"
    assert upload.ref == "e27"

    assert len(parsed.buttons) == 2
    assert parsed.buttons[0].kind == "next"
    assert parsed.buttons[1].kind == "submit"
