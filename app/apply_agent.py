"""Multi-page Agentic Job Application Engine using Playwright MCP + Ollama + HITL."""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from app.config_manager import AppConfig, load_config, resolve_project_path
from app.llm_client import LLMClient, create_llm_client
from app.mcp_wrapper import PlaywrightMCPClient
from app.profile_manager import (
    flatten_profile,
    load_personal_info,
    profile_for_prompt,
    set_profile_field,
    suggest_canonical_key,
)
from app.resume_rag import load_smart_resume, match_fields_from_resume
from app.snapshot_parser import ActionButton, FormField, ParsedPage, parse_playwright_snapshot

FIELD_MATCH_SYSTEM_PROMPT = """You are an AI form-filling agent.
Given a user's personal profile and a list of web form fields, match each field to the best value from the profile.
Rules:
1. If a field has "options" (for "combobox" or "radio"), you MUST return one of the exact strings from "options" that best matches the profile.
2. For "checkbox_group" ("select all that apply") with "options", return a JSON array of matching exact strings from "options" (or [] if none match).
3. For single checkboxes ("type": "checkbox"), return "Yes" to check it or "No" to leave unchecked.
4. For negative checkboxes like "I don't have a LinkedIn Profile" or "No experience": if the profile HAS that item (e.g. links.linkedin_url exists), return "No" with high confidence (0.95) so it stays unchecked.
5. If the profile does NOT contain enough information to answer a field accurately, set "matched_key": null, "value": null, "confidence": 0.0. Do NOT invent facts.
6. Return ONLY valid JSON in this format:
{
  "mappings": [
    {"ref": "e14", "matched_key": "personal.first_name", "value": "Alex", "confidence": 0.98, "reason": "exact match"}
  ]
}"""

# Fast deterministic aliases to save LLM tokens/latency on 2GB VRAM hardware
_FAST_ALIASES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bfirst\s*name\b|\bgiven\s*name\b", re.I), "personal.first_name"),
    (re.compile(r"\blast\s*name\b|\bfamily\s*name\b|\bsurname\b", re.I), "personal.last_name"),
    (re.compile(r"\bfull\s*name\b|\byour\s*name\b", re.I), "personal.full_name"),
    (re.compile(r"\bpreferred\s*name\b|\bnickname\b", re.I), "personal.preferred_name"),
    (re.compile(r"\bpronouns\b", re.I), "personal.pronouns"),
    (re.compile(r"\be-?mail\b", re.I), "personal.email"),
    (re.compile(r"\bphone\s*type\b", re.I), "personal.phone_type"),
    (re.compile(r"\bcontact\s*number\b|\bphone\s*number\b|\bphone\b|\bmobile\b|\btelephone\b", re.I), "personal.phone"),
    (re.compile(r"\bstreet\b|\baddress\s*line\b|\bmailing\s*address\b", re.I), "address.street"),
    (re.compile(r"\bcity\b|\btown\b", re.I), "address.city"),
    (re.compile(r"\bstate\b|\bprovince\b|\bregion\b", re.I), "address.state"),
    (re.compile(r"\bzip\b|\bpostal\s*code\b", re.I), "address.postal_code"),
    (re.compile(r"\bcountry\b", re.I), "address.country"),
    (re.compile(r"\blinkedin\b", re.I), "links.linkedin_url"),
    (re.compile(r"\bgithub\b", re.I), "links.github_url"),
    (re.compile(r"\bportfolio\b|\bpersonal\s*website\b|\bwebsite\b", re.I), "links.portfolio_url"),
    (re.compile(r"\bcurrent\s*title\b|\bjob\s*title\b", re.I), "professional.current_title"),
    (re.compile(r"\bcurrent\s*company\b|\bcurrent\s*employer\b", re.I), "professional.current_company"),
    (re.compile(r"\byears\s*of\s*experience\b|\btotal\s*experience\b", re.I), "professional.years_of_experience"),
    (re.compile(r"\bdesired\s*salary\b|\bexpected\s*salary\b|\bcompensation\b", re.I), "professional.desired_salary"),
    (re.compile(r"\bnotice\s*period\b", re.I), "professional.notice_period"),
    (re.compile(r"\buniversity\b|\bschool\b|\bcollege\b|\binstitution\b", re.I), "education.university"),
    (re.compile(r"\bdegree\b", re.I), "education.highest_degree"),
    (re.compile(r"\bfield\s*of\s*study\b|\bmajor\b", re.I), "education.field_of_study"),
    (re.compile(r"\bgraduation\s*year\b", re.I), "education.graduation_year"),
    (re.compile(r"\bgpa\b", re.I), "education.gpa"),
    (re.compile(r"\bauthorized\s*to\s*work\b|\bwork\s*authorization\b|\blegally\s*authorized\b", re.I), "work_authorization.authorized_to_work_in_us"),
    (re.compile(r"\bsponsorship\b|\bvisa\s*sponsorship\b", re.I), "work_authorization.requires_sponsorship"),
    (re.compile(r"\bhow\s*did\s*you\s*hear\b|\bsource\b", re.I), "application_defaults.how_did_you_hear_about_us"),
    (re.compile(r"\bcover\s*letter\b", re.I), "application_defaults.cover_letter_text"),
    (re.compile(r"\bresume\b|\bcv\b", re.I), "application_defaults.resume_path"),
]


@dataclass
class PendingFieldPrompt:
    ref: str
    label: str
    role: str
    required: bool
    suggested_key: str
    options: list[str] = field(default_factory=list)


