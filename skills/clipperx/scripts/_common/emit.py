"""Structured JSON/text output, shared CLI flags, and error reporting."""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
from typing import Any, Dict, List, NoReturn, Optional


class ToolError(RuntimeError):
    def __init__(self, message: str, kind: str = "error", hint: Optional[str] = None, code: int = 1) -> None:
        super().__init__(message)
        self.message = message
        self.kind = kind
        self.hint = hint
        self.code = code


class RunState:
    """Mutable per-invocation execution log."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.json_mode: bool = False
        self.json_brief: bool = False
        self.dry_run: bool = False
        self.overwrite: bool = False
        self.hw: str = "auto"
        self.timeout: int = 1800
        self.commands: List[List[str]] = []
        self.warnings: List[str] = []
        self.notes: List[str] = []

    def record_command(self, cmd: List[str]) -> None:
        self.commands.append(list(cmd))

    def warn(self, msg: str) -> None:
        if msg not in self.warnings:
            self.warnings.append(msg)

    def note(self, msg: str) -> None:
        if msg not in self.notes:
            self.notes.append(msg)


STATE = RunState()


def add_common_flags(parser: argparse.ArgumentParser, *, include_hw: bool = True, include_overwrite: bool = True) -> None:
    grp = parser.add_argument_group("common options")
    grp.add_argument("--json", action="store_true", help="Emit full structured JSON result on stdout")
    grp.add_argument("--json-brief", action="store_true", help="Emit compact JSON (status + summary)")
    grp.add_argument("--dry-run", action="store_true", help="Plan commands without writing media outputs")
    if include_overwrite:
        grp.add_argument("--overwrite", action="store_true", help="Allow overwriting an existing output file")
    grp.add_argument("--timeout", type=int, default=1800, help="Per-command wall-clock timeout in seconds (0 = none)")
    if include_hw:
        grp.add_argument("--hw", choices=["auto", "none", "nvenc", "qsv", "videotoolbox"], default="auto",
                         help="Hardware encoder preference (default: auto -> CPU libx264/libx265 unless hw chosen)")


def apply_common_flags(args: argparse.Namespace) -> None:
    STATE.reset()
    STATE.json_mode = bool(getattr(args, "json", False))
    STATE.json_brief = bool(getattr(args, "json_brief", False))
    STATE.dry_run = bool(getattr(args, "dry_run", False))
    STATE.overwrite = bool(getattr(args, "overwrite", False))
    STATE.timeout = int(getattr(args, "timeout", 1800) or 0)
    STATE.hw = str(getattr(args, "hw", "auto") or "auto")


def die(message: str, *, kind: str = "error", hint: Optional[str] = None, code: int = 1) -> NoReturn:
    payload: Dict[str, Any] = {
        "status": "error",
        "error": {
            "kind": kind,
            "message": message,
        },
        "commands": STATE.commands,
        "warnings": STATE.warnings,
    }
    if hint:
        payload["error"]["hint"] = hint
    if STATE.json_mode or STATE.json_brief:
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    else:
        sys.stderr.write(f"Error [{kind}]: {message}\n")
        if hint:
            sys.stderr.write(f"Hint: {hint}\n")
    raise SystemExit(code)


def emit_result(
    summary: str,
    *,
    output: Optional[str] = None,
    probe: Optional[Dict[str, Any]] = None,
    verified: Optional[bool] = None,
    data: Optional[Dict[str, Any]] = None,
    status: str = "ok",
) -> int:
    if STATE.dry_run and status == "ok":
        status = "dry_run"

    if STATE.json_brief:
        doc: Dict[str, Any] = {
            "status": status,
            "summary": summary,
        }
        if output is not None:
            doc["output"] = output
        if verified is not None:
            doc["verified"] = verified
        if STATE.warnings:
            doc["warnings"] = STATE.warnings
        sys.stdout.write(json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
        return 0

    if STATE.json_mode:
        doc = {
            "status": status,
            "summary": summary,
            "output": output,
            "verified": verified,
            "commands": STATE.commands,
            "warnings": STATE.warnings,
            "notes": STATE.notes,
        }
        if probe is not None:
            doc["probe"] = probe
        if data:
            doc.update(data)
        sys.stdout.write(json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
        return 0

    sys.stdout.write(summary + "\n")
    for w in STATE.warnings:
        sys.stderr.write(f"Warning: {w}\n")
    return 0


def run_subtool(module: Any, argv: List[str]) -> tuple[int, Dict[str, Any]]:
    """Invoke a sibling script module in-process without polluting parent stdout or STATE."""
    saved_json = STATE.json_mode
    saved_brief = STATE.json_brief
    saved_dry = STATE.dry_run
    saved_ov = STATE.overwrite
    saved_hw = STATE.hw
    saved_to = STATE.timeout
    saved_cmds = list(STATE.commands)
    saved_warns = list(STATE.warnings)
    saved_notes = list(STATE.notes)

    sub_argv = list(argv)
    if "--json" not in sub_argv and "--json-brief" not in sub_argv:
        sub_argv.append("--json")

    buf = io.StringIO()
    rc = 0
    try:
        with contextlib.redirect_stdout(buf):
            rc = int(module.main(sub_argv))
    except SystemExit as exc:
        rc = int(exc.code) if isinstance(exc.code, int) else 1
    finally:
        sub_cmds = list(STATE.commands)
        sub_warns = list(STATE.warnings)
        STATE.json_mode = saved_json
        STATE.json_brief = saved_brief
        STATE.dry_run = saved_dry
        STATE.overwrite = saved_ov
        STATE.hw = saved_hw
        STATE.timeout = saved_to
        STATE.commands = saved_cmds + sub_cmds
        STATE.warnings = saved_warns
        for w in sub_warns:
            STATE.warn(w)
        STATE.notes = saved_notes

    raw = buf.getvalue().strip()
    parsed: Dict[str, Any] = {}
    if raw:
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = {"raw_output": raw}
    return rc, parsed
