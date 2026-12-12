# Standard Workflows

> **First Principle — Lock the edit before dubbing/subtitling:** Finish `silence` / `cut` / `mashup` timeline edits *before* running `asr`, `translate`, and `tts` whenever possible so subtitle and dub timestamps never drift after re-cuts.

## 1. Auto-Cut from Speech (ASR -> Review/Filter -> Cut)

1. Transcribe with VAD and word timings:
   `python scripts/asr.py input.mp4 --vad --language zh --words --md`
2. Either let the human mark `[x]` in `input.md`, or let the agent select ranges / remove silences:
   - Silence jump-cut: `python scripts/silence.py input.mp4 --edl keep.txt`
   - Word-range cut: `python scripts/cut.py input.mp4 --words input.words.json --word-ranges 0-25,40-85`
3. Verify duration and stream health: `python scripts/check.py input_cut.mp4 --platform douyin`.

## 2. Multi-Clip Mashup with B-Roll & BGM Ducking

1. Probe each source (`probe.py --vfr`) to confirm aspect ratios and frame rates.
2. Dry-run the mashup:
   `python scripts/mashup.py a.mp4 b.mp4 --aspect 9:16 --fit crop --transition fade --broll demo.mp4 --broll-at 4 --music bgm.mp3 --duck --lufs -14 --dry-run --json`
3. Execute and visually inspect with `look.py out.mp4 --tiles 3x2`.

## 3. Cross-Lingual Bilingual Dubbing & Voice Cloning

1. Extract clean 3-10s voice reference:
   `python scripts/voice_clone.py source.mp4 --name speaker --asr`
2. Transcribe and translate:
   `python scripts/asr.py source.mp4 --vad --language en --words`
   `python scripts/translate.py source.srt --backend hunyuan --target zh --bilingual`
3. Synthesize per-cue cloned voice dubs (target-only SRT or main text):
   `python scripts/translate.py source.srt --backend hunyuan --target zh --target-only -o source_zh.srt`
   `python scripts/tts.py --srt source_zh.srt --voice speaker --provider qwen3_tts -o dubs/`
4. Align dubs onto the video timeline (pitch-preserving `librubberband` / `atempo`):
   `python scripts/align.py dub source.mp4 --manifest dubs/manifest.json --keep-bg -o source_dubbed.mp4`
5. Burn bilingual subtitles & verify:
   `python scripts/caption.py source_dubbed.mp4 --srt source_bilingual.srt --mode burn --animate pop -o final.mp4`
   `python scripts/check.py final.mp4 --platform bilibili --content`
   `python scripts/look.py final.mp4 --tiles 3x2`
