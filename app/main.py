"""FastAPI backend for the Agentic Job Search & Application Portal."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.apply_agent import ApplicationManager
from app.config_manager import (
    BASE_DIR,
    MCPServersConfig,
    RESOURCE_DIR,
    ensure_runtime_files,
    load_config,
    load_mcp_servers,
    resolve_project_path,
    save_mcp_servers,
    update_config_partial,
)
from app.llm_client import OpenRouterClient, create_llm_client
from app.mcp_wrapper import LinkedInMCPClient, PlaywrightMCPClient
from app.ollama_client import OllamaClient
from app.profile_manager import (
    delete_profile_field,
    flatten_profile,
    load_personal_info,
    save_personal_info,
    set_profile_field,
)
from app.resume_parser import (
    combine_search_keywords,
    extract_keywords_from_resume,
    extract_text_from_bytes,
)
from app.resume_rag import load_smart_resume, save_smart_resume
from app.secrets_manager import (
    clear_openrouter_api_key,
    get_openrouter_api_key,
    mask_api_key,
    set_openrouter_api_key,
)

ensure_runtime_files()
STATIC_DIR = RESOURCE_DIR / "static"

app = FastAPI(title="Agentic Job Search & Application Portal", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

apply_manager = ApplicationManager()
_login_browser_task: asyncio.Task[None] | None = None
_login_stop_event: asyncio.Event | None = None


class JobSearchRequest(BaseModel):
    keywords: str = ""
    resume_skills: list[str] = Field(default_factory=list)
    resume_query: str = ""
    location: str | None = None
    limit: int | None = None
    remote_only: bool | None = None
    hours_old: int | None = None
    exclude_easy_apply: bool | None = None


class ProfileFieldRequest(BaseModel):
    key: str
    value: Any


class StartApplyRequest(BaseModel):
    job_title: str = "Software Engineer"
    company: str = "Company"
    apply_url: str
    linkedin_url: str = ""
    is_easy_apply: bool = False


class SubmitFieldsRequest(BaseModel):
    answers: dict[str, dict[str, Any]]


class ApprovalRequest(BaseModel):
    decision: str  # "approve" | "cancel"


class OpenRouterKeyRequest(BaseModel):
    api_key: str


@app.get("/", response_class=HTMLResponse)
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/demo-portal", response_class=HTMLResponse)
async def demo_portal() -> FileResponse:
    return FileResponse(STATIC_DIR / "demo_portal.html")


@app.get("/api/health")
async def health() -> dict[str, Any]:
    cfg = load_config()
    ollama = OllamaClient(cfg.ollama)
    ollama_status = await ollama.health()
    or_key = get_openrouter_api_key()
    mcp_cfg = load_mcp_servers()
    active_provider = cfg.llm.provider.lower()
    active_model = cfg.openrouter.model if active_provider == "openrouter" else cfg.ollama.model
    return {
        "status": "ok",
        "llm_provider": active_provider,
        "active_model": active_model,
        "ollama": ollama_status,
        "openrouter": {
            "has_key": bool(or_key),
            "masked_key": mask_api_key(or_key),
            "configured_model": cfg.openrouter.model,
        },
        "mcp_servers": {
            name: {"enabled": entry.enabled, "command": entry.command, "description": entry.description}
            for name, entry in mcp_cfg.mcpServers.items()
        },
        "hardware_profile": {
            "target_ram": "8GB",
            "target_vram": "2GB",
            "active_model": active_model,
            "num_ctx": cfg.ollama.num_ctx,
        },
    }


@app.get("/api/secrets/openrouter")
async def get_openrouter_key_status() -> dict[str, Any]:
    key = get_openrouter_api_key()
    return {
        "has_key": bool(key),
        "masked_key": mask_api_key(key),
    }


@app.post("/api/secrets/openrouter")
async def save_openrouter_key(req: OpenRouterKeyRequest) -> dict[str, Any]:
    try:
        masked = set_openrouter_api_key(req.api_key)
        return {"ok": True, "has_key": True, "masked_key": masked}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/secrets/openrouter/test")
async def test_openrouter_key() -> dict[str, Any]:
    cfg = load_config()
    client = OpenRouterClient(cfg.openrouter)
    return await client.health()


@app.delete("/api/secrets/openrouter")
async def delete_openrouter_key() -> dict[str, Any]:
    clear_openrouter_api_key()
    return {"ok": True, "has_key": False, "masked_key": ""}


@app.get("/api/config")
async def get_config() -> dict[str, Any]:
    return load_config().model_dump()


@app.patch("/api/config")
async def patch_config(patch: dict[str, Any]) -> dict[str, Any]:
    try:
        updated = update_config_partial(patch)
        return updated.model_dump()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/mcp-servers")
async def get_mcp_servers() -> dict[str, Any]:
    return load_mcp_servers().model_dump()


@app.put("/api/mcp-servers")
async def put_mcp_servers(payload: MCPServersConfig) -> dict[str, Any]:
    return save_mcp_servers(payload).model_dump()


@app.get("/api/profile")
async def get_profile() -> dict[str, Any]:
    cfg = load_config()
    path = resolve_project_path(cfg.paths.personal_info_file)
    data = load_personal_info(path)
    return {"profile": data, "flat": flatten_profile(data), "file": str(path)}


@app.put("/api/profile")
async def replace_profile(payload: dict[str, Any]) -> dict[str, Any]:
    cfg = load_config()
    path = resolve_project_path(cfg.paths.personal_info_file)
    saved = save_personal_info(path, payload)
    return {"profile": saved, "flat": flatten_profile(saved)}


@app.post("/api/profile/field")
async def add_or_update_profile_field(req: ProfileFieldRequest) -> dict[str, Any]:
    cfg = load_config()
    path = resolve_project_path(cfg.paths.personal_info_file)
    try:
        saved = set_profile_field(path, req.key, req.value)
        return {"profile": saved, "flat": flatten_profile(saved)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/profile/field")
async def remove_profile_field(key: str) -> dict[str, Any]:
    cfg = load_config()
    path = resolve_project_path(cfg.paths.personal_info_file)
    saved = delete_profile_field(path, key)
    return {"profile": saved, "flat": flatten_profile(saved)}


@app.post("/api/resume/parse")
async def parse_resume(
    file: UploadFile = File(...),
    manual_keywords: str = Form(""),
    save_as_default_resume: bool = Form(True),
) -> dict[str, Any]:
    cfg = load_config()
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    uploads_dir = resolve_project_path(cfg.paths.uploads_dir)
    uploads_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(file.filename or "resume.pdf").name
    saved_file = uploads_dir / safe_name
    saved_file.write_bytes(content)

    if save_as_default_resume:
        profile_path = resolve_project_path(cfg.paths.personal_info_file)
        set_profile_field(profile_path, "application_defaults.resume_path", str(saved_file))

    text = extract_text_from_bytes(safe_name, content)
    if not text:
        raise HTTPException(status_code=400, detail="Could not extract readable text from uploaded resume.")

    llm_client = create_llm_client(cfg)
    analysis = await extract_keywords_from_resume(
        text,
        ollama=llm_client,
        max_chars=cfg.search.max_resume_chars,
        manual_keywords=manual_keywords,
    )
    analysis["saved_path"] = str(saved_file)
    analysis["filename"] = safe_name
    return analysis


@app.get("/api/smart-resume")
async def get_smart_resume_status() -> dict[str, Any]:
    cfg = load_config()
    store_path = resolve_project_path(cfg.paths.smart_resume_file)
    data = load_smart_resume(store_path)
    return {
        "enabled": cfg.agent.smart_fill_from_resume,
        "has_resume": bool(data.get("chunks")),
        "filename": data.get("filename", ""),
        "file_path": data.get("file_path", ""),
        "chunk_count": data.get("chunk_count", 0),
        "char_count": data.get("char_count", 0),
    }


@app.post("/api/smart-resume/upload")
async def upload_smart_resume(
    file: UploadFile = File(...),
    enable_smart_fill: bool = Form(True),
    save_as_default_resume_file: bool = Form(True),
) -> dict[str, Any]:
    """Independent resume upload for Smart Fill mode (separate from LinkedIn keyword search)."""
    cfg = load_config()
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    uploads_dir = resolve_project_path(cfg.paths.uploads_dir)
    uploads_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(file.filename or "smart_resume.pdf").name
    saved_file = uploads_dir / safe_name
    saved_file.write_bytes(content)

    text = extract_text_from_bytes(safe_name, content)
    if not text:
        raise HTTPException(status_code=400, detail="Could not extract readable text from uploaded resume.")

    store_path = resolve_project_path(cfg.paths.smart_resume_file)
    saved_store = save_smart_resume(
        store_path,
        filename=safe_name,
        file_path=str(saved_file),
        raw_text=text,
    )

    if save_as_default_resume_file:
        profile_path = resolve_project_path(cfg.paths.personal_info_file)
        set_profile_field(profile_path, "application_defaults.resume_path", str(saved_file))

    if enable_smart_fill:
        update_config_partial({"agent": {"smart_fill_from_resume": True}})

    return {
        "ok": True,
        "enabled": enable_smart_fill or cfg.agent.smart_fill_from_resume,
        "has_resume": True,
        "filename": saved_store["filename"],
        "file_path": saved_store["file_path"],
        "chunk_count": saved_store["chunk_count"],
        "char_count": saved_store["char_count"],
    }


@app.delete("/api/smart-resume")
async def clear_smart_resume() -> dict[str, Any]:
    cfg = load_config()
    store_path = resolve_project_path(cfg.paths.smart_resume_file)
    if store_path.exists():
        store_path.unlink()
    update_config_partial({"agent": {"smart_fill_from_resume": False}})
    return {"ok": True, "enabled": False, "has_resume": False}


@app.post("/api/uploads/file")
async def upload_attachment_file(file: UploadFile = File(...)) -> dict[str, Any]:
    """Save a resume/cover-letter/attachment uploaded from the HITL missing-field drawer."""
    cfg = load_config()
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    uploads_dir = resolve_project_path(cfg.paths.uploads_dir)
    uploads_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(file.filename or "attachment.pdf").name
    saved_file = uploads_dir / safe_name
    saved_file.write_bytes(content)
    return {"ok": True, "filename": safe_name, "path": str(saved_file)}


@app.post("/api/jobs/search")
async def search_jobs(req: JobSearchRequest) -> dict[str, Any]:
    cfg = load_config()
    query = combine_search_keywords(req.keywords, req.resume_query, req.resume_skills)
    if not query:
        raise HTTPException(
            status_code=400,
            detail="Provide job keywords or upload a resume to extract search keywords.",
        )

    location = req.location if req.location is not None else cfg.search.default_location
    limit = req.limit if req.limit is not None else cfg.search.results_limit
    remote_only = req.remote_only if req.remote_only is not None else cfg.search.remote_only
    hours_old = req.hours_old if req.hours_old is not None else cfg.search.hours_old
    exclude_easy_apply = (
        req.exclude_easy_apply if req.exclude_easy_apply is not None else cfg.search.exclude_easy_apply
    )

    try:
        li_client = LinkedInMCPClient()
        result = await li_client.search_jobs(
            keywords=query,
            location=location,
            limit=limit,
            remote_only=remote_only,
            hours_old=hours_old,
            exclude_easy_apply=exclude_easy_apply,
            resolve_external_urls=cfg.search.resolve_external_urls,
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"LinkedIn MCP error: {exc}") from exc

    # Score jobs against user profile skills + resume skills
    profile_path = resolve_project_path(cfg.paths.personal_info_file)
    profile = load_personal_info(profile_path)
    profile_skills = profile.get("professional", {}).get("skills", [])
    if isinstance(profile_skills, str):
        profile_skills = [s.strip() for s in profile_skills.split(",")]
    all_skills = list({s for s in (list(req.resume_skills) + list(profile_skills)) if s})

    jobs = result.get("jobs") or []
    for job in jobs:
        job["matched_skills"] = _compute_skill_overlap(job, all_skills)
        job["query_used"] = query

    result["query_used"] = query
    return result


def _compute_skill_overlap(job: dict[str, Any], skills: list[str]) -> list[str]:
    haystack = f"{job.get('title', '')} {job.get('description', '')}".lower()
    return [s for s in skills if re.search(rf"\b{re.escape(s.lower())}\b", haystack)][:8]


@app.post("/api/apply/start")
async def start_apply(req: StartApplyRequest) -> dict[str, Any]:
    if req.is_easy_apply:
        raise HTTPException(
            status_code=400,
            detail="LinkedIn Easy Apply links are blocked by policy; use external career portal URLs.",
        )
    if not req.apply_url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="Valid http(s) career portal URL is required.")

    # Ensure persistent browser profile isn't locked by the one-time login window
    if _login_browser_task and not _login_browser_task.done():
        await stop_browser_login()

    session = apply_manager.start_session(
        job_title=req.job_title,
        company=req.company,
        apply_url=req.apply_url,
    )
    return {
        "session_id": session.session_id,
        "status": session.status,
        "apply_url": session.apply_url,
    }


@app.get("/api/apply/{session_id}")
async def get_apply_state(session_id: str) -> dict[str, Any]:
    session = apply_manager.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Application session not found.")
    return {
        "session_id": session.session_id,
        "job_title": session.job_title,
        "company": session.company,
        "apply_url": session.apply_url,
        "status": session.status,
        "current_page": session.current_page,
        "filled_log": session.filled_log,
        "events": session.events[-50:],
        "pending_prompts": [
            {
                "ref": p.ref,
                "label": p.label,
                "role": p.role,
                "required": p.required,
                "suggested_key": p.suggested_key,
                "options": p.options,
            }
            for p in session.pending_prompts
        ],
        "screenshot_b64": session.screenshot_b64,
        "final_submit_label": session.final_submit_label,
    }


@app.get("/api/apply/{session_id}/events")
async def stream_apply_events(session_id: str) -> StreamingResponse:
    session = apply_manager.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Application session not found.")

    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    session.subscribers.append(queue)

    async def event_generator():
        try:
            # Replay existing events so UI never misses early startup steps
            for ev in list(session.events):
                yield f"data: {json.dumps(ev)}\n\n"
            while True:
                try:
                    ev = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield f"data: {json.dumps(ev)}\n\n"
                    if ev.get("status") in ("submitted", "cancelled", "error") and ev.get("type") in (
                        "submitted",
                        "cancelled",
                        "error",
                    ):
                        break
                except asyncio.TimeoutError:
                    yield f"data: {json.dumps({'type': 'ping', 'status': session.status})}\n\n"
        finally:
            if queue in session.subscribers:
                session.subscribers.remove(queue)

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@app.post("/api/apply/{session_id}/fields")
async def submit_missing_fields(session_id: str, req: SubmitFieldsRequest) -> dict[str, Any]:
    ok = apply_manager.submit_missing_fields(session_id, req.answers)
    if not ok:
        raise HTTPException(status_code=400, detail="Session is not awaiting field inputs.")
    return {"ok": True}


@app.post("/api/apply/{session_id}/approve")
async def submit_approval(session_id: str, req: ApprovalRequest) -> dict[str, Any]:
    if req.decision not in ("approve", "cancel"):
        raise HTTPException(status_code=400, detail="decision must be 'approve' or 'cancel'.")
    ok = apply_manager.submit_approval(session_id, req.decision)
    if not ok:
        raise HTTPException(status_code=400, detail="Session is not awaiting approval.")
    return {"ok": True, "decision": req.decision}


@app.post("/api/browser/login/start")
async def start_browser_login(url: str = "https://accounts.google.com") -> dict[str, Any]:
    """Open the persistent Chrome profile on disk so the user can sign into Gmail & LinkedIn once."""
    global _login_browser_task, _login_stop_event
    if _login_browser_task and not _login_browser_task.done():
        return {"status": "already_open", "message": "Login browser is already open."}

    stop_ev = asyncio.Event()
    _login_stop_event = stop_ev

    async def _run_login() -> None:
        async with PlaywrightMCPClient(headless=False) as pw:
            await pw.navigate(url)
            try:
                await pw.new_tab("https://www.linkedin.com/login")
            except Exception:
                pass
            await stop_ev.wait()

    _login_browser_task = asyncio.create_task(_run_login())
    return {
        "status": "opened",
        "profile_dir": str((BASE_DIR / "data" / "playwright_profile").resolve()),
    }


@app.post("/api/browser/login/stop")
async def stop_browser_login() -> dict[str, Any]:
    """Close the login browser window and flush cookies to data/playwright_profile."""
    global _login_stop_event, _login_browser_task
    if _login_stop_event:
        _login_stop_event.set()
    if _login_browser_task:
        try:
            await asyncio.wait_for(_login_browser_task, timeout=10.0)
        except Exception:
            pass
    _login_stop_event = None
    _login_browser_task = None
    return {"status": "saved"}


@app.get("/api/applications")
async def get_applications_history() -> dict[str, Any]:
    cfg = load_config()
    log_path = resolve_project_path(cfg.paths.applications_log_file)
    if not log_path.exists():
        return {"applications": []}
    try:
        data = json.loads(log_path.read_text(encoding="utf-8"))
        return {"applications": data}
    except Exception:
        return {"applications": []}
