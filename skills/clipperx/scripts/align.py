#!/usr/bin/env python3
"""Align audio/video tracks via FFT cross-correlation, fit TTS dubs to timelines, or force-align script text.

Subcommands / modes:
  align.py sync REF SECOND [--replace-audio | --trim-second] [--fix-drift]
  align.py dub VIDEO --srt SUBS.srt --audio-dir DUBS/ [-o dubbed.mp4]
  align.py text AUDIO --script SCRIPT.txt [-o aligned.srt]
"""
from __future__ import annotations

import argparse
import difflib
import os
import re
import struct
import subprocess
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
    probe_media,
    require_binary,
    run_cmd,
)
from _common.io_guard import (  # noqa: E402
    atomic_replace,
    check_output_writable,
    default_output,
    read_json,
    read_text_utf8,
    refuse_output_is_input,
    safe_remove,
    sibling_temp,
    write_json,
)
from _common.media_ops import verify_media_output  # noqa: E402
from _common.runtime import apply_runtime_env, maybe_reexec_for_modules  # noqa: E402
from _common.srt_io import SubtitleCue, read_srt, read_words_json, write_srt  # noqa: E402


SR = 8000
MIN_OVERLAP_FRACTION = 0.35


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["sync", "dub", "text"], help="Alignment mode: sync, dub, or text")
    ap.add_argument("inputs", nargs="+", help="Input file(s): sync=<ref second>, dub=<video>, text=<audio>")
    ap.add_argument("-o", "--output", help="Output file path")
    # sync options
    ap.add_argument("--max-offset", type=float, default=60.0, help="Max expected offset in seconds for sync (default 60)")
    ap.add_argument("--replace-audio", action="store_true", help="Replace first input's audio with aligned second input")
    ap.add_argument("--trim-second", action="store_true", help="Write second input trimmed/padded to match reference start")
    ap.add_argument("--fix-drift", action="store_true", help="Measure and correct linear clock drift on long takes")
    # dub options
    ap.add_argument("--srt", help="Target SRT timeline for dubbing alignment")
    ap.add_argument("--audio-dir", help="Directory with 0001.wav.. or manifest.json produced by tts.py")
    ap.add_argument("--manifest", help="Path to tts.py manifest.json")
    ap.add_argument("--max-tempo", type=float, default=1.25, help="Max speech speedup ratio before flagging overflow (default 1.25)")
    ap.add_argument("--min-tempo", type=float, default=0.90, help="Min speech slowdown ratio (default 0.90)")
    ap.add_argument("--keep-bg", action="store_true", help="Mix attenuated original audio under dub track")
    ap.add_argument("--bg-volume", type=float, default=-18.0, help="Original background volume in dB when --keep-bg (default -18)")
    ap.add_argument("--bg-duck", action="store_true", help="Auto-duck original background audio under dubbing speech (with --keep-bg)")
    # text forced-align options
    ap.add_argument("--script", help="Plain text script file for text alignment")
    ap.add_argument("--words", help="Existing words.json to skip running ASR")
    ap.add_argument("--language", default="zh", help="Language for ASR forced alignment (default zh)")
    add_common_flags(ap, include_hw=False)
    return ap


def _decode_pcm_mono(path: str, sr: int = SR, start: float = 0.0, duration: Optional[float] = None) -> List[float]:
    exe = require_binary("ffmpeg")
    cmd = [exe, "-hide_banner", "-nostdin", "-v", "error"]
    if start > 0:
        cmd.extend(["-ss", f"{start:.3f}"])
    if duration is not None and duration > 0:
        cmd.extend(["-t", f"{duration:.3f}"])
    cmd.extend(["-i", path, "-vn", "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"])
    kwargs: Dict[str, Any] = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(cmd, **kwargs)
    if proc.returncode != 0:
        die(f"Failed decoding PCM for alignment from '{path}'", kind="ffmpeg")
    raw = proc.stdout or b""
    n = len(raw) // 2
    if n == 0:
        return []
    ints = struct.unpack(f"<{n}h", raw[: n * 2])
    return [x / 32768.0 for x in ints]


def _rms_envelope(samples: List[float], step: int) -> List[float]:
    env: List[float] = []
    for i in range(0, len(samples) - step + 1, step):
        blk = samples[i : i + step]
        env.append((sum(x * x for x in blk) / step) ** 0.5)
    if not env:
        return []
    mean = sum(env) / len(env)
    return [v - mean for v in env]


