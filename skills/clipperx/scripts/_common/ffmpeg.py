"""Stdlib-only FFmpeg/FFprobe command orchestration, probing, and analysis helpers."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from _common.emit import STATE, die


def require_binary(name: str) -> str:
    found = shutil.which(name)
    if not found:
        die(
            f"Required binary '{name}' not found on PATH.",
            kind="missing_tool",
            hint="Install FFmpeg 6.1+ (Windows: winget install --id Gyan.FFmpeg -e; macOS: brew install ffmpeg; Linux: apt install ffmpeg).",
        )
    return found


def run_cmd(
    cmd: List[str],
    *,
    timeout: Optional[int] = None,
    capture: bool = True,
    record: bool = True,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    if record:
        STATE.record_command(cmd)
    effective_timeout = STATE.timeout if timeout is None else timeout
    kwargs: Dict[str, Any] = {
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if capture:
        kwargs["stdout"] = subprocess.PIPE
        kwargs["stderr"] = subprocess.PIPE
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            cmd,
            timeout=effective_timeout if effective_timeout > 0 else None,
            **kwargs,
        )
    except subprocess.TimeoutExpired:
        die(
            f"Command timed out after {effective_timeout}s: {' '.join(cmd[:4])} ...",
            kind="timeout",
            hint="Pass --timeout 0 to disable timeout or increase --timeout.",
        )
    except FileNotFoundError:
        die(f"Executable not found: {cmd[0]}", kind="missing_tool")

    if check and proc.returncode != 0:
        err_tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-12:]
        die(
            f"Command failed (exit {proc.returncode}): {' '.join(cmd[:6])}\n" + "\n".join(err_tail),
            kind="ffmpeg",
        )
    return proc


def ffmpeg_base(*, overwrite: bool = True) -> List[str]:
    exe = require_binary("ffmpeg")
    args = [exe, "-hide_banner", "-nostdin"]
    if overwrite:
        args.append("-y")
    return args


def escape_filter_path(path: str | Path) -> str:
    """Escape a filesystem path for FFmpeg filter arguments (Windows drive-letter safe)."""
    s = Path(path).resolve().as_posix()
    # Escape characters significant to ffmpeg filtergraph option parsing
    s = s.replace("\\", "/")
    s = s.replace(":", r"\:")
    s = s.replace("'", r"\'")
    s = s.replace(",", r"\,")
    s = s.replace("[", r"\[").replace("]", r"\]")
    return s


def default_font_file() -> Optional[Path]:
    """Return an existing system TTF/TTC font path so drawtext avoids Windows Fontconfig crashes."""
    candidates = [
        Path("C:/Windows/Fonts/arial.ttf"),
        Path("C:/Windows/Fonts/msyh.ttc"),
        Path("C:/Windows/Fonts/segoeui.ttf"),
        Path("/System/Library/Fonts/Helvetica.ttc"),
        Path("/Library/Fonts/Arial.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None


def parse_time(value: str | float | int) -> float:
    """Parse seconds, mm:ss, hh:mm:ss(.ms), or hh:mm:ss:ff@fps into seconds."""
    if isinstance(value, (int, float)):
        return float(value)
    raw = str(value).strip()
    if not raw:
        raise ValueError("Empty time value")
    if "@" in raw:
        tc, fps_str = raw.split("@", 1)
        fps = float(fps_str)
        parts = tc.split(":")
        if len(parts) != 4:
            raise ValueError(f"Invalid SMPTE timecode: {value}")
        hh, mm, ss, ff = int(parts[0]), int(parts[1]), int(parts[2]), int(parts[3])
        return hh * 3600 + mm * 60 + ss + ff / fps
    try:
        return float(raw)
    except ValueError:
        pass
    parts = raw.split(":")
    if len(parts) == 2:
        return int(parts[0]) * 60 + float(parts[1])
    if len(parts) == 3:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    raise ValueError(f"Unrecognized time format: {value}")


def fmt_secs(seconds: float) -> str:
    s = max(0.0, float(seconds))
    h = int(s // 3600)
    m = int((s % 3600) // 60)
    rem = s % 60
    if h > 0:
        return f"{h:02d}:{m:02d}:{rem:06.3f}"
    return f"{m:02d}:{rem:06.3f}"


def fmt_srt_time(seconds: float) -> str:
    ms_total = max(0, int(round(float(seconds) * 1000)))
    ms = ms_total % 1000
    s_total = ms_total // 1000
    s = s_total % 60
    m = (s_total // 60) % 60
    h = s_total // 3600
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _parse_rate(rate_str: Optional[str]) -> Optional[float]:
    if not rate_str or rate_str in ("0/0", "N/A"):
        return None
    if "/" in rate_str:
        num, den = rate_str.split("/", 1)
        d = float(den)
        return float(num) / d if d else None
    return float(rate_str)


def probe_media(path: str | Path, *, check_vfr: bool = False) -> Dict[str, Any]:
    """Probe media streams and container metadata with ffprobe."""
    p = Path(path)
    if not p.exists():
        die(f"Input file does not exist: {path}", kind="input")
    ffprobe = require_binary("ffprobe")
    cmd = [
        ffprobe, "-v", "quiet", "-print_format", "json",
        "-show_format", "-show_streams", str(p),
    ]
    proc = run_cmd(cmd, record=False, timeout=30)
    try:
        raw = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        die(f"Failed to parse ffprobe JSON for {path}: {exc}", kind="ffmpeg")

    fmt = raw.get("format", {}) or {}
    streams = raw.get("streams", []) or []
    videos = [s for s in streams if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")]
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    subtitles = [s for s in streams if s.get("codec_type") == "subtitle"]

    v0 = videos[0] if videos else None
    a0 = audios[0] if audios else None

    duration = float(fmt.get("duration") or (v0 or a0 or {}).get("duration") or 0.0)
    fps = _parse_rate((v0 or {}).get("avg_frame_rate")) or _parse_rate((v0 or {}).get("r_frame_rate"))
    r_fps = _parse_rate((v0 or {}).get("r_frame_rate"))

    is_vfr = False
    if v0 and fps and r_fps and abs(fps - r_fps) > 0.5:
        is_vfr = True
    if check_vfr and v0 and not is_vfr:
        is_vfr = detect_vfr(p)

    info: Dict[str, Any] = {
        "path": str(p),
        "format_name": fmt.get("format_name"),
        "duration": round(duration, 4),
        "size_bytes": int(fmt.get("size") or p.stat().st_size),
        "bit_rate": int(fmt.get("bit_rate") or 0),
        "video": None,
        "audio": None,
        "subtitles": [
            {"index": s.get("index"), "codec": s.get("codec_name"), "tags": s.get("tags", {})}
            for s in subtitles
        ],
        "video_streams": len(videos),
        "audio_streams": len(audios),
        "subtitle_streams": len(subtitles),
    }

    if v0:
        color_transfer = v0.get("color_transfer") or ""
        is_hdr = color_transfer in ("smpte2084", "arib-std-b67")
        info["video"] = {
            "index": v0.get("index"),
            "codec": v0.get("codec_name"),
            "profile": v0.get("profile"),
            "width": int(v0.get("width") or 0),
            "height": int(v0.get("height") or 0),
            "pix_fmt": v0.get("pix_fmt"),
            "fps": round(fps, 4) if fps else None,
            "r_fps": round(r_fps, 4) if r_fps else None,
            "is_vfr": is_vfr,
            "color_space": v0.get("color_space"),
            "color_transfer": color_transfer or None,
            "color_primaries": v0.get("color_primaries"),
            "is_hdr": is_hdr,
            "start_time": float(v0.get("start_time") or 0.0),
        }

    if a0:
        info["audio"] = {
            "index": a0.get("index"),
            "codec": a0.get("codec_name"),
            "sample_rate": int(a0.get("sample_rate") or 0),
            "channels": int(a0.get("channels") or 0),
            "channel_layout": a0.get("channel_layout"),
            "start_time": float(a0.get("start_time") or 0.0),
        }

    return info


def detect_vfr(path: str | Path, sample_packets: int = 120) -> bool:
    """Sample packet PTS deltas to determine if video has variable frame duration."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return False
    cmd = [
        ffprobe, "-v", "error", "-select_streams", "v:0",
        "-show_entries", "packet=pts_time", "-of", "csv=p=0",
        "-read_intervals", "%+#" + str(sample_packets),
        str(path),
    ]
    proc = run_cmd(cmd, record=False, check=False, timeout=15)
    if proc.returncode != 0:
        return False
    pts_vals: List[float] = []
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line or line == "N/A":
            continue
        try:
            pts_vals.append(float(line))
        except ValueError:
            pass
    if len(pts_vals) < 6:
        return False
    pts_vals.sort()
    deltas = [pts_vals[i + 1] - pts_vals[i] for i in range(len(pts_vals) - 1) if pts_vals[i + 1] > pts_vals[i]]
    if len(deltas) < 4:
        return False
    avg_d = sum(deltas) / len(deltas)
    if avg_d <= 0:
        return False
    max_dev = max(abs(d - avg_d) / avg_d for d in deltas)
    return max_dev > 0.15


