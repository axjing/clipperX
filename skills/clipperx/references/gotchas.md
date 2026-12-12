# Media & Platform Gotchas

- **Windows Filter Paths**: FFmpeg's `ass=` / `subtitles=` filter parses `:` and `\` specially. Always pass paths through `_common.ffmpeg.escape_filter_path` (`D:/dir/file.ass` -> `D\:/dir/file.ass`).
- **Windows Console Encoding**: Always ensure UTF-8 (`_common.ensure_utf8_stdio()`) so CJK filenames and subtitle previews do not crash under GBK (`cp936`).
- **Keyframe Snapping**: `cut.py` without `--accurate` uses `-c copy`, which snaps cuts to nearby keyframes. Pass `--accurate` when exact subtitle/word boundaries matter.
- **Variable Frame Rate (VFR)**: Phone and screen recordings are often VFR. `cut.py` automatically checks VFR and switches to CFR re-encode when VFR is detected to prevent audio/video desync.
- **Short-Form Safe Zones**: Douyin, TikTok, Reels, and Shorts cover the bottom ~260px and right ~140px with UI overlays. Keep `margin_v >= 260` on `1080x1920` vertical exports (`assets/styles/bilingual_default.json` `vertical` preset handles this automatically).
- **CJK Fonts**: Specify a font installed on the target OS (default `Microsoft YaHei` on Windows; override with `--font "Noto Sans CJK SC"` on Linux/macOS).
