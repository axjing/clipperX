#!/usr/bin/env python3
"""Detect scene boundaries, audio highlight peaks, and musical beats for montage planning."""
from __future__ import annotations

import argparse
import os
import re
import struct
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from _common.emit import STATE, add_common_flags, apply_common_flags, emit_result  # noqa: E402
from _common.ffmpeg import probe_media, require_binary, run_cmd  # noqa: E402
from _common.io_guard import write_json, write_text_utf8  # noqa: E402
from _common.media_ops import write_cmx3600_edl  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", help="Input video or audio file")
    ap.add_argument("--threshold", type=float, default=10.0, help="Scene change threshold for ffmpeg scdet (default 10.0)")
    ap.add_argument("--highlights", type=int, default=0, help="Return top N high-energy segments")
    ap.add_argument("--target", type=float, default=60.0, help="Target total seconds when --highlights > 0 (default 60)")
    ap.add_argument("--edl", help="Write highlight segments as START-END lines")
    ap.add_argument("--cmx-edl", help="Write highlight/scene segments as CMX 3600 EDL for NLE import")
    ap.add_argument("--beats", help="Detect audio onset/beat timestamps and write beats JSON")
    add_common_flags(ap, include_hw=False, include_overwrite=False)
    return ap


def _detect_scene_cuts(path: str, threshold: float) -> List[float]:
    exe = require_binary("ffmpeg")
    cmd = [
        exe, "-hide_banner", "-nostdin", "-i", path,
        "-vf", f"scdet=threshold={threshold}",
        "-an", "-f", "null", os.devnull,
    ]
    proc = run_cmd(cmd, record=False, check=False, timeout=300)
    cuts: List[float] = []
    for line in (proc.stderr or "").splitlines():
        m = re.search(r"lavfi\.scd\.time:\s*([\d.]+)", line)
        if m:
            cuts.append(float(m.group(1)))
    return cuts


def _decode_rms_windows(path: str, step_s: float = 0.5, sr: int = 8000) -> Tuple[List[float], List[float]]:
    """Decode mono PCM and compute RMS envelope + spectral flux peaks for beats."""
    exe = require_binary("ffmpeg")
    cmd = [
        exe, "-hide_banner", "-nostdin", "-v", "error", "-i", path,
        "-vn", "-ac", "1", "-ar", str(sr), "-f", "s16le", "-",
    ]
    proc = run_cmd(cmd, record=False, check=False, timeout=180)
    if proc.returncode != 0 or not proc.stdout:
        return [], []
    # Re-run binary mode to get raw PCM bytes cleanly
    import subprocess
    kwargs: Dict[str, Any] = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    bproc = subprocess.run(cmd, **kwargs)
    raw = bproc.stdout or b""
    n_samples = len(raw) // 2
    if n_samples == 0:
        return [], []
    samples = struct.unpack(f"<{n_samples}h", raw[: n_samples * 2])

    win = max(1, int(sr * step_s))
    rms: List[float] = []
    for i in range(0, n_samples, win):
        chunk = samples[i : i + win]
        if not chunk:
            break
        val = (sum(x * x for x in chunk) / len(chunk)) ** 0.5 / 32768.0
        rms.append(val)

    # Simple 50ms energy flux beat detector
    bwin = max(1, int(sr * 0.05))
    energies: List[float] = []
    for i in range(0, n_samples, bwin):
        chunk = samples[i : i + bwin]
        energies.append(sum(abs(x) for x in chunk) / (len(chunk) * 32768.0))
    beats: List[float] = []
    last_beat = -1.0
    avg_e = sum(energies) / max(1, len(energies))
    for idx in range(1, len(energies) - 1):
        if energies[idx] > energies[idx - 1] * 1.35 and energies[idx] >= energies[idx + 1] and energies[idx] > avg_e * 1.2:
            t = idx * 0.05
            if t - last_beat >= 0.28:
                beats.append(round(t, 3))
                last_beat = t
    return rms, beats


def main(argv: Optional[List[str]] = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    apply_common_flags(args)

    meta = probe_media(args.input)
    dur = float(meta.get("duration") or 0.0)
    cuts = _detect_scene_cuts(args.input, args.threshold) if meta.get("video") else []
    boundaries = [0.0] + [c for c in cuts if 0.5 < c < dur - 0.5] + [dur]

    rms, beats = _decode_rms_windows(args.input, step_s=0.5) if meta.get("audio") else ([], [])

    scenes: List[Dict[str, Any]] = []
    for i in range(len(boundaries) - 1):
        s, e = boundaries[i], boundaries[i + 1]
        i0, i1 = int(s / 0.5), max(int(s / 0.5) + 1, int(e / 0.5))
        score = sum(rms[i0:i1]) / max(1, len(rms[i0:i1])) if rms else 0.0
        scenes.append({"index": i, "start": round(s, 3), "end": round(e, 3), "duration": round(e - s, 3), "energy": round(score, 5)})

    picks: List[Dict[str, Any]] = []
    if args.highlights > 0 and scenes:
        ranked = sorted(scenes, key=lambda x: x["energy"], reverse=True)
        total_picked = 0.0
        for sc in ranked:
            if len(picks) >= args.highlights or total_picked >= args.target:
                break
            picks.append(sc)
            total_picked += sc["duration"]
        picks.sort(key=lambda x: x["start"])
        if args.edl and not STATE.dry_run:
            write_text_utf8(args.edl, "\n".join(f"{p['start']:.3f}-{p['end']:.3f}" for p in picks) + "\n")

    if args.cmx_edl and not STATE.dry_run:
        target_spans = [(float(x["start"]), float(x["end"])) for x in (picks or scenes)]
        fps = float((meta.get("video") or {}).get("fps") or 30.0)
        write_cmx3600_edl(args.cmx_edl, target_spans, title=Path(args.input).stem, fps=fps)

    if args.beats and not STATE.dry_run:
        write_json(args.beats, {"input": args.input, "beats": beats})

    return emit_result(
        f"Found {len(scenes)} scene(s), {len(beats)} beat(s), {len(picks)} highlight pick(s)",
        verified=True,
        data={"scenes": scenes, "highlights": picks, "beats": beats[:200], "beat_count": len(beats)},
    )


if __name__ == "__main__":
    raise SystemExit(main())
