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

