#!/usr/bin/env python3
"""Self-Producing Execution Contract (SPEC) & capability doctor for clipperx.

Usage:
  python scripts/_contract.py --json
  python scripts/_contract.py --json --static
  python scripts/_contract.py --json --tool cut
  python scripts/_contract.py doctor [--json]
"""
from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
SKILL_ROOT = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from _common.ffmpeg import detect_ffmpeg_capabilities  # noqa: E402
from _common.io_guard import assets_dir, read_json  # noqa: E402
from _common.runtime import resolve_ai_python  # noqa: E402

SKILL_ID = "clipperx"
SKILL_VERSION = "2.0.0"
CONTRACT_VERSION = "1.0"

TOOL_META: Dict[str, Dict[str, Any]] = {
    "probe": {
        "role": "analysis",
        "dry_run": "measures_only",
        "capabilities": ["ffmpeg", "ffprobe"],
        "summary": "Probe media streams, duration, FPS, VFR status, colour, and audio layout.",
    },
    "cut": {
        "role": "execution",
        "dry_run": "plans_only",
        "capabilities": ["ffmpeg", "ffprobe"],
        "summary": "Cut or keep segments with optional speed, LUFS normalization, HDR tonemap, companion SRT re-timing, and CMX EDL.",
    },
    "silence": {
        "role": "analysis_and_execution",
        "dry_run": "measures_or_plans",
        "capabilities": ["ffmpeg", "ffprobe"],
        "summary": "Detect and remove silent dead-air spans with optional LUFS normalization, companion SRT re-timing, and CMX EDL export.",
    },
    "scenes": {
        "role": "analysis",
        "dry_run": "measures_only",
        "capabilities": ["ffmpeg", "ffprobe"],
        "summary": "Detect scene cuts, audio highlight peaks, and musical beats for montage planning (optional EDL/CMX-EDL export).",
    },
    "mashup": {
        "role": "execution",
        "dry_run": "plans_only",
        "capabilities": ["ffmpeg", "ffprobe"],
        "summary": "Normalize and join clips with transitions, single or manifest B-rolls, beat-sync cutting, intro/outro BGM ducking, and HDR tonemap.",
    },
    "asr": {
        "role": "execution",
        "dry_run": "plans_only",
        "capabilities": ["ffmpeg", "ffprobe", "optional:whisper|faster_whisper|funasr"],
        "summary": "Transcribe speech/dialects (Whisper, Faster-Whisper, FunASR) with VAD window merging into SRT, words.json, and MD.",
    },
    "translate": {
        "role": "execution",
        "dry_run": "plans_only",
        "capabilities": ["optional:transformers|openai|requests|llama_cpp"],
        "summary": "Translate or adapt SRT subtitles/dialects with cue caching (Hy-MT3 GGUF, HY-MT1.5, OpenAI-compat, DeepL, Google, apply JSON, mock).",
    },
    "caption": {
        "role": "execution",
        "dry_run": "plans_only",
        "capabilities": ["ffmpeg", "ffprobe"],
        "summary": "Wrap CJK/Latin subtitles, generate bilingual, boxed, or karaoke ASS with HDR tonemap, and burn or soft-mux into video.",
    },
    "voice_clone": {
        "role": "execution",
        "dry_run": "plans_only",
        "capabilities": ["ffmpeg", "ffprobe"],
        "summary": "Extract clean 3-10s reference speech and manage reusable voice cloning profiles (with optional dialect tags).",
    },
    "tts": {
        "role": "execution",
        "dry_run": "plans_only",
        "capabilities": ["ffmpeg", "ffprobe", "optional:tts_provider"],
        "summary": "Synthesize speech, cloned voices, and dialects (Qwen3-TTS 0.6B/1.7B, IndexTTS-2, CosyVoice 3/2, HTTP, mock).",
    },
    "align": {
        "role": "analysis_and_execution",
        "dry_run": "measures_or_plans",
        "capabilities": ["ffmpeg", "ffprobe"],
        "summary": "Align multi-track audio via FFT cross-correlation, fit TTS dubs to subtitle windows, or force-align script text.",
    },
    "render": {
        "role": "execution",
        "dry_run": "plans_only",
        "capabilities": ["ffmpeg", "ffprobe"],
        "summary": "Execute declarative multi-stage project.json edits with stage caching and verification.",
    },
    "batch": {
        "role": "execution",
        "dry_run": "plans_only",
        "capabilities": ["ffmpeg", "ffprobe"],
        "summary": "Batch process or watch a folder (asr, cut, silence + LUFS, or project.json template rendering).",
    },
    "check": {
        "role": "verification",
        "dry_run": "measures_only",
        "capabilities": ["ffmpeg", "ffprobe"],
        "summary": "Verify output specs against platform presets (Douyin, Bilibili, TikTok, Reels, Shorts, YouTube, Podcast) and content health.",
    },
    "look": {
        "role": "verification",
        "dry_run": "plans_only",
        "capabilities": ["ffmpeg", "ffprobe"],
        "summary": "Render a tiled contact sheet PNG or extract a full-resolution single frame PNG for covers and visual inspection.",
    },
}