def _correlate_envelopes(a: List[float], b: List[float], step_s: float) -> Tuple[float, float]:
    """Return (offset_seconds, confidence). Positive offset => b starts LATER than a."""
    na, nb = len(a), len(b)
    if na < 10 or nb < 10:
        return 0.0, 0.0
    min_ov = max(5, int(min(na, nb) * MIN_OVERLAP_FRACTION))

    try:
        import numpy as np  # fast FFT path
        va = np.asarray(a, dtype=np.float64)
        vb = np.asarray(b, dtype=np.float64)
        nfft = 1 << (na + nb - 1).bit_length()
        cc = np.fft.irfft(np.fft.rfft(va, nfft) * np.conj(np.fft.rfft(vb, nfft)), nfft)
        # Positive lag k means a[t+k] aligns with b[t] => b starts later by k*step_s
        # Negative lag -k means cc[nfft - k]
        best_score = -1.0
        best_lag = 0
        va_sq = np.cumsum(np.insert(va * va, 0, 0.0))
        vb_sq = np.cumsum(np.insert(vb * vb, 0, 0.0))

        for lag in range(-(nb - min_ov), na - min_ov + 1):
            a0 = max(0, lag)
            b0 = max(0, -lag)
            ov = min(na - a0, nb - b0)
            if ov < min_ov:
                continue
            dot = float(cc[lag % nfft])
            ea = float(va_sq[a0 + ov] - va_sq[a0])
            eb = float(vb_sq[b0 + ov] - vb_sq[b0])
            denom = (ea * eb) ** 0.5
            if denom <= 1e-12:
                continue
            sim = dot / denom
            score = sim * ((ov / min(na, nb)) ** 0.5)
            if score > best_score:
                best_score = score
                best_lag = lag
        return best_lag * step_s, max(0.0, min(1.0, best_score))
    except ImportError:
        # Stdlib fallback
        best_score = -1.0
        best_lag = 0
        for lag in range(-(nb - min_ov), na - min_ov + 1):
            a0 = max(0, lag)
            b0 = max(0, -lag)
            ov = min(na - a0, nb - b0)
            if ov < min_ov:
                continue
            dot = sum(a[a0 + k] * b[b0 + k] for k in range(ov))
            ea = sum(a[a0 + k] ** 2 for k in range(ov))
            eb = sum(b[b0 + k] ** 2 for k in range(ov))
            denom = (ea * eb) ** 0.5
            if denom <= 1e-12:
                continue
            score = (dot / denom) * ((ov / min(na, nb)) ** 0.5)
            if score > best_score:
                best_score = score
                best_lag = lag
        return best_lag * step_s, max(0.0, min(1.0, best_score))


def measure_audio_offset(ref_path: str, sec_path: str, *, max_offset: float = 60.0) -> Dict[str, Any]:
    """Measure offset between ref_path and sec_path (coarse 20ms + fine 2ms)."""
    win_s = max(20.0, min(240.0, max_offset * 4.0))
    a_pcm = _decode_pcm_mono(ref_path, SR, start=0.0, duration=win_s)
    b_pcm = _decode_pcm_mono(sec_path, SR, start=0.0, duration=win_s)
    if not a_pcm or not b_pcm:
        die("One or both inputs have empty audio tracks", kind="input")

    # Coarse 20ms envelope
    step_coarse = int(SR * 0.02)
    a_env = _rms_envelope(a_pcm, step_coarse)
    b_env = _rms_envelope(b_pcm, step_coarse)
    coarse_off, conf = _correlate_envelopes(a_env, b_env, 0.02)

    # Fine 2ms refinement around coarse_off (+/- 0.06s)
    step_fine = int(SR * 0.002)
    a_f = _rms_envelope(a_pcm, step_fine)
    b_f = _rms_envelope(b_pcm, step_fine)
    center_lag = int(round(coarse_off / 0.002))
    search_rad = int(0.06 / 0.002)
    best_lag = center_lag
    best_sim = -1.0
    na, nb = len(a_f), len(b_f)
    for lag in range(center_lag - search_rad, center_lag + search_rad + 1):
        a0 = max(0, lag)
        b0 = max(0, -lag)
        ov = min(na - a0, nb - b0)
        if ov < 20:
            continue
        dot = sum(a_f[a0 + k] * b_f[b0 + k] for k in range(ov))
        ea = sum(a_f[a0 + k] ** 2 for k in range(ov))
        eb = sum(b_f[b0 + k] ** 2 for k in range(ov))
        denom = (ea * eb) ** 0.5
        if denom > 1e-12:
            sim = dot / denom
            if sim > best_sim:
                best_sim = sim
                best_lag = lag

    fine_off = round(best_lag * 0.002, 4)
    meaning = (
        "second starts together with reference"
        if abs(fine_off) < 0.001
        else f"second starts {abs(fine_off):.3f}s {'later' if fine_off > 0 else 'earlier'} than reference"
    )
    return {
        "offset_seconds": fine_off,
        "confidence": round(max(conf, best_sim if best_sim > 0 else 0.0), 4),
        "meaning": meaning,
    }


