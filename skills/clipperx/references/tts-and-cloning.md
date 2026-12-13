# Autoregressive TTS & Voice Cloning Guide

## Pluggable Providers (`assets/tts_providers.json`)

| Provider | Strengths | License | Key Env Vars |
|---|---|---|---|
| `qwen3_tts` | **Default.** 3s zero-shot clone, natural-language `--instruct`, 9 Chinese dialects (`0.6b` fast / `1.7b` `--quality high`) | Apache 2.0 | `CLIPPERX_QWEN3_TTS_PYTHON`, `CLIPPERX_QWEN3_TTS_ENDPOINT` |
| `indextts2` | Explicit duration control & timbre/emotion decoupling; best for strict subtitle-window Mandarin/English dubbing | Open-Weight | `CLIPPERX_INDEXTTS2_PYTHON`, `CLIPPERX_INDEXTTS2_ENDPOINT`, `CLIPPERX_INDEXTTS2_DIR` |
| `cosyvoice` | CosyVoice 3 / 2 cross-lingual timbre transfer & 18+ Chinese dialects (`--dialect`) | Apache 2.0 | `CLIPPERX_COSYVOICE_PYTHON`, `CLIPPERX_COSYVOICE_ENDPOINT` |
| `openai_compat` | Fish-Speech / OpenAI `/v1/audio/speech` / custom REST server | External | `CLIPPERX_TTS_HTTP_ENDPOINT`, `OPENAI_API_KEY` |
| `mock` | Zero-dependency synthetic cadence tone for offline tests & CI | MIT | None |

## Execution Modes (`--provider-mode`)

- `auto` (default): Uses `--endpoint` / env endpoint if set; otherwise auto-spawns a local HTTP worker (`_ai/tts/worker_manager.py`) using either the provider's isolated Python executable (`CLIPPERX_<PROVIDER>_PYTHON`) or the current interpreter.
- `worker`: Forces warm local worker reuse across multiple utterances, then auto-exits after `--idle-ttl` seconds (default 600s) to free GPU VRAM.
- `direct`: Imports and runs the adapter in-process (useful for single-shot scripts when weights share the same environment).
- `http`: Connects directly to an already-running external TTS server.

## Reference Audio Best Practices (`voice_clone.py`)

- Target **3 to 10 seconds** of clean, single-speaker speech without background music or reverb.
- Always provide `--ref-text` (or pass `--asr` during `voice_clone.py`) so zero-shot autoregressive models align phoneme-to-timbre cleanly.
- `tts.py` automatically runs a silent-audio check (`max_volume <= -50 dBFS`) and retries up to `--max-retries` times to catch autoregressive collapse.
