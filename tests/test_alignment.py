"""Tests for audio-video track alignment: waveform sync, TTS dub timeline fit, and forced text alignment."""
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


def test_audio_sync_known_offset(tmp_path: Path) -> None:
    # Reference: pulsed tone burst (0.5s tone + 0.5s silence + 0.8s tone + 2.2s silence)
    ref_wav = tmp_path / "ref.wav"
    sec_wav = tmp_path / "sec.wav"
    ref_vid = tmp_path / "ref.mp4"

    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "sine=frequency=500:sample_rate=48000:duration=0.4",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=0.6",
            "-f", "lavfi", "-i", "sine=frequency=750:sample_rate=48000:duration=0.7",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=2.3",
            "-filter_complex", "[0:a][1:a][2:a][3:a]concat=n=4:v=0:a=1[a]",
            "-map", "[a]", str(ref_wav),
        ],
        capture_output=True, check=True,
    )
    # Secondary starts 0.800s LATER => trim first 0.800s from ref_wav
    subprocess.run(
        ["ffmpeg", "-y", "-ss", "0.800", "-i", str(ref_wav), str(sec_wav)],
        capture_output=True, check=True,
    )
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "color=c=black:s=320x240:r=25:d=4.0",
            "-i", str(ref_wav),
            "-c:v", "libx264", "-c:a", "aac", "-shortest", str(ref_vid),
        ],
        capture_output=True, check=True,
    )

    res = _run_tool("align", ["sync", str(ref_vid), str(sec_wav)])
    assert abs(res["offset_seconds"] - 0.800) <= 0.025, f"Got offset {res['offset_seconds']}"
    assert res["confidence"] >= 0.5

    synced_vid = tmp_path / "synced.mp4"
    s_res = _run_tool("align", ["sync", str(ref_vid), str(sec_wav), "--replace-audio", "-o", str(synced_vid)])
    assert s_res["verified"] is True
    assert synced_vid.exists()


def test_dub_timeline_alignment_and_overflow_detection(tmp_path: Path) -> None:
    vid = tmp_path / "base.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "color=c=darkblue:s=320x240:r=25:d=6.0",
            "-f", "lavfi", "-i", "sine=frequency=300:sample_rate=48000:duration=6.0",
            "-c:v", "libx264", "-c:a", "aac", str(vid),
        ],
        capture_output=True, check=True,
    )
    srt_p = tmp_path / "dub.srt"
    srt_p.write_text(
        "1\n00:00:00,500 --> 00:00:02,000\n短句配音\n\n"
        "2\n00:00:03,000 --> 00:00:03,800\n这是一句故意很长很长用来测试超长溢出告警的配音文本内容\n\n"
        "3\n00:00:03,900 --> 00:00:05,200\n下一句紧随其后\n",
        encoding="utf-8",
    )
    dub_dir = tmp_path / "dub_parts"
    t_res = _run_tool("tts", [
        "--srt", str(srt_p), "--provider", "mock", "--provider-mode", "direct", "-o", str(dub_dir),
    ])
    assert t_res["verified"] is True
    assert t_res["count"] == 3

    # Make cue 1 (0.5-2.0s, next cue at 3.0s => avail=2.45s) slightly longer than strict_dur (1.5s) -> tempo must remain 1.0
    wav1 = dub_dir / "0001.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=320:sample_rate=24000:duration=1.9", str(wav1)],
        capture_output=True, check=True,
    )
    # Make the second WAV artificially longer (2.2s for 0.8s window) to exercise tempo fitting + overflow flag
    long_wav = dub_dir / "0002.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=350:sample_rate=24000:duration=2.2", str(long_wav)],
        capture_output=True, check=True,
    )

    dubbed = tmp_path / "dubbed.mp4"
    a_res = _run_tool("align", [
        "dub", str(vid), "--srt", str(srt_p), "--audio-dir", str(dub_dir),
        "--keep-bg", "--bg-duck", "--max-tempo", "1.25", "-o", str(dubbed),
    ])
    assert a_res["verified"] is True
    assert a_res["aligned"][0]["tempo"] == 1.0
    assert len(a_res["overflow_segments"]) == 1
    assert dubbed.exists()


def test_dub_batch_mixing_over_20_cues(tmp_path: Path) -> None:
    vid = tmp_path / "long_base.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "color=c=black:s=320x240:r=25:d=12.0",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=12.0",
            "-c:v", "libx264", "-c:a", "aac", str(vid),
        ],
        capture_output=True, check=True,
    )
    srt_lines = []
    for i in range(1, 25):
        s = (i - 1) * 0.45
        e = s + 0.4
        srt_lines.append(f"{i}\n00:00:{s:06.3f}".replace(".", ",") + " --> " + f"00:00:{e:06.3f}".replace(".", ",") + "\n短句\n")
    srt_p = tmp_path / "many.srt"
    srt_p.write_text("\n".join(srt_lines), encoding="utf-8")

    dub_dir = tmp_path / "many_dubs"
    _run_tool("tts", ["--srt", str(srt_p), "--provider", "mock", "--provider-mode", "direct", "-o", str(dub_dir)])
    out = tmp_path / "many_dubbed.mp4"
    res = _run_tool("align", ["dub", str(vid), "--srt", str(srt_p), "--audio-dir", str(dub_dir), "-o", str(out)])
    assert res["verified"] is True
    assert len(res["aligned"]) == 24
    assert out.exists()


def test_forced_text_alignment_with_words_json(tmp_path: Path) -> None:
    audio = tmp_path / "speech.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000:duration=4.0", str(audio)],
        capture_output=True, check=True,
    )
    words_p = tmp_path / "words.json"
    words_p.write_text(json.dumps({
        "words": [
            {"word": "hello", "start": 0.2, "end": 0.6},
            {"word": "world", "start": 0.6, "end": 1.1},
            {"word": "welcome", "start": 1.8, "end": 2.4},
            {"word": "home", "start": 2.4, "end": 3.0},
        ]
    }), encoding="utf-8")
    script_p = tmp_path / "script.txt"
    script_p.write_text("Hello world\nWelcome home\n", encoding="utf-8")

    out_srt = tmp_path / "aligned.srt"
    res = _run_tool("align", ["text", str(audio), "--script", str(script_p), "--words", str(words_p), "-o", str(out_srt)])
    assert res["verified"] is True
    assert res["cue_count"] == 2
    srt_txt = out_srt.read_text(encoding="utf-8")
    assert "Hello world" in srt_txt
    assert "Welcome home" in srt_txt
