"""Path safety, atomic file replacement, UTF-8 I/O, and cache helpers."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, Callable, Iterable, Optional


def skill_root() -> Path:
    """Return the root directory of the clipperx skill (contains SKILL.md)."""
    return Path(__file__).resolve().parents[2]


def assets_dir() -> Path:
    return skill_root() / "assets"


def cache_dir(*parts: str) -> Path:
    """Return a writable per-user cache directory (cross-platform)."""
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    target = base / "clipperx"
    for p in parts:
        target = target / p
    target.mkdir(parents=True, exist_ok=True)
    return target


def read_text_utf8(path: str | Path) -> str:
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def write_text_utf8(path: str | Path, content: str) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)
    return p


def read_json(path: str | Path) -> Any:
    return json.loads(read_text_utf8(path))


def write_json(path: str | Path, data: Any, *, indent: int = 2) -> Path:
    return write_text_utf8(path, json.dumps(data, ensure_ascii=False, indent=indent) + "\n")


def canonical_path(path: str | Path) -> Path:
    try:
        return Path(path).expanduser().resolve()
    except OSError:
        return Path(os.path.abspath(str(path)))


def same_file(a: str | Path, b: str | Path) -> bool:
    pa = canonical_path(a)
    pb = canonical_path(b)
    if os.name == "nt":
        return str(pa).lower() == str(pb).lower()
    return pa == pb


def refuse_output_is_input(
    output: str | Path,
    inputs: Iterable[str | Path],
    die_fn: Callable[..., Any],
) -> None:
    """Refuse when destination matches any declared input path."""
    for inp in inputs:
        if inp and same_file(output, inp):
            die_fn(
                f"Output path matches input '{inp}'. Refusing to overwrite source file.",
                kind="input",
                hint="Specify a different -o/--output path.",
            )


def check_output_writable(
    output: str | Path,
    overwrite: bool,
    die_fn: Callable[..., Any],
    *,
    dry_run: bool = False,
) -> None:
    p = Path(output)
    if p.exists() and not overwrite and not dry_run:
        die_fn(
            f"Output already exists: {output}",
            kind="exists",
            hint="Pass --overwrite to replace it, or choose a different -o path.",
        )


def sibling_temp(target: str | Path, suffix: Optional[str] = None) -> Path:
    """Create a unique temporary file path in the target's directory for atomic replace."""
    p = Path(target)
    p.parent.mkdir(parents=True, exist_ok=True)
    ext = suffix if suffix is not None else p.suffix
    fd, tmp_name = tempfile.mkstemp(prefix=".clipperx_tmp_", suffix=ext, dir=str(p.parent))
    os.close(fd)
    return Path(tmp_name)


def atomic_replace(tmp_path: str | Path, dest_path: str | Path) -> None:
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    os.replace(str(tmp_path), str(dest))


def safe_remove(path: str | Path) -> None:
    try:
        p = Path(path)
        if p.is_file() or p.is_symlink():
            p.unlink(missing_ok=True)
        elif p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
    except OSError:
        pass


def default_output(input_path: str | Path, tag: str, ext: Optional[str] = None) -> str:
    p = Path(input_path)
    out_ext = ext if ext is not None else p.suffix
    if out_ext and not out_ext.startswith("."):
        out_ext = "." + out_ext
    return str(p.with_name(f"{p.stem}_{tag}{out_ext}"))
