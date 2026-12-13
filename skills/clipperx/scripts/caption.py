#!/usr/bin/env python3
"""Wrap CJK/Latin subtitles, generate bilingual or karaoke ASS, and burn or soft-mux into video."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from _common.emit import STATE, add_common_flags, apply_common_flags, die, emit_result  # noqa: E402
from _common.ffmpeg import (  # noqa: E402
    escape_filter_path,
    ffmpeg_base,
    hdr_tonemap_filter,
    probe_media,
    run_cmd,
    video_encode_args,
)
from _common.io_guard import (  # noqa: E402
    assets_dir,
    atomic_replace,
    check_output_writable,
    default_output,
    read_json,
    refuse_output_is_input,
    safe_remove,
    sibling_temp,
    write_text_utf8,
)
from _common.media_ops import verify_media_output  # noqa: E402
from _common.srt_io import build_ass_subtitles, read_srt, read_words_json  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", help="Input video file")
    ap.add_argument("-o", "--output", help="Output video path (default: <name>_captioned.<ext>)")
    ap.add_argument("--srt", help="Input SRT subtitle file")
    ap.add_argument("--ass", help="Pre-styled ASS subtitle file (only valid with --mode burn)")
    ap.add_argument("--words", help="Optional words.json for word-level karaoke highlighting")
    ap.add_argument("--mode", choices=["burn", "mux"], default="burn",
                    help="burn (render pixels) or mux (lossless soft subtitle stream)")
    ap.add_argument("--animate", choices=["none", "pop"], default="none", help="Caption entrance animation")
    ap.add_argument("--style", choices=["default", "box", "minimal"], default="default",
                    help="Subtitle visual style preset (use 'box' for semi-transparent backdrop over existing text)")
    ap.add_argument("--karaoke", action="store_true", help="Enable word-by-word karaoke highlight (with --words)")
    ap.add_argument("--font", help="Override subtitle font name (default Microsoft YaHei)")
    ap.add_argument("--size", type=int, help="Override primary font size")
    ap.add_argument("--position", choices=["bottom", "top", "middle"], default="bottom",
                    help="Subtitle placement (default bottom; use top to avoid lower-thirds)")
    ap.add_argument("--margin-v", type=int, help="Override vertical margin")
    ap.add_argument("--no-tonemap", action="store_true", help="Disable automatic HDR->SDR Hable tonemap when burning")
    ap.add_argument("--crf", type=int, default=18, help="Quality CRF/CQ when burning (default 18)")
    ap.add_argument("--preset", default="medium", help="Encoder preset when burning (default medium)")
    add_common_flags(ap)
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    apply_common_flags(args)

    if not args.srt and not args.ass:
        die("Provide --srt or --ass", kind="input")
    if args.mode == "mux" and args.ass:
        die("--mode mux does not support --ass styling; use --srt or --mode burn", kind="input")

    out_path = args.output or default_output(args.input, "captioned")
    refuse_output_is_input(out_path, [args.input], die)
    check_output_writable(out_path, STATE.overwrite, die, dry_run=STATE.dry_run)

    meta = probe_media(args.input)
    v = meta.get("video")
    if not v:
        die("caption.py requires a video stream", kind="input")
    vw, vh = int(v["width"]), int(v["height"])

    tmp_out = sibling_temp(out_path, Path(out_path).suffix or ".mp4")
    temp_files: List[Path] = [tmp_out]

    try:
        if args.mode == "mux":
            ext = Path(out_path).suffix.lower()
            sub_codec = "srt" if ext == ".mkv" else ("webvtt" if ext == ".webm" else "mov_text")
            cmd = [
                *ffmpeg_base(),
                "-i", args.input,
                "-i", args.srt,
                "-map", "0:v", "-map", "0:a?", "-map", "1:0",
                "-c:v", "copy", "-c:a", "copy", "-c:s", sub_codec,
                str(tmp_out),
            ]
        else:
            if args.ass:
                ass_path = Path(args.ass)
            else:
                styles = read_json(assets_dir() / "styles" / "bilingual_default.json")
                is_vertical = vh > vw
                style_cfg = styles["vertical"] if is_vertical else styles["default"]
                preset_cfg = (styles.get("presets") or {}).get(args.style, {})
                ref_h = 1920.0 if is_vertical else 1080.0
                scale = max(0.55, min(2.2, vh / ref_h))

                base_font_size = int(style_cfg.get("font_size", 48))
                base_sec_size = int(style_cfg.get("secondary_font_size", 36))
                base_mv = 52 if args.position == "top" else int(style_cfg.get("margin_v", 80))
                base_mlr = int(style_cfg.get("margin_lr", 60))

                font_size = args.size or max(18, int(round(base_font_size * scale)))
                sec_size = max(14, int(round(font_size * (base_sec_size / max(1, base_font_size))))) if args.size else max(14, int(round(base_sec_size * scale)))
                margin_v = args.margin_v if args.margin_v is not None else max(16, int(round(base_mv * scale)))
                margin_lr = max(20, int(round(base_mlr * scale)))

                cues = read_srt(args.srt)
                words = read_words_json(args.words) if (args.words and args.karaoke) else None
                ass_text = build_ass_subtitles(
                    cues,
                    play_res_x=vw,
                    play_res_y=vh,
                    font_name=args.font or style_cfg.get("font_name", "Microsoft YaHei"),
                    font_size=font_size,
                    secondary_font_size=sec_size,
                    outline_color=str(preset_cfg.get("outline_color", "&H00101010")),
                    back_color=str(preset_cfg.get("back_color", "&H80000000")),
                    border_style=int(preset_cfg.get("border_style", 1)),
                    outline=preset_cfg.get("outline"),
                    shadow=preset_cfg.get("shadow"),
                    margin_v=margin_v,
                    margin_lr=margin_lr,
                    max_lines=int(style_cfg.get("max_lines", 2)),
                    position=args.position,
                    karaoke_words=words,
                    animate=args.animate,
                )
                ass_tmp = sibling_temp(out_path, ".ass")
                temp_files.append(ass_tmp)
                write_text_utf8(ass_tmp, ass_text)
                ass_path = ass_tmp

            escaped = escape_filter_path(ass_path)
            hdr_f = hdr_tonemap_filter(v, enabled=not args.no_tonemap)
            vf_chain = f"{hdr_f},format=yuv420p,ass='{escaped}'" if hdr_f else f"ass='{escaped}'"
            cmd = [
                *ffmpeg_base(),
                "-i", args.input,
                "-vf", vf_chain,
                *video_encode_args(crf=args.crf, preset=args.preset, hw=STATE.hw, width=vw, height=vh),
                "-c:a", "copy",
                str(tmp_out),
            ]

        if STATE.dry_run:
            STATE.record_command(cmd)
            return emit_result(
                f"Dry-run: would {args.mode} subtitles -> {out_path}",
                output=out_path,
                verified=None,
                data={"mode": args.mode},
            )

        run_cmd(cmd)
        atomic_replace(tmp_out, out_path)
        out_meta, ok = verify_media_output(out_path, expect_video=True)
        if not ok:
            die(f"Verification failed for captioned output '{out_path}'", kind="verify")

        return emit_result(
            f"Applied subtitles ({args.mode}) -> {out_path}",
            output=out_path,
            probe=out_meta,
            verified=True,
            data={"mode": args.mode},
        )
    finally:
        for tf in temp_files:
            if tf.exists():
                safe_remove(tf)


if __name__ == "__main__":
    raise SystemExit(main())
