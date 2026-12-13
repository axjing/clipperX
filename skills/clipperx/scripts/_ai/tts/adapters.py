"""Built-in pluggable adapters for autoregressive TTS and voice cloning."""
from __future__ import annotations

import json
import math
import os
import struct
import urllib.error
import urllib.request
import wave
from pathlib import Path
from typing import Any, Dict, Optional

from _ai.tts.base import BaseTTSProvider, TTSRequest, TTSResult, register_provider
from _common.dialects import resolve_dialect


def _wav_duration(path: str | Path) -> tuple[float, int]:
    with wave.open(str(path), "rb") as wf:
        frames = wf.getnframes()
        rate = wf.getframerate()
        return (frames / float(rate) if rate else 0.0), rate


class MockTTSProvider(BaseTTSProvider):
    """Zero-dependency synthetic speech-cadence tone generator for offline testing & CI."""

    name = "mock"

    def capabilities(self) -> Dict[str, Any]:
        return {
            "streaming": False,
            "zero_shot_clone": True,
            "duration_control": True,
            "emotion_instruct": True,
            "languages": ["zh", "en", "ja", "ko"],
        }

    def synthesize(self, req: TTSRequest) -> TTSResult:
        sr = 24000
        if req.target_duration and req.target_duration > 0.1:
            dur = float(req.target_duration)
        else:
            char_count = max(3, len("".join(req.text.split())))
            dur = max(0.4, min(15.0, (char_count * 0.14) / max(0.25, req.speed)))

        n_frames = int(sr * dur)
        # Distinct pitch slightly influenced by ref_audio name or instruct for deterministic tests
        base_freq = 220.0
        if req.ref_audio:
            base_freq += (sum(ord(c) for c in Path(req.ref_audio).name) % 90)
        amp = int(0.25 * 32767)

        out_p = Path(req.output_wav)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(out_p), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            buf = bytearray()
            for i in range(n_frames):
                t = i / sr
                # Gentle syllable-like amplitude envelope (3 Hz modulation + fade edges)
                env = 0.55 + 0.45 * math.sin(2 * math.pi * 3.0 * t)
                if t < 0.03:
                    env *= t / 0.03
                elif dur - t < 0.03:
                    env *= max(0.0, (dur - t) / 0.03)
                val = int(amp * env * math.sin(2 * math.pi * base_freq * t))
                buf.extend(struct.pack("<h", max(-32767, min(32767, val))))
            wf.writeframes(bytes(buf))

        actual_dur, actual_sr = _wav_duration(out_p)
        return TTSResult(
            wav_path=str(out_p),
            duration_seconds=round(actual_dur, 4),
            sample_rate=actual_sr,
            provider=self.name,
            model=req.model or "sine-synth-v1",
        )


class OpenAICompatTTSProvider(BaseTTSProvider):
    """Adapter for OpenAI /v1/audio/speech or Fish-Speech / custom local HTTP TTS endpoints."""

    name = "openai_compat"

    def capabilities(self) -> Dict[str, Any]:
        return {
            "streaming": False,
            "zero_shot_clone": True,
            "duration_control": False,
            "emotion_instruct": False,
            "languages": ["zh", "en", "ja", "ko"],
        }

    def synthesize(self, req: TTSRequest) -> TTSResult:
        endpoint = self.config.get("endpoint") or os.environ.get("CLIPPERX_TTS_HTTP_ENDPOINT")
        if not endpoint:
            raise RuntimeError(
                "CLIPPERX_TTS_HTTP_ENDPOINT is not set for openai_compat provider."
            )
        url = endpoint.rstrip("/")
        if not url.endswith("/audio/speech") and not url.endswith("/tts"):
            url = f"{url}/v1/audio/speech"

        payload: Dict[str, Any] = {
            "model": req.model or self.config.get("default_model") or "tts-1",
            "input": req.text,
            "voice": self.config.get("voice") or "alloy",
            "response_format": "wav",
            "speed": req.speed,
        }
        if req.ref_audio:
            payload["reference_audio"] = req.ref_audio
        if req.ref_text:
            payload["reference_text"] = req.ref_text
        if req.instruct:
            payload["instructions"] = req.instruct

        headers = {"Content-Type": "application/json"}
        api_key = self.config.get("api_key") or os.environ.get("OPENAI_API_KEY")
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        http_req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(http_req, timeout=180) as resp:
                audio_bytes = resp.read()
        except urllib.error.URLError as exc:
            raise RuntimeError(f"HTTP TTS request to {url} failed: {exc}") from exc

        out_p = Path(req.output_wav)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_bytes(audio_bytes)
        dur, sr = _wav_duration(out_p)
        return TTSResult(
            wav_path=str(out_p),
            duration_seconds=round(dur, 4),
            sample_rate=sr,
            provider=self.name,
            model=payload["model"],
        )