@dataclass
class ApplySession:
    session_id: str
    job_title: str
    company: str
    apply_url: str
    status: str = "starting"  # starting | running | awaiting_fields | awaiting_approval | submitted | cancelled | error
    current_page: int = 0
    events: list[dict[str, Any]] = field(default_factory=list)
    subscribers: list[asyncio.Queue[dict[str, Any]]] = field(default_factory=list)
    filled_log: list[dict[str, Any]] = field(default_factory=list)
    pending_prompts: list[PendingFieldPrompt] = field(default_factory=list)
    user_field_answers: dict[str, dict[str, str]] = field(default_factory=dict)  # ref -> {key, value, skip}
    field_answer_event: asyncio.Event = field(default_factory=asyncio.Event)
    approval_decision: str | None = None  # "approve" | "cancel"
    approval_event: asyncio.Event = field(default_factory=asyncio.Event)
    screenshot_b64: str | None = None
    final_submit_label: str = "Submit Application"

    def emit(self, event_type: str, message: str, data: dict[str, Any] | None = None) -> None:
        payload = {
            "type": event_type,
            "message": message,
            "status": self.status,
            "page": self.current_page,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "data": data or {},
        }
        self.events.append(payload)
        for q in list(self.subscribers):
            q.put_nowait(payload)


