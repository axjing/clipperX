# Scripts & Execution Contract Reference

The authoritative machine-readable schema for every script is generated live by:

```bash
python scripts/_contract.py --json
```

Environment capability diagnostics:

```bash
python scripts/_contract.py doctor --json
```

## Shared Output Envelope (`--json`)

Every script prints a structured JSON object on stdout when `--json` is passed:
- `status`: `"ok"`, `"dry_run"`, or `"error"`
- `summary`: Human-readable single-line summary with measured numbers
- `output`: Output file or manifest path (when applicable)
- `verified`: Boolean verification status (`true`/`false`/`null` on dry-run)
- `commands`: Executed or planned `ffmpeg` commands
- `warnings` / `notes`: Non-fatal advisories (e.g., VFR fallback, overflow dub cues)
- `probe`: `ffprobe` metadata of the written artifact
- `error`: Present only when `status == "error"` (`kind`, `message`, `hint`)

## MCP Server

Start the zero-dependency stdio MCP server:

```bash
python mcp/server.py
```

All scripts under `scripts/` (except `_`-prefixed internals) are exposed automatically via `tools/list` and `tools/call`.
