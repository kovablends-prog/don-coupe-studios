#!/usr/bin/env python3
"""End-to-end test of the streaming pipeline (no GUI needed).

Needs: an X display (Xvfb is fine), an open X window and a local RTMP ingest.
Environment:
  DISPLAY          X display to capture (default :99)
  DCS_RTMP_URL     RTMP server base URL (default rtmp://127.0.0.1:1935/live)
  DCS_STREAM_KEY   stream key (default dcstest)
  DCS_FFMPEG       ffmpeg binary (default ffmpeg)
  DCS_FFPROBE      ffprobe binary (default ffprobe, optional)

Checks:
  * VAAPI probe falls back to libx264 when there is no render node
  * stream goes live, telemetry reports fps / bitrate / RAM
  * the encoder is paced to real time (no startup burst)
  * Desktop -> Picture -> App Window -> Desktop switches keep the SAME encoder
    process and PID (RTMP connection stays up)
  * the RTMP output really is H.264 + AAC at 720x1280, then 1280x720 after the
    aspect switch
  * bitrate change restarts only the encoder and stays live
  * preview source produces frames and Low-RAM mode stops it
  * stop_stream leaves no FFmpeg child behind
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from don_coupe import capture, ffmpeg_cmd, telemetry  # noqa: E402
from don_coupe.config import Config  # noqa: E402
from don_coupe.engine import StudioEngine, StudioError  # noqa: E402

FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("PASS  " if cond else "FAIL  ") + name + (f"  [{detail}]" if detail else ""), flush=True)
    if not cond:
        FAILS.append(name)


def wait_for(cond, timeout: float, desc: str, interval: float = 0.2):
    end = time.time() + timeout
    while time.time() < end:
        value = cond()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError("timeout waiting for: " + desc)


def ffmpeg_baseline_mb(ffmpeg: str) -> float:
    """RSS of one bare FFmpeg process doing nothing.  Some builds (for example
    the one in a minimal cloud image) map about 200 MB of libraries, so the
    studio's memory check adds this baseline for every FFmpeg child."""
    proc = subprocess.Popen([ffmpeg, "-hide_banner", "-loglevel", "error", "-re", "-f", "lavfi", "-i",
                             "color=c=black:s=256x256:r=10:d=5", "-f", "null", "-"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(0.6)
        rss = telemetry._rss_kb(proc.pid) / 1024.0
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
    return round(rss, 1)


def ffprobe_stream(url: str) -> dict:
    ffprobe = os.environ.get("DCS_FFPROBE", "ffprobe")
    cmd = [ffprobe, "-v", "error", "-rtmp_live", "live", "-show_entries",
           "stream=codec_type,codec_name,width,height,channels,sample_rate", "-of", "json", url]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=25)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip()[:300])
    return json.loads(res.stdout)


