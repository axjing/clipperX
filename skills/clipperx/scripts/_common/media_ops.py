"""Shared segment, timeline, and filter-building helpers for editing scripts."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from _common.emit import die
from _common.ffmpeg import parse_time, probe_media
from _common.io_guard import write_text_utf8


def parse_segments_spec(spec: str, max_duration: Optional[float] = None) -> List[Tuple[float, float]]:
    """Parse 'START-END,START-END' into validated (start, end) float tuples."""
    ranges: List[Tuple[float, float]] = []
    for raw in spec.split(","):
        item = raw.strip()
        if not item:
            continue
        if "-" not in item:
            die(f"Invalid segment '{item}', expected START-END", kind="input")
        left, right = item.split("-", 1)
        start = parse_time(left)
        end = parse_time(right) if right.strip() else (max_duration or 0.0)
        if max_duration is not None and end > max_duration:
            end = max_duration
        if start < 0 or end <= start:
            die(f"Invalid segment range '{item}': start={start}, end={end}", kind="input")
        ranges.append((start, end))
    if not ranges:
        die("No valid segments parsed", kind="input")
    return ranges


def merge_ranges(ranges: List[Tuple[float, float]], *, gap_threshold: float = 0.0) -> List[Tuple[float, float]]:
    if not ranges:
        return []
    ordered = sorted(ranges, key=lambda x: x[0])
    merged: List[Tuple[float, float]] = [ordered[0]]
    for s, e in ordered[1:]:
        prev_s, prev_e = merged[-1]
        if s <= prev_e + gap_threshold:
            merged[-1] = (prev_s, max(prev_e, e))
        else:
            merged.append((s, e))
    return merged


def invert_ranges(remove_ranges: List[Tuple[float, float]], total_duration: float) -> List[Tuple[float, float]]:
    merged = merge_ranges(remove_ranges)
    keep: List[Tuple[float, float]] = []
    cursor = 0.0
    for s, e in merged:
        s_c = max(0.0, min(total_duration, s))
        e_c = max(0.0, min(total_duration, e))
        if s_c > cursor + 1e-3:
            keep.append((cursor, s_c))
        cursor = max(cursor, e_c)
    if total_duration > cursor + 1e-3:
        keep.append((cursor, total_duration))
    return keep


def parse_aspect(aspect_str: str) -> Tuple[int, int]:
    if ":" in aspect_str:
        w, h = aspect_str.split(":", 1)
        return int(w), int(h)
    raise ValueError(f"Invalid aspect ratio '{aspect_str}', expected W:H (e.g. 9:16)")


def target_dimensions(
    src_w: int,
    src_h: int,
    *,
    aspect: Optional[str] = None,
    width: Optional[int] = None,
    height: Optional[int] = None,
) -> Tuple[int, int]:
    """Compute even target (width, height) given optional aspect, width, height."""
    if width and height:
        w, h = width, height
    elif aspect:
        aw, ah = parse_aspect(aspect)
        if width:
            w = width
            h = int(round(width * ah / aw))
        elif height:
            h = height
            w = int(round(height * aw / ah))
        else:
            # Default 1080p-class sizing
            if aw < ah:
                w = 1080
                h = int(round(1080 * ah / aw))
            else:
                h = 1080
                w = int(round(1080 * aw / ah))
    elif width:
        w = width
        h = int(round(src_h * (width / max(1, src_w))))
    elif height:
        h = height
        w = int(round(src_w * (height / max(1, src_h))))
    else:
        w, h = src_w, src_h
    w = max(2, w - (w % 2))
    h = max(2, h - (h % 2))
    return w, h


def build_fit_filter(
    src_w: int,
    src_h: int,
    target_w: int,
    target_h: int,
    *,
    mode: str = "pad",
    pad_color: str = "black",
    crop_anchor: str = "center",
) -> str:
    """Build FFmpeg video filter chain to fit (src_w, src_h) into (target_w, target_h)."""
    if src_w == target_w and src_h == target_h:
        return "setsar=1"
    if mode == "crop":
        anchor_coords = {
            "center": f"crop={target_w}:{target_h}",
            "left": f"crop={target_w}:{target_h}:0:(ih-{target_h})/2",
            "right": f"crop={target_w}:{target_h}:iw-{target_w}:(ih-{target_h})/2",
            "top": f"crop={target_w}:{target_h}:(iw-{target_w})/2:0",
            "bottom": f"crop={target_w}:{target_h}:(iw-{target_w})/2:ih-{target_h}",
        }
        crop_expr = anchor_coords.get(crop_anchor, anchor_coords["center"])
        return (
            f"scale={target_w}:{target_h}:force_original_aspect_ratio=increase,"
            f"{crop_expr},setsar=1"
        )
    if mode == "blur":
        return (
            f"split=2[bg][fg];"
            f"[bg]scale={target_w}:{target_h}:force_original_aspect_ratio=increase,"
            f"crop={target_w}:{target_h},gblur=sigma=24[bgb];"
            f"[fg]scale={target_w}:{target_h}:force_original_aspect_ratio=decrease[fgb];"
            f"[bgb][fgb]overlay=(W-w)/2:(H-h)/2,setsar=1"
        )
    return (
        f"scale={target_w}:{target_h}:force_original_aspect_ratio=decrease,"
        f"pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2:color={pad_color},setsar=1"
    )


def atempo_chain(speed: float, *, use_rubberband: bool = False) -> str:
    """Build pitch-preserving audio tempo filter chain for any speed in [0.25, 4.0]."""
    spd = float(speed)
    if abs(spd - 1.0) < 1e-4:
        return ""
    if use_rubberband:
        return f"rubberband=tempo={spd:.4f}"
    parts: List[str] = []
    rem = spd
    while rem > 2.0 + 1e-6:
        parts.append("atempo=2.0")
        rem /= 2.0
    while rem < 0.5 - 1e-6:
        parts.append("atempo=0.5")
        rem /= 0.5
    parts.append(f"atempo={rem:.4f}")
    return ",".join(parts)


def _fmt_smpte(seconds: float, fps: float = 30.0) -> str:
    rate = max(1, int(round(fps)))
    total_frames = max(0, int(round(float(seconds) * rate)))
    ff = total_frames % rate
    total_s = total_frames // rate
    ss = total_s % 60
    mm = (total_s // 60) % 60
    hh = total_s // 3600
    return f"{hh:02d}:{mm:02d}:{ss:02d}:{ff:02d}"


def write_cmx3600_edl(
    path: str | Path,
    ranges: List[Tuple[float, float]],
    *,
    title: str = "clipperx",
    fps: float = 30.0,
    reel: str = "AX",
) -> Path:
    """Export standard CMX 3600 EDL compatible with DaVinci Resolve and Premiere Pro."""
    lines = [
        f"TITLE: {title}",
        "FCM: NON-DROP FRAME",
        "",
    ]
    rec_cursor = 0.0
    for idx, (s, e) in enumerate(ranges, start=1):
        if e <= s:
            continue
        dur = e - s
        src_in = _fmt_smpte(s, fps)
        src_out = _fmt_smpte(e, fps)
        rec_in = _fmt_smpte(rec_cursor, fps)
        rec_out = _fmt_smpte(rec_cursor + dur, fps)
        lines.append(f"{idx:03d}  {reel:<8} V     C        {src_in} {src_out} {rec_in} {rec_out}")
        lines.append(f"{idx:03d}  {reel:<8} AA    C        {src_in} {src_out} {rec_in} {rec_out}")
        rec_cursor += dur
    return write_text_utf8(path, "\n".join(lines) + "\n")


def verify_media_output(path: str | Path, *, expect_video: bool = False, expect_audio: bool = False) -> Tuple[Dict[str, Any], bool]:
    p = Path(path)
    if not p.exists() or p.stat().st_size == 0:
        return {}, False
    meta = probe_media(p)
    ok = float(meta.get("duration") or 0.0) > 0.0
    if expect_video and not meta.get("video"):
        ok = False
    if expect_audio and not meta.get("audio"):
        ok = False
    return meta, ok