@lru_cache(maxsize=1)
def detect_ffmpeg_capabilities() -> Dict[str, Any]:
    """Detect installed ffmpeg version, encoders, and key filters."""
    ffmpeg_exe = shutil.which("ffmpeg")
    ffprobe_exe = shutil.which("ffprobe")
    caps: Dict[str, Any] = {
        "ffmpeg": bool(ffmpeg_exe),
        "ffprobe": bool(ffprobe_exe),
        "version": None,
        "encoders": [],
        "filters": [],
    }
    if not ffmpeg_exe:
        return caps

    v_proc = run_cmd([ffmpeg_exe, "-version"], record=False, check=False, timeout=10)
    if v_proc.returncode == 0 and v_proc.stdout:
        first_line = v_proc.stdout.splitlines()[0]
        caps["version"] = first_line

    e_proc = run_cmd([ffmpeg_exe, "-hide_banner", "-encoders"], record=False, check=False, timeout=10)
    wanted_enc = {"libx264", "libx265", "h264_nvenc", "hevc_nvenc", "h264_qsv", "aac", "libmp3lame", "libopus"}
    if e_proc.returncode == 0:
        found_enc = set()
        for line in e_proc.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1] in wanted_enc:
                found_enc.add(parts[1])
        caps["encoders"] = sorted(found_enc)

    f_proc = run_cmd([ffmpeg_exe, "-hide_banner", "-filters"], record=False, check=False, timeout=10)
    wanted_flt = {
        "subtitles", "ass", "loudnorm", "xfade", "acrossfade",
        "sidechaincompress", "rubberband", "scdet", "silencedetect",
        "volumedetect", "afftdn", "zscale", "tonemap", "acompressor", "highpass", "atempo",
    }
    if f_proc.returncode == 0:
        found_flt = set()
        for line in f_proc.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1] in wanted_flt:
                found_flt.add(parts[1])
        caps["filters"] = sorted(found_flt)

    return caps


