"""Tests for translation backends, voice reference extraction, and TTS worker lifecycle."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "skills" / "clipperx" / "scripts"


def _run_tool(script: str, args: list[str]) -> dict:
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / f"{script}.py"), *args, "--json"],
        capture_output=True, text=True, encoding="utf-8",
    )
    if proc.returncode != 0:
        raise AssertionError(f"{script}.py failed ({proc.returncode}):\n{proc.stdout}\n{proc.stderr}")
    return json.loads(proc.stdout)


def test_translate_bilingual_glossary_and_formats(tmp_path: Path) -> None:
    srt_in = tmp_path / "en.srt"
    srt_in.write_text(
        "1\n00:00:01,000 --> 00:00:03,000\nHello clipperX world.\n\n"
        "2\n00:00:04,000 --> 00:00:06,000\nThank you for watching.\n",
        encoding="utf-8",
    )
    glossary_p = tmp_path / "glossary.json"
    glossary_p.write_text(json.dumps({"clipperX": "智剪X"}), encoding="utf-8")

    out_bi = tmp_path / "bi.srt"
    res = _run_tool("translate", [
        str(srt_in), "--backend", "mock", "--target", "zh",
        "--glossary", str(glossary_p), "--md", "-o", str(out_bi),
    ])
    assert res["verified"] is True
    assert res["cue_count"] == 2
    bi_txt = out_bi.read_text(encoding="utf-8")
    assert "智剪X" in bi_txt
    assert (tmp_path / "bi.md").exists()

    out_local = tmp_path / "local.srt"
    res_l = _run_tool("translate", [
        str(srt_in), "--backend", "local", "--target-only", "-o", str(out_local),
    ])
    assert res_l["bilingual"] is False
    assert "你好" in out_local.read_text(encoding="utf-8")


def test_voice_clone_profile_and_tts_worker_lifecycle(tmp_path: Path) -> None:
    src_vid = tmp_path / "speaker.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "color=c=black:s=320x240:r=25:d=5.0",
            "-f", "lavfi", "-i", "sine=frequency=330:sample_rate=48000:duration=5.0",
            "-c:v", "libx264", "-c:a", "aac", str(src_vid),
        ],
        capture_output=True, check=True,
    )

    voices_dir = tmp_path / "voices"
    vc_res = _run_tool("voice_clone", [
        str(src_vid), "--name", "host_test", "--duration", "4.0",
        "--ref-text", "这是一个测试音色样本", "--out-dir", str(voices_dir),
    ])
    assert vc_res["verified"] is True
    profile_p = Path(vc_res["output"])
    assert profile_p.exists()

    list_res = _run_tool("voice_clone", ["--list", "--out-dir", str(voices_dir)])
    assert len(list_res["profiles"]) == 1

    # Exercise auto-managed background HTTP worker mode with mock provider
    out_wav = tmp_path / "cloned_long.wav"
    long_text = "第一句话用来测试长文本自动切分功能。第二句话继续验证语音克隆以及本地 Worker 复用效果！"
    try:
        tts_res = _run_tool("tts", [
            "--text", long_text,
            "--voice", str(profile_p),
            "--provider", "mock",
            "--provider-mode", "worker",
            "--idle-ttl", "30",
            "-o", str(out_wav),
        ])
        assert tts_res["verified"] is True
        assert out_wav.exists() and tts_res["probe"]["duration"] > 0.5
    finally:
        stop_res = _run_tool("tts", ["--provider", "mock", "--stop-worker"])
        assert stop_res["verified"] is True


def test_wrap_cjk_text_no_token_duplication() -> None:
    sys.path.insert(0, str(SCRIPTS_DIR))
    from _common.srt_io import SubtitleCue, build_ass_subtitles, wrap_cjk_text

    text = "It's hard to give advice, at least as hard as to take advice."
    wrapped = wrap_cjk_text(text, max_em=20.0, max_lines=2)
    assert " ".join(wrapped.splitlines()) == text
    assert "hardhard" not in wrapped

    ass = build_ass_subtitles(
        [SubtitleCue(1, 0.0, 3.0, text, translation="给出建议很难。")],
        play_res_x=1280,
        play_res_y=720,
        font_size=35,
        secondary_font_size=25,
        position="top",
    )
    assert r"\N{\rTrans}" in ass
    assert ",8," in ass


def test_dialects_cache_apply_vad_merge_and_tts_adapters(tmp_path: Path) -> None:
    """Verify dialect registry, apply-JSON translation, SQLite cue cache, VAD window merge, and TTS adapters."""
    sys.path.insert(0, str(SCRIPTS_DIR))
    from _ai.asr_engine import _merge_speech_spans
    from _ai.tts.adapters import CosyVoiceProvider, IndexTTS2Provider, Qwen3TTSProvider
    from _ai.tts.base import TTSRequest
    from _ai.translator_engine import BaseTranslator, _CueTranslationCache, _parse_numbered_lines, resolve_target_label
    from _common.dialects import resolve_dialect

    # 1. Canonical dialect resolution & translation target labels
    assert resolve_dialect("粤语")["code"] == "yue"
    assert resolve_dialect("四川话")["code"] == "sichuan"
    assert resolve_dialect("东北话")["code"] == "dongbei"
    assert "Cantonese" in resolve_target_label("yue")
    assert "Sichuanese" in resolve_target_label("zh", "四川话")

    # 2. VAD chunk merging caps windows at <=28s while consolidating short pauses
    raw_vad = [
        {"start": 0, "end": 4 * 16000},
        {"start": 5 * 16000, "end": 12 * 16000},
        {"start": 13 * 16000, "end": 22 * 16000},
        {"start": 23 * 16000, "end": 34 * 16000},
    ]
    spans = _merge_speech_spans(raw_vad, 40 * 16000, 16000)
    assert len(spans) == 2
    assert all((e - s) <= 28.5 * 16000 for s, e in spans)

    # 3. Apply-JSON backend & numbered output parser
    assert _parse_numbered_lines("[1] 你好\n2. 世界") == {1: "你好", 2: "世界"}
    srt_in = tmp_path / "en2.srt"
    srt_in.write_text(
        "1\n00:00:00,000 --> 00:00:02,000\nGood morning.\n\n"
        "2\n00:00:02,500 --> 00:00:04,500\nHave a nice day.\n",
        encoding="utf-8",
    )
    tr_json = tmp_path / "trans.json"
    tr_json.write_text(json.dumps(["早安。", "祝你今天愉快。"], ensure_ascii=False), encoding="utf-8")
    out_apply = tmp_path / "applied_bi.srt"
    res_ap = _run_tool("translate", [str(srt_in), "--translations-json", str(tr_json), "--dialect", "粤语", "-o", str(out_apply)])
    assert res_ap["verified"] is True
    assert res_ap["backend"] == "apply"
    assert res_ap["dialect"] == "yue"
    assert "祝你今天愉快。" in out_apply.read_text(encoding="utf-8")

    # 4. SQLite cue translation cache hit + glossary invalidation
    calls: list[list[str]] = []

    class CountingTranslator(BaseTranslator):
        name = "counting"

        def _translate_uncached(self, texts, *, source_lang="auto", target_lang="zh", dialect=None, glossary=None):
            calls.append(list(texts))
            return [f"T:{t}" for t in texts]

    db_file = tmp_path / "cue_cache.sqlite3"
    ct = CountingTranslator({"cache_db": db_file})
    r1 = ct.translate_batch(["hello", "world"], target_lang="zh")
    r2 = ct.translate_batch(["hello", "new line"], target_lang="zh")
    assert r1 == ["T:hello", "T:world"]
    assert r2 == ["T:hello", "T:new line"]
    assert calls == [["hello", "world"], ["new line"]]
    # Changing glossary invalidates cache
    ct.translate_batch(["hello"], target_lang="zh", glossary={"hello": "hi"})
    assert calls[-1] == ["hello"]
    assert _CueTranslationCache(db_file).path.exists()

    # 5. Voice profile dialect inheritance into tts.py
    vid = tmp_path / "spk_yue.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-nostdin",
            "-f", "lavfi", "-i", "color=c=black:s=320x240:r=25:d=3.0",
            "-f", "lavfi", "-i", "sine=frequency=330:sample_rate=48000:duration=3.0",
            "-c:v", "libx264", "-c:a", "aac", str(vid),
        ],
        capture_output=True, check=True,
    )
    vdir = tmp_path / "voices_d"
    vc_d = _run_tool("voice_clone", [
        str(vid), "--name", "yue_spk", "--dialect", "粤语",
        "--ref-text", "今日天气唔错", "--out-dir", str(vdir),
    ])
    assert vc_d["profile"]["dialect"] == "yue"
    prof_path = Path(vc_d["output"])

    wav_d = tmp_path / "dub_yue.wav"
    tts_d = _run_tool("tts", [
        "--text", "大家好", "--voice", str(prof_path), "--provider", "mock",
        "--provider-mode", "direct", "-o", str(wav_d),
    ])
    assert tts_d["verified"] is True

    # 6. Adapter dialect/quality/duration unit behaviors with lightweight mocks
    qp = Qwen3TTSProvider({})
    assert qp._resolve_model_id("1.7b") == "Qwen/Qwen3-TTS-12Hz-1.7B-Base"
    q_instr = qp._merge_dialect_instruct(TTSRequest(text="hi", output_wav="x.wav", dialect="四川话", instruct="开心点"))
    assert "四川话" in (q_instr or "") and "开心点" in (q_instr or "")

    class FakeCosyEngine:
        sample_rate = 24000

        def __init__(self) -> None:
            self.calls: list[tuple] = []

        def inference_instruct2(self, text, instruct, ref_audio, stream=False):
            import torch
            self.calls.append((text, instruct, ref_audio))
            return [{"tts_speech": torch.zeros((1, 2400))}]

    cp = CosyVoiceProvider({})
    fake_cosy = FakeCosyEngine()
    cp._engine = fake_cosy
    c_wav = tmp_path / "cosy.wav"
    cp.synthesize(TTSRequest(text="食咗饭未", output_wav=str(c_wav), ref_audio=vc_d["profile"]["ref_audio"], dialect="粤语"))
    assert len(fake_cosy.calls) == 1
    assert "请用广东话表达。" in fake_cosy.calls[0][1]

    class FakeIndexEngine:
        def __init__(self) -> None:
            self.kwargs: dict = {}

        def infer(self, spk_audio_prompt, text, output_path, target_duration=None, **kw):
            self.kwargs = {"target_duration": target_duration, **kw}
            import wave
            with wave.open(output_path, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(24000)
                wf.writeframes(b"\x00\x00" * 2400)

    ip = IndexTTS2Provider({})
    fake_idx = FakeIndexEngine()
    ip._engine = fake_idx
    i_wav = tmp_path / "idx.wav"
    ip.synthesize(TTSRequest(text="测试", output_wav=str(i_wav), ref_audio=vc_d["profile"]["ref_audio"], target_duration=2.4))
    assert fake_idx.kwargs["target_duration"] == 2.4

