"""Shared standard-library utilities for clipperx skill scripts."""
from __future__ import annotations

import os
import site
import sys


def isolate_venv_from_usersite() -> None:
    """When running inside a conda/venv, prevent Windows AppData user-site packages from shadowing env libs."""
    if sys.prefix != sys.base_prefix or os.environ.get("CONDA_PREFIX"):
        try:
            user_site = site.getusersitepackages()
            if isinstance(user_site, str):
                norm_u = os.path.normcase(os.path.abspath(user_site))
                sys.path[:] = [p for p in sys.path if os.path.normcase(os.path.abspath(p or ".")) != norm_u]
        except Exception:
            pass


def ensure_utf8_stdio() -> None:
    """Force UTF-8 stdout/stderr on Windows consoles to prevent CJK encoding errors."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


isolate_venv_from_usersite()
ensure_utf8_stdio()
