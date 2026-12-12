"""Cross-environment Python interpreter resolution for AI-backed scripts."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from _common.io_guard import cache_dir, read_json, same_file, skill_root


REEXEC_ENV_FLAG = "_CLIPPERX_REEXEC"


def load_runtime_config() -> Dict[str, Any]:
    """Load optional runtime.json from skill root or user cache."""
    candidates = [
        skill_root() / "runtime.json",
        cache_dir() / "runtime.json",
    ]
    for p in candidates:
        if p.is_file():
            try:
                data = read_json(p)
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
    return {}


def apply_runtime_env() -> None:
    """Apply optional environment defaults (e.g. HF_ENDPOINT) from runtime.json if unset."""
    cfg = load_runtime_config()
    hf_ep = cfg.get("hf_endpoint")
    if hf_ep and not os.environ.get("HF_ENDPOINT"):
        os.environ["HF_ENDPOINT"] = str(hf_ep)
    # Prevent overseas HTTP_PROXY from triggering hf-mirror.com GeoIP 308 redirect to huggingface.co
    cur_ep = os.environ.get("HF_ENDPOINT", "")
    if "hf-mirror.com" in cur_ep:
        no_proxy = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
        parts = [p.strip() for p in no_proxy.split(",") if p.strip()]
        for host in ("hf-mirror.com", ".hf-mirror.com"):
            if host not in parts:
                parts.append(host)
        os.environ["NO_PROXY"] = ",".join(parts)


def _find_conda_python(env_name: str) -> Optional[str]:
    if not env_name:
        return None
    conda_exe = shutil.which("conda")
    if not conda_exe:
        return None
    try:
        kwargs: Dict[str, Any] = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "text": True, "timeout": 5}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run([conda_exe, "env", "list", "--json"], **kwargs)
        if proc.returncode != 0:
            return None
        target = env_name.strip().lower()
        envs = json.loads(proc.stdout).get("envs", [])
        for env_dir in envs:
            ep = Path(env_dir)
            if ep.name.lower() == target:
                py = ep / ("python.exe" if os.name == "nt" else "bin/python")
                if py.is_file():
                    return str(py)
    except Exception:
        return None
    return None


def resolve_ai_python() -> Optional[str]:
    """Locate configured Python executable containing AI libraries."""
    env_py = os.environ.get("CLIPPERX_PYTHON")
    if env_py and Path(env_py).is_file():
        return env_py

    cfg = load_runtime_config()
    cfg_py = cfg.get("python_exe")
    if cfg_py and Path(cfg_py).is_file():
        return str(cfg_py)

    conda_env = os.environ.get("CLIPPERX_CONDA_ENV") or cfg.get("conda_env")
    if conda_env:
        return _find_conda_python(str(conda_env))
    return None


def has_any_module(modules: Iterable[str]) -> bool:
    for m in modules:
        if importlib.util.find_spec(m) is not None:
            return True
    return False


def maybe_reexec_for_modules(script_file: str | Path, required_any: Iterable[str], argv: Optional[list[str]] = None) -> Optional[int]:
    """If current Python lacks required AI modules, re-execute under configured AI Python."""
    apply_runtime_env()
    if os.environ.get(REEXEC_ENV_FLAG) == "1":
        return None
    if has_any_module(required_any):
        return None

    target_py = resolve_ai_python()
    if not target_py or same_file(target_py, sys.executable):
        return None

    env = os.environ.copy()
    env[REEXEC_ENV_FLAG] = "1"
    env["PYTHONNOUSERSITE"] = "1"
    env.setdefault("PYTHONUTF8", "1")
    cmd = [target_py, str(script_file), *(sys.argv[1:] if argv is None else argv)]
    proc = subprocess.run(cmd, env=env)
    return int(proc.returncode)
