"""MCP stdio client wrappers for LinkedIn Job Search MCP and Playwright MCP (@playwright/mcp)."""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import shutil
import sys
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from app.config_manager import BASE_DIR, MCPServerEntry, load_mcp_servers
from app.snapshot_parser import FormField, extract_snapshot_text

_DEFAULT_PYTHON_COMMANDS = {
    "python",
    "python3",
    ".venv/scripts/python.exe",
    ".venv/bin/python",
    ".venv/bin/python3",
    ".venv/python.exe",
}


def _resolve_command(command: str, args: list[str]) -> tuple[str, list[str]]:
    """Resolve relative executable/script paths inside the project workspace."""
    # In a frozen executable, dispatch bundled MCP scripts via the exe itself
    if getattr(sys, "frozen", False) and any(
        a.replace("\\", "/").endswith("mcp_servers/linkedin_mcp.py") for a in args
    ):
        return sys.executable, ["--mcp-linkedin"]

    normalized = command.replace("\\", "/").removeprefix("./").lower()
    if normalized in _DEFAULT_PYTHON_COMMANDS:
        command = sys.executable
    else:
        cmd_path = Path(command)
        if not cmd_path.is_absolute() and ("/" in command or "\\" in command):
            candidate = (BASE_DIR / cmd_path).resolve()
            if candidate.exists():
                command = str(candidate)

    # On Windows, npx needs npx.cmd when invoked via CreateProcess in some contexts
    if os.name == "nt" and command.lower() in {"npx", "npx.cmd"}:
        resolved_npx = shutil.which("npx.cmd") or shutil.which("npx")
        if resolved_npx:
            command = resolved_npx
        else:
            for base_dir in (
                str(BASE_DIR / "nodejs"),
                os.path.join(os.environ.get("LOCALAPPDATA", ""), "AgenticJobPortal", "nodejs"),
                os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "nodejs"),
                os.path.join(os.environ.get("ProgramFiles", ""), "nodejs"),
                os.path.join(os.environ.get("ProgramFiles(x86)", ""), "nodejs"),
            ):
                candidate = Path(base_dir) / "npx.cmd"
                if base_dir and candidate.exists():
                    command = str(candidate)
                    break
            else:
                command = "npx.cmd"

    resolved_args: list[str] = []
    for arg in args:
        arg_path = Path(arg)
        if not arg_path.is_absolute() and ("/" in arg or "\\" in arg) and not arg.startswith("@"):
            candidate = (BASE_DIR / arg_path).resolve()
            if candidate.exists():
                resolved_args.append(str(candidate))
                continue
        resolved_args.append(arg)
    return command, resolved_args


class MCPConnection:
    """Managed async stdio connection to any configured MCP server."""

    def __init__(self, name: str, entry: MCPServerEntry, extra_args: list[str] | None = None) -> None:
        self.name = name
        self.entry = entry
        self.extra_args = extra_args or []
        self._stack = AsyncExitStack()
        self.session: ClientSession | None = None
        self.tools: dict[str, Any] = {}

    async def __aenter__(self) -> "MCPConnection":
        cmd, args = _resolve_command(self.entry.command, list(self.entry.args) + self.extra_args)
        merged_env = os.environ.copy()
        cmd_parent = Path(cmd).parent
        if Path(cmd).is_absolute() and cmd_parent.exists():
            current_path = merged_env.get("PATH", "")
            if str(cmd_parent) not in current_path.split(os.pathsep):
                merged_env["PATH"] = f"{cmd_parent}{os.pathsep}{current_path}" if current_path else str(cmd_parent)
        merged_env.update(self.entry.env)

        params = StdioServerParameters(
            command=cmd,
            args=args,
            env=merged_env,
            cwd=str(BASE_DIR),
        )
        read_stream, write_stream = await self._stack.enter_async_context(stdio_client(params))
        self.session = await self._stack.enter_async_context(ClientSession(read_stream, write_stream))
        await asyncio.wait_for(self.session.initialize(), timeout=float(self.entry.timeout_seconds))
        tools_resp = await self.session.list_tools()
        self.tools = {t.name: t for t in tools_resp.tools}
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self._stack.aclose()

    async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> Any:
        if not self.session:
            raise RuntimeError(f"MCP session '{self.name}' is not connected.")
        return await asyncio.wait_for(
            self.session.call_tool(tool_name, arguments=arguments),
            timeout=float(self.entry.timeout_seconds),
        )


