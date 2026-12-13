#!/usr/bin/env python3
"""Extract clean 3-10s reference speech and manage reusable voice cloning profiles."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from _common.dialects import resolve_dialect  # noqa: E402
from _common.emit import STATE, add_common_flags, apply_common_flags, die, emit_result  # noqa: E402
from _common.ffmpeg import detect_silences, ffmpeg_base, parse_time, probe_media, run_cmd  # noqa: E402
from _common.io_guard import cache_dir, read_json, write_json  # noqa: E402
from _common.runtime import apply_runtime_env, maybe_reexec_for_modules  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", nargs="?", help="Source video or audio file to extract clean reference speech")
    ap.add_argument("--name", help="Speaker profile name to save/inspect")
    ap.add_argument("--start", help="Optional manual start time for reference slice")
    ap.add_argument("--duration", type=float, default=6.0, help="Target reference length in seconds (3-10s recommended, default 6.0)")
    ap.add_argument("--ref-text", help="Known transcript of the reference clip (improves zero-shot cloning)")
    ap.add_argument("--asr", action="store_true", help="Auto-transcribe the extracted reference clip if --ref-text is omitted")
    ap.add_argument("--language", help="Optional spoken language hint for --asr (e.g. zh, en, yue)")
    ap.add_argument("--dialect", help="Optional Chinese dialect metadata (e.g. yue, sichuan, 粤语, 四川话)")
    ap.add_argument("--model", default="small", help="Whisper model size for --asr (default small)")
    ap.add_argument("--out-dir", help="Optional directory to store voice profile JSON + WAV")
    ap.add_argument("--list", action="store_true", help="List saved speaker profiles")
    add_common_flags(ap, include_hw=False)
    return ap


def _profiles_dir(custom_dir: Optional[str]) -> Path:
    return Path(custom_dir) if custom_dir else cache_dir("voices")


def _pick_speech_window(path: str, total_dur: float, target_dur: float) -> tuple[float, float]:
    silences = detect_silences(path, threshold_db=-35.0, min_silence=0.35)
    # Build active speech spans
    speech: List[tuple[float, float]] = []
    cur = 0.0
    for s, e in silences:
        if s > cur + 0.5:
            speech.append((cur, s))
        cur = max(cur, e)
    if total_dur > cur + 0.5:
        speech.append((cur, total_dur))

    if not speech:
        start = 0.0
        end = min(total_dur, target_dur)
        return start, end

    # Pick span closest to target_dur (or longest if shorter)
    best = max(speech, key=lambda span: min(target_dur, span[1] - span[0]))
    s0, e0 = best
    dur = min(target_dur, e0 - s0)
    return round(s0, 3), round(s0 + dur, 3)


def main(argv: Optional[List[str]] = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    apply_common_flags(args)

    pdir = _profiles_dir(args.out_dir)

    if args.list:
        profiles = []
        if pdir.exists():
            for jf in sorted(pdir.glob("*.json")):
                try:
                    profiles.append(read_json(jf))
                except Exception:
                    pass
        return emit_result(
            f"Found {len(profiles)} voice profile(s) in {pdir}",
            verified=True,
            data={"profiles": profiles, "profiles_dir": str(pdir)},
        )

    if not args.input or not args.name:
        die("Provide <input> and --name, or pass --list", kind="input")

    meta = probe_media(args.input)
    if not meta.get("audio"):
        die(f"Input '{args.input}' has no audio stream", kind="input")
    total_dur = float(meta.get("duration") or 0.0)

    if args.start is not None:
        s_t = parse_time(args.start)
        e_t = min(total_dur, s_t + max(1.0, args.duration))
    else:
        s_t, e_t = _pick_speech_window(args.input, total_dur, max(2.0, min(12.0, args.duration)))

    wav_out = pdir / f"{args.name}.wav"
    profile_out = pdir / f"{args.name}.json"

    if wav_out.exists() and not STATE.overwrite and not STATE.dry_run:
        die(f"Voice profile '{args.name}' already exists at {wav_out}", kind="exists", hint="Pass --overwrite to replace it.")

    af = "highpass=f=80,afftdn=nf=-25:tn=1,aresample=24000,aformat=channel_layouts=mono"
    cmd = [
        *ffmpeg_base(),
        "-ss", f"{s_t:.3f}", "-to", f"{e_t:.3f}",
        "-i", args.input,
        "-vn", "-af", af,
        "-c:a", "pcm_s16le",
        str(wav_out),
    ]

    if STATE.dry_run:
        STATE.record_command(cmd)
        return emit_result(
            f"Dry-run: would extract voice reference [{s_t:.2f}s-{e_t:.2f}s] -> {profile_out}",
            output=str(profile_out),
            verified=None,
        )

    pdir.mkdir(parents=True, exist_ok=True)
    run_cmd(cmd)

    d_spec = resolve_dialect(args.dialect) if args.dialect else None
    dialect_code = d_spec["code"] if d_spec else args.dialect

    ref_text = args.ref_text or ""
    if not ref_text and args.asr:
        reexec_rc = maybe_reexec_for_modules(__file__, ("faster_whisper", "whisper"))
        if reexec_rc is not None:
            return reexec_rc
        apply_runtime_env()
        from _ai.asr_engine import run_asr
        asr_lang = args.language or (d_spec.get("whisper_lang") if d_spec else None)
        asr_prompt = d_spec.get("whisper_prompt") if d_spec else None
        asr_t2s = not bool(d_spec and d_spec.get("preserve_traditional"))
        asr_res = run_asr(
            str(wav_out),
            model_name=args.model,
            language=asr_lang,
            dialect=dialect_code,
            prompt=asr_prompt,
            word_timestamps=False,
            t2s=asr_t2s,
        )
        ref_text = " ".join(seg["text"] for seg in asr_res.get("segments", [])).strip()

    ref_meta = probe_media(wav_out)
    profile: Dict[str, Any] = {
        "name": args.name,
        "ref_audio": str(wav_out),
        "ref_text": ref_text,
        "language": args.language or (d_spec.get("whisper_lang") if d_spec else "zh"),
        "dialect": dialect_code,
        "duration": ref_meta["duration"],
        "sample_rate": (ref_meta.get("audio") or {}).get("sample_rate"),
        "source": str(Path(args.input).resolve()),
        "slice": {"start": s_t, "end": e_t},
    }
    write_json(profile_out, profile)

    return emit_result(
        f"Saved voice profile '{args.name}' ({ref_meta['duration']:.2f}s) -> {profile_out}",
        output=str(profile_out),
        probe=ref_meta,
        verified=True,
        data={"profile": profile},
    )


if __name__ == "__main__":
    raise SystemExit(main())