class ApplicationManager:
    """Coordinates active Playwright MCP application sessions."""

    def __init__(self) -> None:
        self.sessions: dict[str, ApplySession] = {}

    def start_session(self, job_title: str, company: str, apply_url: str) -> ApplySession:
        sid = uuid.uuid4().hex[:12]
        session = ApplySession(
            session_id=sid,
            job_title=job_title,
            company=company,
            apply_url=apply_url,
        )
        self.sessions[sid] = session
        asyncio.create_task(self._run_session(session))
        return session

    def get_session(self, session_id: str) -> ApplySession | None:
        return self.sessions.get(session_id)

    def submit_missing_fields(self, session_id: str, answers: dict[str, dict[str, str]]) -> bool:
        session = self.sessions.get(session_id)
        if not session or session.status != "awaiting_fields":
            return False
        session.user_field_answers = answers
        session.field_answer_event.set()
        return True

    def submit_approval(self, session_id: str, decision: str) -> bool:
        session = self.sessions.get(session_id)
        if not session or session.status != "awaiting_approval":
            return False
        session.approval_decision = decision
        session.approval_event.set()
        return True

    async def _run_session(self, session: ApplySession) -> None:
        cfg = load_config()
        profile_path = resolve_project_path(cfg.paths.personal_info_file)
        log_path = resolve_project_path(cfg.paths.applications_log_file)
        llm_client = create_llm_client(cfg)

        session.status = "running"
        session.emit("status", f"Opening Playwright MCP browser for {session.company} - {session.job_title}")

        try:
            async with PlaywrightMCPClient(headless=cfg.agent.headless) as pw:
                session.emit("info", f"Playwright MCP connected. Navigating to {session.apply_url}")
                await pw.navigate(session.apply_url)
                await pw.wait(cfg.agent.page_transition_wait_seconds)

                # If LinkedIn withheld the external URL in guest HTML, follow the offsite Apply button via Playwright
                if _is_linkedin_url(session.apply_url):
                    resolved_external = await self._resolve_linkedin_offsite_in_browser(pw, session, cfg)
                    if not resolved_external:
                        return

                visited_signatures: set[str] = set()

                for page_num in range(1, cfg.agent.max_form_pages + 1):
                    session.current_page = page_num
                    snap_text = await pw.snapshot()
                    parsed: ParsedPage = parse_playwright_snapshot(
                        snap_text, max_chars=cfg.agent.max_snapshot_chars
                    )
                    # Give client-side SPAs (Angular/React) a moment to hydrate if snapshot is initially empty
                    for _spa_wait in range(3):
                        if (
                            parsed.fields
                            or parsed.buttons
                            or parsed.action_links
                            or _is_security_verification_page(parsed)
                            or _looks_like_confirmation_page(parsed)
                        ):
                            break
                        await pw.wait(1.5)
                        snap_text = await pw.snapshot()
                        parsed = parse_playwright_snapshot(
                            snap_text, max_chars=cfg.agent.max_snapshot_chars
                        )
                    session.emit(
                        "page_loaded",
                        f"Page {page_num}: found {len(parsed.fields)} form fields and {len(parsed.buttons)} buttons.",
                        {
                            "url": parsed.url or session.apply_url,
                            "title": parsed.title,
                            "headings": parsed.headings[:5],
                        },
                    )

                    # Report and pause cleanly on CAPTCHA / security verification gates (never bypass)
                    if _is_security_verification_page(parsed):
                        should_continue = await self._pause_for_manual_step(
                            session,
                            pw,
                            prompt_ref="security_gate",
                            title_msg="Security verification / CAPTCHA detected on portal.",
                            prompt_label="A security verification or CAPTCHA gate is blocking this page. Complete it directly in the Chrome window if you choose to, then click Continue (or click Cancel Agent).",
                            is_gate_prompt=True,
                        )
                        if not should_continue:
                            session.status = "cancelled"
                            session.emit("cancelled", "Stopped at security verification / CAPTCHA gate.")
                            _append_application_log(log_path, session, "cancelled_captcha_gate")
                            return
                        continue

                    # Detect if we're already on a confirmation page after submission
                    if _looks_like_confirmation_page(parsed):
                        session.status = "submitted"
                        session.emit("submitted", "Application confirmation page detected!")
                        _append_application_log(log_path, session, "submitted")
                        return

                    # Auto-handle login/auth pages that offer "Continue with Google" using saved Chrome session
                    all_controls = parsed.buttons + parsed.action_links
                    if cfg.agent.auto_google_sso and _should_attempt_google_sso(parsed, all_controls):
                        sso_ok = await self._try_google_sso(pw, parsed, all_controls, session, profile_path, cfg)
                        if sso_ok:
                            continue

                    # Identify unfilled actionable fields (never re-prompt file_upload fields already uploaded in this session)
                    already_uploaded = {
                        (x.get("url", ""), x.get("label", ""))
                        for x in session.filled_log
                        if x.get("role") == "file_upload"
                    }
                    cur_url = parsed.url or session.apply_url
                    actionable_fields = [
                        f
                        for f in parsed.fields
                        if not f.disabled
                        and _needs_filling(f)
                        and not (f.role == "file_upload" and (cur_url, f.label) in already_uploaded)
                    ]

                    if actionable_fields:
                        profile_data = load_personal_info(profile_path)
                        smart_resume_path = resolve_project_path(cfg.paths.smart_resume_file)
                        smart_resume_data = (
                            load_smart_resume(smart_resume_path)
                            if cfg.agent.smart_fill_from_resume
                            else {}
                        )
                        matched, unmatched = await _match_fields_with_smart_resume(
                            actionable_fields,
                            profile_data,
                            smart_resume_data,
                            llm_client,
                            cfg,
                            on_error=lambda msg: session.emit("warning", msg),
                            on_progress=lambda msg: session.emit("progress", msg),
                        )

                        # Fill matched fields via Playwright MCP
                        for item in matched:
                            ff: FormField = item["field"]
                            raw_val = item["value"]
                            val_display = (
                                " || ".join(str(x) for x in raw_val)
                                if isinstance(raw_val, list)
                                else str(raw_val)
                            )
                            if ff.role == "file_upload" and not Path(val_display).exists():
                                # Treat missing resume file path as unmatched so user can pick or skip
                                unmatched.append(ff)
                                continue
                            try:
                                await pw.fill_field(ff, raw_val)
                            except Exception as fill_exc:
                                session.emit(
                                    "warning",
                                    f"Could not auto-fill '{ff.label}' ({fill_exc}); prompting you instead.",
                                )
                                unmatched.append(ff)
                                continue
                            session.filled_log.append(
                                {
                                    "page": page_num,
                                    "url": cur_url,
                                    "role": ff.role,
                                    "label": ff.label,
                                    "value": val_display,
                                    "source_key": item["matched_key"],
                                    "confidence": item["confidence"],
                                }
                            )
                            session.emit(
                                "field_filled",
                                f"Filled '{ff.label}' <- {item['matched_key']} ({item['confidence']:.0%})",
                                {"label": ff.label, "value": val_display, "key": item["matched_key"]},
                            )
                            await asyncio.sleep(cfg.agent.action_delay_ms / 1000.0)

                        # Filter unmatched fields according to knob prompt_for_optional_unmatched
                        fields_to_prompt = [
                            f
                            for f in unmatched
                            if cfg.agent.prompt_for_optional_unmatched or f.required
                        ]

                        # Wait for HITL if any fields could not be matched!
                        if fields_to_prompt:
                            session.pending_prompts = [
                                PendingFieldPrompt(
                                    ref=f.ref,
                                    label=f.label,
                                    role=f.role,
                                    required=f.required,
                                    suggested_key=_suggest_key_for_field(f),
                                    options=(
                                        [c["label"] for c in f.radio_choices]
                                        if f.radio_choices
                                        else [c["label"] for c in f.checkbox_choices]
                                        if f.checkbox_choices
                                        else f.options
                                    ),
                                )
                                for f in fields_to_prompt
                            ]
                            session.status = "awaiting_fields"
                            session.field_answer_event.clear()
                            session.emit(
                                "fields_required",
                                f"{len(fields_to_prompt)} unmatched field(s) need your input (will be saved to personal_info.json).",
                                {
                                    "fields": [
                                        {
                                            "ref": p.ref,
                                            "label": p.label,
                                            "role": p.role,
                                            "required": p.required,
                                            "suggested_key": p.suggested_key,
                                            "options": p.options,
                                        }
                                        for p in session.pending_prompts
                                    ]
                                },
                            )

                            # Pause until human enters missing field values in the portal UI
                            await session.field_answer_event.wait()
                            session.status = "running"

                            ref_to_field = {f.ref: f for f in fields_to_prompt}
                            for ref, ans in session.user_field_answers.items():
                                ff = ref_to_field.get(ref)
                                if not ff or ans.get("skip"):
                                    continue
                                val = str(ans.get("value", "")).strip()
                                key_name = str(ans.get("key", "")).strip() or suggest_canonical_key(ff.label)
                                if not val:
                                    continue
                                # Persist to personal_info.json!
                                set_profile_field(profile_path, key_name, val)
                                await pw.fill_field(ff, val)
                                session.filled_log.append(
                                    {
                                        "page": page_num,
                                        "url": cur_url,
                                        "role": ff.role,
                                        "label": ff.label,
                                        "value": val,
                                        "source_key": key_name,
                                        "confidence": 1.0,
                                    }
                                )
                                session.emit(
                                    "field_saved_and_filled",
                                    f"Saved '{key_name}' to personal_info.json & filled '{ff.label}'.",
                                    {"label": ff.label, "key": key_name, "value": val},
                                )
                                await asyncio.sleep(cfg.agent.action_delay_ms / 1000.0)

                    # Decide next action: Apply-start landing page, Next page, or Final Submit Approval
                    all_controls = parsed.buttons + parsed.action_links
                    next_btn = _pick_button(all_controls, "next")
                    apply_start_btn = _pick_button(all_controls, "apply_start")
                    submit_btn = _pick_button(parsed.buttons, "submit")

                    page_sig = (
                        f"{parsed.url}|{'|'.join(f.label for f in parsed.fields)}|"
                        f"{next_btn.label if next_btn else ''}|{apply_start_btn.label if apply_start_btn else ''}"
                    )
                    if (
                        apply_start_btn
                        and not apply_start_btn.disabled
                        and len(parsed.fields) == 0
                        and not submit_btn
                        and page_sig not in visited_signatures
                    ):
                        visited_signatures.add(page_sig)
                        session.emit("info", f"Clicking '{apply_start_btn.label}' on career portal to open form...")
                        await pw.click(apply_start_btn.ref, apply_start_btn.label)
                        await pw.wait(cfg.agent.page_transition_wait_seconds)
                        continue

                    if next_btn and not next_btn.disabled and cfg.agent.auto_advance_pages and page_sig not in visited_signatures:
                        visited_signatures.add(page_sig)
                        session.emit("info", f"Advancing to next page via '{next_btn.label}'...")
                        await pw.click(next_btn.ref, next_btn.label)
                        await pw.wait(cfg.agent.page_transition_wait_seconds)
                        continue

                    # Only trigger final Submit approval if an actual Submit button exists OR fields were filled
                    if submit_btn or (not next_btn and not apply_start_btn and len(session.filled_log) > 0):
                        session.final_submit_label = submit_btn.label if submit_btn else "Submit Application"
                        if cfg.agent.capture_screenshot_on_review:
                            session.screenshot_b64 = await pw.screenshot_base64()

                        if cfg.agent.pause_before_submit:
                            session.status = "awaiting_approval"
                            session.approval_event.clear()
                            session.emit(
                                "approval_required",
                                f"Ready to submit! Waiting for your approval to click '{session.final_submit_label}'.",
                                {
                                    "submit_label": session.final_submit_label,
                                    "filled_count": len(session.filled_log),
                                    "filled_log": session.filled_log,
                                    "screenshot_b64": session.screenshot_b64,
                                    "has_submit_button": bool(submit_btn),
                                },
                            )
                            await session.approval_event.wait()

                            if session.approval_decision != "approve":
                                session.status = "cancelled"
                                session.emit(
                                    "cancelled",
                                    "Submission cancelled by user. Browser session ended without submitting.",
                                )
                                _append_application_log(log_path, session, "cancelled")
                                return

                        if submit_btn:
                            session.status = "running"
                            session.emit("info", f"Approved! Clicking '{submit_btn.label}'...")
                            await pw.click(submit_btn.ref, submit_btn.label)
                            await pw.wait(cfg.agent.page_transition_wait_seconds)
                            if cfg.agent.capture_screenshot_on_review:
                                session.screenshot_b64 = await pw.screenshot_base64()
                            session.status = "submitted"
                            session.emit(
                                "submitted",
                                f"Application submitted for {session.job_title} at {session.company}!",
                                {"screenshot_b64": session.screenshot_b64},
                            )
                            _append_application_log(log_path, session, "submitted")
                            return
                        else:
                            session.status = "cancelled"
                            session.emit(
                                "cancelled",
                                "No submit button was detected on the final page; stopped safely.",
                            )
                            return

                    # Semantic fallback: ask LLM to interpret unfamiliar buttons/sections when deterministic rules aren't sure
                    if cfg.agent.enable_semantic_navigation and all_controls:
                        sem_choice = await _semantic_choose_next_action(parsed, all_controls, llm_client)
                        sem_action = sem_choice.get("action")
                        sem_ref = str(sem_choice.get("ref") or "").strip()
                        if sem_action == "security_gate":
                            should_continue = await self._pause_for_manual_step(
                                session,
                                pw,
                                prompt_ref="security_gate",
                                title_msg="Security verification / CAPTCHA detected.",
                                prompt_label="Complete the security verification in Chrome, then click Continue (or Cancel Agent).",
                                is_gate_prompt=True,
                            )
                            if not should_continue:
                                session.status = "cancelled"
                                session.emit("cancelled", "Stopped at security gate.")
                                _append_application_log(log_path, session, "cancelled_captcha_gate")
                                return
                            continue
                        if sem_action in ("click_apply_start", "click_next", "click_sso", "click_control") and sem_ref:
                            target_ctrl = next((c for c in all_controls if c.ref == sem_ref and not c.disabled), None)
                            if target_ctrl and target_ctrl.kind != "submit" and f"{page_sig}|{sem_ref}" not in visited_signatures:
                                visited_signatures.add(f"{page_sig}|{sem_ref}")
                                session.emit(
                                    "info",
                                    f"Semantic agent clicking '{target_ctrl.label}' ({sem_choice.get('reason', 'next step')})...",
                                )
                                await pw.click(target_ctrl.ref, target_ctrl.label)
                                await pw.wait(cfg.agent.page_transition_wait_seconds)
                                continue

                    # Unrecognized landing page (0 fields, 0 filled, no Apply/Next/Submit buttons)
                    should_continue = await self._pause_for_manual_step(
                        session,
                        pw,
                        prompt_ref="manual_navigation",
                        title_msg="No form fields or Apply/Submit buttons detected on this page.",
                        prompt_label="Navigate or sign in inside the Chrome window (or paste the direct application URL here), then click Continue to re-scan.",
                        is_gate_prompt=True,
                    )
                    if not should_continue:
                        session.status = "cancelled"
                        session.emit("cancelled", "Stopped by user before entering application form.")
                        _append_application_log(log_path, session, "cancelled")
                        return

                session.status = "cancelled"
                session.emit("cancelled", f"Reached max_form_pages ({cfg.agent.max_form_pages}) safety limit.")
        except Exception as exc:
            session.status = "error"
            session.emit("error", f"Application agent error: {exc}")
            _append_application_log(log_path, session, f"error: {exc}")

    async def _pause_for_manual_step(
        self,
        session: ApplySession,
        pw: PlaywrightMCPClient,
        *,
        prompt_ref: str,
        title_msg: str,
        prompt_label: str,
        is_gate_prompt: bool = True,
    ) -> bool:
        """Pause cleanly for a human action (e.g. CAPTCHA/verification or manual navigation)."""
        session.pending_prompts = [
            PendingFieldPrompt(
                ref=prompt_ref,
                label=prompt_label,
                role="textbox",
                required=False,
                suggested_key="",
            )
        ]
        session.status = "awaiting_fields"
        session.field_answer_event.clear()
        session.emit(
            "fields_required",
            title_msg,
            {
                "is_auth_prompt": True,
                "is_gate_prompt": is_gate_prompt,
                "is_signin_wall": False,
                "fields": [
                    {
                        "ref": prompt_ref,
                        "label": prompt_label,
                        "role": "textbox",
                        "required": False,
                        "suggested_key": "",
                        "options": [],
                    }
                ],
            },
        )
        await session.field_answer_event.wait()
        session.status = "running"
        ans = session.user_field_answers.get(prompt_ref, {})
        if ans.get("cancel"):
            return False
        pasted = str(ans.get("value", "")).strip()
        if pasted.startswith(("http://", "https://")):
            session.apply_url = pasted
            await pw.navigate(pasted)
            await pw.wait(2.0)
        return True

    async def _resolve_linkedin_offsite_in_browser(
        self, pw: PlaywrightMCPClient, session: ApplySession, cfg: AppConfig
    ) -> bool:
        """Click the offsite Apply button on LinkedIn and switch to the external career portal."""
        for _ in range(3):
            # 1. Check if already on an external portal tab or URL
            if await self._switch_to_external_portal_if_ready(pw, session):
                return True

            # 2. Wait briefly for LinkedIn SPA top-card Apply button/link to hydrate
            parsed: ParsedPage | None = None
            apply_btn: ActionButton | None = None
            easy_btn: ActionButton | None = None

            for wait_try in range(4):
                snap = await pw.snapshot()
                parsed = parse_playwright_snapshot(snap, max_chars=cfg.agent.max_snapshot_chars)
                if parsed.url and not _is_linkedin_url(parsed.url):
                    session.apply_url = parsed.url
                    session.emit("info", f"Navigated to external career portal: {session.apply_url}")
                    return True

                controls = parsed.buttons + parsed.action_links
                # Check offsite Apply control FIRST so unrelated "Easy Apply" links on the page never cause false positives
                apply_btn = _find_linkedin_offsite_apply_control(controls)
                if apply_btn:
                    break

                easy_btn = next(
                    (b for b in parsed.buttons if b.label.strip().lower().startswith("easy apply")),
                    None,
                )
                if easy_btn:
                    break

                # If a Sign-in / Join modal is already visible, stop waiting
                if any(b.label.strip().lower() in ("sign in", "join now") for b in controls) and wait_try >= 1:
                    break
                await pw.wait(1.5)

            if easy_btn and not apply_btn and cfg.search.exclude_easy_apply:
                session.status = "cancelled"
                session.emit("cancelled", "LinkedIn page shows Easy Apply; stopped per policy.")
                return False

            if apply_btn:
                session.emit("info", f"Clicking offsite '{apply_btn.label}' on LinkedIn to open external portal...")
                try:
                    await pw.click(apply_btn.ref, apply_btn.label)
                except Exception as click_exc:
                    session.emit("info", f"Snapshot click fallback ({click_exc}); trying DOM click...")
                    await pw.evaluate(
                        """() => {
                            const els = Array.from(document.querySelectorAll('button, a'));
                            const btn = els.find(el => {
                                const r = el.getBoundingClientRect();
                                const txt = ((el.innerText || '') + ' ' + (el.getAttribute('aria-label') || '')).toLowerCase();
                                return r.width > 0 && r.height > 0 && txt.includes('apply') && !txt.includes('easy apply') && !txt.includes('clicked apply');
                            });
                            if (btn) { btn.scrollIntoView({block: 'center'}); btn.click(); return true; }
                            return false;
                        }"""
                    )

                # Poll for new external tab or external redirect (LinkedIn redir can take >2.5s)
                for _poll in range(6):
                    await pw.wait(1.5)
                    if await self._switch_to_external_portal_if_ready(pw, session):
                        return True
                    # Check if LinkedIn popped a "Continue" / "Leave LinkedIn" interstitial button
                    mid_snap = await pw.snapshot()
                    mid_parsed = parse_playwright_snapshot(mid_snap, max_chars=cfg.agent.max_snapshot_chars)
                    leave_btn = next(
                        (
                            b
                            for b in (mid_parsed.buttons + mid_parsed.action_links)
                            if b.label.strip().lower() in ("continue", "continue to external site")
                        ),
                        None,
                    )
                    if leave_btn:
                        await pw.click(leave_btn.ref, leave_btn.label)

            # 3. Distinguish actual Sign-In wall vs. popup/click issue when already signed in
            controls = (parsed.buttons + parsed.action_links) if parsed else []
            is_signin_wall = any(
                b.label.strip().lower() in ("sign in", "join now") for b in controls
            ) or (parsed is not None and any(p in (parsed.url or "").lower() for p in ("/login", "/uas/login", "/signup")))

            if is_signin_wall:
                prompt_label = "One-time LinkedIn sign-in needed (cookies are saved in data/playwright_profile). Sign in inside the Chrome window and leave this blank, OR paste the direct career portal URL:"
                event_msg = "LinkedIn requires sign-in (or direct URL) to open the external career portal."
            else:
                prompt_label = "LinkedIn did not open a new career portal tab automatically. Click the blue 'Apply' button in the Chrome window (or paste the career portal URL here) and click Continue:"
                event_msg = "Please click the blue Apply button in Chrome (or paste the external portal URL) and click Continue."

            session.pending_prompts = [
                PendingFieldPrompt(
                    ref="linkedin_offsite_url",
                    label=prompt_label,
                    role="textbox",
                    required=False,
                    suggested_key="",
                )
            ]
            session.status = "awaiting_fields"
            session.field_answer_event.clear()
            session.emit(
                "fields_required",
                event_msg,
                {
                    "is_auth_prompt": True,
                    "is_signin_wall": is_signin_wall,
                    "fields": [
                        {
                            "ref": "linkedin_offsite_url",
                            "label": prompt_label,
                            "role": "textbox",
                            "required": False,
                            "suggested_key": "",
                            "options": [],
                        }
                    ],
                },
            )
            await session.field_answer_event.wait()
            session.status = "running"

            ans = session.user_field_answers.get("linkedin_offsite_url", {})
            if ans.get("cancel"):
                session.status = "cancelled"
                session.emit("cancelled", "Cancelled by user during LinkedIn redirect.")
                return False
            pasted = str(ans.get("value", "")).strip()
            if pasted.startswith(("http://", "https://")) and not _is_linkedin_url(pasted):
                session.apply_url = pasted
                await pw.navigate(pasted)
                await pw.wait(cfg.agent.page_transition_wait_seconds)
                return True

        session.status = "cancelled"
        session.emit("cancelled", "Could not resolve external career portal URL from LinkedIn.")
        return False

    async def _switch_to_external_portal_if_ready(
        self, pw: PlaywrightMCPClient, session: ApplySession
    ) -> bool:
        tabs_text = await pw.list_tabs()
        ext_tab_idx = _find_external_tab_index(tabs_text)
        if ext_tab_idx is not None:
            await pw.select_tab(ext_tab_idx)
            await pw.wait(1.0)
            new_snap = await pw.snapshot()
            new_parsed = parse_playwright_snapshot(new_snap)
            if new_parsed.url and not _is_linkedin_url(new_parsed.url):
                session.apply_url = new_parsed.url
                session.emit("info", f"Switched to external career portal: {session.apply_url}")
                return True

        post_snap = await pw.snapshot()
        post_parsed = parse_playwright_snapshot(post_snap)
        if post_parsed.url and not _is_linkedin_url(post_parsed.url):
            session.apply_url = post_parsed.url
            session.emit("info", f"Redirected to external career portal: {session.apply_url}")
            return True
        return False

    async def _try_google_sso(
        self,
        pw: PlaywrightMCPClient,
        parsed: ParsedPage,
        controls: list[ActionButton],
        session: ApplySession,
        profile_path: Path,
        cfg: AppConfig,
    ) -> bool:
        """Click 'Continue with Google' / 'Sign in with Google' on login walls and select saved Google account."""
        sso_btn = _pick_button(controls, "sso_google")
        profile_data = load_personal_info(profile_path)
        user_email = str((profile_data.get("personal") or {}).get("email") or "").strip().lower()
        portal_host = urlparse(parsed.url or session.apply_url).netloc.lower()

        if sso_btn and not sso_btn.disabled:
            session.emit("info", f"Detected login wall with '{sso_btn.label}' — signing in with saved Google session...")
            try:
                await pw.click(sso_btn.ref, sso_btn.label)
            except Exception:
                return False
        else:
            # Fallback: click visible "Sign in with Google" / "Continue with Google" via DOM if snapshot missed it
            clicked = await pw.evaluate(
                """() => {
                    const els = Array.from(document.querySelectorAll('button, a, [role="button"], div, span'));
                    const match = els.find(el => {
                        const r = el.getBoundingClientRect();
                        if (r.width <= 0 || r.height <= 0) return false;
                        const txt = ((el.innerText || '') + ' ' + (el.getAttribute('aria-label') || '')).trim().toLowerCase();
                        return txt === 'sign in with google' || txt === 'continue with google' || txt === 'log in with google' || txt === 'login with google';
                    });
                    if (match) { match.scrollIntoView({block: 'center'}); match.click(); return true; }
                    return false;
                }"""
            )
            if "true" not in clicked.lower():
                return False
            session.emit("info", "Clicked 'Sign in with Google' on login wall — completing Google SSO...")

        await pw.wait(cfg.agent.page_transition_wait_seconds)

        # Handle accounts.google.com account chooser / consent (in current tab or popup tab)
        for _ in range(5):
            tabs_text = await pw.list_tabs()
            google_tab = _find_tab_by_host(tabs_text, "accounts.google.com")
            if google_tab is not None:
                await pw.select_tab(google_tab)
                await pw.wait(0.8)

            g_snap = await pw.snapshot()
            g_parsed = parse_playwright_snapshot(g_snap, max_chars=cfg.agent.max_snapshot_chars)
            g_host = urlparse(g_parsed.url or "").netloc.lower()

            if "accounts.google.com" in g_host:
                g_controls = g_parsed.buttons + g_parsed.action_links
                # Look for email match or "Continue as ..." or single account entry or consent "Continue"
                acct_btn = None
                if user_email:
                    acct_btn = next((b for b in g_controls if user_email in b.label.lower()), None)
                if not acct_btn:
                    acct_btn = next(
                        (
                            b
                            for b in g_controls
                            if ("@gmail.com" in b.label.lower() or "continue as" in b.label.lower() or b.label.strip().lower() == "continue")
                        ),
                        None,
                    )
                if acct_btn:
                    session.emit("info", f"Selecting Google account/consent '{acct_btn.label}'...")
                    await pw.click(acct_btn.ref, acct_btn.label)
                    await pw.wait(cfg.agent.page_transition_wait_seconds)
                    continue
                # Try DOM click on Google account chooser list item (often role="link" or [data-identifier])
                clicked_dom = await pw.evaluate(
                    f"""() => {{
                        const email = {json.dumps(user_email)};
                        const els = Array.from(document.querySelectorAll('[data-identifier], [data-email], li [role="link"], div[role="button"]'));
                        const match = (email && els.find(e => (e.innerText || e.getAttribute('data-identifier') || '').toLowerCase().includes(email)))
                            || els.find(e => (e.innerText || '').includes('@'));
                        if (match) {{ match.click(); return true; }}
                        return false;
                    }}"""
                )
                if "true" in clicked_dom.lower():
                    await pw.wait(cfg.agent.page_transition_wait_seconds)
                    continue
                break

            # Returned from Google OAuth back to portal!
            if portal_host and portal_host in g_host and not _should_attempt_google_sso(g_parsed, g_parsed.buttons + g_parsed.action_links):
                session.emit("info", "Google SSO completed!")
                return True

            # Check if original portal tab is now signed in
            if portal_host:
                orig_tab = _find_tab_by_host(tabs_text, portal_host)
                if orig_tab is not None:
                    await pw.select_tab(orig_tab)
                    await pw.wait(0.8)
                    return True
            break

        return True


