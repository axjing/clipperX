# clipperX

> **Agent Skill** for **Claude Code, Codex, Antigravity (AGY), Cursor**, and any **MCP** client: automated video editing, mashup, bilingual subtitling, autoregressive TTS voice cloning, and audio-video track alignment.

`clipperX` is packaged as a self-contained [Agent Skill (`agentskills.io`)](https://agentskills.io/specification) under [`skills/clipperx/`](skills/clipperx/SKILL.md). Users describe editing goals in **natural language**; the coding agent reads `SKILL.md`, probes real media files, runs deterministic scripts with `--json` verification, and reports measured results.

## How It Works

1. **Install the Skill** once for your agents:
   ```powershell
   python bin/install.py --all
   ```
   This copies [`skills/clipperx/`](skills/clipperx/) into `~/.agents/skills/clipperx`, `~/.claude/skills/clipperx`, `~/.codex/skills/clipperx`, and `~/.cursor/skills/clipperx`, binds the active Python environment (e.g. `conda` `vclip`), and prints the MCP config snippet if you also want MCP tools.
2. **Talk to your agent naturally**:
   - *"把 `data/demo.mp4` 剪掉超过 0.8 秒的停顿，转录成中英双语字幕并烧录导出为抖音竖屏。"*
   - *"提取这段演讲的干净人声克隆音色，用中文重新配音并对齐原视频时间轴。"*
   - *"Sync `cam.mp4` with external `lav.wav`, fix clock drift, and mash up with B-roll and auto-ducked BGM."*

## Core Capabilities

- **Auto-Editing & Mashup**: Lossless `-c copy` / frame-accurate `cut.py`, silence jump-cut (`silence.py`), scene & beat detection (`scenes.py`), multi-clip aspect/FPS normalization, `xfade` transitions, B-roll cutaways, BGM auto-ducking (`mashup.py`), and cached `project.json` rendering (`render.py`).
- **Auto-Subtitles & Translation**: Silero-VAD + Whisper/Faster-Whisper ASR with word-level `words.json` (`asr.py`), unified translation via `Hunyuan-MT-7B`, OpenAI-compatible LLMs, DeepL, or Google (`translate.py`), plus CJK-aware ASS karaoke & bilingual subtitle burning/muxing (`caption.py`).
- **Autoregressive TTS & Voice Cloning**: Clean 3–10s reference extraction (`voice_clone.py`), pluggable autoregressive TTS adapters (`qwen3_tts`, `indextts2`, `cosyvoice`, `openai_compat`, `mock`) with an auto-managed, idle-TTL local GPU worker (`tts.py`).
- **Audio-Video Track Alignment**: FFT cross-correlation multi-track sync with drift correction, pitch-preserving `librubberband`/`atempo` dubbing alignment, and forced script-to-audio alignment (`align.py`).
- **Verification & Visual Inspection**: SPEC contract (`_contract.py`), capability `doctor`, platform compliance checks (`check.py`), and contact-sheet rendering (`look.py`).

## Requirements

- **Python 3.10+** and **FFmpeg / FFprobe 6.1+** on `PATH` (core editing, alignment, contract, and MCP server use Python standard library only).
- Optional GPU environment (e.g. `conda activate vclip`) for local Whisper ASR, `Hunyuan-MT-7B`, and autoregressive TTS (`qwen-tts`, `indextts`, `cosyvoice`).
- On mainland China networks when fetching HuggingFace weights, set:
  ```powershell
  $env:HF_ENDPOINT = "https://hf-mirror.com"
  ```

## Documentation

- [skills/clipperx/SKILL.md](skills/clipperx/SKILL.md) — Core Agent Skill entrypoint
- [skills/clipperx/references/workflow.md](skills/clipperx/references/workflow.md) — End-to-end pipelines
- [skills/clipperx/references/tts-and-cloning.md](skills/clipperx/references/tts-and-cloning.md) — Autoregressive TTS & worker configuration
- [skills/clipperx/references/alignment.md](skills/clipperx/references/alignment.md) — Sync, dubbing fit, and forced alignment