def _json_type_for_action(action: argparse.Action) -> Dict[str, Any]:
    if isinstance(action, (argparse._StoreTrueAction, argparse._StoreFalseAction)):
        return {"type": "boolean"}
    if isinstance(action, argparse._AppendAction):
        item_type = "string"
        if action.type is int:
            item_type = "integer"
        elif action.type is float:
            item_type = "number"
        return {"type": "array", "items": {"type": item_type}}
    if action.nargs in ("+", "*"):
        return {"type": "array", "items": {"type": "string"}}
    if action.type is int:
        schema: Dict[str, Any] = {"type": "integer"}
    elif action.type is float:
        schema = {"type": "number"}
    else:
        schema = {"type": "string"}
    if action.choices:
        schema["enum"] = list(action.choices)
    return schema


def parser_to_spec(name: str, parser: argparse.ArgumentParser) -> Dict[str, Any]:
    meta = TOOL_META.get(name, {})
    properties: Dict[str, Any] = {}
    required: List[str] = []
    positional: List[str] = []
    arg_flags: Dict[str, str] = {}

    for action in parser._actions:
        if isinstance(action, argparse._HelpAction):
            continue
        dest = action.dest
        schema = _json_type_for_action(action)
        if action.help and action.help is not argparse.SUPPRESS:
            schema["description"] = action.help
        if action.default is not None and action.default is not argparse.SUPPRESS:
            if not isinstance(action, (argparse._StoreTrueAction, argparse._StoreFalseAction)) or action.default is True:
                schema["default"] = action.default

        if not action.option_strings:
            positional.append(dest)
            if action.nargs not in ("?", "*"):
                required.append(dest)
        else:
            # Prefer longest --flag
            long_flags = [f for f in action.option_strings if f.startswith("--")]
            arg_flags[dest] = long_flags[-1] if long_flags else action.option_strings[-1]
            if action.required:
                required.append(dest)

        properties[dest] = schema

    return {
        "name": name,
        "role": meta.get("role", "execution"),
        "description": meta.get("summary") or (parser.description or "").strip().splitlines()[0] if (meta.get("summary") or parser.description) else name,
        "dry_run": meta.get("dry_run", "plans_only"),
        "capabilities": meta.get("capabilities", []),
        "input_schema": {
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        },
        "mcp": {
            "positional": positional,
            "flags": arg_flags,
        },
    }


def load_tool_parser(tool_name: str) -> argparse.ArgumentParser:
    mod = importlib.import_module(tool_name)
    build_fn = getattr(mod, "build_parser", None)
    if callable(build_fn):
        return build_fn()
    raise RuntimeError(f"Tool '{tool_name}' does not define build_parser()")


def discover_tools() -> List[str]:
    tools: List[str] = []
    for name in TOOL_META:
        if (HERE / f"{name}.py").exists():
            tools.append(name)
    for py in sorted(HERE.glob("*.py")):
        stem = py.stem
        if stem.startswith("_") or stem in tools:
            continue
        tools.append(stem)
    return tools


def check_module_installed(mod_name: str) -> bool:
    return importlib.util.find_spec(mod_name) is not None


def detect_gpu() -> Dict[str, Any]:
    smi = shutil.which("nvidia-smi")
    if not smi:
        return {"available": False, "gpus": []}
    try:
        kwargs: Dict[str, Any] = {"text": True, "capture_output": True, "timeout": 5}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run([smi, "--query-gpu=name,memory.total", "--format=csv,noheader"], **kwargs)
        if proc.returncode != 0:
            return {"available": False, "gpus": []}
        gpus = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
        return {"available": bool(gpus), "gpus": gpus}
    except Exception:
        return {"available": False, "gpus": []}


