---
name: clipperx
version: "2.0.0"
description: >-
  Edit and mash up videos, generate bilingual subtitles, clone voices with
  autoregressive TTS, and align audio-video tracks via local FFmpeg scripts.
  Use when cutting, transcribing, dubbing, or syncing video and audio files.
license: MIT
compatibility: >-
  Python 3.10+ and FFmpeg/FFprobe 6.1+ on PATH. Optional CUDA/MPS GPU for
  local Whisper ASR, Hunyuan-MT translation, and Qwen3-TTS/IndexTTS-2 cloning.
metadata:
  author: clipperX
  version: "2.0.0"
  tags:
    - video-editing
    - subtitles
    - tts
    - voice-cloning
    - audio-sync
---

# clipperx

## Purpose

`clipperx` gives coding agents (Claude Code, Codex, Antigravity, Cursor, and MCP clients) a self-contained, local-first toolkit for end-to-end video production: lossless/accurate cutting, multi-clip mashups, ASR & bilingual subtitling, autoregressive TTS voice cloning, and audio-video track alignment.

> **Path rule:** Let `<skill-dir>` be the directory containing this `SKILL.md`. Because your current working directory is normally the user's media folder, always invoke scripts as `python "<skill-dir>/scripts/<script>.py" ... --json-brief` (never bare relative `scripts/...`).

## Prerequisites

- **Core editing & alignment:** Python 3.10+ (stdlib only) and `ffmpeg` / `ffprobe` 6.1+ on `PATH`.
- **AI capabilities (`asr.py`, `translate.py`, `tts.py`):** Local Whisper (`openai-whisper` / `faster-whisper`), translation (`transformers` for `Hunyuan-MT-7B`, or `OPENAI_API_KEY` / `DEEPL_API_KEY`), and autoregressive TTS (`qwen-tts`, `indextts`, `cosyvoice`, or HTTP endpoint).
- **Cross-environment resolution:** If invoked from a plain system Python lacking AI libraries, AI scripts automatically re-execute under `CLIPPERX_PYTHON`, `runtime.json`, or `CLIPPERX_CONDA_ENV`.
- **Diagnostics:** Run `python "<skill-dir>/scripts/_contract.py" doctor --json` when troubleshooting missing binaries, encoders, or AI backends.

## Available Scripts

All scripts support `--json`, `--json-brief`, `--dry-run`, `--overwrite`, `--timeout SECONDS`, and `--hw auto|none|nvenc|qsv` (`auto` prefers verified GPU encoders when available; `--hw none` forces CPU).

