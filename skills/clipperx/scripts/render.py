#!/usr/bin/env python3
"""Execute declarative project.json multi-stage edits with stage caching."""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import align as align_tool  # noqa: E402
import asr as asr_tool  # noqa: E402
import caption as caption_tool  # noqa: E402
import check as check_tool  # noqa: E402
import cut as cut_tool  # noqa: E402
import mashup as mashup_tool  # noqa: E402
import silence as silence_tool  # noqa: E402
import translate as translate_tool  # noqa: E402
import tts as tts_tool  # noqa: E402
from _common.emit import STATE, add_common_flags, apply_common_flags, die, emit_result, run_subtool  # noqa: E402
from _common.ffmpeg import probe_media  # noqa: E402
from _common.io_guard import cache_dir, check_output_writable, read_json, write_json  # noqa: E402


STARTER_PROJECT = {
    "output": "final.mp4",
    "clips": [
        {"src": "input.mp4", "in": "0:00", "out": "0:30"}
    ],
    "mashup": {"aspect": "9:16", "fit": "crop", "transition": "fade", "lufs": -14.0},
    "silence": {"enabled": False, "threshold": -35.0, "min_silence": 0.6},
    "captions": {"srt": None, "mode": "burn", "animate": "pop"},
    "check": {"platform": "douyin", "content": False},
}


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("project", nargs="?", help="Path to project.json")
    ap.add_argument("--init", metavar="PATH", help="Write a starter project.json template and exit")
    ap.add_argument("--cache-dir", help="Directory for cached intermediate stage outputs")
    add_common_flags(ap)
    return ap


def _stage_hash(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:12]


def _file_fingerprint(path: Optional[str]) -> Any:
    if not path:
        return None
    p = Path(path)
    if not p.exists():
        return {"path": str(path), "missing": True}
    st = p.stat()
    return {"path": str(p.resolve()), "size": st.st_size, "mtime_ns": st.st_mtime_ns}