class Qwen3TTSProvider(BaseTTSProvider):
    """Adapter for Qwen3-TTS autoregressive zero-shot voice cloning, NL instruct & dialects."""

    name = "qwen3_tts"
    MODEL_ALIASES = {
        "0.6b": "Qwen/Qwen3-TTS-12Hz-0.6B-Base",
        "fast": "Qwen/Qwen3-TTS-12Hz-0.6B-Base",
        "1.7b": "Qwen/Qwen3-TTS-12Hz-1.7B-Base",
        "high": "Qwen/Qwen3-TTS-12Hz-1.7B-Base",
    }

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(config)
        self._model = None

    def capabilities(self) -> Dict[str, Any]:
        return {
            "streaming": True,
            "zero_shot_clone": True,
            "duration_control": False,
            "emotion_instruct": True,
            "languages": ["zh", "en", "ja", "ko", "yue", "de", "fr", "es"],
            "dialects": ["mandarin", "yue", "sichuan", "beijing", "wuu", "nan", "tianjin", "shaanxi"],
        }

    def _resolve_model_id(self, requested: Optional[str]) -> str:
        raw = requested or self.config.get("default_model") or "Qwen/Qwen3-TTS-12Hz-0.6B-Base"
        return self.MODEL_ALIASES.get(str(raw).strip().lower(), str(raw))

    def _ensure_model(self, model_id: str) -> Any:
        if self._model is not None:
            return self._model
        import contextlib
        import sys
        try:
            with contextlib.redirect_stdout(sys.stderr):
                import torch
                from qwen_tts import Qwen3TTSModel
        except ImportError as exc:
            raise RuntimeError(
                "Qwen3-TTS package ('qwen_tts') is not installed in this Python environment. "
                "Install it in your target env (e.g. `pip install qwen-tts`) or set "
                "CLIPPERX_QWEN3_TTS_PYTHON / CLIPPERX_QWEN3_TTS_ENDPOINT."
            ) from exc

        dtype = torch.bfloat16 if torch.cuda.is_available() else torch.float32
        device_map = "cuda:0" if torch.cuda.is_available() else "cpu"
        with contextlib.redirect_stdout(sys.stderr):
            try:
                self._model = Qwen3TTSModel.from_pretrained(
                    model_id,
                    device_map=device_map,
                    dtype=dtype,
                    attn_implementation="sdpa",
                )
            except TypeError:
                self._model = Qwen3TTSModel.from_pretrained(
                    model_id,
                    device_map=device_map,
                    dtype=dtype,
                )
        return self._model

    @staticmethod
    def _merge_dialect_instruct(req: TTSRequest) -> Optional[str]:
        d_spec = resolve_dialect(req.dialect or (req.language if req.language.lower() == "yue" else None))
        d_note = (d_spec or {}).get("qwen3_instruct") or ""
        parts = [p.strip() for p in (d_note, req.instruct or "") if p and p.strip()]
        return " ".join(parts) if parts else None

    def synthesize(self, req: TTSRequest) -> TTSResult:
        import contextlib
        import inspect
        import sys
        import soundfile as sf  # type: ignore

        model_id = self._resolve_model_id(req.model)
        model = self._ensure_model(model_id)
        lang_map = {"zh": "Chinese", "en": "English", "ja": "Japanese", "ko": "Korean", "yue": "Chinese"}
        lang = lang_map.get(req.language.lower(), req.language)
        eff_instruct = self._merge_dialect_instruct(req)

        with contextlib.redirect_stdout(sys.stderr):
            if req.ref_audio:
                has_ref_text = bool(req.ref_text and req.ref_text.strip())
                vc_kwargs: Dict[str, Any] = {
                    "text": req.text,
                    "language": lang,
                    "ref_audio": req.ref_audio,
                    "ref_text": req.ref_text if has_ref_text else None,
                    "x_vector_only_mode": not has_ref_text,
                }
                if eff_instruct:
                    try:
                        sig = inspect.signature(model.generate_voice_clone)
                        if "instruct" in sig.parameters:
                            vc_kwargs["instruct"] = eff_instruct
                    except Exception:
                        pass
                wavs, sr = model.generate_voice_clone(**vc_kwargs)
            elif eff_instruct and hasattr(model, "generate_voice_design"):
                wavs, sr = model.generate_voice_design(
                    text=req.text,
                    language=lang,
                    instruct=eff_instruct,
                )
            else:
                wavs, sr = model.generate_custom_voice(
                    text=req.text,
                    language=lang,
                    speaker=self.config.get("speaker") or "Vivian",
                    instruct=eff_instruct or "",
                )

        out_p = Path(req.output_wav)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(out_p), wavs[0], sr)
        dur, actual_sr = _wav_duration(out_p)
        return TTSResult(
            wav_path=str(out_p),
            duration_seconds=round(dur, 4),
            sample_rate=actual_sr,
            provider=self.name,
            model=model_id,
        )

    def cleanup(self) -> None:
        self._model = None
        try:
            import gc
            import torch
            gc.collect()
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass


class IndexTTS2Provider(BaseTTSProvider):
    """Adapter for IndexTTS-2 (autoregressive duration-controlled video dubbing)."""

    name = "indextts2"

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(config)
        self._engine = None

    def capabilities(self) -> Dict[str, Any]:
        return {
            "streaming": False,
            "zero_shot_clone": True,
            "duration_control": True,
            "emotion_instruct": True,
            "languages": ["zh", "en"],
        }

    def _ensure_engine(self) -> Any:
        if self._engine is not None:
            return self._engine
        try:
            from indextts.infer_v2 import IndexTTS2  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "IndexTTS-2 package ('indextts') is not installed in this Python environment. "
                "Install IndexTTS-2 in an isolated env and point CLIPPERX_INDEXTTS2_PYTHON or CLIPPERX_INDEXTTS2_ENDPOINT to it."
            ) from exc
        model_dir = os.environ.get("CLIPPERX_INDEXTTS2_DIR") or self.config.get("model_dir") or "checkpoints"
        cfg_path = str(Path(model_dir) / "config.yaml")
        self._engine = IndexTTS2(cfg_path=cfg_path, model_dir=model_dir, use_fp16=True)
        return self._engine

    def synthesize(self, req: TTSRequest) -> TTSResult:
        import inspect
        import sys

        if not req.ref_audio:
            raise RuntimeError("IndexTTS-2 requires --ref-audio / --voice reference audio.")
        if req.dialect:
            d_spec = resolve_dialect(req.dialect)
            if d_spec and d_spec["code"] != "mandarin":
                sys.stderr.write(
                    f"[clipperx warning] IndexTTS-2 primarily supports Mandarin/English; "
                    f"for '{d_spec['display_zh']}', prefer --provider qwen3_tts or cosyvoice.\n"
                )
        eng = self._ensure_engine()
        out_p = Path(req.output_wav)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        kwargs: Dict[str, Any] = {
            "spk_audio_prompt": req.ref_audio,
            "text": req.text,
            "output_path": str(out_p),
        }
        if req.instruct:
            kwargs["emo_text"] = req.instruct
            kwargs["use_emo_text"] = True
        if req.target_duration and req.target_duration > 0.2:
            try:
                params = inspect.signature(eng.infer).parameters
                if "target_duration" in params:
                    kwargs["target_duration"] = float(req.target_duration)
                elif "duration" in params:
                    kwargs["duration"] = float(req.target_duration)
                elif "max_mel_tokens" in params:
                    # ~50 mel frames/s with safety headroom
                    kwargs["max_mel_tokens"] = max(80, min(1815, int(round(req.target_duration * 52))))
            except Exception:
                pass
        eng.infer(**kwargs)
        dur, sr = _wav_duration(out_p)
        return TTSResult(
            wav_path=str(out_p),
            duration_seconds=round(dur, 4),
            sample_rate=sr,
            provider=self.name,
            model=req.model or "IndexTTS-2",
        )

    def cleanup(self) -> None:
        self._engine = None


