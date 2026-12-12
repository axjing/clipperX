# AGENTS.md — Guidelines for Agents & Contributors

This file governs agents and contributors modifying **this repository** (`clipperX`).
Runtime usage of the skill itself is documented in [`skills/clipperx/SKILL.md`](skills/clipperx/SKILL.md).

## 1. Repository Boundaries & Invariants

- **`skills/clipperx/` must remain 100% self-contained.**
  Scripts inside `skills/clipperx/scripts/` and `skills/clipperx/mcp/` must NEVER import modules from outside `skills/clipperx/` (copying `skills/clipperx/` alone to `~/.agents/skills/clipperx` or `~/.claude/skills/clipperx` must always work standalone).
- **`3rdparty/` is strictly read-only and git-ignored.**
  Never edit, delete, or add files inside `3rdparty/`, and never require `3rdparty/` at runtime.
- **`data/` is local user media and git-ignored.**
  Never commit media files, `.srt`/`.ass` artifacts, cloned voice profiles (`voices/`), `runtime.json`, or credentials.
- **Legacy code reference:** Pre-refactor v1.x files are tagged at `v1.0.0` (`git show v1.0.0`). Do not reintroduce `moviepy` or legacy web/notebook clutter.

## 2. Development Environment (Windows / Conda)

- Run development and tests inside an isolated Python environment (e.g., Conda or venv with Python 3.10+, FFmpeg 6.1+, and optional CUDA PyTorch / Whisper / Qwen3-TTS).
- Do **not** create new `.venv` or conda environments inside the repository, and **never** commit personal environment names, local usernames, paths, or `runtime.json`.
- On Windows, global `%APPDATA%\Python\Python3xx\site-packages` can shadow virtual/conda packages (such as `numpy`). Core entrypoints handle this via `isolate_venv_from_usersite()` in `skills/clipperx/scripts/_common/__init__.py` and `PYTHONNOUSERSITE=1` in sub-process launchers; when running `pytest`, pass `$env:PYTHONNOUSERSITE="1"`.
- When pulling HuggingFace weights in restricted networks, users can configure `HF_ENDPOINT` (such as `https://hf-mirror.com`), and `runtime.py` keeps the `NO_PROXY` safeguard for `hf-mirror.com`.

## 3. Code & Tooling Contracts

Every public script under `skills/clipperx/scripts/` (not prefixed with `_`) must:
1. Expose `build_parser() -> argparse.ArgumentParser` and `main(argv=None) -> int` so `_contract.py` can derive JSON schemas and MCP tool definitions without side effects.
2. Call `add_common_flags(ap)` and `apply_common_flags(args)` (`--json`, `--json-brief`, `--dry-run`, `--overwrite`, `--timeout`, `--hw`).
3. Protect source files with `refuse_output_is_input()` and `check_output_writable()`, write via `sibling_temp()` + `atomic_replace()`, and verify written outputs with `probe_media()` / `verify_media_output()`.
4. Keep core FFmpeg, alignment, subtitle parsing, SPEC contract, and `mcp/server.py` free of third-party Python dependencies (**stdlib only**). Lazy-load AI libraries under `skills/clipperx/scripts/_ai/`.
5. Redirect noisy third-party `stdout` prints (`contextlib.redirect_stdout(sys.stderr)`) inside `_ai/` loaders so `--json` stdout stays parseable.
6. Escape Windows drive letters in FFmpeg filter arguments using `escape_filter_path()`, and avoid Fontconfig null crashes in `drawtext` via `default_font_file()`.
7. Register/update any new tool metadata in `TOOL_META` inside `skills/clipperx/scripts/_contract.py` and keep `skills/clipperx/SKILL.md` synchronized.

## 4. Verification Before Finishing Changes

Run all checks inside your activated Python environment (`<your-env>`) after your final edit:

```powershell
# 1. Automated test suite (without user-site shadowing)
$env:PYTHONNOUSERSITE="1"; python -m pytest -v

# 2. Skill quality & script lint gates
Remove-Item Env:PYTHONNOUSERSITE -ErrorAction SilentlyContinue
skillevaluator quality-check skills/clipperx
skillevaluator lint-scripts skills/clipperx

# 3. Sync updated skill to local agent directories (binds the active Python into local runtime.json)
python bin/install.py --all
```
