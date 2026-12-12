#!/usr/bin/env python3
"""Probe media streams, duration, FPS, VFR status, colour tags, and audio layout."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from _common.emit import add_common_flags, apply_common_flags, emit_result  # noqa: E402
from _common.ffmpeg import probe_media  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", help="Input media file path")
    ap.add_argument("--vfr", action="store_true", help="Sample packet PTS deltas to detect variable frame rate")
    add_common_flags(ap, include_hw=False, include_overwrite=False)
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    apply_common_flags(args)

    info = probe_media(args.input, check_vfr=args.vfr)
    parts = [f"{Path(args.input).name}: {info['duration']:.2f}s"]
    if info.get("video"):
        v = info["video"]
        parts.append(f"{v['width']}x{v['height']} @ {v['fps']}fps ({v['codec']})")
        if v.get("is_vfr"):
            parts.append("VFR")
        if v.get("is_hdr"):
            parts.append("HDR")
    if info.get("audio"):
        a = info["audio"]
        parts.append(f"{a['codec']} {a['sample_rate']}Hz {a['channels']}ch")

    return emit_result(" | ".join(parts), probe=info, verified=True)


if __name__ == "__main__":
    raise SystemExit(main())
