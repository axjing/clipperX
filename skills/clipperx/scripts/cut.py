#!/usr/bin/env python3
"""Cut or keep media segments by timestamps, SRT, Markdown checklist, or words.json.

Prefers lossless stream copy (-c copy) when cutting a single contiguous span or
consistent segments without --accurate; falls back to accurate re-encode when
--accurate is passed or source is VFR.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from _common.emit import STATE, add_common_flags, apply_common_flags, die, emit_result  # noqa: E402
from _common.ffmpeg import (  # noqa: E402
    audio_encode_args,
    detect_ffmpeg_capabilities,
    ffmpeg_base,
    fmt_secs,
    hdr_tonemap_filter,
    parse_time,
    probe_media,
    run_cmd,
    video_encode_args,
)
from _common.io_guard import (  # noqa: E402
    atomic_replace,
    check_output_writable,
    default_output,
    read_text_utf8,
    refuse_output_is_input,
    safe_remove,
    sibling_temp,
    write_text_utf8,
)
from _common.media_ops import (  # noqa: E402
    atempo_chain,
    invert_ranges,
    merge_ranges,
    parse_segments_spec,
    verify_media_output,
    write_cmx3600_edl,
)
from _common.srt_io import (  # noqa: E402
    parse_markdown_selection,
    read_srt,
    read_words_json,
    remap_srt_for_ranges,
    write_srt,
)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", help="Input video or audio file")
    ap.add_argument("-o", "--output", help="Output media file (default: <name>_cut.<ext>)")
    ap.add_argument("--start", help="Start timestamp (seconds, mm:ss, hh:mm:ss)")
    ap.add_argument("--end", help="End timestamp")
    ap.add_argument("--duration", help="Duration from --start")
    ap.add_argument("--segments", help="Comma-separated keep ranges: '0:05-0:15,1:00-1:30'")
    ap.add_argument("--edl", help="Path to text file with START-END lines to keep")
    ap.add_argument("--remove", help="Comma-separated ranges to remove: '0:20-0:35'")
    ap.add_argument("--srt", help="Keep segments matching an SRT file")
    ap.add_argument("--md", help="Markdown checklist (.md) paired with --srt to select [x] items")
    ap.add_argument("--words", help="words.json file for word-index or phrase range cutting")
    ap.add_argument("--word-ranges", help="Word index ranges like '0-12,25-40' (with --words)")
    ap.add_argument("--gap-merge", type=float, default=0.5, help="Merge adjacent subtitle segments closer than N seconds (default 0.5)")
    ap.add_argument("--speed", type=float, default=1.0, help="Playback speed multiplier in [0.25, 4.0] (default 1.0)")
    ap.add_argument("--lufs", type=float, help="Optional integrated loudness normalization target (e.g. -14 or -16)")
    ap.add_argument("--srt-map", help="Existing SRT file to re-time onto cut output timeline")
    ap.add_argument("--srt-out", help="Output path for re-timed companion SRT")
    ap.add_argument("--cmx-edl", help="Optional path to export standard CMX 3600 EDL for NLE import")
    ap.add_argument("--no-tonemap", action="store_true", help="Disable automatic HDR->SDR Hable tonemap when re-encoding")
    ap.add_argument("--accurate", action="store_true", help="Force frame/sample-accurate re-encode instead of stream copy")
    ap.add_argument("--crf", type=int, default=18, help="Quality CRF/CQ when re-encoding (default 18)")
    ap.add_argument("--preset", default="medium", help="x264/x265 preset when re-encoding (default medium)")
    add_common_flags(ap)
    return ap


def _resolve_keep_ranges(args: argparse.Namespace, total_dur: float) -> List[Tuple[float, float]]:
    if args.segments:
        return merge_ranges(parse_segments_spec(args.segments, total_dur))
    if args.edl:
        lines = [ln.strip() for ln in read_text_utf8(args.edl).splitlines() if ln.strip() and not ln.strip().startswith("#")]
        return merge_ranges(parse_segments_spec(",".join(lines), total_dur))
    if args.remove:
        rem = parse_segments_spec(args.remove, total_dur)
        keep = invert_ranges(rem, total_dur)
        if not keep:
            die("Removing requested ranges leaves zero duration", kind="input")
        return keep
    if args.srt:
        cues = read_srt(args.srt)
        if args.md:
            done, selected = parse_markdown_selection(args.md)
            if not done:
                STATE.warn(f"Markdown checklist '{args.md}' is not marked done editing; proceeding with checked items.")
            if selected:
                cues = [c for c in cues if c.index in set(selected)]
        if not cues:
            die("No subtitle cues selected for cutting", kind="input")
        raw = [(c.start, c.end) for c in cues if c.end > c.start]
        return merge_ranges(raw, gap_threshold=args.gap_merge)
    if args.words and args.word_ranges:
        words = read_words_json(args.words)
        ranges: List[Tuple[float, float]] = []
        for part in args.word_ranges.split(","):
            part = part.strip()
            if not part or "-" not in part:
                continue
            a, b = part.split("-", 1)
            i0, i1 = int(a), int(b)
            if i0 < 0 or i1 >= len(words) or i1 < i0:
                die(f"Word range {part} out of bounds (0..{len(words)-1})", kind="input")
            ranges.append((float(words[i0]["start"]), float(words[i1]["end"])))
        if not ranges:
            die("No valid word ranges resolved", kind="input")
        return merge_ranges(ranges, gap_threshold=0.1)

    start = parse_time(args.start) if args.start else 0.0
    if args.end:
        end = min(total_dur, parse_time(args.end))
    elif args.duration:
        end = min(total_dur, start + parse_time(args.duration))
    else:
        die("Specify --start/--end, --segments, --edl, --remove, --srt, or --words + --word-ranges", kind="input")
    if end <= start:
        die(f"End ({end}) must be greater than start ({start})", kind="input")
    return [(start, end)]


def main(argv: Optional[List[str]] = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    apply_common_flags(args)

    if not (0.25 <= float(args.speed) <= 4.0):
        die("--speed must be within [0.25, 4.0]", kind="input")

    out_path = args.output or default_output(args.input, "cut")
    refuse_output_is_input(out_path, [args.input], die)
    check_output_writable(out_path, STATE.overwrite, die, dry_run=STATE.dry_run)
    if args.srt_out:
        src_srt_for_map = args.srt_map or args.srt
        if not src_srt_for_map:
            die("--srt-out requires --srt-map (or --srt)", kind="input")
        refuse_output_is_input(args.srt_out, [src_srt_for_map], die)
        check_output_writable(args.srt_out, STATE.overwrite, die, dry_run=STATE.dry_run)

    meta = probe_media(args.input, check_vfr=not args.accurate)
    total_dur = float(meta.get("duration") or 0.0)
    has_video = bool(meta.get("video"))
    has_audio = bool(meta.get("audio"))
    is_vfr = bool((meta.get("video") or {}).get("is_vfr"))

    ranges = _resolve_keep_ranges(args, total_dur)
    out_ext = Path(out_path).suffix.lower()
    audio_only_out = out_ext in {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus"}

    speed_changed = abs(float(args.speed) - 1.0) > 1e-4
    hdr_filter = hdr_tonemap_filter(meta.get("video"), enabled=not args.no_tonemap) if not audio_only_out else None
    accurate = bool(args.accurate or is_vfr or (audio_only_out and not has_audio) or speed_changed or args.lufs is not None or hdr_filter is not None)
    if is_vfr and not args.accurate:
        STATE.note("Source is VFR; switching to accurate re-encode for clean frame timing.")
    if hdr_filter is not None:
        STATE.note("HDR source detected; applying automatic Hable HDR->SDR tonemap.")
    if not accurate and any((e - s) < 3.0 for s, e in ranges):
        STATE.warn("Lossless copy (-c copy) on short segment(s) < 3s may land between keyframes; pass --accurate for frame-exact cuts.")

    tmp_out = sibling_temp(out_path)
    temp_artifacts: List[Path] = [tmp_out]

    try:
        if len(ranges) == 1 and not accurate and not audio_only_out:
            s, e = ranges[0]
            cmd = [
                *ffmpeg_base(),
                "-ss", f"{s:.6f}", "-to", f"{e:.6f}",
                "-i", args.input,
                "-c", "copy",
                "-avoid_negative_ts", "make_zero",
                str(tmp_out),
            ]
            mode = "copy"
            if STATE.dry_run:
                STATE.record_command(cmd)
            else:
                run_cmd(cmd)
        elif not accurate and not audio_only_out and len(ranges) > 1:
            # Multi-segment lossless concat via temp segment files
            seg_files: List[Path] = []
            list_file = sibling_temp(out_path, ".txt")
            temp_artifacts.append(list_file)
            lines: List[str] = []
            for idx, (s, e) in enumerate(ranges):
                seg_p = sibling_temp(out_path, Path(out_path).suffix)
                seg_files.append(seg_p)
                temp_artifacts.append(seg_p)
                seg_cmd = [
                    *ffmpeg_base(),
                    "-ss", f"{s:.6f}", "-to", f"{e:.6f}",
                    "-i", args.input,
                    "-c", "copy", "-avoid_negative_ts", "make_zero",
                    str(seg_p),
                ]
                if STATE.dry_run:
                    STATE.record_command(seg_cmd)
                else:
                    run_cmd(seg_cmd)
                lines.append(f"file '{seg_p.as_posix()}'")
            concat_cmd = [
                *ffmpeg_base(),
                "-f", "concat", "-safe", "0", "-i", str(list_file),
                "-c", "copy",
                str(tmp_out),
            ]
            mode = "copy"
            if STATE.dry_run:
                STATE.record_command(concat_cmd)
            else:
                write_text_utf8(list_file, "\n".join(lines) + "\n")
                run_cmd(concat_cmd)
        else:
            # Accurate filter_complex re-encode
            fc_parts: List[str] = []
            concat_inputs: List[str] = []
            include_video = has_video and not audio_only_out
            for idx, (s, e) in enumerate(ranges):
                if include_video:
                    fc_parts.append(f"[0:v]trim=start={s:.6f}:end={e:.6f},setpts=PTS-STARTPTS[v{idx}]")
                    concat_inputs.append(f"[v{idx}]")
                if has_audio:
                    seg_dur = e - s
                    declick = ""
                    if seg_dur >= 0.08:
                        fade_out_st = max(0.0, seg_dur - 0.01)
                        declick = f",afade=t=in:d=0.01,afade=t=out:st={fade_out_st:.4f}:d=0.01"
                    fc_parts.append(f"[0:a]atrim=start={s:.6f}:end={e:.6f},asetpts=PTS-STARTPTS{declick}[a{idx}]")
                    concat_inputs.append(f"[a{idx}]")

            n = len(ranges)
            v_flag = 1 if include_video else 0
            a_flag = 1 if has_audio else 0
            out_maps = ("[vcat]" if v_flag else "") + ("[acat]" if a_flag else "")
            fc_parts.append(f"{''.join(concat_inputs)}concat=n={n}:v={v_flag}:a={a_flag}{out_maps}")

            v_map = "[vcat]"
            if v_flag:
                v_post: List[str] = []
                if speed_changed:
                    v_post.append(f"setpts=PTS/{float(args.speed):.4f}")
                if hdr_filter:
                    v_post.append(hdr_filter)
                if v_post:
                    fc_parts.append(f"{v_map}{','.join(v_post)}[vout]")
                    v_map = "[vout]"

            a_map = "[acat]"
            if a_flag:
                a_post: List[str] = []
                if speed_changed:
                    caps = detect_ffmpeg_capabilities()
                    use_rb = "rubberband" in set(caps.get("filters", []))
                    a_post.append(atempo_chain(float(args.speed), use_rubberband=use_rb))
                if args.lufs is not None:
                    a_post.append(f"loudnorm=I={float(args.lufs)}:TP=-1.0:LRA=11")
                if a_post:
                    fc_parts.append(f"{a_map}{','.join(a_post)}[aout]")
                    a_map = "[aout]"

            cmd = [*ffmpeg_base(), "-i", args.input, "-filter_complex", ";".join(fc_parts)]
            if v_flag:
                vmeta = meta.get("video") or {}
                fps = vmeta.get("fps") or 30
                cmd.extend([
                    "-map", v_map,
                    *video_encode_args(
                        crf=args.crf,
                        preset=args.preset,
                        hw=STATE.hw,
                        width=int(vmeta.get("width") or 0) or None,
                        height=int(vmeta.get("height") or 0) or None,
                    ),
                    "-r", str(fps),
                ])
            if a_flag:
                cmd.extend(["-map", a_map, *audio_encode_args(out_ext or ".mp4")])
            cmd.append(str(tmp_out))
            mode = "accurate"

            if STATE.dry_run:
                STATE.record_command(cmd)
            else:
                run_cmd(cmd)

        if STATE.dry_run:
            safe_remove(tmp_out)
            est_dur = sum(e - s for s, e in ranges) / float(args.speed)
            return emit_result(
                f"Dry-run: would cut {len(ranges)} segment(s) (~{est_dur:.2f}s) -> {out_path} ({mode})",
                output=out_path,
                verified=None,
                data={"mode": mode, "speed": float(args.speed), "segments": [{"start": s, "end": e} for s, e in ranges]},
            )

        atomic_replace(tmp_out, out_path)
        out_meta, ok = verify_media_output(
            out_path,
            expect_video=(has_video and not audio_only_out),
            expect_audio=has_audio,
        )
        if not ok:
            die(f"Verification failed: output '{out_path}' is missing expected streams or empty", kind="verify")

        srt_out_written: Optional[str] = None
        if args.srt_out:
            src_srt = args.srt_map or args.srt
            remapped = remap_srt_for_ranges(read_srt(src_srt), ranges, speed=float(args.speed))
            write_srt(args.srt_out, remapped)
            srt_out_written = args.srt_out

        cmx_written: Optional[str] = None
        if args.cmx_edl:
            fps = float((meta.get("video") or {}).get("fps") or 30.0)
            write_cmx3600_edl(args.cmx_edl, ranges, title=Path(args.input).stem, fps=fps)
            cmx_written = args.cmx_edl

        return emit_result(
            f"Cut {len(ranges)} segment(s) ({mode}) -> {out_path} ({out_meta['duration']:.2f}s, {fmt_secs(out_meta['duration'])})",
            output=out_path,
            probe=out_meta,
            verified=True,
            data={
                "mode": mode,
                "speed": float(args.speed),
                "segments": [{"start": s, "end": e} for s, e in ranges],
                "srt_out": srt_out_written,
                "cmx_edl": cmx_written,
            },
        )
    finally:
        for p in temp_artifacts:
            if p.exists():
                safe_remove(p)


if __name__ == "__main__":
    raise SystemExit(main())
