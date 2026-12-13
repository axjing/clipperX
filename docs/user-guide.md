# clipperX 使用教程（User Guide）

`clipperX` 是一个标准 **Agent Skill**，核心用法是在 **Antigravity（AGY）、Claude Code、Codex、Cursor** 等智能体中**直接用自然语言提出视频需求**，由智能体自动调用本地脚本完成剪辑、字幕、配音与对齐。

---

## 1. 环境准备

### 1.1 基础依赖（必须）
1. **Python 3.10+**
2. **FFmpeg & FFprobe 6.1+**（需包含 `libx264`、`libass` 等常用滤镜，建议 Windows 使用 `winget` 或 `scoop` 安装）：
   ```powershell
   winget install --id Gyan.FFmpeg -e
   # 或 scoop install ffmpeg
   ```

### 1.2 AI 模型环境（可选，用于 ASR / 本地翻译 / 语音克隆）
你可以使用**任意环境工具**（Conda、`python -m venv`、`uv` 等）和**任意环境名称**来存放深度学习依赖，避免污染系统默认 Python（以下以 `<your-env>` 为例，可替换为任意你喜欢的名字）：

```powershell
# 1. 创建并激活你的独立 Python 环境（示例使用 Conda；也可改用 venv / uv）
conda create -n <your-env> python=3.12 -y
conda activate <your-env>

# 2. 按你的硬件从 https://pytorch.org 安装对应的 PyTorch（CUDA GPU 或 CPU 版本）
# 3. 安装语音识别、繁简转换、本地翻译与自回归 TTS 依赖
pip install -U openai-whisper opencc-python-reimplemented transformers accelerate qwen-tts soundfile hf_xet
```

> 若仅使用无损剪辑、静音切除、混剪、外录音频同步、硬/软字幕烧录，**无需安装上述 AI 依赖**；若翻译使用在线 API（`OPENAI_API_KEY` / `DEEPL_API_KEY`），也无需安装本地大模型。

中国大陆网络环境下按需拉取 HuggingFace 模型权重时，可设置镜像环境变量：
```powershell
$env:HF_ENDPOINT = "https://hf-mirror.com"
```

---

## 2. 获取与安装 Skill

本项目的 [`skills/clipperx/`](../skills/clipperx/SKILL.md) 完全遵循 Agent Skills 标准目录规范，支持 **4 种安装方式**，按自己习惯任选其一即可：

