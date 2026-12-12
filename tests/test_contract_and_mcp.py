"""Tests for SPEC _contract.py, MCP server, dry-run, and source-overwrite guards."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = REPO_ROOT / "skills" / "clipperx"
SCRIPTS_DIR = SKILL_DIR / "scripts"
MCP_SERVER = SKILL_DIR / "mcp" / "server.py"


def test_contract_static_and_doctor() -> None:
    c_proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "_contract.py"), "--json", "--static"],
        capture_output=True, text=True, encoding="utf-8", check=True,
    )
    contract = json.loads(c_proc.stdout)
    assert contract["skill_id"] == "clipperx"
    tool_names = {t["name"] for t in contract["tools"]}
    expected = {
        "probe", "cut", "silence", "scenes", "mashup", "asr", "translate",
        "caption", "voice_clone", "tts", "align", "render", "batch", "check", "look",
    }
    assert expected.issubset(tool_names)

    d_proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "_contract.py"), "doctor", "--json"],
        capture_output=True, text=True, encoding="utf-8", check=True,
    )
    doc = json.loads(d_proc.stdout)
    assert doc["ok"] is True
    assert doc["ffmpeg"]["ffmpeg"] is True
    assert doc["ffmpeg"]["ffprobe"] is True


def test_refuse_output_equals_input(tmp_path: Path) -> None:
    vid = tmp_path / "sample.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=1",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-c:v", "libx264", "-c:a", "aac", str(vid)],
        capture_output=True, check=True,
    )
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "cut.py"), str(vid), "-o", str(vid), "--start", "0", "--end", "0.5", "--json"],
        capture_output=True, text=True, encoding="utf-8",
    )
    assert proc.returncode != 0
    payload = json.loads(proc.stdout)
    assert payload["status"] == "error"
    assert payload["error"]["kind"] == "input"


def test_mcp_stdio_roundtrip(tmp_path: Path) -> None:
    vid = tmp_path / "mcp_in.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=1.5",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=1.5", "-c:v", "libx264", "-c:a", "aac", str(vid)],
        capture_output=True, check=True,
    )
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "probe", "arguments": {"input": str(vid)}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {
            "name": "cut",
            "arguments": {"input": str(vid), "start": "0", "end": "0.8", "output": str(tmp_path / "mcp_out.mp4"), "dry_run": True},
        }},
    ]
    stdin_data = "\n".join(json.dumps(r) for r in requests) + "\n"
    proc = subprocess.run(
        [sys.executable, str(MCP_SERVER)],
        input=stdin_data, capture_output=True, text=True, encoding="utf-8", check=True,
    )
    responses = [json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip()]
    by_id = {r["id"]: r for r in responses}
    assert by_id[1]["result"]["serverInfo"]["name"] == "clipperx"
    tool_names = {t["name"] for t in by_id[2]["result"]["tools"]}
    assert {"probe", "cut", "tts", "align", "caption"}.issubset(tool_names)

    probe_doc = json.loads(by_id[3]["result"]["content"][0]["text"])
    assert probe_doc["status"] == "ok"
    assert probe_doc["probe"]["video"]["width"] == 320

    cut_doc = json.loads(by_id[4]["result"]["content"][0]["text"])
    assert cut_doc["status"] == "dry_run"
    assert not (tmp_path / "mcp_out.mp4").exists()


def test_runtime_hf_mirror_noproxy_and_ai_python(monkeypatch) -> None:
    sys.path.insert(0, str(SCRIPTS_DIR))
    from _common.runtime import apply_runtime_env, resolve_ai_python

    monkeypatch.setenv("HF_ENDPOINT", "https://hf-mirror.com")
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1")
    monkeypatch.setenv("CLIPPERX_PYTHON", sys.executable)
    apply_runtime_env()
    import os
    assert "hf-mirror.com" in os.environ["NO_PROXY"]
    assert resolve_ai_python() == sys.executable