def main() -> int:
    display = os.environ.get("DISPLAY", ":99")
    rtmp_base = os.environ.get("DCS_RTMP_URL", "rtmp://127.0.0.1:1935/live")
    key = os.environ.get("DCS_STREAM_KEY", "dcstest")
    ffmpeg = os.environ.get("DCS_FFMPEG", "ffmpeg")
    live_url = rtmp_base.rstrip("/") + "/" + key

    print("display:", display, "| rtmp:", live_url, "| ffmpeg:", ffmpeg)
    os.environ["DISPLAY"] = display

    size = capture.screen_size(display)
    check("screen size readable", bool(size), str(size))

    tmp = tempfile.mkdtemp(prefix="dcs-test-")
    os.environ["DCS_CONFIG_DIR"] = tmp
    os.environ["DCS_PICTURES_DIR"] = os.path.join(tmp, "pictures")
    cfg = Config(tmp)
    cfg["server_url"] = rtmp_base
    cfg["stream_key"] = key
    cfg["aspect"] = "9:16"
    cfg["bitrate"] = 2500
    cfg["vaapi"] = True
    cfg["display"] = display
    cfg["bridge"] = "udp"
    cfg["low_ram"] = True
    cfg["chat_enabled"] = False
    cfg.save()

    engine = StudioEngine(cfg, ffmpeg=ffmpeg)
    print("vaapi probe:", ffmpeg_cmd.probe_vaapi(ffmpeg, cfg["vaapi_device"]), "| v4l2 loopback:",
          ffmpeg_cmd.find_v4l2_loopback())
    print("pulse sources:", engine.pulse.capture_sources())

    # error handling: missing key / bad URL
    cfg["stream_key"] = ""
    try:
        engine.start_stream()
        check("empty key rejected", False)
    except StudioError as exc:
        check("empty key rejected", "key" in str(exc).lower(), str(exc))
    cfg["stream_key"] = key
    cfg["server_url"] = "http://example.com"
    try:
        engine.start_stream()
        check("bad URL rejected", False)
    except StudioError as exc:
        check("bad URL rejected", "rtmp" in str(exc).lower(), str(exc))
    cfg["server_url"] = rtmp_base

    # ---- go live -----------------------------------------------------------
    t0 = time.time()
    engine.start_stream()
    print(f"start_stream took {time.time() - t0:.2f}s")
    s = engine.state_snapshot()
    check("stream is live", s["live"] is True)
    check("encoder uses libx264 fallback (no /dev/dri here)", s["encoder"] == "x264", str(s["encoder"]))
    check("first scene is desktop", s["scene"]["type"] == "desktop")
    pid1 = engine.encoder.pid
    print("encoder pid:", pid1)
    enc_cmd = " ".join(engine.encoder.args) if engine.encoder and isinstance(engine.encoder.args, list) else ""
    print("encoder cmd:", " ".join(enc_cmd.split())[:700])
    feeder_cmd = engine.feeder.args if engine.feeder and isinstance(engine.feeder.args, list) else []
    print("feeder cmd:", " ".join(feeder_cmd)[:700])
    check("feeder scales and pads without distortion",
          "force_original_aspect_ratio=decrease" in " ".join(feeder_cmd) and "pad=720:1280" in " ".join(feeder_cmd))
    check("encoder uses libx264 ultrafast zerolatency",
          "-preset ultrafast" in enc_cmd and "-tune zerolatency" in enc_cmd and "h264_vaapi" not in enc_cmd)

    def frames() -> int:
        return int(engine.progress_reader.latest().get("frame", 0)) if engine.progress_reader else 0

    prog = wait_for(lambda: engine.progress_reader.latest() if frames() > 5 else None, 15, "encoder progress frames", 0.25)
    print("progress after desktop start:", prog)
    check("encoder reports frames", prog.get("frame", 0) > 5, str(prog))
    time.sleep(1.5)
    st = engine.state_snapshot()["status"]
    print("telemetry:", st)
    check("fps reported", st["fps"] > 0, str(st["fps"]))
    check("encoder is paced near real time (fps not far above 30)", 0 < st["fps"] <= 36, str(st["fps"]))
    check("bitrate reported", st["bitrate_kbps"] > 100, str(st["bitrate_kbps"]))
    baseline = ffmpeg_baseline_mb(ffmpeg)
    print(f"bare FFmpeg baseline RSS on this machine: {baseline} MB per process")
    if baseline < 80:
        ram_limit = 400.0
    else:
        # unusally heavy FFmpeg build: allow the two bare FFmpeg processes plus 200 MB of studio overhead
        ram_limit = baseline * 2 + 200.0
    check(f"studio RAM below limit ({ram_limit:.0f} MB; target 400 MB on a normal system)",
          0 < st["ram_mb"] < ram_limit, f"{st['ram_mb']} MB with FFmpeg baseline {baseline} MB")

    if shutil.which(os.environ.get("DCS_FFPROBE", "ffprobe")):
        try:
            info = ffprobe_stream(live_url)
            streams = {x["codec_type"]: x for x in info.get("streams", [])}
            v, a = streams.get("video", {}), streams.get("audio", {})
            print("ffprobe streams (9:16):", info.get("streams"))
            check("RTMP video is h264 720x1280", v.get("codec_name") == "h264" and v.get("width") == 720 and v.get("height") == 1280, str(v))
            check("RTMP audio is aac stereo", a.get("codec_name") == "aac" and a.get("channels") == 2, str(a))
        except Exception as exc:
            check("ffprobe reads RTMP output", False, str(exc))
    else:
        print("SKIP  ffprobe not available")

    # ---- hot scene switching: encoder PID must not change -------------------
    frames_before = engine.progress_reader.latest().get("frame", 0)
    engine.set_scene("picture", picture="starting-soon.png")
    check("picture scene selected", engine.current_scene()["type"] == "picture", engine.current_scene()["title"])
    time.sleep(2.5)
    check("encoder still same process after Desktop -> Picture", engine.live and engine.encoder and engine.encoder.pid == pid1)
    frames_pic = engine.progress_reader.latest().get("frame", 0)
    check("frames keep flowing after picture switch", frames_pic > frames_before, f"{frames_before} -> {frames_pic}")

    windows = engine.refresh_windows()
    print("windows:", [(w["id"], w["title"]) for w in windows])
    target_win = next((w for w in windows if "DCS Test Window" in w["title"]), None)
    if target_win is None:
        try:
            engine.set_scene("window", window_id="0xdeadbeef")
            check("bad window rejected", False)
        except StudioError as exc:
            check("bad window rejected", "window" in str(exc).lower(), str(exc))
    else:
        engine.set_scene("window", window_id=target_win["id"])
        check("window scene selected", engine.current_scene()["type"] == "window", engine.current_scene()["title"])
        time.sleep(2.5)
        check("encoder still same process after Picture -> App Window", engine.live and engine.encoder and engine.encoder.pid == pid1)
        frames_win = engine.progress_reader.latest().get("frame", 0)
        check("frames keep flowing after window switch", frames_win > frames_pic, f"{frames_pic} -> {frames_win}")
        # a window that does not exist must be refused and must not break the stream
        try:
            engine.set_scene("window", window_id="0x0badf00d")
            check("missing window rejected", False)
        except StudioError:
            check("missing window rejected", True)
        check("stream survives a failed scene switch", engine.live and engine.encoder.pid == pid1)
        check("scene unchanged after failed switch", engine.current_scene()["type"] == "window")

    engine.set_scene("desktop")
    time.sleep(2.0)
    check("encoder still same process after -> Desktop", engine.live and engine.encoder and engine.encoder.pid == pid1)
    frames_desktop = engine.progress_reader.latest().get("frame", 0)
    print("frames now:", frames_desktop)

    # ---- bitrate change: encoder restarts, still live -----------------------
    engine.set_bitrate(3500)
    pid2 = engine.encoder.pid if engine.encoder else None
    check("bitrate change restarts encoder and stays live", engine.live and pid2 and pid2 != pid1, f"{pid1} -> {pid2}")
    check("bitrate stored", engine.state_snapshot()["bitrate_kbps"] == 3500)
    wait_for(lambda: engine.progress_reader and engine.progress_reader.latest().get("frame", 0) > 5, 12, "frames after bitrate change")

    # ---- aspect switch: pipeline restarts at 16:9 --------------------------
    engine.set_aspect("16:9")
    check("aspect switch stays live at 16:9", engine.live and engine.state_snapshot()["width"] == 1280 and engine.state_snapshot()["height"] == 720)
    pid3 = engine.encoder.pid
    wait_for(lambda: engine.progress_reader and engine.progress_reader.latest().get("frame", 0) > 10, 12, "frames after aspect change")
    if shutil.which(os.environ.get("DCS_FFPROBE", "ffprobe")):
        try:
            info = ffprobe_stream(live_url)
            v = next((x for x in info.get("streams", []) if x["codec_type"] == "video"), {})
            print("ffprobe video (16:9):", v)
            check("RTMP video is h264 1280x720 after switch", v.get("codec_name") == "h264" and v.get("width") == 1280 and v.get("height") == 720, str(v))
        except Exception as exc:
            check("ffprobe reads RTMP output after aspect switch", False, str(exc))

    # ---- preview + Low-RAM mode --------------------------------------------
    engine.set_scene("desktop")
    engine.set_low_ram(False)
    active = engine.preview_update(True)
    check("preview helper runs when Low-RAM mode is off", active is True)
    try:
        frame = wait_for(lambda: engine.preview.latest() if engine.preview else None, 8, "preview frame")
        check("preview produces JPEG frames", frame[:2] == b"\xff\xd8", f"{len(frame)} bytes")
    except AssertionError as exc:
        check("preview produces JPEG frames", False, str(exc))
    engine.set_low_ram(True)
    check("Low-RAM mode stops preview", engine.preview_update(True) is False and engine.preview is None)
    check("low_ram flag in state", engine.state_snapshot()["low_ram"] is True)

    # ---- audio state (no PulseAudio server in this cloud VM) ----------------
    engine.set_audio("mic", muted=True, volume=40)
    engine.set_audio("desktop", muted=True, volume=25)
    a = engine.state_snapshot()["audio"]
    check("audio mixer state updates", a["mic_muted"] and a["mic_volume"] == 40 and a["desktop_muted"] and a["desktop_volume"] == 25, str(a))
    print("pulse available:", engine.pulse.available())

    ram = engine.state_snapshot()["status"]["ram_mb"]
    print(f"peak studio RAM during live 16:9 encode (without preview): {ram} MB")

    # ---- stop ---------------------------------------------------------------
    engine.stop_stream()
    time.sleep(0.6)
    s = engine.state_snapshot()
    check("stream stopped", s["live"] is False)
    leftover = [p for p in ("encoder", "feeder") if getattr(engine, p) is not None]
    check("no FFmpeg child left running", not leftover, str(leftover))
    engine.shutdown()

    print("\nRESULT:", "ALL PASSED" if not FAILS else f"{len(FAILS)} FAILED: {FAILS}")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(main())
