"""End-to-end media editing, mashup, captioning, checking, and standalone distribution tests."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = REPO_ROOT / "skills" / "clipperx"
SCRIPTS_DIR = SKILL_DIR / "scripts"


def _run_tool(script: str, args: list[str], *, check: bool = True, scripts_dir: Path = SCRIPTS_DIR) -> dict:
    proc = subprocess.run(
        [sys.executable, str(scripts_dir / f"{script}.py"), *args, "--json"],
        capture_output=True, text=True, encoding="utf-8",
    )
    if check and proc.returncode != 0:
        raise AssertionError(f"{script}.py failed ({proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return json.loads(proc.stdout)


def _make_clip(path: Path, *, dur: float = 2.0, freq: int = 440, color: str = "blue", size: str = "640x360") -> None:
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", f"color=c={color}:s={size}:r=30:d={dur}",
            "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000:d={dur}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ac", "2",
            str(path),
        ],
        capture_output=True, check=True,
    )


def test_cut_srt_md_and_words(tmp_path: Path) -> None:
    vid = tmp_path / "talk.mp4"
    _make_clip(vid, dur=3.0)

    srt_p = tmp_path / "talk.srt"
    srt_p.write_text(
        "1\n00:00:00,000 --> 00:00:00,900\nFirst sentence.\n\n"
        "2\n00:00:01,500 --> 00:00:02,600\nSecond sentence.\n",
        encoding="utf-8",
    )
    md_p = tmp_path / "talk.md"
    md_p.write_text(
        "- [x] <-- Mark if you are done editing.\n"
        "- [ ] [1,00:00] First sentence.\n"
        "- [x] [2,00:01] Second sentence.\n",
        encoding="utf-8",
    )
    out_md_cut = tmp_path / "talk_md_cut.mp4"
    res = _run_tool("cut", [str(vid), "--srt", str(srt_p), "--md", str(md_p), "--accurate", "-o", str(out_md_cut)])
    assert res["verified"] is True
    assert 0.9 <= res["probe"]["duration"] <= 1.3

    words_p = tmp_path / "words.json"
    words_p.write_text(json.dumps({
        "words": [
            {"word": "hello", "start": 0.2, "end": 0.7},
            {"word": "world", "start": 0.7, "end": 1.4},
            {"word": "skip", "start": 1.6, "end": 2.2},
        ]
    }), encoding="utf-8")
    out_word_cut = tmp_path / "talk_word_cut.mp4"
    res_w = _run_tool("cut", [str(vid), "--words", str(words_p), "--word-ranges", "0-1", "--accurate", "-o", str(out_word_cut)])
    assert res_w["verified"] is True
    assert 1.0 <= res_w["probe"]["duration"] <= 1.5


def test_silence_and_scenes(tmp_path: Path) -> None:
    # Build 1s tone + 1.2s silence + 1s tone
    vid = tmp_path / "pauses.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=3.2",
            "-f", "lavfi", "-i", "sine=frequency=520:sample_rate=48000:duration=1.0",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=1.2",
            "-f", "lavfi", "-i", "sine=frequency=660:sample_rate=48000:duration=1.0",
            "-filter_complex", "[1:a][2:a][3:a]concat=n=3:v=0:a=1[aout]",
            "-map", "0:v", "-map", "[aout]", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            str(vid),
        ],
        capture_output=True, check=True,
    )
    out_ns = tmp_path / "pauses_cut.mp4"
    edl = tmp_path / "keep.txt"
    res = _run_tool("silence", [str(vid), "--min-silence", "0.7", "--margin", "0.1", "--edl", str(edl), "-o", str(out_ns)])
    assert res["verified"] is True
    assert res["probe"]["duration"] < 2.6
    assert edl.exists()

    beats_p = tmp_path / "beats.json"
    sc_res = _run_tool("scenes", [str(vid), "--highlights", "2", "--target", "2.0", "--beats", str(beats_p)])
    assert len(sc_res["scenes"]) >= 1
    assert beats_p.exists()


def test_mashup_caption_check_look_and_render(tmp_path: Path) -> None:
    a = tmp_path / "a.mp4"
    b = tmp_path / "b.mp4"
    broll = tmp_path / "broll.mp4"
    bgm = tmp_path / "bgm.wav"
    _make_clip(a, dur=2.0, freq=440, color="navy", size="640x360")
    _make_clip(b, dur=2.0, freq=550, color="darkgreen", size="360x640")
    _make_clip(broll, dur=1.0, freq=660, color="red", size="640x360")
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=220:sample_rate=48000:duration=5", str(bgm)],
                   capture_output=True, check=True)

    mashed = tmp_path / "mashed.mp4"
    m_res = _run_tool("mashup", [
        str(a), str(b), "--aspect", "9:16", "--width", "540", "--fit", "crop", "--crop-anchor", "left",
        "--transition", "fade", "--transition-duration", "0.4",
        "--broll", str(broll), "--broll-at", "1.0", "--broll-duration", "0.8", "--broll-audio", "mix",
        "--music", str(bgm), "--music-fade-out", "1.2", "--duck", "--lufs", "-14",
        "-o", str(mashed),
    ])
    assert m_res["verified"] is True
    assert m_res["probe"]["video"]["width"] == 540
    assert m_res["probe"]["video"]["height"] == 960

    srt_p = tmp_path / "bi.srt"
    srt_p.write_text("1\n00:00:00,200 --> 00:00:02,000\nHello clipperX\n你好，智能剪辑助手\n", encoding="utf-8")
    captioned = tmp_path / "captioned.mp4"
    c_res = _run_tool("caption", [str(mashed), "--srt", str(srt_p), "--mode", "burn", "--position", "top", "--animate", "pop", "-o", str(captioned)])
    assert c_res["verified"] is True

    muxed = tmp_path / "muxed.mp4"
    mx_res = _run_tool("caption", [str(mashed), "--srt", str(srt_p), "--mode", "mux", "-o", str(muxed)])
    assert mx_res["verified"] is True
    assert mx_res["probe"]["subtitle_streams"] == 1

    sheet = tmp_path / "sheet.png"
    lk_res = _run_tool("look", [str(captioned), "--tiles", "2x2", "--width", "240", "-o", str(sheet)])
    assert lk_res["verified"] is True
    assert sheet.exists() and sheet.stat().st_size > 500

    chk_res = _run_tool("check", [str(captioned), "--platform", "douyin", "--content"], check=False)
    assert "rows" in chk_res

    # Declarative render.py with caching & file-fingerprint invalidation
    proj_p = tmp_path / "project.json"
    render_out = tmp_path / "rendered.mp4"
    cache_dir = tmp_path / "cache"
    proj_p.write_text(json.dumps({
        "output": str(render_out),
        "clips": [{"src": str(a), "in": "0", "out": "1.5"}],
        "mashup": {"aspect": "9:16", "fit": "pad", "lufs": -14},
        "captions": {"srt": str(srt_p), "mode": "burn"},
    }), encoding="utf-8")
    r_res = _run_tool("render", [str(proj_p), "--cache-dir", str(cache_dir), "--overwrite"])
    assert r_res["verified"] is True
    assert render_out.exists()
    first_cap_stage = [s["output"] for s in r_res["stages"] if s["stage"] == "captions"][0]

    # Modifying SRT must invalidate caption stage hash
    srt_p.write_text("1\n00:00:00,200 --> 00:00:02,000\nUpdated line\n更新后的字幕\n", encoding="utf-8")
    r_res2 = _run_tool("render", [str(proj_p), "--cache-dir", str(cache_dir), "--overwrite"])
    second_cap_stage = [s["output"] for s in r_res2["stages"] if s["stage"] == "captions"][0]
    assert first_cap_stage != second_cap_stage


def test_standalone_skill_copy_works(tmp_path: Path) -> None:
    """Copying skills/clipperx alone outside the repo must run with zero repo dependencies."""
    copied = tmp_path / "isolated_clipperx"
    shutil.copytree(SKILL_DIR, copied, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))

    doc = _run_tool("_contract", ["doctor"], scripts_dir=copied / "scripts")
    assert doc["ok"] is True

    vid = tmp_path / "probe_me.mp4"
    _make_clip(vid, dur=1.0)
    p_res = _run_tool("probe", [str(vid)], scripts_dir=copied / "scripts")
    assert p_res["verified"] is True


def test_editor_workflow_hdr_speed_srt_edl_broll_beats_box_frame_and_batch(tmp_path: Path) -> None:
    """Verify P0+P1+P2 video-editor workflow upgrades end-to-end offline."""
    sys.path.insert(0, str(SCRIPTS_DIR))
    from _common.srt_io import read_srt

    # 1. HDR synthetic clip -> cut with --speed 1.5, --lufs -16, --srt-map/--srt-out, --cmx-edl
    hdr_vid = tmp_path / "hdr_src.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-nostdin",
            "-f", "lavfi", "-i", "color=c=white:s=320x240:r=30:d=3.0,format=yuv420p10le,setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:d=3.0",
            "-c:v", "libx264", "-pix_fmt", "yuv420p10le",
            "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc",
            "-c:a", "aac", "-ac", "2", str(hdr_vid),
        ],
        capture_output=True, check=True,
    )
    src_srt = tmp_path / "src.srt"
    src_srt.write_text(
        "1\n00:00:00,000 --> 00:00:00,800\nIntro line\n\n"
        "2\n00:00:01,500 --> 00:00:02,700\nKept line\n",
        encoding="utf-8",
    )
    cut_hdr = tmp_path / "hdr_cut.mp4"
    srt_retimed = tmp_path / "hdr_retimed.srt"
    cmx_edl = tmp_path / "rough.edl"
    c_res = _run_tool("cut", [
        str(hdr_vid), "--segments", "0:01.5-0:03.0", "--speed", "1.5",
        "--lufs", "-16", "--srt-map", str(src_srt), "--srt-out", str(srt_retimed),
        "--cmx-edl", str(cmx_edl), "-o", str(cut_hdr),
    ])
    assert c_res["verified"] is True
    assert 0.85 <= c_res["probe"]["duration"] <= 1.25
    assert c_res["probe"]["video"]["pix_fmt"] == "yuv420p"
    assert c_res["probe"]["video"]["is_hdr"] is False

    remapped_cues = read_srt(srt_retimed)
    assert len(remapped_cues) == 1
    assert remapped_cues[0].text == "Kept line"
    assert remapped_cues[0].start == 0.0
    assert 0.75 <= remapped_cues[0].end <= 0.85

    edl_txt = cmx_edl.read_text(encoding="utf-8")
    assert "TITLE:" in edl_txt and "FCM: NON-DROP FRAME" in edl_txt and "001  AX" in edl_txt

    # 2. Multi-B-roll manifest + BGM start/fade-in + beats-json + boxed ASS + cover frame extraction
    clip1 = tmp_path / "c1.mp4"
    clip2 = tmp_path / "c2.mp4"
    b1 = tmp_path / "b1.mp4"
    b2 = tmp_path / "b2.mp4"
    bgm = tmp_path / "music.wav"
    _make_clip(clip1, dur=2.0, freq=330, color="navy", size="320x240")
    _make_clip(clip2, dur=2.0, freq=440, color="teal", size="320x240")
    _make_clip(b1, dur=1.0, freq=660, color="red", size="320x240")
    _make_clip(b2, dur=1.0, freq=770, color="green", size="320x240")
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-nostdin", "-f", "lavfi", "-i", "sine=frequency=220:sample_rate=48000:duration=6", str(bgm)],
        capture_output=True, check=True,
    )
    manifest_p = tmp_path / "brolls.json"
    manifest_p.write_text(json.dumps([
        {"path": str(b1), "start": "0.1", "duration": 0.6, "audio": "a"},
        {"path": str(b2), "start": "1.0", "duration": 0.6, "audio": "mix"},
    ]), encoding="utf-8")
    beats_p = tmp_path / "beats.json"
    beats_p.write_text(json.dumps({"beats": [0.2, 1.0, 2.0, 2.9]}), encoding="utf-8")

    mashed = tmp_path / "beat_mash.mp4"
    m_res = _run_tool("mashup", [
        str(clip1), str(clip2),
        "--broll-manifest", str(manifest_p),
        "--music", str(bgm), "--music-start", "1.0", "--music-fade-in", "0.3", "--music-fade-out", "0.4",
        "--beats-json", str(beats_p), "-o", str(mashed),
    ])
    assert m_res["verified"] is True
    assert m_res["broll_count"] == 2
    assert m_res["beat_synced"] is True
    assert 1.4 <= m_res["probe"]["duration"] <= 2.3

    box_cap = tmp_path / "box_cap.mp4"
    cap_res = _run_tool("caption", [str(mashed), "--srt", str(srt_retimed), "--style", "box", "-o", str(box_cap)])
    assert cap_res["verified"] is True

    frame_png = tmp_path / "cover.png"
    fr_res = _run_tool("look", [str(box_cap), "--frame", "0.3", "-o", str(frame_png)])
    assert fr_res["verified"] is True
    assert frame_png.exists() and frame_png.stat().st_size > 200

    # 3. Batch silence mode
    batch_dir = tmp_path / "batch_in"
    batch_dir.mkdir()
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-nostdin",
            "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=2.8",
            "-f", "lavfi", "-i", "sine=frequency=520:sample_rate=48000:duration=0.8",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=1.2",
            "-f", "lavfi", "-i", "sine=frequency=660:sample_rate=48000:duration=0.8",
            "-filter_complex", "[1:a][2:a][3:a]concat=n=3:v=0:a=1[aout]",
            "-map", "0:v", "-map", "[aout]", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            str(batch_dir / "clip_a.mp4"),
        ],
        capture_output=True, check=True,
    )
    b_res = _run_tool("batch", [str(batch_dir), "--mode", "silence", "--lufs", "-16"])
    assert b_res["verified"] is True
    assert len(b_res["actions"]) == 1
    assert (batch_dir / "clip_a_nosilence.mp4").exists()