@lru_cache(maxsize=8)
def _probe_working_hw_encoder(encoder_name: str) -> bool:
    """Verify a detected hardware encoder actually initializes on this machine."""
    ffmpeg_exe = shutil.which("ffmpeg")
    if not ffmpeg_exe:
        return False
    cmd = [
        ffmpeg_exe, "-hide_banner", "-nostdin",
        "-f", "lavfi", "-i", "color=c=black:s=256x256:d=0.04",
        "-frames:v", "1", "-c:v", encoder_name, "-pix_fmt", "yuv420p",
        "-f", "null", os.devnull,
    ]
    proc = run_cmd(cmd, record=False, check=False, timeout=8)
    return proc.returncode == 0


def hdr_tonemap_filter(video_meta: Optional[Dict[str, Any]], *, enabled: bool = True) -> Optional[str]:
    """Return an HDR->SDR Hable tonemap filter chain when source is PQ/HLG HDR."""
    if not enabled or not video_meta or not video_meta.get("is_hdr"):
        return None
    caps = detect_ffmpeg_capabilities()
    flts = set(caps.get("filters", []))
    if "zscale" not in flts or "tonemap" not in flts:
        STATE.warn("HDR source detected, but zscale/tonemap filters are unavailable; output may look washed out.")
        return None
    trc = str(video_meta.get("color_transfer") or "smpte2084")
    prim = str(video_meta.get("color_primaries") or "bt2020")
    raw_space = str(video_meta.get("color_space") or "bt2020nc")
    space = "bt2020nc" if raw_space in ("bt2020nc", "bt2020_ncl", "") else raw_space
    return (
        f"zscale=pin={prim}:min={space}:tin={trc}:rin=tv:t=linear:npl=100,"
        f"format=gbrpf32le,tonemap=tonemap=hable:desat=0,"
        f"zscale=t=bt709:m=bt709:p=bt709:r=tv"
    )