class LinkedInMCPClient:
    """Wrapper over the configured 'linkedin' MCP server."""

    def __init__(self) -> None:
        servers = load_mcp_servers().mcpServers
        if "linkedin" not in servers or not servers["linkedin"].enabled:
            raise RuntimeError("LinkedIn MCP server is missing or disabled in mcp_servers.json.")
        self.entry = servers["linkedin"]

    async def search_jobs(
        self,
        keywords: str,
        location: str = "Remote",
        limit: int = 15,
        remote_only: bool = False,
        hours_old: int = 168,
        exclude_easy_apply: bool = True,
        resolve_external_urls: bool = True,
    ) -> dict[str, Any]:
        async with MCPConnection("linkedin", self.entry) as conn:
            tool_name = "search_linkedin_jobs"
            if tool_name not in conn.tools:
                # Adapt gracefully if user plugged in a third-party LinkedIn MCP server
                for candidate in conn.tools:
                    if "search" in candidate and "job" in candidate:
                        tool_name = candidate
                        break

            res = await conn.call_tool(
                tool_name,
                {
                    "keywords": keywords,
                    "location": location,
                    "limit": limit,
                    "remote_only": remote_only,
                    "hours_old": hours_old,
                    "exclude_easy_apply": exclude_easy_apply,
                    "resolve_external_urls": resolve_external_urls,
                },
            )
            raw_text = extract_snapshot_text(res)
            try:
                return json.loads(raw_text)
            except json.JSONDecodeError:
                return {"jobs": [], "raw": raw_text, "error": "Non-JSON response from LinkedIn MCP"}

    async def resolve_apply_url(self, linkedin_url: str) -> dict[str, Any]:
        async with MCPConnection("linkedin", self.entry) as conn:
            res = await conn.call_tool("resolve_external_apply_url", {"linkedin_job_url": linkedin_url})
            raw_text = extract_snapshot_text(res)
            try:
                return json.loads(raw_text)
            except json.JSONDecodeError:
                return {"error": raw_text}


def _has_windows_browser(candidates: tuple[Path, ...]) -> bool:
    return any(p.exists() for p in candidates if str(p))


def _resolve_windows_browser(args: list[str]) -> list[str]:
    """Fall back from chrome to msedge on Windows when Chrome is not installed."""
    if os.name != "nt":
        return args
    resolved = list(args)
    for i, arg in enumerate(resolved[:-1]):
        if arg == "--browser" and resolved[i + 1].lower() == "chrome":
            chrome_paths = (
                Path(os.environ.get("ProgramFiles", "")) / "Google/Chrome/Application/chrome.exe",
                Path(os.environ.get("ProgramFiles(x86)", "")) / "Google/Chrome/Application/chrome.exe",
                Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
            )
            if not _has_windows_browser(chrome_paths):
                edge_paths = (
                    Path(os.environ.get("ProgramFiles(x86)", "")) / "Microsoft/Edge/Application/msedge.exe",
                    Path(os.environ.get("ProgramFiles", "")) / "Microsoft/Edge/Application/msedge.exe",
                )
                if _has_windows_browser(edge_paths):
                    resolved[i + 1] = "msedge"
            break
    return resolved


