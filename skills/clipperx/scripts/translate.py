#!/usr/bin/env python3
"""Translate SRT subtitles into target-language or bilingual SRT."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Dict, List, Optional

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from _ai.translator_engine import build_translator  # noqa: E402
from _common.dialects import resolve_dialect  # noqa: E402
from _common.emit import STATE, add_common_flags, apply_common_flags, die, emit_result  # noqa: E402
from _common.io_guard import check_output_writable, default_output, read_json, refuse_output_is_input  # noqa: E402
from _common.runtime import apply_runtime_env, maybe_reexec_for_modules  # noqa: E402
from _common.srt_io import SubtitleCue, read_srt, write_markdown_checklist, write_srt  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", help="Input .srt subtitle file")
    ap.add_argument("-o", "--output", help="Output .srt path (default: <name>_bilingual.srt or <name>_<target>.srt)")
    ap.add_argument("--backend", choices=["hymt3", "hunyuan", "ollama", "openai", "deepl", "google", "apply", "local", "mock"],
                    default="openai", help="Translation backend (hymt3=GGUF, hunyuan=HY-MT1.5/Hunyuan-MT, apply=pre-translated JSON)")
    ap.add_argument("--model", help="Override model ID (e.g. gpt-4o-mini, tencent/HY-MT1.5-1.8B, tencent/Hy-MT3-1.8B-GGUF)")
    ap.add_argument("--source", default="auto", help="Source language code (default auto)")
    ap.add_argument("--target", default="zh", help="Target language code (e.g. zh, en, yue, ja, bo, ug, kk, mn)")
    ap.add_argument("--dialect", help="Optional target Chinese dialect phrasing (e.g. 粤语, 四川话, 东北话, sichuan)")
    ap.add_argument("--bilingual", action="store_true", default=True, help="Keep original + translation lines (default True)")
    ap.add_argument("--target-only", action="store_true", help="Write translated text only (disables bilingual)")
    ap.add_argument("--format", choices=["dual_line", "brackets", "slash"], default="dual_line",
                    help="Bilingual layout format (default dual_line)")
    ap.add_argument("--glossary", help="Path to JSON dict of source->target glossary terms")
    ap.add_argument("--translations-json", help="JSON file of pre-translated cue strings (auto-selects --backend apply)")
    ap.add_argument("--batch-size", type=int, help="Lines per batch chunk (default 8 local LLM / 20 OpenAI)")
    ap.add_argument("--quant", choices=["auto", "bf16", "4bit", "Q8_0", "Q4_K_M"], default="auto",
                    help="Quantization for local LLM/GGUF backends (default auto)")
    ap.add_argument("--no-cache", action="store_true", help="Bypass per-cue SQLite translation cache")
    ap.add_argument("--md", action="store_true", help="Also write paired .md checklist")
    add_common_flags(ap, include_hw=False)
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    apply_common_flags(args)

    backend = "apply" if args.translations_json else args.backend
    bilingual = bool(args.bilingual and not args.target_only)
    d_spec = resolve_dialect(args.dialect) if args.dialect else None
    eff_dialect = d_spec["code"] if d_spec else args.dialect

    tag = "bilingual" if bilingual else (eff_dialect or args.target)
    out_path = args.output or default_output(args.input, tag, ".srt")
    refuse_output_is_input(out_path, [args.input], die)
    check_output_writable(out_path, STATE.overwrite, die, dry_run=STATE.dry_run)

    cues = read_srt(args.input)
    glossary: Optional[Dict[str, str]] = read_json(args.glossary) if args.glossary else None
    pre_translations = read_json(args.translations_json) if args.translations_json else None

    if STATE.dry_run:
        return emit_result(
            f"Dry-run: would translate {len(cues)} cue(s) via {backend} -> {out_path}",
            output=out_path,
            verified=None,
            data={"backend": backend, "target": args.target, "dialect": eff_dialect, "bilingual": bilingual, "cue_count": len(cues)},
        )

    needed = (
        ("transformers",) if backend in ("hunyuan", "hunyuanmt")
        else (("openai",) if backend in ("openai", "ollama")
        else (("llama_cpp", "huggingface_hub", "openai") if backend in ("hymt3", "gguf") else ()))
    )
    if needed:
        reexec_rc = maybe_reexec_for_modules(__file__, needed, argv)
        if reexec_rc is not None:
            return reexec_rc
    apply_runtime_env()

    cfg: Dict[str, object] = {
        "quant": args.quant,
        "use_cache": not args.no_cache,
    }
    if args.model:
        cfg["model"] = args.model
    if args.batch_size:
        cfg["batch_size"] = args.batch_size
    if pre_translations is not None:
        cfg["translations"] = pre_translations

    translator = build_translator(backend, cfg)
    try:
        src_texts = [c.text for c in cues]
        translated = translator.translate_batch(
            src_texts,
            source_lang=args.source,
            target_lang=args.target,
            dialect=eff_dialect,
            glossary=glossary,
            use_cache=not args.no_cache,
        )
    finally:
        translator.cleanup()

    out_cues: List[SubtitleCue] = []
    for cue, trans in zip(cues, translated):
        if bilingual:
            if args.format == "brackets":
                out_cues.append(SubtitleCue(cue.index, cue.start, cue.end, f"{cue.text} ({trans})"))
            elif args.format == "slash":
                out_cues.append(SubtitleCue(cue.index, cue.start, cue.end, f"{cue.text} / {trans}"))
            else:
                out_cues.append(SubtitleCue(cue.index, cue.start, cue.end, cue.text, translation=trans))
        else:
            out_cues.append(SubtitleCue(cue.index, cue.start, cue.end, trans))

    write_srt(out_path, out_cues)
    md_out = None
    if args.md:
        md_out = str(Path(out_path).with_suffix(".md"))
        write_markdown_checklist(md_out, out_cues, srt_name=Path(out_path).name, bilingual=bilingual)

    return emit_result(
        f"Translated {len(out_cues)} cue(s) ({backend} -> {eff_dialect or args.target}) -> {out_path}",
        output=out_path,
        verified=True,
        data={"backend": backend, "cue_count": len(out_cues), "bilingual": bilingual, "dialect": eff_dialect, "md": md_out},
    )


if __name__ == "__main__":
    raise SystemExit(main())
