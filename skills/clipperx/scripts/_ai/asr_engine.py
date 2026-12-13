"""Lazy-loaded ASR engines with optional Silero-VAD and OpenCC normalization."""
from __future__ import annotations

import gc
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from _common.emit import STATE, die


def _cleanup_torch() -> None:
    gc.collect()
    try:
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass


def _load_audio_16k(media_path: str) -> Any:
    import shutil
    import subprocess
    import numpy as np

    ffmpeg_exe = shutil.which("ffmpeg")
    if not ffmpeg_exe:
        die("ffmpeg binary required to decode audio for ASR", kind="missing_tool")

    cmd = [
        ffmpeg_exe, "-nostdin", "-threads", "0", "-i", media_path,
        "-f", "s16le", "-ac", "1", "-acodec", "pcm_s16le", "-ar", "16000", "-",
    ]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode != 0:
        die(f"Failed to decode audio from {media_path}: {proc.stderr.decode('utf-8', 'replace')}", kind="ffmpeg")
    return np.frombuffer(proc.stdout, np.int16).flatten().astype(np.float32) / 32768.0


def _merge_speech_spans(
    raw: List[Dict[str, Any]],
    total_samples: int,
    sr: int = 16000,
    *,
    merge_gap_s: float = 1.2,
    max_chunk_s: float = 28.0,
) -> List[Tuple[int, int]]:
    """Filter tiny bursts, pad edges, and aggregate speech into <=28s Whisper-friendly windows."""
    if not raw:
        return [(0, total_samples)]

    filtered = [(int(s["start"]), int(s["end"])) for s in raw if (s["end"] - s["start"]) > sr * 0.6]
    if not filtered:
        return [(0, total_samples)]

    padded: List[Tuple[int, int]] = []
    for i, (s, e) in enumerate(filtered):
        ns = max(int(s - 0.2 * sr), padded[-1][1] if i > 0 else 0)
        ne = min(int(e + 0.1 * sr), filtered[i + 1][0] if i + 1 < len(filtered) else total_samples)
        padded.append((ns, max(ns + 1, ne)))

    gap_samples = int(merge_gap_s * sr)
    max_samples = int(max_chunk_s * sr)
    merged: List[Tuple[int, int]] = [padded[0]]
    for s, e in padded[1:]:
        prev_s, prev_e = merged[-1]
        if (s - prev_e) <= gap_samples and (e - prev_s) <= max_samples:
            merged[-1] = (prev_s, max(prev_e, e))
        else:
            merged.append((s, e))
    return merged


def _detect_vad_segments(audio: Any, sr: int = 16000) -> List[Tuple[int, int]]:
    import contextlib
    import sys
    import torch

    with contextlib.redirect_stdout(sys.stderr):
        torch.hub._validate_not_a_forked_repo = lambda a, b, c: True
        try:
            vad_model, funcs = torch.hub.load(
                repo_or_dir="snakers4/silero-vad",
                model="silero_vad",
                trust_repo=True,
                skip_validation=True,
            )
        except TypeError:
            vad_model, funcs = torch.hub.load(
                repo_or_dir="snakers4/silero-vad",
                model="silero_vad",
                trust_repo=True,
            )
        get_speech_timestamps = funcs[0]
        raw = get_speech_timestamps(audio, vad_model, sampling_rate=sr)
    del vad_model
    _cleanup_torch()
    return _merge_speech_spans(raw, len(audio), sr)


