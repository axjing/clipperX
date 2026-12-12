#!/usr/bin/env python3
"""Install skills/clipperx into Claude Code, Codex, Cursor, and .agents skill directories."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional


REPO_ROOT = Path(__file__).resolve().parent.parent
SKILL_SRC = REPO_ROOT / "skills" / "clipperx"

TARGETS: Dict[str, Path] = {
    "agents": Path.home() / ".agents" / "skills" / "clipperx",
    "claude": Path.home() / ".claude" / "skills" / "clipperx",
    "cursor": Path.home() / ".cursor" / "skills" / "clipperx",
    "codex": Path.home() / ".codex" / "skills" / "clipperx",
}


def _detect_vclip_python() -> str:
    env_py = os.environ.get("CLIPPERX_PYTHON")
    if env_py and Path(env_py).is_file():
        return env_py
    conda_exe = shutil.which("conda")
    if conda_exe:
        try:
            kwargs = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "text": True, "timeout": 5}
            if os.name == "nt":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.run([conda_exe, "env", "list", "--json"], **kwargs)
            if proc.returncode == 0:
                for env_dir in json.loads(proc.stdout).get("envs", []):
                    ep = Path(env_dir)
                    if ep.name.lower() == "vclip":
                        py = ep / ("python.exe" if os.name == "nt" else "bin/python")
                        if py.is_file():
                            return str(py)
        except Exception:
            pass
    return sys.executable


def _cache_runtime_path() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    target = base / "clipperx"
    target.mkdir(parents=True, exist_ok=True)
    return target / "runtime.json"


def _copy_skill(dest: Path, runtime_cfg: Dict[str, str]) -> None:
    if dest.exists() or dest.is_symlink():
        if dest.is_symlink() or dest.is_file():
            dest.unlink()
        else:
            shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(
        SKILL_SRC,
        dest,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", "runtime.json"),
    )
    (dest / "runtime.json").write_text(
        json.dumps(runtime_cfg, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _remove_skill(dest: Path) -> bool:
    if dest.exists() or dest.is_symlink():
        if dest.is_symlink() or dest.is_file():
            dest.unlink()
        else:
            shutil.rmtree(dest)
        return True
    return False


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Install clipperx Agent Skill to coding agent directories.")
    ap.add_argument("--agents", action="store_true", help="Install to ~/.agents/skills/clipperx (Antigravity / universal)")
    ap.add_argument("--claude", action="store_true", help="Install to ~/.claude/skills/clipperx (Claude Code)")
    ap.add_argument("--codex", action="store_true", help="Install to ~/.codex/skills/clipperx (Codex)")
    ap.add_argument("--cursor", action="store_true", help="Install to ~/.cursor/skills/clipperx (Cursor)")
    ap.add_argument("--all", action="store_true", help="Install to all detected/known agent directories")
    ap.add_argument("--project", action="store_true", help="Install to ./.agents/skills/clipperx in current directory")
    ap.add_argument("--dir", help="Install inside a custom parent directory")
    ap.add_argument("--dest", help="Exact destination directory path")
    ap.add_argument("--uninstall", action="store_true", help="Uninstall from selected targets")
    ap.add_argument("--python-exe", help="Explicit Python executable (defaults to vclip conda env or current python)")
    ap.add_argument("--hf-endpoint", help="Optional HF_ENDPOINT mirror saved in runtime.json (e.g. https://hf-mirror.com)")
    ap.add_argument("--print-mcp", action="store_true", help="Print MCP server configuration JSON")
    args = ap.parse_args(argv)

    selected: List[tuple[str, Path]] = []
    if args.dest:
        selected.append(("custom", Path(args.dest)))
    elif args.dir:
        selected.append(("custom", Path(args.dir) / "clipperx"))
    elif args.project:
        selected.append(("project", Path.cwd() / ".agents" / "skills" / "clipperx"))
    else:
        flags = [("agents", args.agents), ("claude", args.claude), ("codex", args.codex), ("cursor", args.cursor)]
        explicit = [k for k, on in flags if on]
        if args.all:
            selected = list(TARGETS.items())
        elif explicit:
            selected = [(k, TARGETS[k]) for k in explicit]
        else:
            selected = [(k, p) for k, p in TARGETS.items() if p.parent.parent.exists()] or [("agents", TARGETS["agents"])]

    if args.uninstall:
        for name, dest in selected:
            removed = _remove_skill(dest)
            sys.stdout.write(f"{'Removed' if removed else 'Not installed'}: {name} ({dest})\n")
        return 0

    ai_py = args.python_exe or _detect_vclip_python()
    runtime_cfg: Dict[str, str] = {"python_exe": ai_py}
    hf_ep = args.hf_endpoint or os.environ.get("HF_ENDPOINT")
    if hf_ep:
        runtime_cfg["hf_endpoint"] = hf_ep

    _cache_runtime_path().write_text(
        json.dumps(runtime_cfg, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    for name, dest in selected:
        _copy_skill(dest, runtime_cfg)
        sys.stdout.write(f"Installed clipperx ({name}) -> {dest} (ai_python={ai_py})\n")

    if args.print_mcp or not args.dest:
        mcp_py = selected[0][1] / "mcp" / "server.py"
        mcp_cfg = {
            "mcpServers": {
                "clipperx": {
                    "command": ai_py,
                    "args": [str(mcp_py)],
                }
            }
        }
        sys.stdout.write("\nMCP configuration snippet:\n" + json.dumps(mcp_cfg, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
