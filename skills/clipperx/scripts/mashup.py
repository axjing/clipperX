#!/usr/bin/env python3
"""Mashup and join clips with normalized size/fps/audio, transitions, B-roll, and BGM ducking."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from _common.emit import STATE, add_common_flags, apply_common_flags, die, emit_result  # noqa: E402
from _common.ffmpeg import (  # noqa: E402
    audio_encode_args,
    ffmpeg_base,
    parse_time,
    probe_media,
    run_cmd,
    video_encode_args,
)
from _common.io_guard import atomic_replace, check_output_writable, default_output, refuse_output_is_input, safe_remove, sibling_temp  # noqa: E402
from _common.media_ops import build_fit_filter, target_dimensions, verify_media_output  # noqa: E402


XFADE_CHOICES = [
    "none", "fade", "dissolve", "wipeleft", "wiperight", "wipeup", "wipedown",
    "slideleft", "slideright", "fadeblack", "fadewhite", "smoothleft",
]


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("inputs", nargs="+", help="Input video clips to join/mashup in order")
    ap.add_argument("-o", "--output", help="Output video path (default: <first>_mashup.mp4)")
    ap.add_argument("--aspect", help="Target aspect ratio, e.g. 9:16, 16:9, 1:1")
    ap.add_argument("--width", type=int, help="Target width in pixels")
    ap.add_argument("--height", type=int, help="Target height in pixels")
    ap.add_argument("--fit", choices=["pad", "crop", "blur"], default="crop", help="How to fit mismatched aspect ratios (default crop)")
    ap.add_argument("--crop-anchor", choices=["center", "left", "right", "top", "bottom"], default="center",
                    help="Framing anchor when --fit crop (default center)")
    ap.add_argument("--fps", type=float, default=30.0, help="Target constant frame rate (default 30)")
    ap.add_argument("--transition", choices=XFADE_CHOICES, default="none", help="Transition between clips (default none)")
    ap.add_argument("--transition-duration", type=float, default=0.5, help="Transition duration in seconds (default 0.5)")
    ap.add_argument("--broll", help="Optional B-roll video cutaway inserted onto the joined timeline")
    ap.add_argument("--broll-at", default="0", help="Start time of B-roll cutaway on joined timeline")
    ap.add_argument("--broll-duration", type=float, default=4.0, help="Duration of B-roll cutaway in seconds (default 4.0)")
    ap.add_argument("--broll-audio", choices=["a", "b", "mix"], default="a", help="Audio under B-roll: a (main), b (broll), or mix")
    ap.add_argument("--music", help="Optional background music file mixed under main audio")
    ap.add_argument("--music-volume", type=float, default=-16.0, help="Music gain in dB (default -16)")
    ap.add_argument("--music-fade-out", type=float, default=2.0, help="Fade-out seconds at end of music (default 2.0, 0 = off)")
    ap.add_argument("--duck", action="store_true", help="Auto-duck background music under speech")
    ap.add_argument("--lufs", type=float, help="Optional integrated loudness target (e.g. -14)")
    ap.add_argument("--crf", type=int, default=18, help="Output CRF/CQ (default 18)")
    ap.add_argument("--preset", default="medium", help="Encoder preset (default medium)")
    add_common_flags(ap)
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    apply_common_flags(args)

    out_path = args.output or default_output(args.inputs[0], "mashup", ".mp4")
    all_inputs = list(args.inputs) + ([args.broll] if args.broll else []) + ([args.music] if args.music else [])
    refuse_output_is_input(out_path, all_inputs, die)
    check_output_writable(out_path, STATE.overwrite, die, dry_run=STATE.dry_run)

    metas = [probe_media(p) for p in args.inputs]
    for m in metas:
        if not m.get("video"):
            die(f"Mashup requires video stream in '{m['path']}'", kind="input")

    first_v = metas[0]["video"]
    tw, th = target_dimensions(
        int(first_v["width"]),
        int(first_v["height"]),
        aspect=args.aspect,
        width=args.width,
        height=args.height,
    )
    fps = float(args.fps)

    cmd: List[str] = [*ffmpeg_base()]
    for inp in args.inputs:
        cmd.extend(["-i", inp])

    broll_idx: Optional[int] = None
    music_idx: Optional[int] = None
    next_idx = len(args.inputs)
    if args.broll:
        broll_meta = probe_media(args.broll)
        if not broll_meta.get("video"):
            die(f"B-roll '{args.broll}' has no video stream", kind="input")
        cmd.extend(["-i", args.broll])
        broll_idx = next_idx
        next_idx += 1
    if args.music:
        music_meta = probe_media(args.music)
        if not music_meta.get("audio"):
            die(f"Music '{args.music}' has no audio stream", kind="input")
        cmd.extend(["-stream_loop", "-1", "-i", args.music])
        music_idx = next_idx
        next_idx += 1

    fc: List[str] = []
    n = len(metas)
    td = max(0.05, float(args.transition_duration))

    for i, m in enumerate(metas):
        v = m["video"]
        fit_f = build_fit_filter(int(v["width"]), int(v["height"]), tw, th, mode=args.fit, crop_anchor=args.crop_anchor)
        fc.append(f"[{i}:v]{fit_f},setpts=PTS-STARTPTS,fps={fps},format=yuv420p[v{i}]")
        dur = float(m.get("duration") or 1.0)
        if m.get("audio"):
            declick = ""
            if args.transition == "none" and n > 1 and dur >= 0.08:
                declick = f",afade=t=in:d=0.01,afade=t=out:st={max(0.0, dur - 0.01):.4f}:d=0.01"
            fc.append(f"[{i}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,asetpts=PTS-STARTPTS{declick}[a{i}]")
        else:
            fc.append(f"anullsrc=r=48000:cl=stereo:d={dur:.4f}[a{i}]")

    if n == 1:
        v_cur, a_cur = "[v0]", "[a0]"
        total_est = float(metas[0]["duration"])
    elif args.transition == "none":
        concat_pairs = "".join(f"[v{i}][a{i}]" for i in range(n))
        fc.append(f"{concat_pairs}concat=n={n}:v=1:a=1[vc][ac]")
        v_cur, a_cur = "[vc]", "[ac]"
        total_est = sum(float(m["duration"]) for m in metas)
    else:
        # Chained xfade + acrossfade
        v_cur = "[v0]"
        a_cur = "[a0]"
        offset = float(metas[0]["duration"]) - td
        total_est = float(metas[0]["duration"])
        for i in range(1, n):
            dur_i = float(metas[i]["duration"])
            eff_td = min(td, dur_i * 0.45, max(0.05, offset * 0.45))
            v_next = f"[vx{i}]"
            a_next = f"[ax{i}]"
            fc.append(f"{v_cur}[v{i}]xfade=transition={args.transition}:duration={eff_td:.4f}:offset={max(0.0, offset):.4f}{v_next}")
            fc.append(f"{a_cur}[a{i}]acrossfade=d={eff_td:.4f}{a_next}")
            v_cur, a_cur = v_next, a_next
            total_est += dur_i - eff_td
            offset = total_est - td

    # Optional B-roll cutaway
    if broll_idx is not None:
        b_start = parse_time(args.broll_at)
        b_dur = max(0.1, float(args.broll_duration))
        b_end = b_start + b_dur
        bm = probe_media(args.broll)
        bv = bm["video"]
        bfit = build_fit_filter(int(bv["width"]), int(bv["height"]), tw, th, mode=args.fit, crop_anchor=args.crop_anchor)
        fc.append(f"[{broll_idx}:v]trim=0:{b_dur:.4f},setpts=PTS-STARTPTS,{bfit},fps={fps},format=yuv420p,setpts=PTS+{b_start:.4f}/TB[brollv]")
        fc.append(f"{v_cur}[brollv]overlay=0:0:enable='between(t,{b_start:.4f},{b_end:.4f})':eof_action=pass[vbr]")
        v_cur = "[vbr]"
        if bm.get("audio") and args.broll_audio in ("b", "mix"):
            fc.append(
                f"[{broll_idx}:a]atrim=0:{b_dur:.4f},asetpts=PTS-STARTPTS,"
                f"adelay={int(b_start * 1000)}|{int(b_start * 1000)},"
                f"aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo[brolla]"
            )
            if args.broll_audio == "b":
                fc.append(f"{a_cur}volume=0:enable='between(t,{b_start:.4f},{b_end:.4f})'[amuted]")
                fc.append("[amuted][brolla]amix=inputs=2:duration=first:normalize=0[abrm]")
            else:
                fc.append(f"{a_cur}[brolla]amix=inputs=2:duration=first:normalize=0[abrm]")
            a_cur = "[abrm]"

    # Optional background music + ducking + fade-out
    if music_idx is not None:
        bgm_dur = max(0.5, total_est)
        bgm_fade = ""
        if args.music_fade_out and args.music_fade_out > 0 and bgm_dur > 0.2:
            fd = min(float(args.music_fade_out), bgm_dur * 0.45)
            bgm_fade = f",afade=t=out:st={max(0.0, bgm_dur - fd):.4f}:d={fd:.4f}"
        fc.append(
            f"[{music_idx}:a]atrim=0:{bgm_dur:.4f},aresample=48000,"
            f"aformat=sample_fmts=fltp:channel_layouts=stereo,volume={args.music_volume}dB{bgm_fade}[bgma]"
        )
        if args.duck:
            fc.append(f"{a_cur}asplit=2[vo_main][vo_sc]")
            fc.append("[bgma][vo_sc]sidechaincompress=threshold=0.02:ratio=6:attack=20:release=350[bgm_ducked]")
            fc.append("[vo_main][bgm_ducked]amix=inputs=2:duration=first:normalize=0[amix]")
        else:
            fc.append(f"{a_cur}[bgma]amix=inputs=2:duration=first:normalize=0[amix]")
        a_cur = "[amix]"

    if args.lufs is not None:
        fc.append(f"{a_cur}loudnorm=I={args.lufs}:TP=-1.0:LRA=11[aloud]")
        a_cur = "[aloud]"

    tmp_out = sibling_temp(out_path, ".mp4")
    cmd.extend([
        "-filter_complex", ";".join(fc),
        "-map", v_cur,
        "-map", a_cur,
        *video_encode_args(crf=args.crf, preset=args.preset, hw=STATE.hw),
        *audio_encode_args(".mp4"),
        "-movflags", "+faststart",
        str(tmp_out),
    ])

    try:
        if STATE.dry_run:
            STATE.record_command(cmd)
            safe_remove(tmp_out)
            return emit_result(
                f"Dry-run: would mashup {n} clip(s) -> {out_path} ({tw}x{th} @ {fps}fps, ~{total_est:.2f}s)",
                output=out_path,
                verified=None,
                data={"width": tw, "height": th, "fps": fps, "transition": args.transition},
            )

        run_cmd(cmd)
        atomic_replace(tmp_out, out_path)
        out_meta, ok = verify_media_output(out_path, expect_video=True, expect_audio=True)
        if not ok:
            die(f"Verification failed for mashup output '{out_path}'", kind="verify")

        return emit_result(
            f"Mashup {n} clip(s) -> {out_path} ({out_meta['duration']:.2f}s, {tw}x{th}, {fps}fps)",
            output=out_path,
            probe=out_meta,
            verified=True,
        )
    finally:
        if tmp_out.exists():
            safe_remove(tmp_out)


if __name__ == "__main__":
    raise SystemExit(main())