class PlaywrightMCPClient:
    """Persistent MCP client wrapper for @playwright/mcp during an application session."""

    def __init__(self, headless: bool = False) -> None:
        servers = load_mcp_servers().mcpServers
        if "playwright" not in servers or not servers["playwright"].enabled:
            raise RuntimeError("Playwright MCP server is missing or disabled in mcp_servers.json.")
        raw_entry = servers["playwright"]
        self.entry = raw_entry.model_copy(update={"args": _resolve_windows_browser(list(raw_entry.args))})
        extra_args: list[str] = []
        if headless and "--headless" not in self.entry.args:
            extra_args.append("--headless")
        # Ensure persistent browser profile directory exists so logins persist across sessions
        has_profile_flag = any(
            f in self.entry.args for f in ("--user-data-dir", "--isolated", "--extension")
        )
        profile_dir = (BASE_DIR / "data" / "playwright_profile").resolve()
        profile_dir.mkdir(parents=True, exist_ok=True)
        if not has_profile_flag:
            extra_args.extend(["--user-data-dir", str(profile_dir)])
        self.conn = MCPConnection("playwright", self.entry, extra_args=extra_args)

    async def __aenter__(self) -> "PlaywrightMCPClient":
        await self.conn.__aenter__()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.conn.__aexit__(exc_type, exc, tb)

    @property
    def available_tools(self) -> list[str]:
        return list(self.conn.tools.keys())

    def _target_key(self, tool_name: str) -> str:
        tool = self.conn.tools.get(tool_name)
        schema = getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", None) or {}
        props = schema.get("properties", {}) if isinstance(schema, dict) else {}
        return "target" if "target" in props else "ref"

    async def _call(self, tool_name: str, arguments: dict[str, Any]) -> Any:
        res = await self.conn.call_tool(tool_name, arguments)
        if getattr(res, "is_error", False) or getattr(res, "isError", False):
            raise RuntimeError(f"Playwright MCP '{tool_name}' failed: {extract_snapshot_text(res)}")
        return res

    async def navigate(self, url: str) -> str:
        res = await self._call("browser_navigate", {"url": url})
        return extract_snapshot_text(res)

    async def snapshot(self) -> str:
        res = await self._call("browser_snapshot", {})
        return extract_snapshot_text(res)

    async def wait(self, seconds: float) -> None:
        if "browser_wait_for" in self.conn.tools:
            try:
                await self._call("browser_wait_for", {"time": seconds})
                return
            except Exception:
                pass
        await asyncio.sleep(seconds)

    async def click(self, ref: str, element_desc: str = "element") -> str:
        key = self._target_key("browser_click")
        res = await self._call("browser_click", {"element": element_desc, key: ref})
        return extract_snapshot_text(res)

    async def evaluate(self, js_function: str) -> str:
        if "browser_evaluate" not in self.conn.tools:
            return ""
        res = await self._call("browser_evaluate", {"function": js_function})
        return extract_snapshot_text(res)

    async def fill_field(self, field: FormField, value: str) -> str:
        """Fill a textbox, combobox, radio, checkbox, or file_upload via Playwright MCP."""
        role = field.role
        if role in ("textbox", "searchbox", "spinbutton", "slider"):
            if "browser_fill_form" in self.conn.tools and role in ("textbox", "slider"):
                item_schema = (
                    (getattr(self.conn.tools["browser_fill_form"], "input_schema", None) or {})
                    .get("properties", {})
                    .get("fields", {})
                    .get("items", {})
                    .get("properties", {})
                )
                key = "target" if "target" in item_schema else "ref"
                res = await self._call(
                    "browser_fill_form",
                    {
                        "fields": [
                            {
                                "name": field.label,
                                "type": "textbox" if role == "textbox" else "slider",
                                key: field.ref,
                                "value": value,
                            }
                        ]
                    },
                )
                return extract_snapshot_text(res)
            if "browser_type" in self.conn.tools:
                key = self._target_key("browser_type")
                res = await self._call(
                    "browser_type",
                    {
                        "element": field.label,
                        key: field.ref,
                        "text": value,
                        "submit": False,
                    },
                )
                return extract_snapshot_text(res)

        if role in ("combobox", "listbox"):
            chosen = _snap_to_option(value, field.options) if field.options else value
            # Native <select> elements usually expose option children; <input role="combobox"> (e.g. Angular mat-autocomplete) does not
            if "browser_select_option" in self.conn.tools and field.options:
                key = self._target_key("browser_select_option")
                try:
                    res = await self._call(
                        "browser_select_option",
                        {
                            "element": field.label,
                            key: field.ref,
                            "values": [chosen],
                        },
                    )
                    return extract_snapshot_text(res)
                except Exception as exc:
                    if "not a <select>" not in str(exc).lower():
                        raise
            # Autocomplete <input role="combobox"> fallback: click -> type -> pick matching option if shown
            return await self._fill_autocomplete_combobox(field, chosen)

        if role == "radio":
            target_ref = field.ref
            target_label = value
            if field.radio_choices:
                best = _snap_to_radio(value, field.radio_choices)
                target_ref = best["ref"]
                target_label = f"{field.label}: {best['label']}"
            return await self.click(target_ref, target_label)

        if role in ("checkbox", "switch"):
            want_checked = str(value).strip().lower() in ("true", "yes", "1", "checked", "agree", "y")
            if want_checked != field.checked:
                return await self.click(field.ref, field.label)
            return "already in desired checkbox state"

        if role == "checkbox_group":
            selected = _parse_multi_values(value)
            clicked_any = []
            for choice in field.checkbox_choices:
                c_low = choice["label"].strip().lower()
                if any(s == c_low or s in c_low or c_low in s for s in selected):
                    await self.click(choice["ref"], f"{field.label}: {choice['label']}")
                    clicked_any.append(choice["label"])
            return f"checked {len(clicked_any)} option(s)" if clicked_any else "no matching options checked"

        if role == "file_upload":
            if "browser_file_upload" in self.conn.tools and value:
                await self.click(field.ref, field.label)
                res = await self._call("browser_file_upload", {"paths": [value]})
                return extract_snapshot_text(res)

        return await self.click(field.ref, field.label)

    async def _fill_autocomplete_combobox(self, field: FormField, value: str) -> str:
        """Handle custom <input role='combobox'> dropdowns (e.g. Angular Material mat-autocomplete)."""
        try:
            await self.click(field.ref, field.label)
        except Exception:
            pass

        if "browser_type" in self.conn.tools:
            key = self._target_key("browser_type")
            await self._call(
                "browser_type",
                {
                    "element": field.label,
                    key: field.ref,
                    "text": value,
                    "submit": False,
                },
            )
        elif "browser_fill_form" in self.conn.tools:
            item_schema = (
                (getattr(self.conn.tools["browser_fill_form"], "input_schema", None) or {})
                .get("properties", {})
                .get("fields", {})
                .get("items", {})
                .get("properties", {})
            )
            key = "target" if "target" in item_schema else "ref"
            await self._call(
                "browser_fill_form",
                {"fields": [{"name": field.label, "type": "textbox", key: field.ref, "value": value}]},
            )

        await self.wait(0.7)
        snap = await self.snapshot()
        # Look for popped-up listbox option `- option "..." [ref=eXX]`
        opt_ref = _find_matching_option_ref(snap, value)
        if opt_ref:
            return await self.click(opt_ref, f"{field.label}: {value}")
        if "browser_press_key" in self.conn.tools:
            try:
                await self._call("browser_press_key", {"key": "ArrowDown"})
                await self._call("browser_press_key", {"key": "Enter"})
            except Exception:
                pass
        return snap

    async def screenshot_base64(self) -> str | None:
        if "browser_take_screenshot" not in self.conn.tools:
            return None
        try:
            schema = getattr(self.conn.tools["browser_take_screenshot"], "input_schema", None) or {}
            args: dict[str, Any] = {"type": "png"}
            if "scale" in (schema.get("properties") or {}):
                args["scale"] = "css"
            res = await self._call("browser_take_screenshot", args)
            content = getattr(res, "content", None) or []
            for item in content:
                data = getattr(item, "data", None)
                if data:
                    return str(data)
        except Exception:
            return None
        return None

    async def list_tabs(self) -> str:
        if "browser_tabs" not in self.conn.tools:
            return ""
        try:
            res = await self._call("browser_tabs", {"action": "list"})
            return extract_snapshot_text(res)
        except Exception:
            return ""

    async def select_tab(self, index: int) -> str:
        if "browser_tabs" not in self.conn.tools:
            return ""
        try:
            res = await self._call("browser_tabs", {"action": "select", "index": index})
            return extract_snapshot_text(res)
        except Exception:
            return ""

    async def new_tab(self, url: str) -> str:
        if "browser_tabs" not in self.conn.tools:
            return await self.navigate(url)
        try:
            await self._call("browser_tabs", {"action": "new", "url": url})
            return ""
        except Exception:
            try:
                await self._call("browser_tabs", {"action": "new"})
            except Exception:
                pass
            return await self.navigate(url)