| Script | Purpose | Arguments |
| --- | --- | --- |
| `<skill-dir>/scripts/probe.py` | Inspect streams, FPS, VFR, colour, and audio layout | `INPUT [--vfr] [--json]` |
| `<skill-dir>/scripts/cut.py` | Cut/keep clips, change speed, normalize LUFS, re-time SRT, export CMX EDL | `INPUT [-o OUT] [--segments S \| --srt F --md M \| --words W --word-ranges R] [--speed 1.25] [--lufs -16] [--srt-out OUT.srt] [--cmx-edl OUT.edl] [--no-tonemap] [--accurate]` |
| `<skill-dir>/scripts/silence.py` | Detect and jump-cut silent pauses; re-time SRT; export EDL / CMX EDL | `INPUT [-o OUT] [--threshold DB] [--min-silence S] [--lufs -16] [--srt-in IN.srt --srt-out OUT.srt] [--list] [--edl FILE] [--cmx-edl FILE]` |
| `<skill-dir>/scripts/scenes.py` | Detect scene cuts, highlight peaks, and music beats | `INPUT [--highlights N] [--target S] [--edl FILE] [--cmx-edl FILE] [--beats JSON]` |
| `<skill-dir>/scripts/mashup.py` | Join clips with aspect fit, xfade, B-rolls, beat-sync, and BGM ducking | `INPUTS... [-o OUT] [--aspect 9:16] [--fit crop\|pad\|blur] [--crop-anchor center\|left\|right] [--transition T] [--broll B --broll-at T \| --broll-manifest JSON] [--music M --music-start T --music-fade-in S --duck] [--beat-sync \| --beats-json JSON] [--lufs -14]` |
| `<skill-dir>/scripts/asr.py` | VAD + Whisper/FunASR speech & dialect transcription (SRT, words.json, MD) | `INPUT [-o SRT] [--engine auto\|faster-whisper\|openai-whisper\|funasr] [--model base] [--language zh] [--dialect 粤语\|sichuan\|...] [--vad] [--fast] [--words] [--md]` |
| `<skill-dir>/scripts/translate.py` | Translate/adapt SRT into bilingual, target, or dialect subtitles (cached) | `SRT [-o OUT] [--backend hymt3\|hunyuan\|ollama\|openai\|deepl\|google\|apply\|local\|mock] [--target zh\|yue\|bo\|...] [--dialect 四川话\|...] [--translations-json JSON] [--target-only] [--glossary JSON]` |
| `<skill-dir>/scripts/caption.py` | Wrap CJK/Latin text and burn (with HDR tonemap) or soft-mux subtitles | `VIDEO (--srt SRT \| --ass ASS) [-o OUT] [--mode burn\|mux] [--style default\|box\|minimal] [--position bottom\|top\|middle] [--animate pop] [--karaoke --words JSON] [--no-tonemap]` |
| `<skill-dir>/scripts/voice_clone.py` | Extract 3-10s clean voice reference and save profile (with dialect tag) | `INPUT --name NAME [--duration 6] [--ref-text TXT \| --asr] [--dialect 粤语\|sichuan\|...] [--list]` |
| `<skill-dir>/scripts/tts.py` | Autoregressive TTS, voice cloning & dialects (single or SRT batch) | `(--text TXT \| --srt SRT) [-o OUT] [--voice NAME] [--dialect 粤语\|sichuan\|...] [--quality fast\|high] [--provider qwen3_tts\|indextts2\|cosyvoice\|openai_compat\|mock] [--instruct TXT]` |
| `<skill-dir>/scripts/align.py` | Sync AV tracks, fit TTS dubs, or force-align script | `(sync REF SEC \| dub VIDEO --srt SRT --audio-dir DIR \| text AUDIO --script TXT) [-o OUT]` |
| `<skill-dir>/scripts/render.py` | Run declarative multi-stage `project.json` with caching | `(PROJECT.json \| --init PATH) [--cache-dir DIR]` |
| `<skill-dir>/scripts/batch.py` | Batch process or watch a folder of media/checklists | `FOLDER [--mode asr\|cut\|silence\|template\|auto] [--lufs -16] [--template JSON] [--watch]` |
| `<skill-dir>/scripts/check.py` | Verify platform specs and black/frozen/silence content | `INPUT [--platform douyin\|bilibili\|tiktok\|reels\|shorts\|youtube\|podcast] [--content]` |
| `<skill-dir>/scripts/look.py` | Render tiled contact sheet or extract single cover frame PNG | `INPUT [-o PNG] [--tiles 3x2 --width 480 \| --frame TIMESTAMP]` |

## Workflow

1. **Probe first** (`probe.py`): base plans on measured duration, resolution, FPS, and VFR flags.
2. **Dry-run complex jobs** (`--dry-run --json`): inspect planned commands before writing multi-step outputs.
3. **Prefer lossless**: `cut.py` uses `-c copy` by default; pass `--accurate` for frame-exact cuts.
4. **Lock timeline before dubbing/subtitling**: Finish `cut` / `silence` / `mashup` pacing *first* so the timeline does not shift underneath later `asr`, `tts`, and `caption` stages.
5. **Standard chain**: `cut / silence / mashup` -> `asr` -> `translate` -> `voice_clone / tts` -> `align` -> `caption` -> `check` -> `look`.
   - *Speed tip for bilingual subtitles*: prefer `--engine faster-whisper`, pass agent-translated JSON via `translate.py --translations-json` (or `--backend hymt3` / batched `hunyuan`), and use `--mode mux` for quick drafts before final `--mode burn --hw auto`.
