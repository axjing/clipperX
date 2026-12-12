#!/usr/bin/env python3
"""Render a tiled contact sheet PNG from a video for visual inspection."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from _common.emit import STATE, add_common_flags, apply_common_flags, die, emit_result  # noqa: E402
from _common.ffmpeg import default_font_file, escape_filter_path, ffmpeg_base, probe_media, run_cmd  # noqa: E402
from _common.io_guard import atomic_replace, check_output_writable, default_output, refuse_output_is_input, safe_remove, sibling_temp  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", help="Input video file")
    ap.add_argument("-o", "--output", help="Output PNG path (default: <name>_sheet.png)")
    ap.add_argument("--tiles", default="3x2", help="Grid layout COLSxROWS (default 3x2)")
    ap.add_argument("--width", type=int, default=480, help="Width per tile in pixels (default 480)")
    add_common_flags(ap, include_hw=False)
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    apply_common_flags(args)

    out_path = args.output or default_output(args.input, "sheet", ".png")
    refuse_output_is_input(out_path, [args.input], die)
    check_output_writable(out_path, STATE.overwrite, die, dry_run=STATE.dry_run)

    try:
        cols_s, rows_s = args.tiles.lower().split("x", 1)
        cols, rows = max(1, int(cols_s)), max(1, int(rows_s))
    except ValueError:
        die(f"Invalid --tiles '{args.tiles}', expected COLSxROWS (e.g. 3x2)", kind="input")

    meta = probe_media(args.input)
    if not meta.get("video"):
        die("look.py requires a video stream", kind="input")
    dur = max(0.2, float(meta.get("duration") or 1.0))
    total_frames = cols * rows
    sample_fps = max(0.05, total_frames / dur)

    font_p = default_font_file()
    if font_p is not None:
        dt = (
            f"drawtext=fontfile='{escape_filter_path(font_p)}':"
            f"text='%{{pts\\:hms}}':x=10:y=10:fontsize=18:fontcolor=white:box=1:boxcolor=black@0.6,"
        )
    else:
        dt = ""

    vf = (
        f"fps={sample_fps:.6f},"
        f"scale={args.width}:-2,"
        f"{dt}"
        f"tile={cols}x{rows}:padding=4:color=black"
    )
    tmp_out = sibling_temp(out_path, ".png")
    cmd = [
        *ffmpeg_base(),
        "-i", args.input,
        "-vf", vf,
        "-frames:v", "1",
        str(tmp_out),
    ]

    try:
        if STATE.dry_run:
            STATE.record_command(cmd)
            safe_remove(tmp_out)
            return emit_result(f"Dry-run: would render {cols}x{rows} contact sheet -> {out_path}", output=out_path, verified=None)

        run_cmd(cmd)
        atomic_replace(tmp_out, out_path)
        if not Path(out_path).exists() or Path(out_path).stat().st_size == 0:
            die(f"Failed to write contact sheet '{out_path}'", kind="verify")
        return emit_result(
            f"Rendered {cols}x{rows} contact sheet -> {out_path}",
            output=out_path,
            verified=True,
            data={"tiles": f"{cols}x{rows}", "duration": dur},
        )
    finally:
        if tmp_out.exists():
            safe_remove(tmp_out)


if __name__ == "__main__":
    raise SystemExit(main())