def _parse_multi_values(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(v).strip().lower() for v in value if str(v).strip()]
    raw = str(value).strip()
    if raw.startswith("["):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(v).strip().lower() for v in parsed if str(v).strip()]
        except Exception:
            pass
    # Support || or comma-separated selections (prefer || if options themselves contain commas!)
    if "||" in raw:
        return [p.strip().lower() for p in raw.split("||") if p.strip()]
    return [p.strip().lower() for p in raw.split(",") if p.strip()]


def _find_matching_option_ref(snapshot_text: str, value: str) -> str | None:
    """Find the ref of a popped-up `- option "..." [ref=eXX]` line matching value."""
    import re

    val_low = value.strip().lower()
    candidates: list[tuple[str, str]] = []
    for line in snapshot_text.splitlines():
        m = re.match(r'^\s*-\s+(?:option|menuitem)\s+"([^"]+)"[^\[]*\[ref=([a-zA-Z0-9_-]+)\]', line)
        if m:
            candidates.append((m.group(1), m.group(2)))
    for label, ref in candidates:
        if label.strip().lower() == val_low:
            return ref
    for label, ref in candidates:
        if val_low in label.strip().lower() or label.strip().lower() in val_low:
            return ref
    return candidates[0][1] if candidates else None


def _snap_to_option(value: str, options: list[str]) -> str:
    if not options:
        return value
    val_low = value.strip().lower()
    for opt in options:
        if opt.strip().lower() == val_low:
            return opt
    for opt in options:
        if val_low in opt.strip().lower() or opt.strip().lower() in val_low:
            return opt
    return options[0]


def _snap_to_radio(value: str, choices: list[dict[str, str]]) -> dict[str, str]:
    val_low = value.strip().lower()
    for c in choices:
        if c["label"].strip().lower() == val_low:
            return c
    for c in choices:
        if val_low in c["label"].strip().lower() or c["label"].strip().lower() in val_low:
            return c
    return choices[0]


def parse_env_args(raw: str) -> list[str]:
    return shlex.split(raw) if raw.strip() else []