def _is_linkedin_url(url: str) -> bool:
    if not url:
        return False
    host = urlparse(url.strip()).netloc.lower()
    return host == "linkedin.com" or host.endswith(".linkedin.com")


def _find_linkedin_offsite_apply_control(controls: list[ActionButton]) -> ActionButton | None:
    preferred = ("apply on company website", "apply now", "apply")
    for target in preferred:
        for b in controls:
            low = b.label.strip().lower()
            if "easy apply" in low:
                continue
            if low == target or low.startswith(target + " "):
                return b
    for b in controls:
        low = b.label.strip().lower()
        if "apply" in low and "easy apply" not in low and "dismiss" not in low:
            return b
    return None


def _find_external_tab_index(tabs_text: str) -> int | None:
    """Parse Playwright MCP browser_tabs output for any non-LinkedIn http(s) tab index."""
    for line in tabs_text.splitlines():
        m = re.match(r"^\s*[-*]?\s*(\d+)\s*[:.]\s*(.+)$", line)
        if not m:
            continue
        idx = int(m.group(1))
        rest = m.group(2)
        # @playwright/mcp format: "- 1: (current) [Title](https://boards.greenhouse.io/...?utm_source=linkedin.com)"
        urls = re.findall(r"(https?://[^\s\)\]>]+)", rest)
        if not urls:
            continue
        tab_url = urls[-1]
        if not _is_linkedin_url(tab_url):
            return idx
    return None