class CosyVoiceProvider(BaseTTSProvider):
    """Adapter for CosyVoice2/CosyVoice3 cross-lingual zero-shot voice cloning."""

    name = "cosyvoice"

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(config)
        self._engine = None

    def capabilities(self) -> Dict[str, Any]:
        return {
            "streaming": True,
            "zero_shot_clone": True,
            "duration_control": False,
            "emotion_instruct": True,
            "languages": ["zh", "en", "ja", "ko", "yue"],
            "dialects": ["mandarin", "yue", "sichuan", "wuu", "nan", "dongbei", "shaanxi", "hakka", "tianjin", "shandong"],
        }

    def _ensure_engine(self, model_id: str) -> Any:
        if self._engine is not None:
            return self._engine
        try:
            from cosyvoice.cli.cosyvoice import AutoModel as CosyAutoModel  # type: ignore
            self._engine = CosyAutoModel(model_dir=model_id)
            return self._engine
        except ImportError:
            pass
        try:
            from cosyvoice.cli.cosyvoice import CosyVoice3  # type: ignore
            self._engine = CosyVoice3(model_id)
            return self._engine
        except ImportError:
            pass
        try:
            from cosyvoice.cli.cosyvoice import CosyVoice2  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "CosyVoice package ('cosyvoice') is not installed in this Python environment. "
                "Set CLIPPERX_COSYVOICE_PYTHON or CLIPPERX_COSYVOICE_ENDPOINT to use CosyVoice."
            ) from exc
        self._engine = CosyVoice2(model_id)
        return self._engine

    @staticmethod
    def _build_instruct(req: TTSRequest) -> Optional[str]:
        d_spec = resolve_dialect(req.dialect or (req.language if req.language.lower() == "yue" else None))
        d_instr = (d_spec or {}).get("cosyvoice_instruct") or ""
        if d_instr and req.instruct:
            return f"{d_instr} {req.instruct}".strip()
        if d_instr:
            return d_instr
        if req.instruct:
            txt = req.instruct.strip()
            return txt if "You are a helpful assistant." in txt else f"You are a helpful assistant. {txt}"
        return None

    def synthesize(self, req: TTSRequest) -> TTSResult:
        if not req.ref_audio:
            raise RuntimeError("CosyVoice requires --ref-audio / --voice reference audio.")
        model_id = req.model or self.config.get("default_model") or "FunAudioLLM/Fun-CosyVoice3-0.5B"
        eng = self._ensure_engine(model_id)
        out_p = Path(req.output_wav)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        instruct = self._build_instruct(req)
        if instruct and hasattr(eng, "inference_instruct2"):
            chunks = list(eng.inference_instruct2(req.text, instruct, req.ref_audio, stream=False))
        else:
            chunks = list(eng.inference_zero_shot(req.text, req.ref_text or "", req.ref_audio, stream=False))
        if not chunks:
            raise RuntimeError("CosyVoice returned zero audio chunks.")
        import torch
        audio = torch.cat([c["tts_speech"] for c in chunks], dim=-1)
        pcm = audio.squeeze().detach().cpu().numpy()
        try:
            import soundfile as sf  # type: ignore
            sf.write(str(out_p), pcm, int(eng.sample_rate))
        except ImportError:
            clipped = [max(-32767, min(32767, int(float(x) * 32767))) for x in pcm.tolist()]
            with wave.open(str(out_p), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(int(eng.sample_rate))
                wf.writeframes(struct.pack(f"<{len(clipped)}h", *clipped))
        dur, sr = _wav_duration(out_p)
        return TTSResult(
            wav_path=str(out_p),
            duration_seconds=round(dur, 4),
            sample_rate=sr,
            provider=self.name,
            model=model_id,
        )

    def cleanup(self) -> None:
        self._engine = None


register_provider("mock", MockTTSProvider)
register_provider("openai_compat", OpenAICompatTTSProvider)
register_provider("qwen3_tts", Qwen3TTSProvider)
register_provider("indextts2", IndexTTS2Provider)
register_provider("cosyvoice", CosyVoiceProvider)
