"""Parse Playwright MCP accessibility snapshots into compact structured form fields & buttons."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any


@dataclass
class FormField:
    ref: str
    role: str  # textbox, combobox, checkbox, checkbox_group, radio, file_upload, spinbutton, slider
    label: str
    value: str = ""
    required: bool = False
    checked: bool = False
    disabled: bool = False
    options: list[str] = field(default_factory=list)
    radio_choices: list[dict[str, str]] = field(default_factory=list)  # [{"label": ..., "ref": ...}]
    checkbox_choices: list[dict[str, str]] = field(default_factory=list)  # [{"label": ..., "ref": ...}]
    section: str = ""

    def to_prompt_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "ref": self.ref,
            "type": self.role,
            "label": self.label,
        }
        if self.required:
            d["required"] = True
        if self.value:
            d["current_value"] = self.value
        if self.options:
            d["options"] = self.options[:25]
        if self.radio_choices:
            d["options"] = [c["label"] for c in self.radio_choices]
        if self.checkbox_choices:
            d["options"] = [c["label"] for c in self.checkbox_choices]
        if self.section:
            d["section"] = self.section
        return d


@dataclass
class ActionButton:
    ref: str
    label: str
    kind: str  # submit | next | apply_start | sso_google | back | upload | other
    disabled: bool = False
    section: str = ""


@dataclass
class ParsedPage:
    title: str
    url: str
    fields: list[FormField]
    buttons: list[ActionButton]
    headings: list[str]
    raw_excerpt: str
    action_links: list[ActionButton] = field(default_factory=list)


_LINE_RE = re.compile(
    r'^(?P<indent>\s*)-\s+(?P<role>[a-zA-Z0-9_-]+)(?:\s+"(?P<name>(?:[^"\\]|\\.)*)")?(?P<rest>.*)$'
)
_REF_RE = re.compile(r"\[ref=([a-zA-Z0-9_-]+)\]")

_NEXT_KEYWORDS = (
    "next", "continue", "save and continue", "save & continue",
    "proceed", "review", "step 2", "step 3", "forward",
)
_SUBMIT_KEYWORDS = (
    "submit application", "submit", "send application", "complete application",
    "confirm and submit", "finish & submit",
)
_APPLY_START_EXACT = (
    "apply", "apply now", "apply for this job", "apply for this position",
    "apply for role", "start application", "i'm interested", "im interested",
)
_BACK_KEYWORDS = ("back", "previous", "prev")
_UPLOAD_KEYWORDS = ("choose file", "upload", "attach", "browse", "select file")

_INPUT_ROLES = {"textbox", "searchbox", "spinbutton", "combobox", "listbox", "checkbox", "radio", "switch", "slider"}


_SSO_GOOGLE_KEYWORDS = (
    "continue with google", "sign in with google", "log in with google",
    "login with google", "sign up with google", "google",
)


def _classify_button(label: str) -> str:
    low = label.strip().lower()
    if any(k in low for k in _UPLOAD_KEYWORDS):
        return "upload"
    if any(k == low or (k != "google" and k in low) for k in _SSO_GOOGLE_KEYWORDS):
        return "sso_google"
    if any(k == low or k in low for k in _SUBMIT_KEYWORDS):
        if "next" in low and "submit" not in low:
            return "next"
        return "submit"
    if any(k in low for k in _NEXT_KEYWORDS):
        return "next"
    if low in _APPLY_START_EXACT or low.startswith(("apply for ", "apply to ")):
        if "easy apply" not in low:
            return "apply_start"
    if any(k == low or low.startswith(k + " ") for k in _BACK_KEYWORDS):
        return "back"
    return "other"


def extract_snapshot_text(mcp_result: Any) -> str:
    """Extract plain text from MCP CallToolResult or raw string."""
    if isinstance(mcp_result, str):
        return mcp_result
    content = getattr(mcp_result, "content", None)
    if isinstance(content, list):
        parts = []
        for item in content:
            txt = getattr(item, "text", None)
            if txt:
                parts.append(str(txt))
            elif isinstance(item, dict) and item.get("text"):
                parts.append(str(item["text"]))
        return "\n".join(parts)
    if isinstance(mcp_result, dict) and "content" in mcp_result:
        return "\n".join(str(c.get("text", "")) for c in mcp_result["content"] if isinstance(c, dict))
    return str(mcp_result)


_LINK_ACTION_WORDS = (
    "apply", "continue", "sign in", "log in", "login", "join now",
    "google", "next", "start", "interested", "submit", "proceed", "begin",
)

_REQUIRED_MARKERS = ("*", "\u2731", "\ufe61", "\uff0a", "(required)", "required")
_GENERIC_UPLOAD_HINTS = {
    "upload file", "choose file", "attach file", "browse", "select file",
    "attach resume/cv", "upload resume", "upload cv",
}
_GENERIC_PLACEHOLDERS = {
    "type your response", "type here", "enter your answer", "enter response",
    "your answer", "your response", "select...", "select", "choose...", "search...",
}


def _has_required_marker(text: str) -> bool:
    return "*" in text or "\u2731" in text or "\ufe61" in text or "\uff0a" in text


def _is_required_marker_only(text: str) -> bool:
    return text.strip().lower() in _REQUIRED_MARKERS


def _record_text_hint(current_hint: str, new_text: str) -> str:
    txt = new_text.strip()
    if not txt:
        return current_hint
    if _is_required_marker_only(txt):
        if current_hint and not _has_required_marker(current_hint):
            return f"{current_hint} *"
        return current_hint
    # Never let a generic "Upload file" / "Choose File" text clobber the actual question prompt above it
    if current_hint and txt.lower() in _GENERIC_UPLOAD_HINTS:
        return current_hint
    return txt


def parse_playwright_snapshot(snapshot_text: str, max_chars: int = 6000) -> ParsedPage:
    """Parse Playwright MCP accessibility snapshot text into form fields and navigation buttons."""
    url = ""
    title = ""
    url_m = re.search(r"Page URL:\s*(.+)", snapshot_text)
    if url_m:
        url = url_m.group(1).strip()
    title_m = re.search(r"Page Title:\s*(.+)", snapshot_text)
    if title_m:
        title = title_m.group(1).strip()

    lines = snapshot_text.splitlines()
    fields: list[FormField] = []
    buttons: list[ActionButton] = []
    action_links: list[ActionButton] = []
    headings: list[str] = []

    current_section = ""
    last_text_hint = ""
    active_combobox: FormField | None = None
    active_combobox_indent = -1
    active_radiogroup_label = ""
    active_radiogroup_indent = -1
    active_control: ActionButton | None = None
    active_control_indent = -1
    list_stack: list[tuple[int, str, str]] = []  # [(indent, question_label, list_ref)]
    radio_groups: dict[str, FormField] = {}
    checkbox_groups: dict[str, FormField] = {}

    for line in lines:
        m = _LINE_RE.match(line)
        if not m:
            # Handle plain `- text: Something` lines
            t_m = re.match(r"^(\s*)-\s+text:\s*(.+)$", line)
            if t_m:
                t_indent = len(t_m.group(1))
                txt = t_m.group(2).strip().strip('"')
                if txt and len(txt) < 600:
                    if active_control is not None and t_indent > active_control_indent:
                        _append_control_label(active_control, txt)
                    else:
                        last_text_hint = _record_text_hint(last_text_hint, txt)
            continue

        indent = len(m.group("indent"))
        role = m.group("role").lower()
        name = (m.group("name") or "").replace('\\"', '"').strip()
        rest = m.group("rest") or ""

        if active_combobox and indent <= active_combobox_indent:
            active_combobox = None
            active_combobox_indent = -1

        if active_radiogroup_label and indent <= active_radiogroup_indent:
            active_radiogroup_label = ""
            active_radiogroup_indent = -1

        if active_control and indent <= active_control_indent:
            active_control = None
            active_control_indent = -1

        while list_stack and indent <= list_stack[-1][0]:
            popped = list_stack.pop()
            if popped[1]:
                last_text_hint = ""

        ref_m = _REF_RE.search(rest)
        ref = ref_m.group(1) if ref_m else ""

        # Extract inline `: value` (either at start of rest like `- text: Foo` or after `]`)
        value = ""
        val_m = re.search(r"(?:^|\]|\"|\b[a-zA-Z0-9_-]+)\s*:\s*(.+)$", rest)
        if val_m:
            candidate_val = val_m.group(1).strip().strip('"')
            if candidate_val and not candidate_val.startswith("["):
                value = candidate_val

        disabled = "[disabled]" in rest
        checked = "[checked]" in rest
        required = "[required]" in rest or _has_required_marker(name) or _has_required_marker(last_text_hint)

        if role == "heading":
            h_text = name or value
            if h_text:
                current_section = h_text
                headings.append(h_text)
                last_text_hint = ""
            continue

        if role in ("text", "paragraph", "label", "img", "generic"):
            txt = name or value
            # Capture clickable [cursor=pointer] div/span controls (e.g. "Sign in with Google")
            if role == "generic" and ref and "[cursor=pointer]" in rest and txt:
                low_txt = txt.lower()
                if any(k in low_txt for k in _LINK_ACTION_WORDS):
                    ctrl = ActionButton(
                        ref=ref,
                        label=txt,
                        kind=_classify_button(txt),
                        disabled=disabled,
                        section=current_section,
                    )
                    buttons.append(ctrl)
                    active_control = ctrl
                    active_control_indent = indent
                    continue
            if txt and len(txt) < 600:
                if active_control is not None and indent > active_control_indent:
                    _append_control_label(active_control, txt)
                else:
                    last_text_hint = _record_text_hint(last_text_hint, txt)
            continue

        if role == "list":
            list_stack.append((indent, last_text_hint, ref or f"list_{indent}_{len(fields)}"))
            last_text_hint = ""
            continue

        if role == "listitem":
            # Start each listitem clean unless inside an option-choice list
            if not (list_stack and list_stack[-1][1]):
                last_text_hint = ""
            continue

        if role == "radiogroup":
            active_radiogroup_label = name or value or last_text_hint or "Choice"
            active_radiogroup_indent = indent
            continue

        if role == "option" and active_combobox is not None:
            opt_label = name or value
            if opt_label and opt_label not in active_combobox.options:
                active_combobox.options.append(opt_label)
            if "[selected]" in rest and opt_label:
                active_combobox.value = opt_label
            continue

        if role == "link" and ref:
            link_label = name or value
            if link_label:
                low_name = link_label.lower()
                if any(k in low_name for k in _LINK_ACTION_WORDS):
                    action_links.append(
                        ActionButton(
                            ref=ref,
                            label=link_label,
                            kind=_classify_button(link_label),
                            disabled=disabled,
                            section=current_section,
                        )
                    )
            else:
                # Unnamed link whose text is in child nodes
                ctrl = ActionButton(
                    ref=ref,
                    label="",
                    kind="other",
                    disabled=disabled,
                    section=current_section,
                )
                action_links.append(ctrl)
                active_control = ctrl
                active_control_indent = indent
            continue

        if role == "button" and ref:
            btn_label = name or value
            if btn_label:
                kind = _classify_button(btn_label)
                if kind == "upload":
                    # Prefer explicit btn_label when it already carries field context (e.g. "Resume/CV ✱ ATTACH RESUME/CV")
                    if last_text_hint and last_text_hint.lower() not in btn_label.lower() and not _is_required_marker_only(last_text_hint):
                        if any(k in btn_label.lower() for k in ("choose file", "browse", "select file")) or btn_label.strip().lower() in ("upload", "attach"):
                            field_label = last_text_hint
                        else:
                            field_label = btn_label
                    else:
                        field_label = btn_label
                    fields.append(
                        FormField(
                            ref=ref,
                            role="file_upload",
                            label=field_label,
                            required=_has_required_marker(field_label) or _has_required_marker(last_text_hint),
                            disabled=disabled,
                            section=current_section,
                        )
                    )
                else:
                    buttons.append(
                        ActionButton(
                            ref=ref,
                            label=btn_label,
                            kind=kind,
                            disabled=disabled,
                            section=current_section,
                        )
                    )
            else:
                # Button text may live inside child `- text:` / `- generic:` lines
                ctrl = ActionButton(
                    ref=ref,
                    label="",
                    kind="other",
                    disabled=disabled,
                    section=current_section,
                )
                buttons.append(ctrl)
                active_control = ctrl
                active_control_indent = indent
            last_text_hint = ""
            continue

        if role in _INPUT_ROLES and ref:
            active_list_label = next((lbl for (_ind, lbl, _lref) in reversed(list_stack) if lbl), "")
            active_list_ref = next((lref for (_ind, lbl, lref) in reversed(list_stack) if lbl), "")

            if role == "radio":
                if active_radiogroup_label:
                    group_label = active_radiogroup_label
                    group_key = f"rg:{active_radiogroup_indent}:{group_label}"
                elif active_list_label:
                    group_label = active_list_label
                    group_key = f"list:{active_list_ref}:{group_label}"
                else:
                    group_label = last_text_hint or current_section or "Radio Selection"
                    group_key = f"fallback:{group_label}"

                if group_key not in radio_groups:
                    rg_field = FormField(
                        ref=ref,
                        role="radio",
                        label=group_label,
                        required=_has_required_marker(group_label),
                        disabled=disabled,
                        section=current_section,
                    )
                    radio_groups[group_key] = rg_field
                    fields.append(rg_field)
                rg = radio_groups[group_key]
                choice_label = name or f"Option {len(rg.radio_choices) + 1}"
                rg.radio_choices.append({"label": choice_label, "ref": ref})
                if checked:
                    rg.value = choice_label
                    rg.checked = True
                continue

            if role == "checkbox" and active_list_label:
                group_key = f"chklist:{active_list_ref}:{active_list_label}"
                if group_key not in checkbox_groups:
                    cg_field = FormField(
                        ref=ref,
                        role="checkbox_group",
                        label=active_list_label,
                        required=_has_required_marker(active_list_label),
                        disabled=disabled,
                        section=current_section,
                    )
                    checkbox_groups[group_key] = cg_field
                    fields.append(cg_field)
                cg = checkbox_groups[group_key]
                choice_label = name or last_text_hint or f"Option {len(cg.checkbox_choices) + 1}"
                cg.checkbox_choices.append({"label": choice_label, "ref": ref})
                if checked:
                    cg.checked = True
                    cg.value = f"{cg.value}, {choice_label}".strip(", ")
                continue

            if name and name.strip().lower() not in _GENERIC_PLACEHOLDERS and not _is_required_marker_only(name):
                label = name
            else:
                label = last_text_hint or name or f"{role}_{ref}"
            # Custom <mat-select> / ARIA comboboxes often concatenate label + selected value into name (e.g. "Phone type Mobile")
            if role in ("combobox", "listbox") and not value and last_text_hint and name:
                if name.lower().startswith(last_text_hint.lower() + " "):
                    trailing = name[len(last_text_hint):].strip()
                    if trailing:
                        label = last_text_hint
                        value = trailing
            ff = FormField(
                ref=ref,
                role=role,
                label=label,
                value=value,
                required=required,
                checked=checked,
                disabled=disabled,
                section=current_section,
            )
            fields.append(ff)
            last_text_hint = ""
            if role in ("combobox", "listbox"):
                active_combobox = ff
                active_combobox_indent = indent

    # If a checkbox_group ended up with only 1 option, keep it as a normal single checkbox
    for ff in fields:
        if ff.role == "checkbox_group" and len(ff.checkbox_choices) == 1:
            only_choice = ff.checkbox_choices[0]
            ff.role = "checkbox"
            if only_choice["label"] and not only_choice["label"].startswith("Option "):
                ff.label = only_choice["label"]
            ff.checkbox_choices = []

    # Filter out any unnamed empty controls that received no label from children
    buttons = [b for b in buttons if b.label]
    action_links = [
        l for l in action_links if l.label and any(k in l.label.lower() for k in _LINK_ACTION_WORDS)
    ]

    return ParsedPage(
        title=title,
        url=url,
        fields=fields,
        buttons=buttons,
        headings=headings,
        raw_excerpt=snapshot_text[:max_chars],
        action_links=action_links,
    )


def _append_control_label(ctrl: ActionButton, text: str) -> None:
    cleaned = text.strip()
    if not cleaned:
        return
    ctrl.label = f"{ctrl.label} {cleaned}".strip() if ctrl.label else cleaned
    ctrl.kind = _classify_button(ctrl.label)