def _needs_filling(ff: FormField) -> bool:
    if ff.role in ("checkbox", "checkbox_group", "switch"):
        return not ff.checked
    if ff.role == "radio":
        return not ff.value
    if ff.role in ("combobox", "listbox"):
        low = ff.value.strip().lower()
        return low in ("", "select", "select...", "-- select --", "choose...")
    return ff.value.strip() == ""


def _pick_button(buttons: list[ActionButton], kind: str) -> ActionButton | None:
    for b in buttons:
        if b.kind == kind and not b.disabled:
            return b
    return None


def _should_attempt_google_sso(parsed: ParsedPage, controls: list[ActionButton]) -> bool:
    """True when page is a login/auth wall that may offer a Google SSO button/link."""
    has_google_btn = _pick_button(controls, "sso_google") is not None
    has_google_text = any(
        k in (parsed.raw_excerpt or "").lower()
        for k in ("sign in with google", "continue with google", "log in with google", "login with google")
    )
    has_secret_field = any(
        any(k in f.label.lower() for k in ("password", "access code", "passcode", "pin"))
        for f in parsed.fields
    )
    auth_heading = any(
        any(k in h.lower() for k in ("sign in", "log in", "login", "create account", "welcome back", "applicant site"))
        for h in parsed.headings
    )
    auth_url = any(k in (parsed.url or "").lower() for k in ("/login", "/signin", "/auth", "/account"))
    if has_google_btn or has_google_text:
        return has_secret_field or auth_heading or auth_url or len(parsed.fields) <= 2
    # On explicit login pages, still allow _try_google_sso's fast DOM check in case Google button is in custom markup
    return bool(has_secret_field and (auth_url or auth_heading))


