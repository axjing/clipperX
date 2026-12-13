#!/usr/bin/env python3
"""Transcribe speech with optional Silero-VAD into SRT, words.json, and Markdown checklist."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from _ai.asr_engine import run_asr  # noqa: E402
from _common.dialects import resolve_dialect  # noqa: E402
from _common.emit import STATE, add_common_flags, apply_common_flags, die, emit_result  # noqa: E402
from _common.io_guard import check_output_writable, write_json  # noqa: E402
from _common.runtime import apply_runtime_env, maybe_reexec_for_modules  # noqa: E402
from _common.srt_io import SubtitleCue, write_markdown_checklist, write_srt  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", help="Input video or audio file")
    ap.add_argument("-o", "--output", help="Output SRT path (default: <input>.srt)")
    ap.add_argument("--engine", choices=["auto", "faster-whisper", "openai-whisper", "funasr"], default="auto",
                    help="Local ASR engine (default auto; prefers faster-whisper or funasr for dialects if installed)")
    ap.add_argument("--model", default="base", help="Whisper or FunASR model name (default base, e.g. small, medium, large-v3, turbo)")
    ap.add_argument("--language", help="Spoken language code (e.g. zh, en, ja, yue); omit for auto-detect")
    ap.add_argument("--dialect", help="Chinese dialect or regional variety (e.g. yue, sichuan, wuu, dongbei, 粤语, 四川话)")
    ap.add_argument("--device", choices=["auto", "cpu", "cuda"], default="auto", help="Inference device")
    ap.add_argument("--vad", action="store_true", help="Enable Silero-VAD / VAD filtering before transcription")
    ap.add_argument("--fast", action="store_true", help="Fast decoding mode (beam_size=1, disables cross-window conditioning)")
    ap.add_argument("--beam-size", type=int, help="Explicit beam search width (default 5, or 1 with --fast)")
    ap.add_argument("--prompt", help="Initial prompt passed to Whisper")
    ap.add_argument("--words", action="store_true", help="Also emit <output>.words.json with word-level timestamps")
    ap.add_argument("--md", action="store_true", help="Also emit <output>.md checklist for manual cut selection")
    ap.add_argument("--no-t2s", action="store_true", help="Disable Traditional-to-Simplified Chinese normalization")
    add_common_flags(ap, include_hw=False)
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    apply_common_flags(args)

    inp = Path(args.input)
    if not inp.exists():
        die(f"Input media not found: {args.input}", kind="input")

    out_srt = Path(args.output) if args.output else inp.with_suffix(".srt")
    check_output_writable(out_srt, STATE.overwrite, die, dry_run=STATE.dry_run)

    words_path = out_srt.with_suffix(".words.json") if args.words else None
    md_path = out_srt.with_suffix(".md") if args.md else None

    dialect_spec = resolve_dialect(args.dialect) if args.dialect else None
    if args.dialect and not dialect_spec:
        STATE.warn(f"Unknown dialect '{args.dialect}'; treating it as a custom prompt hint.")

    eff_lang = args.language
    eff_prompt = args.prompt
    eff_t2s = not args.no_t2s
    if dialect_spec:
        if not eff_lang:
            eff_lang = dialect_spec.get("whisper_lang") or "zh"
        d_prompt = dialect_spec.get("whisper_prompt") or ""
        if d_prompt:
            eff_prompt = f"{d_prompt} {eff_prompt}".strip() if eff_prompt else d_prompt
        if dialect_spec.get("preserve_traditional"):
            eff_t2s = False

    if STATE.dry_run:
        return emit_result(
            f"Dry-run: would transcribe {args.input} ({args.engine}/{args.model}) -> {out_srt}",
            output=str(out_srt),
            verified=None,
            data={
                "engine": args.engine,
                "model": args.model,
                "language": eff_lang,
                "dialect": dialect_spec["code"] if dialect_spec else args.dialect,
                "words_json": str(words_path) if words_path else None,
            },
        )

    needed = ("funasr",) if args.engine == "funasr" else ("faster_whisper", "whisper", "funasr")
    reexec_rc = maybe_reexec_for_modules(__file__, needed, argv)
    if reexec_rc is not None:
        return reexec_rc
    apply_runtime_env()

    res = run_asr(
        str(inp),
        engine=args.engine,
        model_name=args.model,
        language=eff_lang,
        dialect=dialect_spec["code"] if dialect_spec else args.dialect,
        device=args.device,
        use_vad=args.vad,
        prompt=eff_prompt,
        word_timestamps=bool(args.words),
        t2s=eff_t2s,
        fast=bool(args.fast),
        beam_size=args.beam_size,
    )

    cues = [
        SubtitleCue(index=i + 1, start=seg["start"], end=seg["end"], text=seg["text"])
        for i, seg in enumerate(res["segments"])
    ]
    write_srt(out_srt, cues)

    if words_path:
        write_json(words_path, {"language": res["language"], "words": res["words"]})
    if md_path:
        write_markdown_checklist(md_path, cues, srt_name=out_srt.name, media_name=inp.name)

    return emit_result(
        f"Transcribed {len(cues)} cue(s) ({res['engine']}/{res['model']}, lang={res['language']}) -> {out_srt}",
        output=str(out_srt),
        verified=True,
        data={
            "engine": res["engine"],
            "model": res["model"],
            "language": res["language"],
            "cue_count": len(cues),
            "word_count": len(res["words"]),
            "words_json": str(words_path) if words_path else None,
            "md": str(md_path) if md_path else None,
        },
    )


if __name__ == "__main__":
    raise SystemExit(main())