def doctor(*, detect: bool = True) -> Dict[str, Any]:
    ff_caps = detect_ffmpeg_capabilities() if detect else {"ffmpeg": None, "ffprobe": None, "encoders": [], "filters": []}
    gpu_info = detect_gpu() if detect else {"available": None, "gpus": []}

    py_mods = {
        "torch": check_module_installed("torch"),
        "torchaudio": check_module_installed("torchaudio"),
        "whisper": check_module_installed("whisper"),
        "faster_whisper": check_module_installed("faster_whisper"),
        "funasr": check_module_installed("funasr"),
        "llama_cpp": check_module_installed("llama_cpp"),
        "qwen_tts": check_module_installed("qwen_tts"),
        "soundfile": check_module_installed("soundfile"),
        "transformers": check_module_installed("transformers"),
        "opencc": check_module_installed("opencc"),
        "openai": check_module_installed("openai"),
        "requests": check_module_installed("requests"),
        "numpy": check_module_installed("numpy"),
        "srt": check_module_installed("srt"),
    }

    tts_cfg = read_json(assets_dir() / "tts_providers.json")
    tts_status: Dict[str, Any] = {}
    mod_by_provider = {"qwen3_tts": "qwen_tts", "indextts2": "indextts", "cosyvoice": "cosyvoice"}
    for pname, pinfo in tts_cfg.get("providers", {}).items():
        endpoint_env = pinfo.get("endpoint_env") or ""
        endpoint_val = os.environ.get(endpoint_env, "") if endpoint_env else ""
        py_env_raw = pinfo.get("python_env") or ""
        py_env_name = py_env_raw.strip("${}") if py_env_raw.startswith("${") else ""
        py_val = os.environ.get(py_env_name, "") if py_env_name else ""
        pkg_mod = mod_by_provider.get(pname)
        tts_status[pname] = {
            "installed": check_module_installed(pkg_mod) if pkg_mod else (pname == "mock"),
            "endpoint_configured": bool(endpoint_val),
            "python_env_configured": bool(py_val and Path(py_val).exists()),
            "builtin_mock": pname == "mock",
        }

    core_ready = bool(ff_caps.get("ffmpeg") and ff_caps.get("ffprobe"))
    return {
        "ok": core_ready,
        "skill": SKILL_ID,
        "version": SKILL_VERSION,
        "python": platform.python_version(),
        "ai_python": resolve_ai_python() or sys.executable,
        "platform": platform.platform(),
        "ffmpeg": ff_caps,
        "gpu": gpu_info,
        "python_modules": py_mods,
        "tts_providers": tts_status,
        "tools": {t: {"usable": core_ready} for t in discover_tools()},
    }


def build_contract(*, detect: bool = True, only_tools: Optional[List[str]] = None) -> Dict[str, Any]:
    names = only_tools if only_tools else discover_tools()
    specs: List[Dict[str, Any]] = []
    for name in names:
        parser = load_tool_parser(name)
        specs.append(parser_to_spec(name, parser))

    doc: Dict[str, Any] = {
        "contract_version": CONTRACT_VERSION,
        "skill_id": SKILL_ID,
        "skill_version": SKILL_VERSION,
        "tools": specs,
    }
    if detect:
        doc["environment"] = doctor(detect=True)
    return doc


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="subcmd")
    doc_p = sub.add_parser("doctor", help="Inspect FFmpeg, GPU, ASR, translation, and TTS readiness")
    doc_p.add_argument("--json", action="store_true", help="Emit doctor report as JSON")

    ap.add_argument("--json", action="store_true", help="Emit contract JSON")
    ap.add_argument("--static", action="store_true", help="Skip live environment probing")
    ap.add_argument("--tool", action="append", help="Include only the named tool(s)")

    args = ap.parse_args(argv)
    if args.subcmd == "doctor":
        rep = doctor(detect=True)
        if args.json:
            sys.stdout.write(json.dumps(rep, ensure_ascii=False, indent=2) + "\n")
        else:
            sys.stdout.write(f"clipperx {rep['version']} | Python {rep['python']} | FFmpeg={rep['ffmpeg'].get('ffmpeg')} | GPU={rep['gpu'].get('gpus')}\n")
            sys.stdout.write(f"Optional modules: {', '.join(k for k, v in rep['python_modules'].items() if v) or 'none'}\n")
        return 0 if rep["ok"] else 1

    contract = build_contract(detect=not args.static, only_tools=args.tool)
    sys.stdout.write(json.dumps(contract, ensure_ascii=False, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