def _find_tab_by_host(tabs_text: str, host_substr: str) -> int | None:
    for line in tabs_text.splitlines():
        m = re.match(r"^\s*[-*]?\s*(\d+)\s*[:.]\s*(.+)$", line)
        if not m:
            continue
        idx = int(m.group(1))
        urls = re.findall(r"(https?://[^\s\)\]>]+)", m.group(2))
        if urls and host_substr in urlparse(urls[-1]).netloc.lower():
            return idx
    return None


SEMANTIC_NAV_SYSTEM_PROMPT = """You are navigating a job application portal.
Given the page title, headings, and clickable controls (each with ref, label, and section), decide the single best next action to advance the user's job application.
Return ONLY valid JSON:
{
  "action": "click_apply_start | click_sso | click_next | await_submit_approval | security_gate | needs_human",
  "ref": "control ref to click, or null",
  "reason": "short 5-10 word explanation"
}
Rules:
- Never click 'Refer', 'Share', 'Sign Out', 'Privacy', or 'Back'.
- If there is a 'Continue with Google' / 'Sign in with Google' on a login screen, choose 'click_sso'.
- If there is an 'Apply' / 'I am interested' / 'Start Application' button on a job description page, choose 'click_apply_start'.
- If the page is a CAPTCHA / Cloudflare security check, choose 'security_gate' with ref null.
- Only choose 'await_submit_approval' if a final Submit button is present."""


