# Audio-Video Alignment Reference

`scripts/align.py` unifies three alignment workflows:

## 1. Multi-Track Audio Sync (`align.py sync REF SECOND`)

- Decodes 8 kHz mono PCM from both inputs and computes mean-removed RMS envelopes.
- Runs FFT cross-correlation (`20 ms` coarse grid) followed by `2 ms` local refinement.
- Positive `offset_seconds` means `SECOND` started **later** than `REF` (delayed by `adelay` to match `REF`).
- Negative `offset_seconds` means `SECOND` started **earlier** than `REF` (trimmed at head via `atrim`).
- Pass `--fix-drift` on long takes (> 20 s) to measure tail lag and compensate linear clock drift.

## 2. TTS Dub Timeline Alignment (`align.py dub VIDEO`)

- Consumes `tts.py --srt ...` output (`manifest.json` or `--srt` + `--audio-dir`).
- Places each synthesized segment at its subtitle `start` via `adelay`.
- Borrows silent gap before the next cue (`avail_dur`) before speeding up speech, keeping `1.0x` natural cadence whenever the synthesized clip fits without colliding with the next cue; when faster pacing is still needed, applies pitch-preserving tempo scaling (`rubberband` when available, otherwise `atempo`) up to `--max-tempo` (default `1.25x`).
- Lines exceeding `--max-tempo` even after borrowing silent gap before the next cue are reported in `overflow_segments` so the agent can tighten the translation or adjust video pacing.
- Pass `--keep-bg` to retain attenuated original audio (`--bg-volume`, default `-18dB`), and add `--bg-duck` to automatically duck original audio while dubbing speaks.
- Long videos (> 20 cues) are automatically mixed hierarchically in batches to avoid command-line length limits.

## 3. Forced Text-to-Audio Alignment (`align.py text AUDIO --script SCRIPT.txt`)

- Uses word-level timestamps (`--words` or fresh ASR) and `difflib.SequenceMatcher` over CJK character / Latin word tokens to align arbitrary narration scripts into a clean `.srt`.
