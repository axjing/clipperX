#!/usr/bin/env python3
"""Synthesize speech or cloned-voice dubs via pluggable autoregressive TTS adapters.

Supports single-text synthesis (--text -o out.wav) or batch SRT synthesis
(--srt subs.srt -o dub_parts/ producing numbered WAVs + manifest.json for align.py dub).
"""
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

from _ai.tts import adapters as _adapters  # noqa: E402,F401
from _ai.tts.base import TTSRequest, get_provider_class  # noqa: E402
from _ai.tts.worker_manager import (  # noqa: E402
    ensure_worker,
    stop_worker,
    worker_synthesize,
)
from _common.dialects import resolve_dialect  # noqa: E402
from _common.emit import STATE, add_common_flags, apply_common_flags, die, emit_result  # noqa: E402
from _common.ffmpeg import detect_peak_dbfs, ffmpeg_base, probe_media, run_cmd  # noqa: E402
from _common.io_guard import (  # noqa: E402
    assets_dir,
    cache_dir,
    check_output_writable,
    read_json,
    safe_remove,
    sibling_temp,
    write_json,
    write_text_utf8,
)
from _common.runtime import apply_runtime_env, maybe_reexec_for_modules, resolve_ai_python  # noqa: E402
from _common.srt_io import read_srt  # noqa: E402


SILENT_PEAK_DBFS = -50.0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-o", "--output", help="Output WAV file (for --text) or directory (for --srt)")
    ap.add_argument("--text", help="Text to synthesize")
    ap.add_argument("--srt", help="SRT file to synthesize per-cue WAV clips + manifest.json")
    ap.add_argument("--voice", help="Saved voice profile name or path to voice_profile.json")
    ap.add_argument("--ref-audio", help="Direct path to reference WAV for zero-shot voice cloning")
    ap.add_argument("--ref-text", help="Transcript of --ref-audio")
    ap.add_argument("--language", default="zh", help="Target speech language (default zh, e.g. en, yue)")
    ap.add_argument("--dialect", help="Chinese dialect style (e.g. yue, sichuan, dongbei, wuu, 粤语, 四川话)")
    ap.add_argument("--instruct", help="Natural-language style/emotion instruction (if supported by provider)")
    ap.add_argument("--speed", type=float, default=1.0, help="Speaking speed multiplier (default 1.0)")
    ap.add_argument("--provider", choices=["qwen3_tts", "indextts2", "cosyvoice", "openai_compat", "mock"],
                    default="qwen3_tts", help="Autoregressive TTS provider (default qwen3_tts)")
    ap.add_argument("--provider-mode", choices=["auto", "worker", "direct", "http"], default="auto",
                    help="Execution mode: auto (endpoint/worker/direct), worker, direct, or http")
    ap.add_argument("--endpoint", help="Explicit HTTP endpoint URL for http mode")
    ap.add_argument("--model", help="Override model ID (for qwen3_tts supports aliases '0.6b' or '1.7b')")
    ap.add_argument("--quality", choices=["fast", "high"], default="fast",
                    help="Model quality tier when --model is omitted (fast=0.6B, high=1.7B for qwen3_tts)")
    ap.add_argument("--idle-ttl", type=int, default=600, help="Auto-shutdown idle worker after N seconds (default 600)")
    ap.add_argument("--max-retries", type=int, default=2, help="Retries if generated WAV is silent (default 2)")
    ap.add_argument("--stop-worker", action="store_true", help="Stop the cached local worker for --provider and exit")
    add_common_flags(ap, include_hw=False)
    return ap


def _split_long_text(text: str, max_chars: int = 120) -> List[str]:
    clean = " ".join(text.strip().split())
    if len(clean) <= max_chars:
        return [clean] if clean else []
    sentences = re.split(r"(?<=[。！？.!?;；])\s*", clean)
    chunks: List[str] = []
    cur = ""
    for sent in sentences:
        if not sent:
            continue
        if len(cur) + len(sent) <= max_chars:
            cur = (cur + " " + sent).strip() if cur else sent
        else:
            if cur:
                chunks.append(cur)
            cur = sent
    if cur:
        chunks.append(cur)
    return chunks or [clean]


def _resolve_voice(args: argparse.Namespace) -> tuple[Optional[str], Optional[str], Optional[str]]:
    ref_audio = args.ref_audio
    ref_text = args.ref_text
    profile_dialect: Optional[str] = None
    if args.voice:
        vp = Path(args.voice)
        if not vp.exists():
            vp = cache_dir("voices") / f"{args.voice}.json"
        if not vp.exists():
            die(f"Voice profile '{args.voice}' not found", kind="input", hint="Create one with voice_clone.py or pass --ref-audio.")
        prof = read_json(vp)
        ref_audio = ref_audio or prof.get("ref_audio")
        ref_text = ref_text or prof.get("ref_text")
        profile_dialect = prof.get("dialect")
    return ref_audio, ref_text, profile_dialect