async def _semantic_choose_next_action(
    parsed: ParsedPage,
    controls: list[ActionButton],
    llm_client: LLMClient,
) -> dict[str, Any]:
    compact_controls = [
        {"ref": c.ref, "label": c.label, "section": c.section, "kind_hint": c.kind}
        for c in controls[:20]
        if not c.disabled
    ]
    user_prompt = (
        f"URL: {parsed.url}\n"
        f"Title: {parsed.title}\n"
        f"Headings: {parsed.headings[:6]}\n"
        f"Form fields count: {len(parsed.fields)}\n"
        f"Clickable controls:\n{json.dumps(compact_controls, indent=2)}"
    )
    try:
        res = await llm_client.chat_json(SEMANTIC_NAV_SYSTEM_PROMPT, user_prompt)
        return res if isinstance(res, dict) else {}
    except Exception:
        return {}


def _is_security_verification_page(parsed: ParsedPage) -> bool:
    """Detect CAPTCHA / Cloudflare Turnstile / anti-bot gates so we stop & report instead of treating as final submit."""
    if len(parsed.fields) >= 2:
        return False
    haystack = (
        f"{parsed.title} {' '.join(parsed.headings)} {parsed.raw_excerpt}"
    ).lower()
    gate_markers = (
        "performing security verification",
        "verify you are human",
        "checking your browser",
        "just a moment",
        "attention required! | cloudflare",
        "hcaptcha",
        "recaptcha",
        "cf-turnstile",
        "turnstile",
        "bot verification",
    )
    return any(m in haystack for m in gate_markers)


def _looks_like_confirmation_page(parsed: ParsedPage) -> bool:
    if parsed.fields:
        return False
    text = " ".join(parsed.headings).lower() + " " + parsed.raw_excerpt.lower()
    return any(
        phrase in text
        for phrase in (
            "application received",
            "thank you for applying",
            "application submitted",
            "we have received your application",
        )
    )


def _suggest_key_for_field(ff: FormField) -> str:
    low = ff.label.lower()
    if ff.role == "file_upload" and ("resume" in low or "cv" in low):
        return "application_defaults.resume_path"
    return suggest_canonical_key(ff.label)