6. **Verify & visually inspect**: verify `"verified": true` in JSON and inspect `look.py` contact sheets after visual/caption edits.
7. **Decision boundary**: Scripts execute deterministically and measure output; the agent/user chooses cut points, wording, voices, and styles. Never overwrite a source input file.

## Examples

### Auto-cut pauses and burn bilingual subtitles for Douyin

```bash
python "<skill-dir>/scripts/silence.py" talk.mp4 -o talk_clean.mp4 --json-brief
python "<skill-dir>/scripts/asr.py" talk_clean.mp4 --vad --language en --words --json-brief
python "<skill-dir>/scripts/translate.py" talk_clean.srt --backend hunyuan --target zh --json-brief
python "<skill-dir>/scripts/mashup.py" talk_clean.mp4 --aspect 9:16 --fit crop --lufs -14 -o talk_9x16.mp4 --json-brief
python "<skill-dir>/scripts/caption.py" talk_9x16.mp4 --srt talk_clean_bilingual.srt --mode burn --animate pop -o final.mp4 --json-brief
python "<skill-dir>/scripts/check.py" final.mp4 --platform douyin --content --json
python "<skill-dir>/scripts/look.py" final.mp4 --tiles 3x2 -o final_sheet.png --json-brief
```

### Clone speaker voice and dub video onto subtitle timeline

```bash
python "<skill-dir>/scripts/voice_clone.py" source.mp4 --name host --asr --json-brief
python "<skill-dir>/scripts/tts.py" --srt source_zh.srt --voice host --provider qwen3_tts -o dubs/ --json-brief
python "<skill-dir>/scripts/align.py" dub source.mp4 --manifest dubs/manifest.json --keep-bg -o dubbed.mp4 --json
```

## Limitations

- `align.py sync` correlates audio waveforms and cannot detect visual-only lip-sync latency internal to a single capture device.
- `scenes.py --highlights` ranks scenes by audio energy, not semantic importance; inspect `look.py` or ASR text before final cuts.
- Autoregressive TTS models (`qwen3_tts`, `indextts2`, `cosyvoice`) require compatible local GPU weights or configured HTTP endpoints (`mock` is available offline for pipeline testing).

## Troubleshooting

| Error | Cause | Solution |
| --- | --- | --- |
| `kind: missing_tool` (`ffmpeg` / `ffprobe`) | FFmpeg is not on `PATH` | Install FFmpeg 6.1+ (Windows: `winget install --id Gyan.FFmpeg -e`) and retry `_contract.py doctor`. |
| Missing `whisper` / `qwen_tts` / `transformers` | Invoked from bare system Python without AI packages | Set `CLIPPERX_PYTHON` or activate your AI environment and run `python bin/install.py --all` to write `runtime.json`. |
| `Output path matches input` (`kind: input`) | `-o` points to a source file | Specify a distinct `-o` path; source files are never overwritten. |
| `overflow_segments` non-empty in `align.py dub` | Translated/dubbed speech exceeds cue duration beyond `--max-tempo` | Shorten the translated cue text or use `--provider indextts2` for duration-controlled synthesis. |

## References

- `references/workflow.md`: Detailed end-to-end pipelines
- `references/scripts.md`: Contract JSON schema & MCP server instructions
- `references/tts-and-cloning.md`: Autoregressive TTS backends, worker TTL, and cloning guide
- `references/alignment.md`: Waveform sync, drift correction, and dubbing alignment
- `references/gotchas.md`: Windows paths, VFR footage, keyframe cuts, and CJK fonts