def _concat_wavs(wav_paths: List[Path], dest_wav: Path) -> None:
    if len(wav_paths) == 1:
        dest_wav.parent.mkdir(parents=True, exist_ok=True)
        Path(wav_paths[0]).replace(dest_wav)
        return
    list_file = sibling_temp(dest_wav, ".txt")
    try:
        write_text_utf8(list_file, "\n".join(f"file '{p.resolve().as_posix()}'" for p in wav_paths) + "\n")
        cmd = [*ffmpeg_base(), "-f", "concat", "-safe", "0", "-i", str(list_file), "-c:a", "pcm_s16le", str(dest_wav)]
        run_cmd(cmd)
    finally:
        safe_remove(list_file)


def _synthesize_one(
    req: TTSRequest,
    *,
    provider_name: str,
    mode: str,
    provider_cfg: Dict[str, Any],
    endpoint: Optional[str],
    idle_ttl: int,
    max_retries: int,
    direct_instance: Optional[Any],
) -> Dict[str, Any]:
    for attempt in range(max_retries + 1):
        try:
            if mode == "direct":
                assert direct_instance is not None
                res = direct_instance.synthesize(req)
                info = {
                    "wav_path": res.wav_path,
                    "duration_seconds": res.duration_seconds,
                    "sample_rate": res.sample_rate,
                    "provider": res.provider,
                    "model": res.model,
                }
            else:
                info = worker_synthesize(endpoint or "", req)
        except Exception as exc:
            die(f"TTS synthesis failed ({provider_name}/{mode}): {exc}", kind="tts")

        peak = detect_peak_dbfs(req.output_wav)
        info["peak_dbfs"] = peak
        if peak is None or peak > SILENT_PEAK_DBFS:
            return info
        STATE.warn(f"Synthesized audio '{req.output_wav}' appears silent ({peak} dBFS), retrying ({attempt + 1}/{max_retries})")

    die(f"TTS provider '{provider_name}' produced silent audio after {max_retries + 1} attempts", kind="tts")


