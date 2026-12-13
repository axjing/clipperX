#!/usr/bin/env python3
"""Batch process or watch a folder of media files (replaces legacy daemon.py)."""
from __future__ import annotations

import argparse
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import asr as asr_tool  # noqa: E402
import cut as cut_tool  # noqa: E402
import render as render_tool  # noqa: E402
import silence as silence_tool  # noqa: E402
from _common.emit import STATE, add_common_flags, apply_common_flags, die, emit_result, run_subtool  # noqa: E402
from _common.io_guard import read_json, write_json  # noqa: E402
from _common.srt_io import parse_markdown_selection  # noqa: E402


MEDIA_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".mp3", ".wav", ".m4a", ".flac"}
PROCESSED_SUFFIXES = ("_cut", "_nosilence", "_rendered")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", help="Folder containing video/audio files")
    ap.add_argument("--mode", choices=["asr", "cut", "silence", "template", "auto"], default="auto",
                    help="Batch mode: asr, cut, silence, template (with --template), or auto (asr+cut)")
    ap.add_argument("--language", default="zh", help="ASR language code (default zh)")
    ap.add_argument("--model", default="base", help="Whisper model size for ASR (default base)")
    ap.add_argument("--lufs", type=float, help="Optional LUFS target for --mode silence (e.g. -16)")
    ap.add_argument("--template", help="project.json template path for --mode template")
    ap.add_argument("--watch", action="store_true", help="Keep watching folder for new media or completed .md files")
    ap.add_argument("--interval", type=float, default=3.0, help="Watch poll interval in seconds (default 3.0)")
    ap.add_argument("--max-cycles", type=int, default=0, help="Stop watching after N cycles (0 = forever)")
    add_common_flags(ap)
    return ap


def _process_once(folder: Path, args: argparse.Namespace) -> List[Dict[str, Any]]:
    actions: List[Dict[str, Any]] = []
    media_files = sorted(
        p for p in folder.iterdir()
        if p.is_file()
        and p.suffix.lower() in MEDIA_EXTS
        and not p.stem.endswith(PROCESSED_SUFFIXES)
    )
    tpl_base = read_json(args.template) if (args.mode == "template" and args.template) else None
    for mf in media_files:
        srt_p = mf.with_suffix(".srt")
        md_p = mf.with_suffix(".md")
        cut_p = mf.with_name(f"{mf.stem}_cut{mf.suffix}")
        ns_p = mf.with_name(f"{mf.stem}_nosilence{mf.suffix}")
        ren_p = mf.with_name(f"{mf.stem}_rendered.mp4")

        if args.mode in ("asr", "auto") and not srt_p.exists():
            a_argv = [str(mf), "--language", args.language, "--model", args.model, "--overwrite"]
            if STATE.dry_run:
                a_argv.append("--dry-run")
            run_subtool(asr_tool, a_argv)
            actions.append({"action": "asr", "input": str(mf), "output": str(srt_p)})

        if args.mode in ("cut", "auto") and srt_p.exists() and md_p.exists() and not cut_p.exists():
            done, selected = parse_markdown_selection(md_p)
            if done and selected:
                c_argv = [str(mf), "--srt", str(srt_p), "--md", str(md_p), "-o", str(cut_p), "--overwrite", "--hw", STATE.hw]
                if STATE.dry_run:
                    c_argv.append("--dry-run")
                run_subtool(cut_tool, c_argv)
                actions.append({"action": "cut", "input": str(mf), "output": str(cut_p)})

        if args.mode == "silence" and not ns_p.exists():
            s_argv = [str(mf), "-o", str(ns_p), "--overwrite", "--hw", STATE.hw]
            if args.lufs is not None:
                s_argv.extend(["--lufs", str(args.lufs)])
            if STATE.dry_run:
                s_argv.append("--dry-run")
            run_subtool(silence_tool, s_argv)
            actions.append({"action": "silence", "input": str(mf), "output": str(ns_p)})

        if args.mode == "template" and tpl_base is not None and not ren_p.exists():
            job = dict(tpl_base)
            job["clips"] = [{"src": str(mf)}]
            job["output"] = str(ren_p)
            with tempfile.TemporaryDirectory() as tmpd:
                tmp_proj = Path(tmpd) / f"{mf.stem}_batch_project.json"
                write_json(tmp_proj, job)
                r_argv = [str(tmp_proj), "--overwrite", "--hw", STATE.hw]
                if STATE.dry_run:
                    r_argv.append("--dry-run")
                run_subtool(render_tool, r_argv)
                actions.append({"action": "template", "input": str(mf), "output": str(ren_p)})
    return actions


def main(argv: Optional[List[str]] = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    apply_common_flags(args)

    folder = Path(args.folder)
    if not folder.is_dir():
        die(f"Folder does not exist: {args.folder}", kind="input")
    if args.mode == "template" and not args.template:
        die("--mode template requires --template project.json", kind="input")

    all_actions: List[Dict[str, Any]] = []
    if not args.watch:
        all_actions = _process_once(folder, args)
        return emit_result(
            f"Batch completed: {len(all_actions)} action(s) in {folder}",
            verified=True,
            data={"actions": all_actions},
        )

    cycles = 0
    while True:
        cycles += 1
        all_actions.extend(_process_once(folder, args))
        if args.max_cycles > 0 and cycles >= args.max_cycles:
            break
        time.sleep(max(0.5, args.interval))

    return emit_result(
        f"Batch watch finished ({cycles} cycles): {len(all_actions)} action(s)",
        verified=True,
        data={"actions": all_actions},
    )


if __name__ == "__main__":
    raise SystemExit(main())
