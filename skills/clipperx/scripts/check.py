#!/usr/bin/env python3
"""Verify output compliance against platform specs and optional black/frozen/silence content checks."""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from _common.emit import STATE, add_common_flags, apply_common_flags, die, emit_result  # noqa: E402
from _common.ffmpeg import detect_silences, measure_loudness, probe_media, require_binary, run_cmd  # noqa: E402
from _common.io_guard import assets_dir, read_json  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", help="Media file to verify")
    ap.add_argument("--platform", default="douyin",
                    choices=["douyin", "bilibili", "tiktok", "reels", "shorts", "youtube", "podcast", "custom"],
                    help="Target platform preset (default douyin)")
    ap.add_argument("--max-duration", type=float, help="Custom max duration override (seconds)")
    ap.add_argument("--lufs", type=float, help="Custom target LUFS override")
    ap.add_argument("--content", action="store_true", help="Run blackdetect / freezedetect / silence content checks")
    add_common_flags(ap, include_hw=False, include_overwrite=False)
    return ap


def _check_black_freeze(path: str) -> Dict[str, Any]:
    exe = require_binary("ffmpeg")
    cmd = [
        exe, "-hide_banner", "-nostdin", "-i", path,
        "-vf", "blackdetect=d=0.5:pix_th=0.10,freezedetect=n=0.003:d=2.0",
        "-an", "-f", "null", os.devnull,
    ]
    proc = run_cmd(cmd, record=False, check=False, timeout=300)
    stderr = proc.stderr or ""
    black_spans = [float(x) for x in re.findall(r"black_duration:([\d.]+)", stderr)]
    freeze_spans = [float(x) for x in re.findall(r"freeze_duration:([\d.]+)", stderr)]
    return {
        "black_seconds": round(sum(black_spans), 3),
        "black_count": len(black_spans),
        "freeze_seconds": round(sum(freeze_spans), 3),
        "freeze_count": len(freeze_spans),
    }


def main(argv: Optional[List[str]] = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    apply_common_flags(args)

    presets = read_json(assets_dir() / "platforms" / "presets.json")["platforms"]
    spec = presets.get(args.platform, {})
    meta = probe_media(args.input)
    dur = float(meta.get("duration") or 0.0)

    rows: List[Dict[str, Any]] = []
    fails = 0
    warns = 0

    def add_row(name: str, status: str, actual: Any, expected: Any, note: str = "") -> None:
        nonlocal fails, warns
        if status == "FAIL":
            fails += 1
        elif status == "WARN":
            warns += 1
        rows.append({"check": name, "status": status, "actual": actual, "expected": expected, "note": note})

    max_dur = args.max_duration or spec.get("max_duration")
    if max_dur is not None:
        add_row("duration", "PASS" if dur <= max_dur else "WARN", round(dur, 2), f"<= {max_dur}s")

    v = meta.get("video")
    if spec.get("width") and spec.get("height"):
        if not v:
            add_row("video_stream", "FAIL", "missing", f"{spec['width']}x{spec['height']}")
        else:
            ok_dim = v["width"] == spec["width"] and v["height"] == spec["height"]
            add_row("resolution", "PASS" if ok_dim else "WARN", f"{v['width']}x{v['height']}", f"{spec['width']}x{spec['height']}")
            add_row("pix_fmt", "PASS" if v.get("pix_fmt") == spec.get("pix_fmt") else "FAIL", v.get("pix_fmt"), spec.get("pix_fmt"))
            add_row("codec", "PASS" if v.get("codec") == spec.get("vcodec") else "WARN", v.get("codec"), spec.get("vcodec"))

    if meta.get("audio"):
        loud = measure_loudness(args.input)
        target_lufs = args.lufs if args.lufs is not None else spec.get("lufs")
        if loud["input_i"] is not None and target_lufs is not None:
            diff = abs(loud["input_i"] - float(target_lufs))
            add_row("loudness_lufs", "PASS" if diff <= 2.5 else "WARN", loud["input_i"], f"{target_lufs} +/- 2.5")
    else:
        add_row("audio_stream", "WARN", "missing", "audio present")

    if args.content:
        if v:
            bf = _check_black_freeze(args.input)
            add_row("black_frames", "PASS" if bf["black_seconds"] <= max(1.0, dur * 0.1) else "WARN", bf["black_seconds"], "<= 10%")
            add_row("frozen_frames", "PASS" if bf["freeze_seconds"] <= max(2.0, dur * 0.3) else "WARN", bf["freeze_seconds"], "<= 30%")
        if meta.get("audio"):
            sil = detect_silences(args.input, threshold_db=-50.0, min_silence=1.0)
            sil_s = sum(e - s for s, e in sil)
            add_row("silence_share", "PASS" if sil_s <= dur * 0.5 else "WARN", round(sil_s, 2), "<= 50%")

    verified = fails == 0
    summary = f"Check ({args.platform}): {len(rows) - fails - warns} PASS, {warns} WARN, {fails} FAIL"
    emit_result(summary, probe=meta, verified=verified, data={"platform": args.platform, "rows": rows})
    return 0 if verified else 1


if __name__ == "__main__":
    raise SystemExit(main())
