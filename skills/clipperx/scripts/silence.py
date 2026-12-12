#!/usr/bin/env python3
"""Detect and remove silent pauses (jump-cut editing) or export keep EDL."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional, Tuple

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import cut as cut_tool  # noqa: E402
from _common.emit import STATE, add_common_flags, apply_common_flags, die, emit_result  # noqa: E402
from _common.ffmpeg import detect_silences, probe_media  # noqa: E402
from _common.io_guard import check_output_writable, default_output, refuse_output_is_input, write_text_utf8  # noqa: E402
from _common.media_ops import invert_ranges, merge_ranges  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", help="Input media file")
    ap.add_argument("-o", "--output", help="Output media file (default: <name>_nosilence.<ext>)")
    ap.add_argument("--threshold", type=float, default=-35.0, help="Silence noise floor in dB (default -35)")
    ap.add_argument("--min-silence", type=float, default=0.6, help="Minimum silence span in seconds to cut (default 0.6)")
    ap.add_argument("--margin", type=float, default=0.15, help="Keep margin in seconds around speech (default 0.15)")
    ap.add_argument("--list", action="store_true", help="Only measure and list silent/keep ranges without writing media")
    ap.add_argument("--edl", help="Write kept ranges as START-END lines to this file")
    ap.add_argument("--accurate", action="store_true", default=True, help="Frame-accurate re-encode (default True)")
    add_common_flags(ap)
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    apply_common_flags(args)

    meta = probe_media(args.input)
    if not meta.get("audio"):
        die("Input has no audio stream for silence detection", kind="input")
    dur = float(meta.get("duration") or 0.0)

    raw_silences = detect_silences(args.input, threshold_db=args.threshold, min_silence=args.min_silence)
    trimmed_silences: List[Tuple[float, float]] = []
    for s, e in raw_silences:
        ns = s + args.margin
        ne = e - args.margin
        if ne > ns + 0.05:
            trimmed_silences.append((ns, ne))

    keep = invert_ranges(trimmed_silences, dur) if trimmed_silences else [(0.0, dur)]
    keep = merge_ranges(keep, gap_threshold=0.05)

    if args.edl and not STATE.dry_run:
        write_text_utf8(args.edl, "\n".join(f"{s:.3f}-{e:.3f}" for s, e in keep) + "\n")

    if args.list or not trimmed_silences:
        if not trimmed_silences:
            STATE.note(f"No silences >= {args.min_silence}s below {args.threshold} dB found.")
        return emit_result(
            f"Detected {len(trimmed_silences)} removable silence(s); {len(keep)} kept segment(s)",
            verified=True,
            data={
                "silences": [{"start": round(s, 3), "end": round(e, 3)} for s, e in trimmed_silences],
                "keep_segments": [{"start": round(s, 3), "end": round(e, 3)} for s, e in keep],
                "edl": args.edl,
            },
        )

    out_path = args.output or default_output(args.input, "nosilence")
    refuse_output_is_input(out_path, [args.input], die)
    check_output_writable(out_path, STATE.overwrite, die, dry_run=STATE.dry_run)

    seg_spec = ",".join(f"{s:.4f}-{e:.4f}" for s, e in keep)
    cut_argv = [args.input, "-o", out_path, "--segments", seg_spec, "--accurate", "--hw", STATE.hw]
    if STATE.overwrite:
        cut_argv.append("--overwrite")
    if STATE.dry_run:
        cut_argv.append("--dry-run")
    if STATE.json_mode:
        cut_argv.append("--json")
    elif STATE.json_brief:
        cut_argv.append("--json-brief")
    return cut_tool.main(cut_argv)


if __name__ == "__main__":
    raise SystemExit(main())
