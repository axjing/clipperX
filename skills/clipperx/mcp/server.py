#!/usr/bin/env python3
"""Zero-dependency stdio JSON-RPC 2.0 MCP server for clipperx.

Tool definitions and schemas are derived dynamically from scripts/_contract.py.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
SCRIPTS_DIR = HERE.parent / "scripts"
PROTOCOL_VERSION = "2024-11-05"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _contract  # noqa: E402
from _common import ensure_utf8_stdio  # noqa: E402
from _common.runtime import resolve_ai_python  # noqa: E402

ensure_utf8_stdio()

_SPECS_CACHE: Dict[str, Dict[str, Any]] = {}
_SPECS_LOCK = threading.Lock()


def get_specs() -> Dict[str, Dict[str, Any]]:
    if not _SPECS_CACHE:
        with _SPECS_LOCK:
            if not _SPECS_CACHE:
                doc = _contract.build_contract(detect=False)
                for spec in doc["tools"]:
                    _SPECS_CACHE[spec["name"]] = spec
    return _SPECS_CACHE


def build_argv(tool_name: str, arguments: Dict[str, Any]) -> List[str]:
    if isinstance(arguments.get("argv"), list):
        argv = [str(x) for x in arguments["argv"]]
        if "--json" not in argv and "--json-brief" not in argv:
            argv.append("--json")
        return argv

    spec = get_specs().get(tool_name)
    if not spec:
        raise KeyError(f"Unknown tool: {tool_name}")

    positional_names: List[str] = spec["mcp"]["positional"]
    flag_map: Dict[str, str] = spec["mcp"]["flags"]
    props: Dict[str, Any] = spec["input_schema"]["properties"]

    argv: List[str] = []
    for pos in positional_names:
        if pos not in arguments or arguments[pos] is None:
            continue
        val = arguments[pos]
        if isinstance(val, list):
            argv.extend(str(item) for item in val)
        else:
            argv.append(str(val))

    for key, val in arguments.items():
        if key in positional_names or val is None:
            continue
        flag = flag_map.get(key)
        if not flag:
            continue
        prop = props.get(key, {})
        if prop.get("type") == "boolean":
            if val:
                argv.append(flag)
        elif isinstance(val, list):
            for item in val:
                argv.extend([flag, str(item)])
        else:
            argv.extend([flag, str(val)])

    if "--json" not in argv and "--json-brief" not in argv:
        argv.append("--json")
    return argv


def call_tool(tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    script_path = SCRIPTS_DIR / f"{tool_name}.py"
    if not script_path.exists():
        return {
            "content": [{"type": "text", "text": json.dumps({"status": "error", "error": {"kind": "unknown_tool", "message": f"Unknown tool: {tool_name}"}})}],
            "isError": True,
        }

    argv = build_argv(tool_name, arguments)
    py_exe = sys.executable
    if tool_name in ("asr", "translate", "tts", "voice_clone", "align"):
        py_exe = resolve_ai_python() or sys.executable
    cmd = [py_exe, str(script_path), *argv]
    env = os.environ.copy()
    env["PYTHONNOUSERSITE"] = "1"
    env.setdefault("PYTHONUTF8", "1")
    kwargs: Dict[str, Any] = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "env": env,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(cmd, **kwargs)
    out = proc.stdout.strip() or proc.stderr.strip() or "{}"
    return {
        "content": [{"type": "text", "text": out}],
        "isError": proc.returncode != 0,
    }


def handle_request(req: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    req_id = req.get("id")
    method = req.get("method", "")
    params = req.get("params") or {}

    if method == "notifications/initialized":
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": _contract.SKILL_ID, "version": _contract.SKILL_VERSION},
            },
        }
    if method == "tools/list":
        tools = [
            {
                "name": name,
                "description": spec["description"],
                "inputSchema": spec["input_schema"],
            }
            for name, spec in get_specs().items()
        ]
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": tools}}
    if method == "tools/call":
        name = params.get("name", "")
        arguments = params.get("arguments") or {}
        try:
            res = call_tool(name, arguments)
            return {"jsonrpc": "2.0", "id": req_id, "result": res}
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"status": "error", "error": {"kind": "mcp", "message": str(exc)}})}],
                    "isError": True,
                },
            }

    if req_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main() -> int:
    get_specs()
    for line in sys.stdin:
        raw = line.strip()
        if not raw:
            continue
        try:
            req = json.loads(raw)
        except json.JSONDecodeError as exc:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}}
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue

        resp = handle_request(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
