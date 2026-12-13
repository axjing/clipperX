"""Pure-stdlib SRT, Markdown checklist, words.json, and ASS subtitle utilities."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from _common.ffmpeg import fmt_srt_time, parse_time
from _common.io_guard import read_text_utf8, write_text_utf8


@dataclass
class SubtitleCue:
    index: int
    start: float
    end: float
    text: str
    translation: Optional[str] = None


def parse_srt(content: str) -> List[SubtitleCue]:
    blocks = re.split(r"\r?\n\s*\r?\n", content.strip())
    cues: List[SubtitleCue] = []
    for block in blocks:
        lines = [ln.rstrip("\r") for ln in block.splitlines() if ln.strip() != ""]
        if len(lines) < 2:
            continue
        time_idx = 0
        cue_idx = len(cues) + 1
        if "-->" not in lines[0]:
            try:
                cue_idx = int(lines[0].strip().lstrip("\ufeff"))
            except ValueError:
                pass
            time_idx = 1
        if time_idx >= len(lines) or "-->" not in lines[time_idx]:
            continue
        tline = lines[time_idx]
        left, right = [p.strip().split()[0] for p in tline.split("-->", 1)]
        start = parse_time(left.replace(",", "."))
        end = parse_time(right.replace(",", "."))
        body = "\n".join(lines[time_idx + 1 :]).strip()
        cues.append(SubtitleCue(index=cue_idx, start=start, end=end, text=body))
    return cues


def read_srt(path: str | Path) -> List[SubtitleCue]:
    return parse_srt(read_text_utf8(path))


def format_srt(cues: List[SubtitleCue]) -> str:
    parts: List[str] = []
    for i, cue in enumerate(cues, start=1):
        txt = cue.text.strip()
        if cue.translation and cue.translation.strip():
            txt = f"{txt}\n{cue.translation.strip()}"
        parts.append(f"{i}\n{fmt_srt_time(cue.start)} --> {fmt_srt_time(cue.end)}\n{txt}\n")
    return "\n".join(parts)


def write_srt(path: str | Path, cues: List[SubtitleCue]) -> Path:
    return write_text_utf8(path, format_srt(cues))


def remap_srt_for_ranges(
    cues: List[SubtitleCue],
    keep_ranges: List[Tuple[float, float]],
    *,
    speed: float = 1.0,
) -> List[SubtitleCue]:
    """Re-time subtitle cues onto the edited timeline defined by keep_ranges and speed."""
    spd = max(0.1, float(speed))
    timeline_offsets: List[Tuple[float, float, float]] = []
    acc = 0.0
    for rs, re_t in sorted(keep_ranges, key=lambda x: x[0]):
        if re_t > rs:
            timeline_offsets.append((rs, re_t, acc))
            acc += (re_t - rs)

    out: List[SubtitleCue] = []
    for cue in cues:
        for rs, re_t, out_base in timeline_offsets:
            ov_s = max(cue.start, rs)
            ov_e = min(cue.end, re_t)
            if ov_e - ov_s <= 0.02:
                continue
            new_s = round((out_base + (ov_s - rs)) / spd, 3)
            new_e = round((out_base + (ov_e - rs)) / spd, 3)
            if new_e <= new_s:
                continue
            out.append(SubtitleCue(
                index=len(out) + 1,
                start=new_s,
                end=new_e,
                text=cue.text,
                translation=cue.translation,
            ))
    return out


def parse_markdown_selection(md_path: str | Path) -> Tuple[bool, List[int]]:
    """Parse clipperX-style markdown checklist, returning (done_editing, selected_indices)."""
    text = read_text_utf8(md_path)
    done = False
    selected: List[int] = []
    for line in text.splitlines():
        m = re.match(r"^\s*-\s*\[([ xX])\]\s*(.+)$", line)
        if not m:
            continue
        checked = m.group(1).lower() == "x"
        rest = m.group(2).strip()
        if "Mark if you are done editing" in rest:
            if checked:
                done = True
            continue
        if checked:
            idx_m = re.match(r"^\[(\d+)", rest)
            if idx_m:
                selected.append(int(idx_m.group(1)))
    return done, selected


def write_markdown_checklist(
    md_path: str | Path,
    cues: List[SubtitleCue],
    *,
    srt_name: str,
    media_name: Optional[str] = None,
    bilingual: bool = False,
) -> Path:
    lines = [
        "- [ ] <-- Mark if you are done editing.",
        "",
    ]
    if media_name:
        ext = Path(media_name).suffix.lstrip(".") or "mp4"
        lines.append(f'<video controls="true" allowfullscreen="true"><source src="{media_name}" type="video/{ext}"></video>')
        lines.append("")
    if bilingual:
        lines.append("**Bilingual Subtitles**")
    lines.append(f"Texts generated from [{srt_name}]({srt_name}). Mark `[x]` on sentences to keep for cut.")
    lines.append("Format: `[subtitle_index,mm:ss] text`")
    lines.append("")
    for cue in cues:
        sec = int(max(0.0, cue.start))
        tag = f"[{cue.index},{sec // 60:02d}:{sec % 60:02d}]"
        flat = " / ".join(ln.strip() for ln in cue.text.splitlines() if ln.strip())
        if cue.translation:
            flat = f"{flat} | {cue.translation.strip()}"
        lines.append(f"- [ ] {tag:<11} {flat}")
    return write_text_utf8(md_path, "\n".join(lines) + "\n")


def char_width_em(ch: str) -> float:
    code = ord(ch)
    if (
        0x4E00 <= code <= 0x9FFF
        or 0x3040 <= code <= 0x30FF
        or 0xAC00 <= code <= 0xD7AF
        or 0xFF00 <= code <= 0xFFEF
    ):
        return 1.0
    return 0.55


def text_width_em(text: str) -> float:
    return sum(char_width_em(c) for c in text)


def wrap_cjk_text(text: str, max_em: float = 18.0, max_lines: int = 2) -> str:
    """Wrap mixed CJK/Latin subtitle text cleanly without breaking Latin words."""
    clean = " ".join(text.strip().split())
    if not clean or text_width_em(clean) <= max_em:
        return clean

    tokens = re.findall(r"[A-Za-z0-9_'-]+|\s+|.", clean)
    lines: List[str] = []
    cur = ""
    for idx, tok in enumerate(tokens):
        if not cur and tok.isspace():
            continue
        candidate = cur + tok
        if text_width_em(candidate.strip()) <= max_em:
            cur = candidate
        else:
            if cur.strip():
                lines.append(cur.strip())
            cur = "" if tok.isspace() else tok
            if len(lines) >= max_lines - 1:
                tail = (cur + "".join(tokens[idx + 1 :])).strip()
                if tail:
                    lines.append(tail)
                cur = ""
                break
    if cur.strip():
        lines.append(cur.strip())
    return "\n".join(lines[:max_lines]) if lines else clean


def _ass_time(seconds: float) -> str:
    cs_total = max(0, int(round(float(seconds) * 100)))
    cs = cs_total % 100
    s_total = cs_total // 100
    s = s_total % 60
    m = (s_total // 60) % 60
    h = s_total // 3600
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def build_ass_subtitles(
    cues: List[SubtitleCue],
    *,
    play_res_x: int = 1920,
    play_res_y: int = 1080,
    font_name: str = "Microsoft YaHei",
    font_size: int = 52,
    secondary_font_size: int = 38,
    primary_color: str = "&H00FFFFFF",
    secondary_color: str = "&H0000D7FF",
    translation_color: str = "&H00E0E0E0",
    outline_color: str = "&H00101010",
    back_color: str = "&H80000000",
    border_style: int = 1,
    outline: Optional[float] = None,
    shadow: Optional[float] = None,
    margin_v: int = 80,
    margin_lr: int = 60,
    max_lines: int = 2,
    position: str = "bottom",
    karaoke_words: Optional[List[Dict[str, Any]]] = None,
    animate: str = "none",
) -> str:
    """Build an ASS subtitle script supporting bilingual lines, placement, box styles, and karaoke."""
    if position == "top":
        align, mv = 8, margin_v
    elif position == "middle":
        align, mv = 5, 0
    else:
        align, mv = 2, margin_v

    outline_w = round(float(outline), 2) if outline is not None else round(max(1.2, font_size / 22.0), 2)
    trans_outline_w = round(float(outline), 2) if outline is not None else round(max(1.0, secondary_font_size / 20.0), 2)
    sh_w = round(float(shadow), 2) if shadow is not None else 1.0
    trans_sh_w = round(float(shadow), 2) if shadow is not None else 0.8
    eff_outline_color = back_color if border_style == 3 else outline_color

    header = "\n".join([
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {play_res_x}",
        f"PlayResY: {play_res_y}",
        "WrapStyle: 0",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Default,{font_name},{font_size},{primary_color},{secondary_color},{eff_outline_color},{back_color},-1,0,0,0,100,100,0,0,{border_style},{outline_w},{sh_w},{align},{margin_lr},{margin_lr},{mv},1",
        f"Style: Trans,{font_name},{secondary_font_size},{translation_color},{secondary_color},{eff_outline_color},{back_color},0,0,0,0,100,100,0,0,{border_style},{trans_outline_w},{trans_sh_w},{align},{margin_lr},{margin_lr},{mv},1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ])

    max_em = max(10.0, (play_res_x - 2 * margin_lr) / max(16, font_size) * 0.92)
    events: List[str] = []

    for cue in cues:
        s_t = _ass_time(cue.start)
        e_t = _ass_time(max(cue.start + 0.05, cue.end))
        lines = cue.text.splitlines()
        main_line = lines[0] if lines else ""
        trans_line = cue.translation or (lines[1] if len(lines) > 1 else None)

        prefix = ""
        if animate == "pop":
            prefix = r"{\fscx85\fscy85\t(0,90,\fscx103\fscy103)\t(90,150,\fscx100\fscy100)}"

        if karaoke_words:
            seg_words = [
                w for w in karaoke_words
                if float(w.get("end", 0)) > cue.start - 0.05 and float(w.get("start", 0)) < cue.end + 0.05
            ]
            if seg_words:
                k_parts: List[str] = []
                for w in seg_words:
                    dur_cs = max(1, int(round((float(w["end"]) - float(w["start"])) * 100)))
                    word_txt = str(w["word"]).replace("{", r"\{").replace("}", r"\}")
                    k_parts.append(f"{{\\kf{dur_cs}}}{word_txt}")
                main_rendered = prefix + " ".join(k_parts)
            else:
                main_rendered = prefix + wrap_cjk_text(main_line, max_em=max_em, max_lines=max_lines).replace("\n", r"\N")
        else:
            main_rendered = prefix + wrap_cjk_text(main_line, max_em=max_em, max_lines=max_lines).replace("\n", r"\N")

        if trans_line and trans_line.strip():
            trans_wrapped = wrap_cjk_text(trans_line, max_em=max_em * 1.25, max_lines=max_lines).replace("\n", r"\N")
            combined = f"{main_rendered}\\N{{\\rTrans}}{trans_wrapped}"
        else:
            combined = main_rendered
        events.append(f"Dialogue: 0,{s_t},{e_t},Default,,0,0,0,,{combined}")

    return header + "\n" + "\n".join(events) + "\n"


def read_words_json(path: str | Path) -> List[Dict[str, Any]]:
    data = json.loads(read_text_utf8(path))
    if isinstance(data, dict) and "words" in data:
        return list(data["words"])
    if isinstance(data, list):
        return list(data)
    raise ValueError(f"Unsupported words JSON format in {path}")