def main(argv: Optional[List[str]] = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    apply_common_flags(args)

    if args.stop_worker:
        stopped = stop_worker(args.provider)
        return emit_result(
            f"Worker '{args.provider}' {'stopped' if stopped else 'was not running'}",
            verified=True,
        )

    if not args.text and not args.srt:
        die("Provide --text or --srt", kind="input")

    ref_audio, ref_text, profile_dialect = _resolve_voice(args)
    d_spec = resolve_dialect(args.dialect or profile_dialect or (args.language if args.language.lower() == "yue" else None))
    eff_dialect = d_spec["code"] if d_spec else (args.dialect or profile_dialect)

    cfg_doc = read_json(assets_dir() / "tts_providers.json")
    prov_cfg = dict(cfg_doc.get("providers", {}).get(args.provider, {}))
    eff_model = args.model or (prov_cfg.get("high_quality_model") if args.quality == "high" else None)
    if args.provider == "indextts2" and eff_dialect and eff_dialect != "mandarin":
        STATE.warn(f"IndexTTS-2 primarily supports Mandarin/English; consider --provider qwen3_tts or cosyvoice for '{eff_dialect}'.")

    endpoint = args.endpoint or (os.environ.get(prov_cfg.get("endpoint_env") or "") or None)
    py_env_raw = prov_cfg.get("python_env") or ""
    py_env_name = py_env_raw.strip("${}") if py_env_raw.startswith("${") else ""
    worker_python = (os.environ.get(py_env_name) if py_env_name else None) or resolve_ai_python()

    mode = args.provider_mode
    if mode == "auto":
        if args.provider in ("mock", "openai_compat") and not worker_python and not endpoint:
            mode = "direct"
        elif endpoint:
            mode = "http"
        elif worker_python or args.provider in ("qwen3_tts", "indextts2", "cosyvoice"):
            mode = "worker"
        else:
            mode = "direct"

    if STATE.dry_run:
        target = args.output or ("tts_out.wav" if args.text else "dub_parts")
        return emit_result(
            f"Dry-run: would synthesize via {args.provider} ({mode}) -> {target}",
            output=target,
            verified=None,
            data={"provider": args.provider, "mode": mode, "ref_audio": ref_audio},
        )

    apply_runtime_env()
    if mode == "direct" and args.provider in ("qwen3_tts", "indextts2", "cosyvoice"):
        mod_map = {"qwen3_tts": ("qwen_tts",), "indextts2": ("indextts",), "cosyvoice": ("cosyvoice",)}
        reexec_rc = maybe_reexec_for_modules(__file__, mod_map[args.provider], argv)
        if reexec_rc is not None:
            return reexec_rc

    direct_instance = None
    if mode == "worker":
        endpoint = ensure_worker(args.provider, python_exe=worker_python, idle_ttl=args.idle_ttl)
    elif mode == "http":
        if not endpoint:
            die(f"HTTP mode requires --endpoint or {prov_cfg.get('endpoint_env')}", kind="input")
    elif mode == "direct":
        cls = get_provider_class(args.provider)
        direct_instance = cls(prov_cfg)

    try:
        if args.text:
            out_wav = Path(args.output or "tts_out.wav")
            check_output_writable(out_wav, STATE.overwrite, die, dry_run=STATE.dry_run)
            chunks = _split_long_text(args.text)
            if len(chunks) == 1:
                req = TTSRequest(
                    text=chunks[0],
                    output_wav=str(out_wav),
                    language=args.language,
                    dialect=eff_dialect,
                    ref_audio=ref_audio,
                    ref_text=ref_text,
                    instruct=args.instruct,
                    speed=args.speed,
                    model=eff_model,
                )
                res_info = _synthesize_one(
                    req,
                    provider_name=args.provider,
                    mode=mode,
                    provider_cfg=prov_cfg,
                    endpoint=endpoint,
                    idle_ttl=args.idle_ttl,
                    max_retries=args.max_retries,
                    direct_instance=direct_instance,
                )
            else:
                part_paths: List[Path] = []
                try:
                    for idx, ch in enumerate(chunks):
                        part_p = sibling_temp(out_wav, f".part{idx}.wav")
                        part_paths.append(part_p)
                        req = TTSRequest(
                            text=ch,
                            output_wav=str(part_p),
                            language=args.language,
                            dialect=eff_dialect,
                            ref_audio=ref_audio,
                            ref_text=ref_text,
                            instruct=args.instruct,
                            speed=args.speed,
                            model=eff_model,
                        )
                        _synthesize_one(
                            req,
                            provider_name=args.provider,
                            mode=mode,
                            provider_cfg=prov_cfg,
                            endpoint=endpoint,
                            idle_ttl=args.idle_ttl,
                            max_retries=args.max_retries,
                            direct_instance=direct_instance,
                        )
                    _concat_wavs(part_paths, out_wav)
                finally:
                    for pp in part_paths:
                        safe_remove(pp)
                meta = probe_media(out_wav)
                res_info = {"wav_path": str(out_wav), "duration_seconds": meta["duration"], "provider": args.provider}

            meta = probe_media(out_wav)
            return emit_result(
                f"Synthesized {meta['duration']:.2f}s speech ({args.provider}/{mode}) -> {out_wav}",
                output=str(out_wav),
                probe=meta,
                verified=True,
                data=res_info,
            )

        # Batch SRT dubbing mode
        out_dir = Path(args.output or (Path(args.srt).stem + "_dubs"))
        out_dir.mkdir(parents=True, exist_ok=True)
        cues = read_srt(args.srt)
        manifest: List[Dict[str, Any]] = []
        for cue in cues:
            txt = " ".join(cue.text.splitlines()).strip()
            if not txt or txt == "< No Speech >":
                continue
            wav_p = out_dir / f"{cue.index:04d}.wav"
            target_dur = max(0.2, cue.end - cue.start)
            req = TTSRequest(
                text=txt,
                output_wav=str(wav_p),
                language=args.language,
                dialect=eff_dialect,
                ref_audio=ref_audio,
                ref_text=ref_text,
                instruct=args.instruct,
                speed=args.speed,
                target_duration=target_dur,
                model=eff_model,
            )
            info = _synthesize_one(
                req,
                provider_name=args.provider,
                mode=mode,
                provider_cfg=prov_cfg,
                endpoint=endpoint,
                idle_ttl=args.idle_ttl,
                max_retries=args.max_retries,
                direct_instance=direct_instance,
            )
            manifest.append({
                "index": cue.index,
                "start": cue.start,
                "end": cue.end,
                "target_duration": round(target_dur, 4),
                "actual_duration": info["duration_seconds"],
                "wav": str(wav_p),
                "text": txt,
            })

        manifest_path = out_dir / "manifest.json"
        write_json(manifest_path, {"provider": args.provider, "language": args.language, "dialect": eff_dialect, "items": manifest})
        return emit_result(
            f"Synthesized {len(manifest)} dub clip(s) -> {out_dir}",
            output=str(manifest_path),
            verified=True,
            data={"count": len(manifest), "manifest": str(manifest_path)},
        )
    finally:
        if direct_instance is not None:
            direct_instance.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