### 2.1 方式 A：使用 `npx skills add` 一行命令安装（最轻量，无需手动 clone）
本仓库布局已原生兼容主流的 [`skills` CLI](https://github.com/vercel-labs/skills)（推送到公开 GitHub 仓库后即可直接使用）：

```powershell
# 全局安装到已检测到的智能体（Claude Code / Cursor / Codex / Antigravity 等）
npx skills add axjing/clipperX -g

# 或显式指定 Skill 名称 / 目标智能体 / 仅安装到当前项目
npx skills add axjing/clipperX --skill clipperx --list
npx skills add axjing/clipperX --skill clipperx --agent claude-code -g
npx skills add axjing/clipperX --skill clipperx
```

**如何衔接你的 AI Python 环境**：
- 若只用核心剪辑、静音切除、混剪、波形同步与字幕烧录：只要系统中有 Python 3.10+ 和 FFmpeg 6.1+，**装完直接可用**，无需额外配置。
- 若需使用本地 Whisper / 翻译 / 语音克隆且深度学习包装在独立的 Conda 或 `venv` 中：设置一次用户环境变量即可自动路由：
  ```powershell
  # 二选一：指向 Python 可执行文件，或指定任意自定义的 Conda 环境名
  $env:CLIPPERX_PYTHON = "D:\path\to\your\env\python.exe"
  # 或：$env:CLIPPERX_CONDA_ENV = "<your-env>"
  ```

### 2.2 方式 B：克隆仓库并用 `bin/install.py` 一键绑定部署（推荐本地开发 / 免手动配环境变量）
先克隆仓库，再**激活你准备好的目标 Python 环境**运行安装脚本——脚本会自动把“当前正在运行它的 Python 解释器”写入本地 `runtime.json`（不限制任何环境名），后续智能体哪怕从系统默认 `python` 发起调用也能自动重派发：

```powershell
git clone https://github.com/axjing/clipperX.git
cd clipperX

# 1. 全局安装到所有常用智能体目录（~/.agents / ~/.claude / ~/.codex / ~/.cursor）
python bin/install.py --all

# 2. 按需只安装到指定客户端（可多选组合）
python bin/install.py --agents        # ~/.agents/skills/clipperx（Antigravity / 通用标准）
python bin/install.py --claude        # ~/.claude/skills/clipperx（Claude Code）
python bin/install.py --codex         # ~/.codex/skills/clipperx（Codex）
python bin/install.py --cursor        # ~/.cursor/skills/clipperx（Cursor）

# 3. 仅安装到当前项目的技能目录（./.agents/skills/clipperx）
python bin/install.py --project

# 4. 安装到自定义目录、显式指定任意 Python / Conda 环境名、或持久化镜像地址
python bin/install.py --dir /path/to/skills
python bin/install.py --all --python-exe /path/to/your/python
python bin/install.py --all --conda-env <your-env>
python bin/install.py --all --hf-endpoint https://hf-mirror.com

# 5. 卸载已安装的 Skill
python bin/install.py --all --uninstall
```

### 2.3 方式 C：零脚本纯手动复制（离线 / 独立分发）
由于 `skills/clipperx/` 目录 **100% 自包含**，无需 Node.js 也无需运行安装脚本即可直接使用：
1. 将整个 [`skills/clipperx/`](../skills/clipperx/SKILL.md) 文件夹直接复制到对应智能体的技能目录（例如 `~/.agents/skills/clipperx`、`~/.claude/skills/clipperx`、`~/.codex/skills/clipperx`、`~/.cursor/skills/clipperx` 或当前项目的 `./.agents/skills/clipperx`）。
2. 如宿主智能体默认从系统全局 `python` 启动，而你的 AI 包在独立环境里，设置 `CLIPPERX_PYTHON`（或 `CLIPPERX_CONDA_ENV`）即可。

### 2.4 方式 D：接入纯 MCP 客户端
执行以下命令可生成 MCP 服务配置片段：

```powershell
python bin/install.py --print-mcp
```

终端会输出类似下面的 JSON（实际内容会自动替换为你的 Python 路径和已安装目录中的 `mcp/server.py`）：

```json
{
  "mcpServers": {
    "clipperx": {
      "command": "<your-python-executable>",
      "args": ["<installed-skill-dir>/mcp/server.py"]
    }
  }
}
```

将该 `clipperx` 条目加入你的客户端配置文件中的 `mcpServers` 字段并重启客户端即可（例如 Cursor MCP 设置、Claude Desktop/Code MCP 配置或支持 `stdio` MCP 的客户端；纯 Codex 若按 CLI Skill 调用则无需额外配置 MCP）。

### 2.5 安全与隐私注意事项
- `bin/install.py` 生成的 `runtime.json` 以及 `--print-mcp` 输出的 JSON 中**包含你本机的 Python 绝对路径（通常带有操作系统用户名）**，切勿上传到公开仓库或随 Skill 压缩包对外发送。
- 克隆语音模板（`voices/`）、个人素材（`data/`）及模型 API 密钥（`.env` / `OPENAI_API_KEY`）均属于个人隐私数据；仓库 `.gitignore` 已默认忽略这些文件，日常使用也请不要把它们放进 `skills/clipperx/` 目录内。

### 2.6 安装自检
```powershell
python skills/clipperx/scripts/_contract.py doctor --json
```
确认输出 `"ok": true`、FFmpeg 编码器/滤镜可用、GPU（如有）与所需 Python 模块检测正常即可开始使用。

---

## 3. 在智能体中自然语言实战

安装后**新开一个对话窗口**，进入你的视频所在文件夹，直接像对剪辑师说话一样下达需求即可。以下为常见场景示例：

### 场景 A：口播视频自动去停顿 + 双语字幕（顶部避让）
> **你对智能体说：**
> “帮我把 `interview.mp4` 超过 0.7 秒的静音停顿剪掉，用 Whisper 转录成英文并翻译成中文双语字幕烧录进去。注意原片左下角有嘉宾介绍条，把字幕放到画面顶部避开它，最后生成拼图给我看效果。”

智能体会自动按以下顺序调用工具：
1. `silence.py` 切除长静音（先确定最终时间轴，避免后续字幕错位）；
2. `asr.py --vad --language en --words` 生成英文 `.srt` 与词级时间戳；
3. `translate.py --backend hunyuan --target zh` 生成中英双语 `_bilingual.srt`；
4. `caption.py --mode burn --position top` 按分辨率自动缩放字号并将双语字幕置于顶部；
5. `look.py --tiles 3x2` 生成拼图截图供你与智能体一起验收。

### 场景 B：跨语种音色克隆配音 + 时间轴对齐
> **你对智能体说：**
> “从 `talk.mp4` 里提取演讲者 5 秒钟的干净人声保存为音色 `speaker`，把视频转录翻译成中文后，用 `speaker` 的克隆声音重新配音并对齐原视频时间轴，保留一点原片环境音，再烧录中英双语字幕导出成 B 站规格。”

智能体会自动执行：
1. `voice_clone.py talk.mp4 --name speaker --duration 5 --asr` 提取纯净人声与参考文本；
2. `asr.py` + `translate.py --target-only` 生成中文配音字幕；
3. `tts.py --srt talk_zh.srt --voice speaker --provider qwen3_tts` 自动拉起本地 GPU Worker 批量克隆配音（默认模型 `Qwen/Qwen3-TTS-12Hz-0.6B-Base`）；
4. `align.py dub talk.mp4 --manifest ... --keep-bg` 优先借用句间停顿保持自然语速，超长部分使用 `librubberband` 保音调微调并混入 `-18dB` 原音（如需说话时自动压低原音，可加 `--bg-duck`）；
5. `caption.py` + `check.py --platform bilibili` 完成字幕烧录与平台合规检查。

### 场景 C：多素材竖屏混剪 + 多段 B-Roll / 节拍卡点 + BGM 切高潮闪避
> **你对智能体说：**
> “把 `cam_wide.mp4` 和 `demo.mp4` 按左侧人物主体裁切成 9:16 抖音竖屏拼在一起，按音乐 `bgm.mp3` 的鼓点自动卡点切换、从 0:30 副歌切入并淡入淡出，中间按时间清单插两段 B-roll；原片自带硬字幕的话加个半透明黑底框盖住，最后抓一张 `0:05` 的高清封面。”

对应底层核心能力（由智能体自动组装调用）：
- `mashup.py cam_wide.mp4 demo.mp4 --aspect 9:16 --fit crop --crop-anchor left --broll-manifest brolls.json --music bgm.mp3 --music-start 0:30 --music-fade-in 0.8 --music-fade-out 2.0 --beat-sync --duck --lufs -14`
- `caption.py out.mp4 --srt subs.srt --style box`（遮旧字幕黑底条，对 iPhone/相机 HDR 素材默认自动做防发灰色调映射）
- `look.py out.mp4 --frame 0:05 -o cover.png`（抓高清单帧封面）

### 场景 D：外录麦克风对齐、变速重排字幕与 NLE 精修交付
> **你对智能体说：**
> “`camera.mp4` 的相机收音很差，帮我用 `lav.wav` 对齐替换掉音轨；再把口播去停顿、整体 `1.2x` 加速并归一化到 `-16 LUFS`，把原来的 `camera.srt` 时间轴同步重排一下，顺便导出能直接拖进达芬奇精修的 `.edl` 工程文件。”

对应能力：
- `align.py sync camera.mp4 lav.wav --replace-audio --fix-drift`
- `silence.py camera_synced.mp4 --srt-in camera.srt --srt-out clean.srt --lufs -16 --cmx-edl rough.edl -o clean.mp4`（也可在 `cut.py` 中直接加 `--speed 1.2 --srt-map ... --srt-out ... --cmx-edl ...`；大文件夹批量去静音可执行 `batch.py FOLDER --mode silence --lufs -16`）

---

## 4. 声明式多阶段工程（`render.py`）

对于反复微调字幕或配音的多阶段任务，可让智能体生成一个 `project.json`：

```powershell
python skills/clipperx/scripts/render.py --init project.json
python skills/clipperx/scripts/render.py project.json --dry-run --json
python skills/clipperx/scripts/render.py project.json
```

`render.py` 会基于源视频、`.srt`、BGM 文件的内容指纹（大小与修改时间）缓存每个中间阶段：仅修改译文字幕时，自动复用前面已剪好的片段，只重跑配音与字幕烧录阶段。

---

## 5. 模型切换、字幕提速与方言指南

- **快速生成中英文双语字幕的 3 种推荐路径**：
  1. **宿主智能体直译注入（最快，通常 <2 秒）**：让对话中的编程智能体直接把 `.srt` 台词翻译成 JSON 列表并运行 `translate.py input.srt --translations-json trans.json`，免外网 API Key 且零冷启动；
  2. **本地新一代模型单环境零冲突**：默认 `translate.py --backend hunyuan` 已升级为批量推理+缓存的 `tencent/HY-MT1.5-1.8B`（兼容 `qwen-tts`）；若想用最新的 `tencent/Hy-MT3-1.8B-GGUF`，可使用 `--backend hymt3`（自动走本机 Ollama 或 `llama-cpp-python`）；
  3. **ASR 与压制提速**：优先使用 `faster-whisper`（可加 `--fast`）；双语草稿审核阶段先用 `caption.py --mode mux` 秒级软封装确认效果，定稿再用 `--mode burn --hw auto`（自动调用 GPU 硬件加速）。
- **方言支持（粤语 / 四川话 / 上海话 / 东北话 / 闽南话等）**：
  - 听写识别：`asr.py talk.mp4 --dialect 粤语`（已装 `funasr` 时多方言自动走 FunASR；Whisper 自动启用方言提示并保留地道粤语用字）；
  - 翻译与改写：`translate.py talk.srt --target zh --dialect 四川话` 或 `--target yue`；
  - 克隆与方言配音：`voice_clone.py src.mp4 --name speaker --dialect 粤语`；`tts.py --srt sub.srt --voice speaker --provider qwen3_tts`（9 大汉语方言）或 `--provider cosyvoice`（Fun-CosyVoice3 支持 18+ 方言）。
- **切换 TTS 模型与质量档位**：
  - 默认使用 `qwen3_tts`（快速档 `0.6B-Base`）；如需更高音色相似度可传 `--quality high`（自动切换 `Qwen/Qwen3-TTS-12Hz-1.7B-Base`）或 `--model 1.7b`。
  - 需要严格卡死每句时长时，可切换 `--provider indextts2`；跨语种方言场景可切换 `--provider cosyvoice`；已有外部 Fish-Speech / OpenAI TTS 接口可设置 `CLIPPERX_TTS_HTTP_ENDPOINT` 并使用 `--provider openai_compat`。
  - 独立环境隔离：若某模型与当前环境存在包版本冲突，可配置环境变量 `CLIPPERX_QWEN3_TTS_PYTHON` / `CLIPPERX_INDEXTTS2_PYTHON` / `CLIPPERX_COSYVOICE_PYTHON` 指向其专属 Python 解释器。
- **释放 TTS Worker 显存**：Worker 在空闲 600 秒后会自动退出；也可随时通过 `tts.py --provider qwen3_tts --stop-worker` 立即释放显存。

---

## 6. 常见问题排障

| 现象 | 原因 | 解决方法 |
| --- | --- | --- |
| 在非技能目录运行报错找不到脚本 | 使用了相对路径 `scripts/...` | 确保使用安装目录绝对路径 `"<skill-dir>/scripts/..."` |
| 系统默认 Python 报缺 `whisper` / `qwen_tts` | 宿主智能体未激活你的 AI 环境 | 设置环境变量 `CLIPPERX_PYTHON` 指向 AI Python，或激活目标环境后运行 `python bin/install.py --all` |
| `hf-mirror.com` 报 `Distant resource does not seem to be on huggingface.co` | 本地海外代理使镜像站返回 308 回源 | 脚本内置 `NO_PROXY` 直连规则；手动拉取时确保 `NO_PROXY` 包含 `hf-mirror.com` 并安装 `hf_xet` |
| `align.py dub` 返回 `overflow_segments` | 译文口播长度即使加速到 `1.25x` 仍超出可用间隙 | 精简对应句译文，或切换支持显式时长控制的 `indextts2` |
| 需要查看重构前旧版 v1 代码 | — | 运行 `git show v1.0.0` 查看历史快照 |