def main(argv: Optional[List[str]] = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    apply_common_flags(args)

    if args.init:
        write_json(args.init, STARTER_PROJECT)
        return emit_result(f"Wrote starter project template -> {args.init}", output=args.init, verified=True)

    if not args.project:
        die("Provide a project.json path or pass --init PATH", kind="input")

    proj = read_json(args.project)
    out_path = proj.get("output") or "final.mp4"
    check_output_writable(out_path, STATE.overwrite, die, dry_run=STATE.dry_run)

    work_dir = Path(args.cache_dir) if args.cache_dir else cache_dir("render", _stage_hash(args.project))
    work_dir.mkdir(parents=True, exist_ok=True)
    steps_log: List[Dict[str, Any]] = []

    clips = proj.get("clips") or []
    if not clips:
        die("project.json must define at least one clip in 'clips'", kind="input")

    clip_outputs: List[str] = []
    for idx, clip in enumerate(clips):
        src = clip["src"]
        if clip.get("in") is not None or clip.get("out") is not None:
            sig = _stage_hash({"clip": clip, "src_fp": _file_fingerprint(src)})
            seg_out = str(work_dir / f"clip_{idx}_{sig}{Path(src).suffix or '.mp4'}")
            if not Path(seg_out).exists() or STATE.dry_run:
                c_argv = [src, "-o", seg_out, "--overwrite"]
                if clip.get("in") is not None:
                    c_argv.extend(["--start", str(clip["in"])])
                if clip.get("out") is not None:
                    c_argv.extend(["--end", str(clip["out"])])
                if STATE.dry_run:
                    c_argv.append("--dry-run")
                rc, sub_doc = run_subtool(cut_tool, c_argv)
                if rc != 0:
                    die(f"Stage cut_{idx} failed: {sub_doc}", kind="render")
            clip_outputs.append(seg_out)
            steps_log.append({"stage": f"cut_{idx}", "output": seg_out})
        else:
            clip_outputs.append(src)

    # Mashup / normalize stage
    mash_cfg = proj.get("mashup") or {}
    mash_fp = {
        "clips": [_file_fingerprint(c) for c in clip_outputs],
        "mashup": mash_cfg,
        "music_fp": _file_fingerprint(mash_cfg.get("music")),
        "broll_fp": _file_fingerprint(mash_cfg.get("broll")),
    }
    cur_media = str(work_dir / f"mashup_{_stage_hash(mash_fp)}.mp4")
    if len(clip_outputs) > 1 or mash_cfg:
        if not Path(cur_media).exists() or STATE.dry_run:
            m_argv = [*clip_outputs, "-o", cur_media, "--overwrite", "--hw", STATE.hw]
            if mash_cfg.get("aspect"):
                m_argv.extend(["--aspect", str(mash_cfg["aspect"])])
            if mash_cfg.get("fit"):
                m_argv.extend(["--fit", str(mash_cfg["fit"])])
            if mash_cfg.get("crop_anchor"):
                m_argv.extend(["--crop-anchor", str(mash_cfg["crop_anchor"])])
            if mash_cfg.get("transition"):
                m_argv.extend(["--transition", str(mash_cfg["transition"])])
            if mash_cfg.get("music"):
                m_argv.extend(["--music", str(mash_cfg["music"])])
            if mash_cfg.get("music_fade_out") is not None:
                m_argv.extend(["--music-fade-out", str(mash_cfg["music_fade_out"])])
            if mash_cfg.get("duck"):
                m_argv.append("--duck")
            if mash_cfg.get("lufs") is not None:
                m_argv.extend(["--lufs", str(mash_cfg["lufs"])])
            if STATE.dry_run:
                m_argv.append("--dry-run")
            rc, sub_doc = run_subtool(mashup_tool, m_argv)
            if rc != 0:
                die(f"Stage mashup failed: {sub_doc}", kind="render")
        steps_log.append({"stage": "mashup", "output": cur_media})
    else:
        cur_media = clip_outputs[0]

    # Optional silence removal
    sil_cfg = proj.get("silence") or {}
    if sil_cfg.get("enabled"):
        sil_out = str(work_dir / f"nosilence_{_stage_hash({'in': _file_fingerprint(cur_media), 'sil': sil_cfg})}.mp4")
        if not Path(sil_out).exists() or STATE.dry_run:
            s_argv = [
                cur_media, "-o", sil_out, "--overwrite",
                "--threshold", str(sil_cfg.get("threshold", -35.0)),
                "--min-silence", str(sil_cfg.get("min_silence", 0.6)),
            ]
            if STATE.dry_run:
                s_argv.append("--dry-run")
            rc, sub_doc = run_subtool(silence_tool, s_argv)
            if rc != 0:
                die(f"Stage silence failed: {sub_doc}", kind="render")
        cur_media = sil_out
        steps_log.append({"stage": "silence", "output": cur_media})

    # Optional TTS dubbing + alignment
    dub_cfg = proj.get("dub") or {}
    if dub_cfg.get("srt") and dub_cfg.get("voice"):
        dub_fp = {"dub": dub_cfg, "srt_fp": _file_fingerprint(dub_cfg["srt"])}
        dub_dir = work_dir / f"dub_{_stage_hash(dub_fp)}"
        dub_out = str(work_dir / f"dubbed_{_stage_hash({'in': _file_fingerprint(cur_media), **dub_fp})}.mp4")
        if not Path(dub_out).exists() or STATE.dry_run:
            t_argv = [
                "--srt", str(dub_cfg["srt"]),
                "--voice", str(dub_cfg["voice"]),
                "--provider", str(dub_cfg.get("provider", "qwen3_tts")),
                "-o", str(dub_dir), "--overwrite",
            ]
            if STATE.dry_run:
                t_argv.append("--dry-run")
            rc, sub_doc = run_subtool(tts_tool, t_argv)
            if rc != 0:
                die(f"Stage tts failed: {sub_doc}", kind="render")

            a_argv = [
                "dub", cur_media, "--srt", str(dub_cfg["srt"]),
                "--audio-dir", str(dub_dir), "-o", dub_out, "--overwrite",
            ]
            if dub_cfg.get("keep_bg"):
                a_argv.append("--keep-bg")
            if dub_cfg.get("bg_duck"):
                a_argv.append("--bg-duck")
            if STATE.dry_run:
                a_argv.append("--dry-run")
            rc, sub_doc = run_subtool(align_tool, a_argv)
            if rc != 0:
                die(f"Stage dub_align failed: {sub_doc}", kind="render")
        cur_media = dub_out
        steps_log.append({"stage": "dub_align", "output": cur_media})

    # Optional captions
    cap_cfg = proj.get("captions") or {}
    if cap_cfg.get("srt"):
        cap_fp = {"in": _file_fingerprint(cur_media), "cap": cap_cfg, "srt_fp": _file_fingerprint(cap_cfg["srt"])}
        cap_out = str(work_dir / f"captioned_{_stage_hash(cap_fp)}.mp4")
        if not Path(cap_out).exists() or STATE.dry_run:
            cp_argv = [
                cur_media, "--srt", str(cap_cfg["srt"]), "-o", cap_out, "--overwrite",
                "--mode", str(cap_cfg.get("mode", "burn")),
                "--animate", str(cap_cfg.get("animate", "none")),
                "--position", str(cap_cfg.get("position", "bottom")),
                "--hw", STATE.hw,
            ]
            if STATE.dry_run:
                cp_argv.append("--dry-run")
            rc, sub_doc = run_subtool(caption_tool, cp_argv)
            if rc != 0:
                die(f"Stage captions failed: {sub_doc}", kind="render")
        cur_media = cap_out
        steps_log.append({"stage": "captions", "output": cur_media})

    if STATE.dry_run:
        return emit_result(
            f"Dry-run: planned {len(steps_log)} stage(s) -> {out_path}",
            output=out_path,
            verified=None,
            data={"stages": steps_log},
        )

    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(cur_media, out_path)
    out_meta = probe_media(out_path)

    chk_cfg = proj.get("check") or {}
    verified = True
    if chk_cfg.get("platform"):
        ck_argv = [out_path, "--platform", str(chk_cfg["platform"])]
        if chk_cfg.get("content"):
            ck_argv.append("--content")
        rc, _ = run_subtool(check_tool, ck_argv)
        verified = rc == 0

    return emit_result(
        f"Rendered project ({len(steps_log)} stages) -> {out_path} ({out_meta['duration']:.2f}s)",
        output=out_path,
        probe=out_meta,
        verified=verified,
        data={"stages": steps_log},
    )


if __name__ == "__main__":
    raise SystemExit(main())