def run_asr(
    media_path: str,
    *,
    engine: str = "auto",
    model_name: str = "base",
    language: Optional[str] = None,
    dialect: Optional[str] = None,
    device: str = "auto",
    use_vad: bool = False,
    prompt: Optional[str] = None,
    word_timestamps: bool = True,
    t2s: bool = True,
    fast: bool = False,
    beam_size: Optional[int] = None,
) -> Dict[str, Any]:
    """Run local ASR and return {'segments': [...], 'words': [...], 'engine': ..., 'language': ...}."""
    chosen = engine
    if chosen == "auto":
        import importlib.util
        has_fw = importlib.util.find_spec("faster_whisper") is not None
        has_ow = importlib.util.find_spec("whisper") is not None
        has_fa = importlib.util.find_spec("funasr") is not None
        if dialect and dialect not in ("mandarin", "zh") and has_fa:
            chosen = "funasr"
        elif has_fw:
            chosen = "faster-whisper"
        elif has_ow:
            chosen = "openai-whisper"
        elif has_fa:
            chosen = "funasr"
        else:
            die(
                "No local ASR engine installed (tried faster-whisper, openai-whisper, funasr).",
                kind="missing_tool",
                hint="Install faster-whisper or openai-whisper (or funasr for dialects) into your Python environment.",
            )

    resolved_device = device
    if resolved_device == "auto":
        try:
            import torch
            resolved_device = "cuda" if torch.cuda.is_available() else "cpu"
        except ImportError:
            resolved_device = "cpu"

    cc = None
    if t2s:
        try:
            import opencc
            cc = opencc.OpenCC("t2s")
        except ImportError:
            cc = None

    def norm_text(txt: str) -> str:
        t = txt.strip()
        return cc.convert(t) if cc and t else t

    eff_beam = beam_size if beam_size is not None else (1 if fast else 5)
    segments_out: List[Dict[str, Any]] = []
    words_out: List[Dict[str, Any]] = []
    detected_lang = language or "auto"

    if chosen == "faster-whisper":
        from faster_whisper import WhisperModel

        compute_type = "float16" if resolved_device == "cuda" else "int8"
        fw_model = WhisperModel(model_name, device=resolved_device, compute_type=compute_type)
        try:
            seg_iter, info = fw_model.transcribe(
                media_path,
                language=language,
                initial_prompt=prompt,
                vad_filter=use_vad,
                vad_parameters={"min_silence_duration_ms": 900} if use_vad else None,
                word_timestamps=word_timestamps,
                beam_size=eff_beam,
                condition_on_previous_text=not fast,
            )
            detected_lang = getattr(info, "language", None) or detected_lang
            for s in seg_iter:
                segments_out.append({
                    "start": round(float(s.start), 3),
                    "end": round(float(s.end), 3),
                    "text": norm_text(s.text),
                })
                if word_timestamps and getattr(s, "words", None):
                    for w in s.words:
                        words_out.append({
                            "word": norm_text(w.word),
                            "start": round(float(w.start), 3),
                            "end": round(float(w.end), 3),
                        })
        finally:
            del fw_model
            _cleanup_torch()
        return {
            "engine": "faster-whisper",
            "model": model_name,
            "device": resolved_device,
            "language": detected_lang,
            "segments": segments_out,
            "words": words_out,
        }

    if chosen == "openai-whisper":
        import contextlib
        import sys
        import whisper

        audio = _load_audio_16k(media_path)
        sr = 16000
        vad_spans = _detect_vad_segments(audio, sr) if use_vad else [(0, len(audio))]
        with contextlib.redirect_stdout(sys.stderr):
            model = whisper.load_model(model_name, device=resolved_device)
        try:
            for s_idx, e_idx in vad_spans:
                offset_s = s_idx / sr
                with contextlib.redirect_stdout(sys.stderr):
                    res = model.transcribe(
                        audio[s_idx:e_idx],
                        task="transcribe",
                        language=language,
                        initial_prompt=prompt,
                        word_timestamps=word_timestamps,
                        beam_size=eff_beam,
                        condition_on_previous_text=not fast,
                        verbose=False,
                    )
                if detected_lang == "auto" and res.get("language"):
                    detected_lang = res["language"]
                for seg in res.get("segments", []):
                    st = round(offset_s + float(seg["start"]), 3)
                    ed = round(min(e_idx / sr, offset_s + float(seg["end"])), 3)
                    if ed <= st:
                        continue
                    segments_out.append({
                        "start": st,
                        "end": ed,
                        "text": norm_text(seg.get("text", "")),
                    })
                    for w in seg.get("words") or []:
                        ws = round(offset_s + float(w["start"]), 3)
                        we = round(min(e_idx / sr, offset_s + float(w["end"])), 3)
                        if we > ws:
                            words_out.append({
                                "word": norm_text(w.get("word", "")),
                                "start": ws,
                                "end": we,
                            })
        finally:
            del model
            _cleanup_torch()

        return {
            "engine": "openai-whisper",
            "model": model_name,
            "device": resolved_device,
            "language": detected_lang,
            "segments": segments_out,
            "words": words_out,
        }

    if chosen == "funasr":
        import contextlib
        import re
        import sys
        try:
            from funasr import AutoModel  # type: ignore
        except ImportError as exc:
            die(
                f"FunASR engine requested but 'funasr' is not installed ({exc}).",
                kind="missing_tool",
                hint="Install `funasr` + `modelscope` (or use --engine faster-whisper).",
            )

        from _common.dialects import resolve_dialect
        dspec = resolve_dialect(dialect)
        fa_model = "iic/SenseVoiceSmall" if model_name in ("base", "small", "medium", "sensevoice") else model_name
        fa_lang = (dspec or {}).get("funasr_lang") or ("yue" if language == "yue" else "auto")
        audio = _load_audio_16k(media_path)
        sr = 16000
        vad_spans = _detect_vad_segments(audio, sr) if use_vad else [(0, len(audio))]

        with contextlib.redirect_stdout(sys.stderr):
            model = AutoModel(model=fa_model, device=resolved_device, disable_update=True)
        try:
            for s_idx, e_idx in vad_spans:
                st = round(s_idx / sr, 3)
                ed = round(e_idx / sr, 3)
                if ed <= st:
                    continue
                with contextlib.redirect_stdout(sys.stderr):
                    res = model.generate(input=audio[s_idx:e_idx], language=fa_lang, use_itn=True)
                raw_txt = ""
                if isinstance(res, list) and res:
                    raw_txt = str(res[0].get("text") or "")
                clean_txt = re.sub(r"<\|[^>]+\|>", "", raw_txt).strip()
                if clean_txt:
                    segments_out.append({"start": st, "end": ed, "text": norm_text(clean_txt)})
        finally:
            del model
            _cleanup_torch()

        return {
            "engine": "funasr",
            "model": fa_model,
            "device": resolved_device,
            "language": dialect or detected_lang,
            "segments": segments_out,
            "words": words_out,
        }

    die(f"Unsupported ASR engine '{chosen}'", kind="input")
