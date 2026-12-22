from __future__ import annotations

import argparse
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from backend.config import load_config

ROOT = Path(__file__).resolve().parent


def _port_in_use(port: int) -> bool:
    for host in ("127.0.0.1", "::1"):
        family = socket.AF_INET6 if ":" in host else socket.AF_INET
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.25)
            try:
                if sock.connect_ex((host, port)) == 0:
                    return True
            except OSError:
                continue
    return False


def _pick_free_port(preferred: int) -> int:
    port = preferred
    while _port_in_use(port) and port < preferred + 20:
        port += 1
    return port


def _python_exe() -> str:
    venv_win = ROOT / ".venv" / "Scripts" / "python.exe"
    venv_unix = ROOT / ".venv" / "bin" / "python"
    if venv_win.exists():
        return str(venv_win)
    if venv_unix.exists():
        return str(venv_unix)
    return sys.executable


def _npm_exe() -> str:
    return shutil.which("npm.cmd") or shutil.which("npm") or "npm"


def _wait_for_health(url: str, timeout_s: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.5) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.35)
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description="ReMotion-RPM unified launcher")
    parser.add_argument("--backend-port", type=int, default=8000)
    parser.add_argument("--frontend-port", type=int, default=5173)
    parser.add_argument("--skip-frontend", action="store_true", help="Run backend only")
    args = parser.parse_args()

    cfg = load_config()
    backend_port = _pick_free_port(args.backend_port)
    frontend_port = args.frontend_port if args.skip_frontend else _pick_free_port(args.frontend_port)
    if backend_port != args.backend_port:
        print(f"[ReMotion-RPM] Port {args.backend_port} in use; switched backend to {backend_port}.")
    if not args.skip_frontend and frontend_port != args.frontend_port:
        print(f"[ReMotion-RPM] Port {args.frontend_port} in use; switched frontend to {frontend_port}.")

    api_token = os.getenv("RPM_API_TOKEN") or str(cfg["resolved_api_token"])
    env = os.environ.copy()
    env["RPM_API_TOKEN"] = api_token
    env["VITE_RPM_API_TOKEN"] = api_token
    env["VITE_BACKEND_URL"] = f"http://127.0.0.1:{backend_port}"

    py = _python_exe()
    backend_cmd = [
        py,
        "-m",
        "uvicorn",
        "backend.app:app",
        "--host",
        "127.0.0.1",
        "--port",
        str(backend_port),
    ]
    print(f"[ReMotion-RPM] Starting FastAPI backend on http://127.0.0.1:{backend_port} ...")
    backend_proc = subprocess.Popen(backend_cmd, cwd=str(ROOT), env=env)

    if not _wait_for_health(f"http://127.0.0.1:{backend_port}/health", timeout_s=25.0):
        print("[ReMotion-RPM] ERROR: Backend failed to respond on /health.")
        backend_proc.terminate()
        return 1

    frontend_proc = None
    if not args.skip_frontend:
        frontend_dir = ROOT / "frontend"
        if not (frontend_dir / "node_modules").exists():
            print("[ReMotion-RPM] Installing frontend npm packages...")
            subprocess.run([_npm_exe(), "install"], cwd=str(frontend_dir), env=env, check=True)
        frontend_cmd = [
            _npm_exe(),
            "run",
            "dev",
            "--",
            "--host",
            "127.0.0.1",
            "--port",
            str(frontend_port),
            "--strictPort",
        ]
        print(f"[ReMotion-RPM] Starting Vite dashboard on http://127.0.0.1:{frontend_port} ...")
        frontend_proc = subprocess.Popen(frontend_cmd, cwd=str(frontend_dir), env=env)

    print("")
    print("=== ReMotion-RPM Running ===")
    print(f"Dashboard UI : http://127.0.0.1:{frontend_port}")
    print(f"Backend API  : http://127.0.0.1:{backend_port}/docs")
    print("Press Ctrl+C to stop both services.")
    print("")

    def _shutdown(signum=None, frame=None):  # type: ignore[no-untyped-def]
        print("\n[ReMotion-RPM] Shutting down services...")
        for proc in (frontend_proc, backend_proc):
            if proc is not None and proc.poll() is None:
                proc.terminate()
        for proc in (frontend_proc, backend_proc):
            if proc is not None:
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()

    signal.signal(signal.SIGINT, _shutdown)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _shutdown)

    try:
        while True:
            if backend_proc.poll() is not None:
                print("[ReMotion-RPM] Backend exited unexpectedly.")
                _shutdown()
                return 1
            if frontend_proc is not None and frontend_proc.poll() is not None:
                print("[ReMotion-RPM] Frontend exited unexpectedly.")
                _shutdown()
                return 1
            time.sleep(0.5)
    except KeyboardInterrupt:
        _shutdown()
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
