# Agentic Job Search & Application Portal

> [!IMPORTANT]
> **Project Portal & Windows App Download:** **https://tanipriyak-byte.github.io/agentic-job-application-workflow/**
>
> - **Download Standalone Windows App (`.exe`)**: [AgenticJobPortal.exe](https://github.com/tanipriyak-byte/agentic-job-application-workflow/releases/latest/download/AgenticJobPortal.exe)
> - **Live 3-Page Demo ATS Preview**: [Interactive Demo Form](https://tanipriyak-byte.github.io/agentic-job-application-workflow/demo_portal.html)

End-to-end local **Agentic Job Search & Application Portal** powered by **OpenRouter / Ollama**, **LinkedIn Job Search MCP**, and **Microsoft Playwright MCP (`@playwright/mcp`)**, tuned specifically for **8 GB RAM / 2 GB VRAM** systems.

---

## Hardware Tuning (8 GB RAM / 2 GB VRAM)

| Model | Q4 Weight Size | Recommended `num_ctx` | Memory Fit |
|---|---|---|---|
| **`qwen2.5:1.5b`** *(default)* | ~1.0–1.2 GB | **`4096`** | Fits completely inside **2 GB VRAM** with KV cache |
| `qwen3:1.7b` | ~1.4 GB | `4096` | Fits inside 2 GB VRAM |
| `qwen2.5:3b` | ~2.0 GB | `4096` | Hybrid VRAM + system RAM (still works on 8 GB RAM, slightly slower) |
| `qwen2.5:0.5b` | ~0.4 GB | `4096–8192` | Ultra-fast, lowest accuracy |

To keep small models fast and accurate inside a 4,096-token context window:
1. Playwright accessibility snapshots are distilled into compact interactive form controls (`app/snapshot_parser.py`).
2. Fields are semantically matched in small batches (`fields_per_batch: 8`) using Ollama JSON mode (`format: "json"`).
3. Common fields can optionally fast-match deterministically (`enable_fast_alias_match: true`) before invoking Ollama on semantic/ambiguous questions.

---

## Key Features

1. **Multi-Input LinkedIn Job Search (via MCP)**:
   - Search with **text keywords**, an uploaded **resume (PDF / DOCX / TXT)** parsed by Ollama to extract skills & roles, or **both combined**.
   - Powered by a real **MCP stdio server** (`mcp_servers/linkedin_mcp.py`) that filters out **LinkedIn Easy Apply** jobs by default and resolves each job's **actual external career portal URL** (e.g., Greenhouse, Lever, Workday, company ATS).
2. **Apply Button -> External Career Portal**:
   - Clicking **Apply** launches the Playwright MCP agent directly on the external career portal URL (never LinkedIn Easy Apply).
   - Includes a **Built-in 3-Page Demo Career Portal** (`/demo-portal`) to test multi-page autofill, missing-field HITL, and final approval offline.
3. **Editable Personal Info JSON (`data/personal_info.json`)**:
   - Pre-populated with a realistic dummy profile.
   - Add, edit, or delete fields directly in the **Personal Info JSON** tab or edit the raw JSON.
4. **Playwright MCP + Semantic Matching + Multi-Page Autofill**:
   - Connects to `@playwright/mcp@latest` over MCP stdio.
   - Semantically maps form labels, dropdowns, radio groups, checkboxes, and file uploads to `personal_info.json`.
   - Automatically clicks `Next` / `Save and Continue` across multi-page forms.
5. **Low-Friction Human-in-the-Loop (HITL)**:
   - **Only two pauses**:
     1. When a form field has no match in `personal_info.json`: prompts you in the UI, appends your answer directly to `data/personal_info.json`, fills the field, and continues.
     2. Before clicking the final `Submit` button: pauses with a filled-fields summary and screenshot preview until you click **Approve & Submit**.

---

## Quick Start (Windows)

### 1. Prerequisites
- **Google Chrome** or **Microsoft Edge** installed (Windows 10/11 includes Edge by default).
- **Python 3.11+** and **Node.js 18+** are auto-provisioned by `start.ps1` if not already installed.
- **LLM**: Either an **OpenRouter API key** (enter directly in the portal UI) or **Ollama** installed and running (`http://127.0.0.1:11434`):
  ```powershell
  ollama pull qwen2.5:1.5b
  ```

### 2. Run the Portal
Double-click **`Launch-Portal.bat`** (recommended — opens in standalone desktop app-window mode with zero terminal setup), or run from PowerShell:
```powershell
.\start.ps1
```
The launcher waits until the server is ready and opens `http://127.0.0.1:8000` automatically.

---

## Configuration Knobs & OpenRouter Support

All knobs can be edited in **`config.json`**, **`mcp_servers.json`**, or live from the **Knobs & MCP Config** tab in the UI:

- `llm.provider`: `"ollama"` *(default, local)* or `"openrouter"`
- `openrouter.model`, `openrouter.max_tokens`, `openrouter.temperature`
- **OpenRouter API Key**: Entered safely in the **Knobs & MCP Config** tab (or via `OPENROUTER_API_KEY` env var). Keys are persisted to a gitignored `.secrets.json` file (never `config.json`), masked in UI/API status responses, and redacted from error logs.
- `ollama.model`, `ollama.num_ctx`, `ollama.temperature`, `ollama.num_predict`, `ollama.keep_alive`
- `search.default_location`, `search.results_limit`, `search.exclude_easy_apply`, `search.remote_only`, `search.hours_old`, `search.max_resume_chars`
- `agent.headless`, `agent.max_form_pages`, `agent.fields_per_batch`, `agent.max_snapshot_chars`, `agent.confidence_threshold`, `agent.enable_fast_alias_match`, `agent.prompt_for_optional_unmatched`, `agent.auto_advance_pages`, `agent.pause_before_submit`
- `mcp_servers.json`: Swap `linkedin` or `playwright` MCP commands/args cleanly without modifying application code.

### One-Time Authentication (LinkedIn / Gmail / ATS Portals)
- Playwright MCP is configured in `mcp_servers.json` with `--browser chrome` and `--user-data-dir data/playwright_profile` (gitignored), so your Google/Gmail, LinkedIn, and ATS cookies persist on disk across restarts. *(You can change `"chrome"` to `"msedge"` in `mcp_servers.json` if you prefer Microsoft Edge.)*
- Click **One-Time Browser Login (Gmail & LinkedIn)** in the portal, sign into Gmail and LinkedIn once, then click **Save & Close Login Browser**. All subsequent Apply sessions reuse that saved Chrome profile on disk.

---

## Running Tests
```powershell
.\.venv\Scripts\pytest.exe -v
```
