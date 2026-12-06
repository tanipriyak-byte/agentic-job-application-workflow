"""Desktop executable entry point for the Agentic Job Search & Application Portal."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import webbrowser
import zipfile
from pathlib import Path


def _find_node_dir(min_major: int = 18) -> Path | None:
    """Locate an existing Node.js 18+ installation with npx."""
    from app.config_manager import BASE_DIR

    candidates: list[Path] = []
    which_node = shutil.which("node")
    if which_node:
        candidates.append(Path(which_node).resolve().parent)

    candidates.extend(
        [
            BASE_DIR / "nodejs",
            Path(os.environ.get("LOCALAPPDATA", "")) / "AgenticJobPortal" / "nodejs",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "nodejs",
            Path(os.environ.get("ProgramFiles", "")) / "nodejs",
            Path(os.environ.get("ProgramFiles(x86)", "")) / "nodejs",
        ]
    )

    node_name = "node.exe" if os.name == "nt" else "node"
    npx_name = "npx.cmd" if os.name == "nt" else "npx"

    for d in candidates:
        if not str(d) or not d.exists():
            continue
        node_exe = d / node_name
        npx_exe = d / npx_name
        if not node_exe.exists() or not npx_exe.exists():
            continue
        try:
            res = subprocess.run(
                [str(node_exe), "-p", "process.versions.node"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if res.returncode == 0:
                major = int(res.stdout.strip().split(".")[0])
                if major >= min_major:
                    return d.resolve()
        except Exception:
            continue
    return None


def _install_portable_node() -> Path | None:
    """Download and SHA256-verify official Windows Node.js LTS zip into user AppData."""
    from app.config_manager import BASE_DIR

    if os.name != "nt":
        return None

    machine = platform.machine().lower()
    arch = "arm64" if "arm" in machine or "aarch64" in machine else "x64"
    print("Node.js 18+ not found. Installing portable Node.js LTS (SHA256-verified)...")

    try:
        with urllib.request.urlopen("https://nodejs.org/dist/index.json", timeout=30) as resp:
            releases = json.loads(resp.read().decode("utf-8"))
        target_tag = ""
        for rel in releases:
            if rel.get("lts") and f"win-{arch}-zip" in (rel.get("files") or []):
                target_tag = str(rel["version"])
                break
        if not target_tag:
            return None

        zip_name = f"node-{target_tag}-win-{arch}.zip"
        zip_url = f"https://nodejs.org/dist/{target_tag}/{zip_name}"
        sha_url = f"https://nodejs.org/dist/{target_tag}/SHASUMS256.txt"

        with urllib.request.urlopen(sha_url, timeout=30) as resp:
            shasums = resp.read().decode("utf-8")
        expected_hash = ""
        for line in shasums.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1].strip() == zip_name:
                expected_hash = parts[0].strip().lower()
                break
        if not expected_hash:
            raise RuntimeError(f"Could not find SHA256 checksum for {zip_name}")

        target_dir = (BASE_DIR / "nodejs").resolve()
        with tempfile.TemporaryDirectory(prefix="node_lts_") as tmp:
            zip_path = Path(tmp) / zip_name
            print(f"Downloading Node.js {target_tag} ({arch})...")
            urllib.request.urlretrieve(zip_url, zip_path)

            digest = hashlib.sha256(zip_path.read_bytes()).hexdigest().lower()
            if digest != expected_hash:
                raise RuntimeError(f"SHA256 mismatch for {zip_name}")

            extract_dir = Path(tmp) / "extract"
            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(extract_dir)

            inner = extract_dir / f"node-{target_tag}-win-{arch}"
            if not (inner / "node.exe").exists():
                raise RuntimeError("Extracted archive missing node.exe")

            if target_dir.exists():
                shutil.rmtree(target_dir)
            target_dir.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(inner), str(target_dir))

        return target_dir
    except Exception as exc:
        print(f"Warning: Could not auto-install Node.js ({exc}). Playwright MCP requires Node.js 18+.")
        return None


def _ensure_node_and_playwright() -> None:
    node_dir = _find_node_dir()
    newly_installed = False
    if not node_dir:
        node_dir = _install_portable_node()
        newly_installed = node_dir is not None

    if node_dir:
        current_path = os.environ.get("PATH", "")
        parts = current_path.split(os.pathsep) if current_path else []
        if str(node_dir) not in parts:
            os.environ["PATH"] = f"{node_dir}{os.pathsep}{current_path}" if current_path else str(node_dir)

        if newly_installed:
            npx_exe = node_dir / ("npx.cmd" if os.name == "nt" else "npx")
            if npx_exe.exists():
                print("Pre-caching Playwright MCP (@playwright/mcp@latest)...")
                subprocess.run(
                    [str(npx_exe), "-y", "@playwright/mcp@latest", "--version"],
                    check=False,
                    timeout=180,
                )


def _pick_port(host: str, preferred: int) -> int:
    for candidate in [preferred] + list(range(preferred + 1, preferred + 20)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((host, candidate))
                return candidate
            except OSError:
                continue
    return preferred


def _open_portal_window(host: str, port: int) -> None:
    browser_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    url = f"http://{browser_host}:{port}"

    for _ in range(150):
        try:
            with socket.create_connection((browser_host, port), timeout=0.25):
                break
        except OSError:
            time.sleep(0.2)
    else:
        return

    if os.name == "nt":
        app_browsers = [
            Path(os.environ.get("ProgramFiles", "")) / "Google/Chrome/Application/chrome.exe",
            Path(os.environ.get("ProgramFiles(x86)", "")) / "Google/Chrome/Application/chrome.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
            Path(os.environ.get("ProgramFiles(x86)", "")) / "Microsoft/Edge/Application/msedge.exe",
            Path(os.environ.get("ProgramFiles", "")) / "Microsoft/Edge/Application/msedge.exe",
        ]
        for exe in app_browsers:
            if str(exe) and exe.exists():
                try:
                    subprocess.Popen([str(exe), f"--app={url}"])
                    return
                except Exception:
                    pass
    webbrowser.open(url)


def main() -> None:
    if "--mcp-linkedin" in sys.argv:
        from mcp_servers.linkedin_mcp import run_stdio

        run_stdio()
        return

    from app.config_manager import BASE_DIR, ensure_runtime_files, load_config
    from app.main import app as fastapi_app
    import uvicorn

    ensure_runtime_files()
    print("=== Agentic Job Search & Application Portal ===")
    print(f"Data directory: {BASE_DIR}")

    _ensure_node_and_playwright()

    cfg = load_config()
    host = cfg.server.host or "127.0.0.1"
    port = _pick_port(host, int(cfg.server.port or 8000))
    browser_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    print(f"Starting portal at http://{browser_host}:{port} (close this window to stop)...")

    if "--no-browser" not in sys.argv:
        threading.Thread(target=_open_portal_window, args=(host, port), daemon=True).start()

    uvicorn.run(fastapi_app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
