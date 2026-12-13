# clipperX 技术方案（Technical Architecture）

## 1. 设计目标与定位

`clipperX` v2.0.0 遵循 [Agent Skills 开放规范 (`agentskills.io/specification`)](https://agentskills.io/specification)，定位为**面向 AI 编码智能体（Claude Code、Codex、Antigravity、Cursor 及 MCP 客户端）的独立自包含音视频制作与配音 Skill**。

### 核心设计原则
1. **智能体决策 + 脚本确定性执行分离（Brain vs. Hands）**：智能体通过自然语言理解用户意图并决定剪辑方案、文案与风格；`skills/clipperx/scripts/` 中的 15 个工具只负责结构化测量、FFmpeg 编排、AI 推理与客观验证，杜绝让大模型临场拼接脆弱的原始 FFmpeg 命令。
2. **核心层零第三方依赖**：媒体探测、裁剪、混剪、波形同步、字幕排版、SPEC 契约与 MCP Server 全部仅依赖 **Python 3.10+ 标准库 + FFmpeg/FFprobe 6.1+**，保证任何轻量 Python 环境都能即时启动。
3. **重型 AI 能力懒加载与跨环境自路由**：ASR（Whisper/Silero-VAD）、翻译（`Hunyuan-MT-7B`）与自回归 TTS（`Qwen3-TTS`/`IndexTTS-2`/`CosyVoice2`）放置在 `scripts/_ai/` 下按需导入，并通过 `runtime.py` 自动从系统默认 Python 重派发至用户绑定的任意独立 Python 环境。
4. **第一性原理视听质量内建**：切点 10ms 音频防爆音、配音借隙自然语速、BGM 片尾淡出、分辨率自适应字幕与非重叠排版、文件指纹缓存均内建于默认链路。

---

## 2. 总体架构与目录分层

```mermaid
flowchart TB
    subgraph Agents["宿主智能体 / 客户端"]
        A1["Claude Code / Codex / AGY / Cursor<br/>(读取 SKILL.md + references/)"]
        A2["MCP Client<br/>(stdio JSON-RPC 2.0)"]
    end

    subgraph Skill["skills/clipperx/ (100% 独立自包含可分发目录)"]
        MD["SKILL.md & references/*.md"]
        MCP["mcp/server.py"]
        CTR["scripts/_contract.py<br/>(SPEC Schema & doctor 探测)"]

        subgraph Tools["scripts/ 15 个确定性 CLI 工具"]
            T1["剪辑混剪: probe / cut / silence / scenes / mashup / render / batch"]
            T2["字幕翻译: asr / translate / caption"]
            T3["语音克隆: voice_clone / tts"]
            T4["轨迹对齐: align (sync / dub / text)"]
            T5["质量验收: check / look"]
        end

        subgraph Infra["scripts/_common/ (纯标准库)"]
            C1["__init__.py (Windows UTF-8 & user-site 隔离)"]
            C2["runtime.py (跨解释器重派发 & HF 镜像直连)"]
            C3["ffmpeg.py / media_ops.py / io_guard.py / emit.py / srt_io.py"]
        end

        subgraph AI["scripts/_ai/ (按需懒加载与 Worker 托管)"]
            AI1["asr_engine.py (Silero-VAD + Whisper / Faster-Whisper + OpenCC)"]
            AI2["translator_engine.py (Hunyuan-MT-7B / OpenAI / DeepL / Google)"]
            AI3["tts/ (BaseTTSProvider 注册表 + worker_manager.py)"]
        end
    end

    A1 --> MD --> Tools
    A2 --> MCP --> CTR
    MCP --> Tools
    Tools --> Infra
    T2 & T3 & T4 --> AI
```

---

## 3. 核心机制详解

### 3.1 SPEC 自生契约与 MCP 零漂移派生
- 每个工具脚本在 `scripts/<tool>.py` 中必须定义无副作用的 `build_parser() -> argparse.ArgumentParser`。
- [`_contract.py`](../skills/clipperx/scripts/_contract.py) 结合 `TOOL_META` 与运行时反射解析 `argparse` 动作，生成完整的 JSON Schema（`input_schema`）、位置参数列表与能力声明；[`mcp/server.py`](../skills/clipperx/mcp/server.py) 启动时直接消费 `_contract.build_contract(detect=False)` 暴露 `tools/list` 与 `tools/call`，确保 CLI、文档与 MCP 接口永不漂移。
- `python scripts/_contract.py doctor --json` 在 0.5 秒内以 `importlib.util.find_spec` 无侵入探测 `ffmpeg`、`ffprobe`、硬件编码器（`h264_nvenc` / `hevc_nvenc` / `libx264`）、滤镜（`ass` / `rubberband` / `sidechaincompress` / `xfade` / `loudnorm`）、GPU 及各 AI 后端状态。

### 3.2 Windows 跨环境路由与 `user-site` 隔离
- **宿主 Python 错配问题**：智能体常从系统默认 `python` 发起调用，缺少用户独立环境中的 `torch`、`whisper`、`qwen_tts`。[`runtime.py`](../skills/clipperx/scripts/_common/runtime.py) 的 `maybe_reexec_for_modules()` 在发现缺包时按 `CLIPPERX_PYTHON` → `runtime.json["python_exe"]` → 可选 `CLIPPERX_CONDA_ENV` / `runtime.json["conda_env"]` 顺序定位 AI 解释器，注入 `_CLIPPERX_REEXEC=1` 与 `PYTHONNOUSERSITE=1` 后透明重派发，不依赖固定环境名称。
- **Windows AppData 依赖污染**：[`_common/__init__.py`](../skills/clipperx/scripts/_common/__init__.py) 的 `isolate_venv_from_usersite()` 在虚拟/Conda 环境启动时主动剔除 `site.getusersitepackages()`，防止全局 `AppData\Roaming\Python` 下的高版本 `numpy` 覆盖环境内依赖导致 `numba`/`whisper` 崩溃。
- **镜像与代理冲突防护**：`apply_runtime_env()` 检测到 `HF_ENDPOINT` 指向 `hf-mirror.com` 时自动将 `hf-mirror.com` 加入 `NO_PROXY`，避免本地海外代理触发 GeoIP `308` 跳转回源引起 `huggingface_hub` 元数据校验失败。

### 3.3 剪辑、混剪、色彩与硬件编码管线
- **无损优先 + 精确防爆音 + 伴生字幕重排**：[`cut.py`](../skills/clipperx/scripts/cut.py) 单段或同参数多段默认走 `-c copy`（对 `< 3s` 短片段会发出非关键帧风险提示）；遇到 `--accurate`、VFR、`--speed`、`--lufs` 或 HDR 源时自动进入精确滤镜管线，并在音频头尾施加 `10ms` `afade` 微淡入淡出。支持 `--speed`（`rubberband` / 链式 `atempo` 保音调变速）、`--lufs`、`--srt-map` / `--srt-out`（[`remap_srt_for_ranges()`](../skills/clipperx/scripts/_common/srt_io.py) 自动重排裁剪+变速后的伴生字幕时间轴）以及 `--cmx-edl`（标准 CMX 3600 EDL）。
- **HDR 自动色调映射与 `--hw auto` GPU 优先**：[`ffmpeg.py`](../skills/clipperx/scripts/_common/ffmpeg.py) 的 `hdr_tonemap_filter()` 对 PQ/HLG HDR 素材默认注入 `zscale` + Hable `tonemap` 防止压成 `yuv420p` 发灰泛白（支持 `--no-tonemap` 关闭）；`video_encode_args()` 在 `--hw auto` 且分辨率满足硬件编码下限时通过 1 帧探活缓存自动选用 `h264_nvenc` / `h264_qsv`（否则回退 CPU，`--hw none` 强制 CPU）。
- **混剪、多段 B-Roll 与节拍卡点**：[`mashup.py`](../skills/clipperx/scripts/mashup.py) 支持 `--crop-anchor`、`xfade`/`acrossfade` 转场、`--broll` 与 `--broll-manifest` 批量多段画中画、`--music-start` / `--music-fade-in` / `--music-fade-out` / `--duck`、`--beats-json` / `--beat-sync` 节拍卡点切片及 `--lufs` 响度标准化。
- **文件指纹缓存**：[`render.py`](../skills/clipperx/scripts/render.py) 通过 `_file_fingerprint()` 记录每个输入视频、`.srt`、BGM、B-roll 的 `(resolved_path, size, mtime_ns)`，确保修改任何素材或字幕后对应阶段立即失效重算；[`batch.py`](../skills/clipperx/scripts/batch.py) 支持 `--mode silence|template` 进行全文件夹批量去停顿与工程模板渲染。

### 3.4 自动字幕、翻译提速与方言全链路支持
- **ASR 与方言识别**：[`asr_engine.py`](../skills/clipperx/scripts/_ai/asr_engine.py) 优先选用 `faster-whisper`（`CTranslate2`），整合 `silero-vad`（相邻停顿聚合成 `<=28s` 连续语音窗减少碎片重入）、OpenCC（粤语等自动保留地道繁体用字）与 `funasr`（按需支持 `SenseVoiceSmall` / `Fun-ASR` 多方言）；[`dialects.json`](../skills/clipperx/assets/dialects.json) 与 [`dialects.py`](../skills/clipperx/scripts/_common/dialects.py) 统一管理粤语、四川话、上海话/吴语、东北话、闽南话、北京话、陕西话、客家话及藏/维/哈/蒙语的别名与提示映射。
- **高效翻译与单环境解耦**：[`translator_engine.py`](../skills/clipperx/scripts/_ai/translator_engine.py) 提供三种高速路径：
  1. `hymt3` / `ollama`（`HyMT3GGUFTranslator`）：通过 `llama_cpp` 或本地 Ollama/OpenAI 兼容端口运行 `tencent/Hy-MT3-1.8B-GGUF`（102 语，完全绕开 `transformers>=5.6` 对主环境 `qwen-tts` 的锁定）；
  2. `hunyuan`（`HunyuanMTTranslator`）：默认升级为与 `transformers 4.57.x` 零冲突兼容的 `tencent/HY-MT1.5-1.8B`，采用编号批翻 + Left-Padding GPU Tensor Batch 兜底及可选 4-bit 量化；
  3. `openai` 并发分块（`ThreadPoolExecutor`）+ `apply`（`--translations-json` 宿主智能体直译毫秒导入）+ 基于 SQLite 的跨运行逐句翻译缓存（`_CueTranslationCache`）。
- **字幕自适应与排版**：
  - [`caption.py`](../skills/clipperx/scripts/caption.py) 按 `1080p`（横屏）/ `1920p`（竖屏）高度基准等比计算 `font_size`、`secondary_font_size` 与边距，支持 `--style default|box|minimal`（`box` 使用 `BorderStyle=3` 半透明黑底框遮挡原硬字幕）及 HDR 自动色调映射；
  - [`srt_io.py`](../skills/clipperx/scripts/_common/srt_io.py) 的 `wrap_cjk_text()` 针对中英混排按字符 em 宽度断行且不劈裂英文单词；`build_ass_subtitles()` 通过单条 `Dialogue` 内联 `{\rTrans}` 样式切换，确保 `--position bottom|top|middle` 在任意折行行数下主副字幕**零重叠**。

### 3.5 自回归 TTS 与可插拔语音克隆架构
- **参考音色提纯**：[`voice_clone.py`](../skills/clipperx/scripts/voice_clone.py) 利用 `silencedetect` 定位 3–10 秒干净语音段，施加 `highpass=f=80` + `afftdn` 降噪并转为 24kHz 单声道 WAV，支持记录 `--dialect` 与 `--asr` 参考文本至 `<name>.json`。
- **可插拔适配器与方言指令**：[`tts/base.py`](../skills/clipperx/scripts/_ai/tts/base.py) 与 [`tts/adapters.py`](../skills/clipperx/scripts/_ai/tts/adapters.py) 注册了 `qwen3_tts`（支持 `0.6b`/`1.7b` 档位切换与 9 大方言指令拼接）、`indextts2`（安全探测并透传 `target_duration` 时长控制）、`cosyvoice`（兼容 `CosyVoice 3 / 2`，按严格 `"You are a helpful assistant. 请用<方言>表达。"` 格式化 `inference_instruct2`）、`openai_compat` 与 `mock`。
- **自动托管本地 Worker**：[`worker_manager.py`](../skills/clipperx/scripts/_ai/tts/worker_manager.py) 使用纯标准库 `ThreadingHTTPServer` 实现 `auto` 模式按需拉起与跨句复用；后台回收线程持有 `not lock.locked()` 守卫（防止首次拉取模型期间误杀），空闲超过 `--idle-ttl`（默认 600s）自动退出释放显存；每条合成输出均经 `-50 dBFS` 静音守卫校验并支持自动重试。

### 3.6 音视频轨迹对齐（`align.py`）
1. **波形互相关同步（`sync`）**：解码 8kHz 单声道 PCM，计算去均值 RMS 能量包络，先做 20ms 步长 FFT 互相关粗搜索，再以 2ms 步长局部精修；支持 `--fix-drift` 测量片尾线性时钟漂移并重采样补偿。
2. **配音时间轴贴合（`dub`）**：优先借用至下一句前 `50ms` 的安全间隙（`avail_dur`）保持 `1.0x` 自然语速，仅当仍超出时以 `librubberband`（回退 `atempo`）保音调微加速至 `--max-tempo`（默认 `1.25x`），超限片段写入 `overflow_segments` 告警；超过 20 条配音自动切换分层分批混音规避 Windows 命令行长度上限；支持 `--keep-bg` 与可选 `--bg-duck` 侧链闪避。
3. **文稿强制对齐（`text`）**：基于词级时间戳与 `difflib.SequenceMatcher` 将纯文本文稿精确映射至 `.srt`。

---

## 4. 安全守卫与验证闭环

- **源文件不可破坏**：所有写操作通过 `refuse_output_is_input()`、`check_output_writable()`、`sibling_temp()` + `atomic_replace()` 保证原子写且不覆盖源素材；`--dry-run` 仅输出规划命令。
- **质量门禁**：由 `tests/` 自动化测试套件、`skillevaluator quality-check` 与 `look.py` 接触表拼图/单帧提取共同构成发布前验证闭环。