async def _match_fields_with_smart_resume(
    fields: list[FormField],
    profile_data: dict[str, Any],
    smart_resume_data: dict[str, Any],
    llm_client: LLMClient,
    cfg: AppConfig,
    on_error: Any = None,
    on_progress: Any = None,
) -> tuple[list[dict[str, Any]], list[FormField]]:
    """Priority order:
    - When smart_fill_from_resume is enabled:
      1) Smart Resume retrieval + LLM answer FIRST across all fields (so resume overrides dummy JSON!),
      2) Fallback to saved personal_info.json (fast aliases + LLM) for anything NOT found in resume,
      3) Return remaining unmatched fields for user HITL prompt (which saves to personal_info.json).
    - When disabled: standard personal_info.json matching -> user HITL prompt.
    """
    if not (cfg.agent.smart_fill_from_resume and smart_resume_data.get("chunks")):
        return await _match_fields(
            fields, profile_data, llm_client, cfg, on_error=on_error, on_progress=on_progress
        )

    resume_matched, not_in_resume = await match_fields_from_resume(
        fields,
        smart_resume_data,
        llm_client,
        confidence_threshold=cfg.agent.confidence_threshold,
        on_error=on_error,
        on_progress=on_progress,
    )
    matched = list(resume_matched)

    if not not_in_resume:
        return matched, []

    # Fallback to personal_info.json (fast aliases + LLM) only for fields not answered by the resume
    json_matched, still_unmatched = await _match_fields(
        not_in_resume,
        profile_data,
        llm_client,
        cfg,
        skip_fast_alias=False,
        on_error=on_error,
        on_progress=on_progress,
    )
    matched.extend(json_matched)
    return matched, still_unmatched


async def _match_fields(
    fields: list[FormField],
    profile_data: dict[str, Any],
    ollama: LLMClient,
    cfg: AppConfig,
    *,
    skip_fast_alias: bool = False,
    on_error: Any = None,
    on_progress: Any = None,
) -> tuple[list[dict[str, Any]], list[FormField]]:
    """Match form fields against personal_info.json via fast aliases + Ollama semantic agent."""
    flat = flatten_profile(profile_data)
    matched: list[dict[str, Any]] = []
    remaining: list[FormField] = []

    if cfg.agent.enable_fast_alias_match and not skip_fast_alias:
        for ff in fields:
            hit = _try_fast_alias(ff, flat)
            if hit:
                matched.append(hit)
            else:
                remaining.append(ff)
    else:
        remaining = list(fields)

    if not remaining:
        return matched, []

    profile_summary = profile_for_prompt(profile_data, max_chars=2200)
    batch_size = max(1, cfg.agent.fields_per_batch)
    unmatched: list[FormField] = []

    total_batches = max(1, (len(remaining) + batch_size - 1) // batch_size)
    for batch_idx, i in enumerate(range(0, len(remaining), batch_size), start=1):
        batch = remaining[i : i + batch_size]
        if on_progress:
            on_progress(f"Profile JSON fallback matching ({batch_idx}/{total_batches})...")
        batch_payload = [f.to_prompt_dict() for f in batch]
        user_prompt = (
            f"User Personal Profile:\n{profile_summary}\n\n"
            f"Form Fields to Fill:\n{json.dumps(batch_payload, indent=2)}"
        )

        llm_mappings: dict[str, dict[str, Any]] = {}
        try:
            resp = await ollama.chat_json(FIELD_MATCH_SYSTEM_PROMPT, user_prompt)
            for m in resp.get("mappings", []) or []:
                if isinstance(m, dict) and m.get("ref"):
                    llm_mappings[str(m["ref"])] = m
        except Exception as exc:
            if on_error:
                on_error(f"Profile LLM match failed ({exc})")
            llm_mappings = {}

        for ff in batch:
            m = llm_mappings.get(ff.ref)
            if not m:
                unmatched.append(ff)
                continue
            val = m.get("value")
            mkey = m.get("matched_key")
            conf = float(m.get("confidence") or 0.0)
            if mkey and val is not None and conf >= cfg.agent.confidence_threshold:
                if isinstance(val, list):
                    cleaned_list = [str(x).strip() for x in val if str(x).strip()]
                    if not cleaned_list:
                        unmatched.append(ff)
                        continue
                    out_val: Any = cleaned_list
                else:
                    s = str(val).strip()
                    if not s:
                        unmatched.append(ff)
                        continue
                    out_val = s
                matched.append(
                    {
                        "field": ff,
                        "matched_key": str(mkey),
                        "value": out_val,
                        "confidence": conf,
                    }
                )
            else:
                unmatched.append(ff)

    return matched, unmatched


def _try_fast_alias(ff: FormField, flat: dict[str, str]) -> dict[str, Any] | None:
    # Checkboxes/switches are boolean declarations (e.g. "I don't have a LinkedIn Profile");
    # let the semantic LLM evaluate them instead of fast text aliases.
    if ff.role in ("checkbox", "switch"):
        return None
    # Match strictly against the field's own label first (never let section heading override label)
    label_only = ff.label.strip()
    for pattern, key in _FAST_ALIASES:
        if pattern.search(label_only):
            val = flat.get(key, "").strip()
            if val:
                return {
                    "field": ff,
                    "matched_key": key,
                    "value": val,
                    "confidence": 0.95,
                }
    # Direct custom_fields key name match (normalized)
    norm_label = re.sub(r"[^a-z0-9]+", "_", ff.label.lower()).strip("_")
    for k, val in flat.items():
        leaf = k.split(".")[-1].lower()
        if leaf == norm_label and val.strip():
            return {
                "field": ff,
                "matched_key": k,
                "value": val.strip(),
                "confidence": 0.92,
            }
    return None


def _append_application_log(log_path: Path, session: ApplySession, outcome: str) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    entries: list[dict[str, Any]] = []
    if log_path.exists():
        try:
            entries = json.loads(log_path.read_text(encoding="utf-8"))
        except Exception:
            entries = []
    entries.insert(
        0,
        {
            "session_id": session.session_id,
            "job_title": session.job_title,
            "company": session.company,
            "apply_url": session.apply_url,
            "outcome": outcome,
            "filled_count": len(session.filled_log),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        },
    )
    log_path.write_text(json.dumps(entries[:100], indent=2) + "\n", encoding="utf-8")