def video_encode_args(
    *,
    codec: str = "h264",
    crf: int = 18,
    preset: str = "medium",
    hw: str = "auto",
    pix_fmt: str = "yuv420p",
    width: Optional[int] = None,
    height: Optional[int] = None,
) -> List[str]:
    """Select software or hardware video encoder flags (preferring verified GPU on hw=auto)."""
    caps = detect_ffmpeg_capabilities()
    encoders = set(caps.get("encoders", []))
    size_ok_for_hw = (width is None or width >= 256) and (height is None or height >= 144)

    use_hw = hw
    if use_hw == "auto":
        if not size_ok_for_hw:
            use_hw = "none"
        elif codec in ("hevc", "h265", "libx265"):
            use_hw = "nvenc" if ("hevc_nvenc" in encoders and _probe_working_hw_encoder("hevc_nvenc")) else "none"
        else:
            if "h264_nvenc" in encoders and _probe_working_hw_encoder("h264_nvenc"):
                use_hw = "nvenc"
            elif "h264_qsv" in encoders and _probe_working_hw_encoder("h264_qsv"):
                use_hw = "qsv"
            else:
                use_hw = "none"

    if codec in ("h264", "libx264"):
        if use_hw == "nvenc" and "h264_nvenc" in encoders:
            return ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", str(crf), "-pix_fmt", pix_fmt]
        if use_hw == "qsv" and "h264_qsv" in encoders:
            return ["-c:v", "h264_qsv", "-global_quality", str(crf), "-pix_fmt", pix_fmt]
        return ["-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", pix_fmt]

    if codec in ("hevc", "h265", "libx265"):
        if use_hw == "nvenc" and "hevc_nvenc" in encoders:
            return ["-c:v", "hevc_nvenc", "-preset", "p4", "-cq", str(crf), "-pix_fmt", pix_fmt]
        return ["-c:v", "libx265", "-preset", preset, "-crf", str(crf), "-pix_fmt", pix_fmt]

    return ["-c:v", codec, "-pix_fmt", pix_fmt]


def audio_encode_args(ext: str, bitrate: str = "192k") -> List[str]:
    e = ext.lower().lstrip(".")
    if e == "wav":
        return ["-c:a", "pcm_s16le"]
    if e == "flac":
        return ["-c:a", "flac"]
    if e == "mp3":
        return ["-c:a", "libmp3lame", "-b:a", bitrate]
    if e == "opus":
        return ["-c:a", "libopus", "-b:a", bitrate]
    return ["-c:a", "aac", "-b:a", bitrate]


def detect_peak_dbfs(path: str | Path) -> Optional[float]:
    """Measure max_volume in dBFS using ffmpeg volumedetect."""
    exe = require_binary("ffmpeg")
    cmd = [exe, "-hide_banner", "-nostdin", "-i", str(path), "-vn", "-af", "volumedetect", "-f", "null", os.devnull]
    proc = run_cmd(cmd, record=False, check=False, timeout=120)
    m = re.search(r"max_volume:\s*([-\d.]+)\s*dB", proc.stderr or "")
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


def measure_loudness(path: str | Path) -> Dict[str, Optional[float]]:
    """Measure integrated LUFS and true peak via ffmpeg loudnorm (print_format=json)."""
    exe = require_binary("ffmpeg")
    cmd = [
        exe, "-hide_banner", "-nostdin", "-i", str(path),
        "-vn", "-af", "loudnorm=I=-14:TP=-1:LRA=11:print_format=json",
        "-f", "null", os.devnull,
    ]
    proc = run_cmd(cmd, record=False, check=False, timeout=180)
    text = proc.stderr or ""
    m = re.search(r"\{\s*\"input_i\".*?\}", text, re.DOTALL)
    if not m:
        return {"input_i": None, "input_tp": None, "input_lra": None}
    try:
        parsed = json.loads(m.group(0))
        return {
            "input_i": float(parsed["input_i"]) if parsed.get("input_i") not in (None, "-inf") else None,
            "input_tp": float(parsed["input_tp"]) if parsed.get("input_tp") not in (None, "-inf") else None,
            "input_lra": float(parsed["input_lra"]) if parsed.get("input_lra") not in (None, "-inf") else None,
        }
    except Exception:
        return {"input_i": None, "input_tp": None, "input_lra": None}


def detect_silences(
    path: str | Path,
    *,
    threshold_db: float = -35.0,
    min_silence: float = 0.6,
) -> List[Tuple[float, float]]:
    """Return list of (start, end) silent spans in seconds."""
    meta = probe_media(path)
    total_dur = float(meta.get("duration") or 0.0)
    exe = require_binary("ffmpeg")
    cmd = [
        exe, "-hide_banner", "-nostdin", "-i", str(path),
        "-vn", "-af", f"silencedetect=noise={threshold_db}dB:d={min_silence}",
        "-f", "null", os.devnull,
    ]
    proc = run_cmd(cmd, record=False, check=False, timeout=300)
    spans: List[Tuple[float, float]] = []
    cur_start: Optional[float] = None
    for line in (proc.stderr or "").splitlines():
        ms = re.search(r"silence_start:\s*([-\d.]+)", line)
        if ms:
            cur_start = max(0.0, float(ms.group(1)))
            continue
        me = re.search(r"silence_end:\s*([-\d.]+)", line)
        if me and cur_start is not None:
            end_t = float(me.group(1))
            if end_t > cur_start:
                spans.append((cur_start, end_t))
            cur_start = None
    if cur_start is not None and total_dur > cur_start:
        spans.append((cur_start, total_dur))
    return spans
