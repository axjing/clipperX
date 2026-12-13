"""Auto-managed local HTTP worker for warm autoregressive TTS inference & VRAM TTL cleanup."""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional

HERE = Path(__file__).resolve().parent
SCRIPTS_DIR = HERE.parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from _ai.tts import adapters as _adapters  # noqa: E402,F401
from _ai.tts.base import BaseTTSProvider, TTSRequest, get_provider_class  # noqa: E402
from _common.io_guard import cache_dir, read_json, safe_remove, write_json  # noqa: E402
from _common.runtime import apply_runtime_env  # noqa: E402


def _state_file(provider: str) -> Path:
    return cache_dir("workers") / f"tts_{provider}.json"


def _find_free_port(preferred: int) -> int:
    for port in range(preferred, preferred + 40):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _http_json(url: str, payload: Optional[Dict[str, Any]] = None, timeout: int = 120) -> Dict[str, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if payload is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            err_msg = json.loads(body).get("error", body)
        except Exception:
            err_msg = body
        raise RuntimeError(f"TTS worker HTTP {exc.code}: {err_msg}") from exc


def check_worker_health(endpoint: str, timeout: float = 2.0) -> Optional[Dict[str, Any]]:
    try:
        req = urllib.request.Request(f"{endpoint.rstrip('/')}/health", method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


def ensure_worker(
    provider: str,
    *,
    python_exe: Optional[str] = None,
    idle_ttl: int = 600,
    startup_timeout: int = 45,
) -> str:
    """Return healthy local worker URL, auto-spawning one if needed."""
    sf = _state_file(provider)
    if sf.exists():
        try:
            st = read_json(sf)
            endpoint = st.get("endpoint", "")
            if endpoint and check_worker_health(endpoint):
                return endpoint
        except Exception:
            pass
        safe_remove(sf)

    port = _find_free_port(18765)
    endpoint = f"http://127.0.0.1:{port}"
    exe = python_exe or sys.executable
    cmd = [
        exe,
        str(Path(__file__).resolve()),
        "--serve",
        "--provider", provider,
        "--port", str(port),
        "--idle-ttl", str(idle_ttl),
    ]
    env = os.environ.copy()
    env["PYTHONNOUSERSITE"] = "1"
    env.setdefault("PYTHONUTF8", "1")
    kwargs: Dict[str, Any] = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "stdin": subprocess.DEVNULL,
        "env": env,
    }
    if os.name == "nt":
        kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
    else:
        kwargs["start_new_session"] = True

    proc = subprocess.Popen(cmd, **kwargs)
    deadline = time.time() + max(5, startup_timeout)
    while time.time() < deadline:
        if check_worker_health(endpoint, timeout=1.0):
            write_json(sf, {"provider": provider, "pid": proc.pid, "port": port, "endpoint": endpoint})
            return endpoint
        if proc.poll() is not None:
            break
        time.sleep(0.25)

    raise RuntimeError(f"TTS worker for '{provider}' failed to become healthy on {endpoint}")


def worker_synthesize(endpoint: str, req: TTSRequest, timeout: int = 600) -> Dict[str, Any]:
    payload = {
        "text": req.text,
        "output_wav": req.output_wav,
        "language": req.language,
        "dialect": req.dialect,
        "ref_audio": req.ref_audio,
        "ref_text": req.ref_text,
        "instruct": req.instruct,
        "speed": req.speed,
        "target_duration": req.target_duration,
        "seed": req.seed,
        "model": req.model,
    }
    return _http_json(f"{endpoint.rstrip('/')}/synthesize", payload, timeout=timeout)


def stop_worker(provider: str) -> bool:
    sf = _state_file(provider)
    if not sf.exists():
        return False
    try:
        st = read_json(sf)
        endpoint = st.get("endpoint")
        if endpoint:
            try:
                _http_json(f"{endpoint.rstrip('/')}/shutdown", {}, timeout=3)
            except Exception:
                pass
    finally:
        safe_remove(sf)
    return True


def serve_worker(provider_name: str, port: int, idle_ttl: int) -> int:
    apply_runtime_env()
    cls = get_provider_class(provider_name)
    provider: BaseTTSProvider = cls({})
    last_used = [time.time()]
    lock = threading.Lock()
    server_ref: list[ThreadingHTTPServer] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send(self, code: int, obj: Dict[str, Any]) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/health":
                last_used[0] = time.time()
                self._send(200, {"ok": True, "provider": provider_name, "capabilities": provider.capabilities()})
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length > 0 else b"{}"
            try:
                data = json.loads(body.decode("utf-8"))
            except Exception as exc:
                self._send(400, {"error": str(exc)})
                return

            if self.path == "/shutdown":
                self._send(200, {"ok": True})
                if server_ref:
                    threading.Thread(target=server_ref[0].shutdown, daemon=True).start()
                return

            if self.path == "/synthesize":
                last_used[0] = time.time()
                try:
                    req = TTSRequest(**data)
                    with lock:
                        res = provider.synthesize(req)
                    last_used[0] = time.time()
                    self._send(200, {
                        "wav_path": res.wav_path,
                        "duration_seconds": res.duration_seconds,
                        "sample_rate": res.sample_rate,
                        "provider": res.provider,
                        "model": res.model,
                    })
                except Exception as exc:
                    self._send(500, {"error": str(exc)})
                return

            self._send(404, {"error": "not found"})

    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server_ref.append(srv)

    if idle_ttl > 0:
        def reaper() -> None:
            while True:
                time.sleep(min(15, max(1, idle_ttl // 4)))
                # Never reap while an active synthesis/model download holds the lock
                if not lock.locked() and (time.time() - last_used[0] >= idle_ttl):
                    provider.cleanup()
                    safe_remove(_state_file(provider_name))
                    srv.shutdown()
                    break

        threading.Thread(target=reaper, daemon=True).start()

    try:
        srv.serve_forever()
    finally:
        provider.cleanup()
        srv.server_close()
        safe_remove(_state_file(provider_name))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--serve", action="store_true")
    ap.add_argument("--provider", default="mock")
    ap.add_argument("--port", type=int, default=18765)
    ap.add_argument("--idle-ttl", type=int, default=600)
    args = ap.parse_args()
    if args.serve:
        return serve_worker(args.provider, args.port, args.idle_ttl)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