def _atempo_chain(ratio: float) -> str:
    """Build chained atempo filters for arbitrary positive speed ratio (each 0.5..2.0)."""
    r = max(0.25, min(4.0, float(ratio)))
    parts: List[str] = []
    while r > 2.0:
        parts.append("atempo=2.0")
        r /= 2.0
    while r < 0.5:
        parts.append("atempo=0.5")
        r /= 0.5
    parts.append(f"atempo={r:.6f}")
    return ",".join(parts)


def _handle_sync(args: argparse.Namespace) -> int:
    if len(args.inputs) < 2:
        die("align.py sync requires 2 inputs: <reference> <secondary>", kind="input")
    ref_p, sec_p = args.inputs[0], args.inputs[1]
    ref_meta = probe_media(ref_p)
    sec_meta = probe_media(sec_p)
    if not ref_meta.get("audio") or not sec_meta.get("audio"):
        die("Both inputs must contain audio streams for sync", kind="input")

    res = measure_audio_offset(ref_p, sec_p, max_offset=args.max_offset)
    off = res["offset_seconds"]

    drift_ratio = 1.0
    if args.fix_drift:
        min_dur = min(float(ref_meta["duration"]), float(sec_meta["duration"]))
        if min_dur >= 20.0:
            tail_start = max(0.0, min_dur - 15.0)
            a_tail = _rms_envelope(_decode_pcm_mono(ref_p, SR, start=tail_start, duration=15.0), int(SR * 0.02))
            b_tail = _rms_envelope(_decode_pcm_mono(sec_p, SR, start=max(0.0, tail_start - off), duration=15.0), int(SR * 0.02))
            tail_off, _ = _correlate_envelopes(a_tail, b_tail, 0.02)
            drift_s = tail_off
            if abs(drift_s) > 0.005:
                drift_ratio = max(0.95, min(1.05, (min_dur - drift_s) / min_dur))
        res["drift_tempo_ratio"] = round(drift_ratio, 6)

    if not args.replace_audio and not args.trim_second:
        return emit_result(
            f"Sync offset: {off:+.3f}s ({res['meaning']}, confidence={res['confidence']:.2f})",
            verified=True,
            data=res,
        )

    out_path = args.output or default_output(ref_p if args.replace_audio else sec_p, "synced")
    refuse_output_is_input(out_path, [ref_p, sec_p], die)
    check_output_writable(out_path, STATE.overwrite, die, dry_run=STATE.dry_run)

    # Shift secondary audio onto reference timeline
    af_parts: List[str] = []
    if off < 0:
        af_parts.append(f"atrim=start={abs(off):.6f},asetpts=PTS-STARTPTS")
    elif off > 0:
        ms = int(round(off * 1000))
        af_parts.append(f"adelay={ms}|{ms}")
    if abs(drift_ratio - 1.0) > 1e-5:
        af_parts.append(_atempo_chain(drift_ratio))
    af_parts.append("aresample=48000")
    af_chain = ",".join(af_parts)

    tmp_out = sibling_temp(out_path, Path(out_path).suffix or ".mp4")
    if args.replace_audio:
        cmd = [
            *ffmpeg_base(),
            "-i", ref_p, "-i", sec_p,
            "-filter_complex", f"[1:a]{af_chain}[aout]",
            "-map", "0:v?", "-map", "[aout]",
            "-c:v", "copy", *audio_encode_args(Path(out_path).suffix),
            "-shortest",
            str(tmp_out),
        ]
    else:
        cmd = [
            *ffmpeg_base(),
            "-i", sec_p,
            "-af", af_chain,
            "-c:v", "copy", *audio_encode_args(Path(out_path).suffix),
            str(tmp_out),
        ]

    try:
        if STATE.dry_run:
            STATE.record_command(cmd)
            safe_remove(tmp_out)
            return emit_result(f"Dry-run: would sync -> {out_path} (offset={off:+.3f}s)", output=out_path, data=res)

        run_cmd(cmd)
        atomic_replace(tmp_out, out_path)
        out_meta, ok = verify_media_output(out_path, expect_audio=True)
        if not ok:
            die(f"Verification failed for '{out_path}'", kind="verify")
        return emit_result(
            f"Synced audio (offset={off:+.3f}s, conf={res['confidence']:.2f}) -> {out_path}",
            output=out_path,
            probe=out_meta,
            verified=True,
            data=res,
        )
    finally:
        if tmp_out.exists():
            safe_remove(tmp_out)


