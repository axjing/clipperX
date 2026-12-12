# clipperX

> **Agent Skill** for **Claude Code, Codex, Antigravity (AGY), Cursor**, and any **MCP** client: automated video editing, mashup, bilingual subtitling, autoregressive TTS voice cloning, and audio-video track alignment.

`clipperX` is packaged as a self-contained [Agent Skill (`agentskills.io`)](https://agentskills.io/specification) under [`skills/clipperx/`](skills/clipperx/SKILL.md), shipping **15 deterministic scripts**, a runtime-derived **SPEC contract** (`_contract.py`), and a zero-dependency **MCP server** (`mcp/server.py`).

Users describe editing goals in **natural language**; the agent probes media specs, plans with `--dry-run`, executes lossless/verified FFmpeg & AI pipelines, and inspects outputs via `check.py` and `look.py` contact sheets.

## Installation & Quick Start

### 1. Prerequisites

- **Core editing, alignment, and subtitling** require only **Python 3.10+** (stdlib) and **FFmpeg / FFprobe 6.1+** on `PATH`.
- **AI features** (Whisper ASR, local translation, autoregressive TTS voice cloning) can run in **any** isolated Python environment you choose (Conda, `venv`, `uv`, etc. — no fixed environment name required).

```powershell
# Example: create your own environment with any name (optional if you only use FFmpeg tools)
conda create -n clipperx python=3.12 -y
conda activate clipperx
pip install openai-whisper opencc-python-reimplemented transformers accelerate qwen-tts soundfile hf_xet
# Install CUDA or CPU PyTorch matching your hardware from https://pytorch.org
```

### 2. Install the Skill for Your Agents

```powershell
# Option A (One-liner via Vercel skills CLI — requires public GitHub repo + Node.js)
npx skills add axjing/clipperX -g
# Or target a specific agent / skill:
# npx skills add axjing/clipperX --skill clipperx --agent claude-code -g
# Note: if AI packages live in an isolated Conda/venv, set CLIPPERX_PYTHON (or CLIPPERX_CONDA_ENV=<your-env>).

# Option B (Via repo installer — binds your active Python environment into local runtime.json)
git clone https://github.com/axjing/clipperX.git
cd clipperX
# Activate your Python environment first, then install to agents:
python bin/install.py --all
# Or pick specific targets / current project only:
# python bin/install.py --claude --codex --cursor --agents
# python bin/install.py --project
# Optional HuggingFace mirror for mainland China networks:
# python bin/install.py --all --hf-endpoint https://hf-mirror.com

# Option C: Standalone zero-script copy
# Copy skills/clipperx/ directly into ~/.agents/skills/clipperx (or ~/.claude/skills/clipperx, etc.)
# and set CLIPPERX_PYTHON to your AI environment's Python executable if needed.

# Option D: MCP-only clients
# Print the mcpServers JSON snippet (uses local absolute paths — keep it private)
python bin/install.py --print-mcp
```

> **Privacy note:** Generated `runtime.json` files and MCP config snippets contain local filesystem paths (which may include your OS username). Never commit them or package local `voices/` / `data/` folders when sharing `skills/clipperx/`.

### 3. Verify & Talk to Your Agent Naturally

```powershell
python skills/clipperx/scripts/_contract.py doctor --json
```

Open **AGY / Claude Code / Codex / Cursor** in any video folder and ask in natural language:
- *"把 `demo.mp4` 剪掉超过 0.8 秒的停顿，转录并翻译成中英双语字幕，字幕放顶部避开底部角标导出。"*
- *"提取演讲者 5 秒干净人声克隆音色，翻译成中文配音并对齐原视频时间轴，保留微弱原声。"*
- *"将这几个横屏素材按左侧主体裁切成 9:16 竖屏混剪，加淡入转场和自动闪避 BGM，片尾音乐淡出 2 秒。"*

## Core Capabilities

- **Auto-Editing & Mashup**: Lossless `-c copy` / frame-accurate `cut.py` (with 10ms audio de-click micro-fades), silence jump-cut (`silence.py`), scene & beat detection (`scenes.py`), multi-clip normalization with `--crop-anchor`, `xfade` transitions, B-roll cutaways, BGM auto-ducking & end fade-out (`mashup.py`), and fingerprint-cached `project.json` rendering (`render.py`).
- **Auto-Subtitles & Bilingual Translation**: Silero-VAD + Whisper / Faster-Whisper ASR with word-level `words.json` (`asr.py`), unified translation (`Hunyuan-MT-7B`, OpenAI-compatible LLMs, DeepL, Google, local, mock via `translate.py`), CJK-aware wrapping, resolution-proportional subtitle scaling (720p/1080p/4K), non-overlapping `{\rTrans}` bilingual ASS placement (`--position bottom|top|middle`), karaoke, and soft muxing (`caption.py`).
- **Autoregressive TTS & Voice Cloning**: Clean 3–10s reference speech extraction (`voice_clone.py`), pluggable autoregressive TTS adapters (`qwen3_tts` defaulting to `Qwen/Qwen3-TTS-12Hz-0.6B-Base`, `indextts2`, `cosyvoice`, `openai_compat`, `mock`) with an auto-managed, idle-TTL local GPU worker (`tts.py`).
- **Audio-Video Track Alignment**: FFT cross-correlation sync with linear clock-drift correction (`align.py sync`), gap-borrowing pitch-preserving `librubberband`/`atempo` dub alignment with optional `--bg-duck` and hierarchical batch mixing (`align.py dub`), and forced script-to-audio alignment (`align.py text`).
- **Verification & Inspection**: Machine-readable SPEC contract & capability diagnostics (`_contract.py doctor`), platform compliance checks (`check.py`), and Windows-safe tiled contact-sheet rendering (`look.py`).

## Repository Layout

```text
clipperX/
├── skills/clipperx/          # Self-contained Agent Skill (SKILL.md, scripts/, mcp/, references/, assets/)
├── bin/install.py            # Multi-agent installer & runtime.json binder
├── docs/                     # Architecture design & Chinese user guide
│   ├── technical-architecture.md
│   └── user-guide.md
├── tests/                    # Automated pytest suite (spec, contract/MCP, media, alignment, TTS)
├── AGENTS.md                 # Guidelines for agents/contributors modifying this repo
├── pytest.ini
└── README.md
```

> Legacy v1.x source files are preserved at git tag `v1.0.0`. `data/` and `3rdparty/` are git-ignored local directories.

## Documentation

- [使用教程 (User Guide)](docs/user-guide.md) — 安装配置、自然语言实战示例、模型切换与排障
- [技术方案 (Technical Architecture)](docs/technical-architecture.md) — 架构设计、契约与跨环境隔离、音视频与 AI 引擎实现细节
- [AGENTS.md](AGENTS.md) — 仓库开发与审计规范
- [skills/clipperx/SKILL.md](skills/clipperx/SKILL.md) — Agent Skill 主清单