def _build_dub_item_plan(
    items: List[Dict[str, Any]],
    *,
    total_dur: float,
    max_tempo: float,
    min_tempo: float,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Compute per-cue tempo & delay, borrowing inter-cue gaps before speeding up."""
    items.sort(key=lambda x: float(x["start"]))
    aligned_plan: List[Dict[str, Any]] = []
    overflow_segments: List[Dict[str, Any]] = []

    for idx, item in enumerate(items):
        start_t = float(item["start"])
        end_t = float(item["end"])
        next_start = float(items[idx + 1]["start"]) if idx + 1 < len(items) else total_dur
        hard_limit = max(end_t, next_start - 0.05)
        avail_dur = max(0.2, hard_limit - start_t)
        strict_dur = max(0.2, end_t - start_t)

        actual = float(item.get("actual_duration") or probe_media(item["wav"])["duration"])
        tempo = 1.0
        if actual > avail_dur:
            needed = actual / avail_dur
            if needed <= max_tempo:
                tempo = needed
            else:
                tempo = max_tempo
                overflow_segments.append({
                    "index": item.get("index"),
                    "start": start_t,
                    "end": end_t,
                    "actual_duration": actual,
                    "available_duration": round(avail_dur, 3),
                    "needed_tempo": round(needed, 3),
                })
        elif actual < strict_dur * min_tempo and min_tempo < 1.0:
            tempo = max(min_tempo, actual / strict_dur)

        aligned_plan.append({
            "index": item.get("index"),
            "wav": item["wav"],
            "start": start_t,
            "end": end_t,
            "tempo": round(tempo, 4),
            "actual_duration": actual,
        })
    return aligned_plan, overflow_segments


def _dub_item_filter(in_idx: int, item: Dict[str, Any], *, has_rubberband: bool, out_label: str) -> str:
    tempo = float(item["tempo"])
    delay_ms = max(0, int(round(float(item["start"]) * 1000)))
    filters: List[str] = []
    if abs(tempo - 1.0) > 0.01:
        filters.append(f"rubberband=tempo={tempo:.4f}" if has_rubberband else _atempo_chain(tempo))
    filters.extend([
        "aresample=48000",
        "aformat=sample_fmts=fltp:channel_layouts=stereo",
        f"adelay={delay_ms}|{delay_ms}",
    ])
    return f"[{in_idx}:a]{','.join(filters)}{out_label}"


def _handle_dub(args: argparse.Namespace) -> int:
    video_p = args.inputs[0]
    v_meta = probe_media(video_p)
    if not v_meta.get("video"):
        die(f"align.py dub requires a video input: {video_p}", kind="input")
    total_dur = float(v_meta.get("duration") or 0.0)

    items: List[Dict[str, Any]] = []
    if args.manifest:
        m_doc = read_json(args.manifest)
        items = list(m_doc.get("items", []))
    elif args.srt and args.audio_dir:
        cues = read_srt(args.srt)
        adir = Path(args.audio_dir)
        for cue in cues:
            wav_p = adir / f"{cue.index:04d}.wav"
            if wav_p.exists():
                wm = probe_media(wav_p)
                items.append({
                    "index": cue.index,
                    "start": cue.start,
                    "end": cue.end,
                    "actual_duration": float(wm["duration"]),
                    "wav": str(wav_p),
                    "text": cue.text,
                })
    else:
        die("align.py dub requires --manifest or (--srt and --audio-dir)", kind="input")

    if not items:
        die("No dub audio clips found to align", kind="input")

    out_path = args.output or default_output(video_p, "dubbed", ".mp4")
    refuse_output_is_input(out_path, [video_p], die)
    check_output_writable(out_path, STATE.overwrite, die, dry_run=STATE.dry_run)

    caps = detect_ffmpeg_capabilities()
    has_rubberband = "rubberband" in set(caps.get("filters", []))

    aligned_plan, overflow_segments = _build_dub_item_plan(
        items,
        total_dur=total_dur,
        max_tempo=args.max_tempo,
        min_tempo=args.min_tempo,
    )
    public_plan = [
        {k: v for k, v in p.items() if k != "wav"}
        for p in aligned_plan
    ]

    tmp_out = sibling_temp(out_path, ".mp4")
    temp_files: List[Path] = [tmp_out]
    BATCH_LIMIT = 20

    try:
        dub_sources: List[str] = []
        if len(aligned_plan) <= BATCH_LIMIT:
            cmd = [*ffmpeg_base(), "-i", video_p]
            fc: List[str] = []
            mix_labels: List[str] = []
            for idx, item in enumerate(aligned_plan):
                cmd.extend(["-i", item["wav"]])
                lbl = f"[d{idx}]"
                fc.append(_dub_item_filter(idx + 1, item, has_rubberband=has_rubberband, out_label=lbl))
                mix_labels.append(lbl)
            fc.append(f"anullsrc=r=48000:cl=stereo:d={total_dur:.4f}[base]")
            fc.append(f"[base]{''.join(mix_labels)}amix=inputs={1 + len(mix_labels)}:duration=first:normalize=0[dubbed]")
        else:
            # Hierarchical chunk mixing prevents Windows command-line overflow on long videos
            for b_start in range(0, len(aligned_plan), BATCH_LIMIT):
                chunk = aligned_plan[b_start : b_start + BATCH_LIMIT]
                batch_wav = sibling_temp(out_path, f".dubbatch{b_start}.wav")
                temp_files.append(batch_wav)
                b_cmd = [*ffmpeg_base()]
                b_fc: List[str] = []
                b_lbls: List[str] = []
                for idx, item in enumerate(chunk):
                    b_cmd.extend(["-i", item["wav"]])
                    lbl = f"[d{idx}]"
                    b_fc.append(_dub_item_filter(idx, item, has_rubberband=has_rubberband, out_label=lbl))
                    b_lbls.append(lbl)
                b_fc.append(f"anullsrc=r=48000:cl=stereo:d={total_dur:.4f}[base]")
                b_fc.append(f"[base]{''.join(b_lbls)}amix=inputs={1 + len(b_lbls)}:duration=first:normalize=0[bout]")
                b_cmd.extend(["-filter_complex", ";".join(b_fc), "-map", "[bout]", "-c:a", "pcm_s16le", str(batch_wav)])
                if STATE.dry_run:
                    STATE.record_command(b_cmd)
                else:
                    run_cmd(b_cmd)
                dub_sources.append(str(batch_wav))

            cmd = [*ffmpeg_base(), "-i", video_p]
            fc = []
            mix_labels = []
            for idx, bw in enumerate(dub_sources):
                cmd.extend(["-i", bw])
                mix_labels.append(f"[{idx + 1}:a]")
            fc.append(f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=first:normalize=0[dubbed]")

        if args.keep_bg and v_meta.get("audio"):
            fc.append(f"[0:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,volume={args.bg_volume}dB[bg]")
            if args.bg_duck:
                fc.append("[dubbed]asplit=2[dub_main][dub_sc]")
                fc.append("[bg][dub_sc]sidechaincompress=threshold=0.02:ratio=6:attack=20:release=350[bg_duck]")
                fc.append("[dub_main][bg_duck]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[aout]")
            else:
                fc.append("[dubbed][bg]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[aout]")
        else:
            fc.append("[dubbed]alimiter=limit=0.95[aout]")

        cmd.extend([
            "-filter_complex", ";".join(fc),
            "-map", "0:v", "-map", "[aout]",
            "-c:v", "copy", *audio_encode_args(".mp4"),
            "-shortest",
            str(tmp_out),
        ])

        if STATE.dry_run:
            STATE.record_command(cmd)
            return emit_result(
                f"Dry-run: would align {len(items)} dub clip(s) -> {out_path} ({len(overflow_segments)} overflow)",
                output=out_path,
                data={"aligned": public_plan, "overflow_segments": overflow_segments},
            )

        run_cmd(cmd)
        atomic_replace(tmp_out, out_path)
        out_meta, ok = verify_media_output(out_path, expect_video=True, expect_audio=True)
        if not ok:
            die(f"Verification failed for dubbed video '{out_path}'", kind="verify")

        if overflow_segments:
            STATE.warn(f"{len(overflow_segments)} dub segment(s) exceeded --max-tempo ({args.max_tempo}x)")

        return emit_result(
            f"Aligned {len(items)} dub clip(s) -> {out_path} ({len(overflow_segments)} overflow)",
            output=out_path,
            probe=out_meta,
            verified=True,
            data={"aligned": public_plan, "overflow_segments": overflow_segments},
        )
    finally:
        for tf in temp_files:
            if tf.exists():
                safe_remove(tf)


def _norm_tokens(text: str) -> List[str]:
    # Character-level for CJK, word-level for Latin
    tokens = re.findall(r"[A-Za-z0-9]+|[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]", text.lower())
    return tokens


def _handle_text(args: argparse.Namespace) -> int:
    audio_p = args.inputs[0]
    if not args.script:
        die("align.py text requires --script PATH", kind="input")

    out_srt = Path(args.output) if args.output else Path(audio_p).with_suffix(".aligned.srt")
    check_output_writable(out_srt, STATE.overwrite, die, dry_run=STATE.dry_run)

    raw_lines = [ln.strip() for ln in read_text_utf8(args.script).splitlines() if ln.strip()]
    if not raw_lines:
        die("Script file is empty", kind="input")

    if STATE.dry_run:
        return emit_result(
            f"Dry-run: would force-align {len(raw_lines)} line(s) from {args.script} -> {out_srt}",
            output=str(out_srt),
            verified=None,
        )

    if args.words:
        words = read_words_json(args.words)
    else:
        reexec_rc = maybe_reexec_for_modules(__file__, ("faster_whisper", "whisper"))
        if reexec_rc is not None:
            return reexec_rc
        apply_runtime_env()
        from _ai.asr_engine import run_asr
        asr_res = run_asr(audio_p, language=args.language, word_timestamps=True)
        words = asr_res.get("words", [])
        if not words:
            # Fallback to segment boundaries
            words = [
                {"word": seg["text"], "start": seg["start"], "end": seg["end"]}
                for seg in asr_res.get("segments", [])
            ]

    if not words:
        die("No timed words available from ASR/words.json for forced alignment", kind="input")

    # Flatten ASR words into tokens carrying (token, start, end)
    asr_toks: List[Tuple[str, float, float]] = []
    for w in words:
        toks = _norm_tokens(str(w.get("word", "")))
        ws, we = float(w["start"]), float(w["end"])
        if not toks:
            continue
        dt = (we - ws) / len(toks)
        for idx, t in enumerate(toks):
            asr_toks.append((t, ws + idx * dt, ws + (idx + 1) * dt))

    # Build script token stream + line spans
    script_toks: List[str] = []
    line_spans: List[Tuple[int, int, str]] = []
    for line in raw_lines:
        toks = _norm_tokens(line)
        s_idx = len(script_toks)
        script_toks.extend(toks if toks else [""])
        line_spans.append((s_idx, len(script_toks) - 1, line))

    asr_seq = [t[0] for t in asr_toks]
    sm = difflib.SequenceMatcher(a=script_toks, b=asr_seq, autojunk=False)
    script_to_asr: Dict[int, int] = {}
    for block in sm.get_matching_blocks():
        for k in range(block.size):
            script_to_asr[block.a + k] = block.b + k

    cues: List[SubtitleCue] = []
    last_end = 0.0
    total_dur = float(probe_media(audio_p)["duration"] or asr_toks[-1][2])
    for i, (s_idx, e_idx, line) in enumerate(line_spans):
        matched_b = [script_to_asr[idx] for idx in range(s_idx, e_idx + 1) if idx in script_to_asr]
        if matched_b:
            st = asr_toks[min(matched_b)][1]
            ed = asr_toks[max(matched_b)][2]
        else:
            st = last_end
            ed = min(total_dur, st + max(1.0, len(line) * 0.15))
        st = max(last_end, st)
        ed = max(st + 0.2, ed)
        last_end = ed
        cues.append(SubtitleCue(index=i + 1, start=round(st, 3), end=round(ed, 3), text=line))

    write_srt(out_srt, cues)
    return emit_result(
        f"Force-aligned {len(cues)} script line(s) -> {out_srt}",
        output=str(out_srt),
        verified=True,
        data={"cue_count": len(cues)},
    )


def main(argv: Optional[List[str]] = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    apply_common_flags(args)

    if args.mode == "sync":
        return _handle_sync(args)
    if args.mode == "dub":
        return _handle_dub(args)
    return _handle_text(args)


if __name__ == "__main__":
    raise SystemExit(main())
