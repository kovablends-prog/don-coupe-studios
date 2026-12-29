"""FFmpeg command builders for Don Coupé Studios.

Two FFmpeg processes keep the RTMP connection alive while scenes change:

  feeder  : captures one scene (X11 desktop, one window region or a still
            picture), scales + pads it to the target aspect and writes it to
            the bridge (v4l2loopback device or a local UDP MPEG-TS stream).
  encoder : reads the bridge forever, mixes the PulseAudio sources and sends
            one continuous H.264/AAC FLV stream to RTMP/RTMPS.

A scene switch restarts only the feeder.  The encoder keeps running, so the
RTMP broadcast is never disconnected.
"""
from __future__ import annotations

import glob
import os
import shutil
import subprocess

ASPECTS: dict[str, dict] = {
    "9:16": {"label": "9:16 Vertical", "width": 720, "height": 1280, "fps": 30},
    "16:9": {"label": "16:9 Landscape", "width": 1280, "height": 720, "fps": 30},
}
BITRATES = (1500, 2000, 2500, 3000, 3500, 4000, 4500)
VAAPI_DEVICE = "/dev/dri/renderD128"
PREVIEW_FPS = 5
PREVIEW_WIDTH = 320


def probe_vaapi(ffmpeg: str, device: str = VAAPI_DEVICE) -> bool:
    """True when h264_vaapi can encode through the given render node."""
    if not device or not os.path.exists(device):
        return False
    if not (shutil.which(ffmpeg) or os.path.exists(ffmpeg)):
        return False
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error",
        "-vaapi_device", device,
        "-f", "lavfi", "-i", "color=c=black:s=256x256:r=30:d=0.3",
        "-vf", "format=nv12,hwupload", "-c:v", "h264_vaapi", "-f", "null", "-",
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, timeout=20)
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def find_v4l2_loopback() -> str | None:
    """Locate a v4l2loopback device (needs no kernel module load by us)."""
    for name in sorted(glob.glob("/sys/class/video4linux/video*")):
        dev = "/dev/" + os.path.basename(name)
        if not os.path.exists(dev):
            continue
        try:
            text = open(os.path.join(name, "name"), encoding="utf-8", errors="ignore").read().lower()
        except OSError:
            continue
        if "loopback" in text or "dummy video" in text:
            return dev
    return None


def scale_pad(target: dict) -> str:
    """Scale to fit, then pad with black: no aspect distortion."""
    w, h = target["width"], target["height"]
    return (
        f"scale={w}:{h}:force_original_aspect_ratio=decrease:flags=bilinear,"
        f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1"
    )


def build_capture_input(source: dict, display: str, framerate: int) -> list[str]:
    """Input arguments for a grab (desktop/window region) or a still picture."""
    kind = source.get("kind")
    if kind == "picture":
        return ["-re", "-loop", "1", "-framerate", str(framerate), "-i", source["path"]]
    # -re paces the capture to real time.  Without it a virtual display (Xvfb)
    # can deliver frames much faster than 30 fps and the encoder runs ahead.
    args = ["-re", "-f", "x11grab", "-draw_mouse", "1" if source.get("cursor") else "0", "-framerate", str(framerate)]
    width, height = int(source.get("width") or 0), int(source.get("height") or 0)
    if width > 0 and height > 0:
        args += ["-video_size", f"{width}x{height}"]
    x, y = int(source.get("x") or 0), int(source.get("y") or 0)
    pos = f"+{x},{y}" if (kind == "window" or x or y) else ""
    args += ["-i", f"{display}{pos}"]
    return args


def build_feeder_cmd(
    ffmpeg: str,
    source: dict,
    target: dict,
    bridge: str,
    ts_offset: float,
    udp_port: int,
    v4l2_device: str,
    display: str,
) -> list[str]:
    w, h, fps = target["width"], target["height"], target["fps"]
    vf = f"fps={fps},{scale_pad(target)},format=yuv420p"
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "warning", "-nostdin"]
    cmd += build_capture_input(source, display, fps)
    cmd += ["-an", "-vf", vf]
    if bridge == "v4l2":
        cmd += ["-c:v", "rawvideo", "-pix_fmt", "yuv420p", "-r", str(fps), "-f", "v4l2", v4l2_device]
    else:
        # MPEG-TS over loopback UDP into the bridge, timestamps keep moving forward
        cmd += [
            "-c:v", "mpeg2video", "-q:v", "3", "-g", str(max(1, fps // 2)), "-bf", "0",
            "-muxdelay", "0", "-muxpreload", "0", "-output_ts_offset", f"{ts_offset:.3f}",
            "-f", "mpegts", f"udp://127.0.0.1:{udp_port}?pkt_size=1316",
        ]
    return cmd


def build_encoder_cmd(
    ffmpeg: str,
    kind: str,
    target: dict,
    bridge: str,
    udp_port: int,
    v4l2_device: str,
    pulse_sources: list[str],
    bitrate_kbps: int,
    rtmp_url: str,
    vaapi_device: str = VAAPI_DEVICE,
    low_ram: bool = False,
) -> list[str]:
    """One encoder command.  `kind` is 'vaapi' or 'x264'.  `pulse_sources` is
    [monitor_source] or [monitor_source, mic_source]; empty = silent audio."""
    w, h, fps = target["width"], target["height"], target["fps"]
    kbps = int(bitrate_kbps)
    k = f"{kbps}k"
    bufsize = f"{kbps * 2}k"
    gop = fps * 2

    cmd = [ffmpeg, "-hide_banner", "-loglevel", "warning", "-nostdin", "-progress", "pipe:1", "-nostats"]
    if kind == "vaapi":
        cmd += ["-vaapi_device", vaapi_device]

    # ---- video input: the bridge ------------------------------------------
    if bridge == "v4l2":
        cmd += ["-thread_queue_size", "1024", "-f", "v4l2", "-framerate", str(fps),
                "-video_size", f"{w}x{h}", "-i", v4l2_device]
    else:
        # Small probe + no input buffering: without this the MPEG-TS demuxer
        # buffers about 5 s of video while probing and then the encoder flushes
        # that burst at once, so it runs ahead of real time at stream start.
        # fifo_size stays small too: it is counted in 188-byte TS packets.
        cmd += ["-thread_queue_size", "512", "-fflags", "nobuffer+discardcorrupt+genpts",
                "-err_detect", "ignore_err",
                "-probesize", "131072", "-analyzeduration", "200000",
                "-f", "mpegts", "-i",
                f"udp://127.0.0.1:{udp_port}?fifo_size=4096&overrun_nonfatal=1&localaddr=127.0.0.1"]

    # ---- audio inputs: desktop monitor + microphone (or silence) ----------
    for name in pulse_sources:
        cmd += ["-thread_queue_size", "512", "-f", "pulse", "-sample_rate", "48000", "-channels", "2", "-i", name]
    if not pulse_sources:
        cmd += ["-thread_queue_size", "512", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]

    # ---- filter graph ------------------------------------------------------
    if kind == "vaapi":
        vchain = (f"[0:v]setpts=N/({fps}*TB),fps={fps},scale={w}:{h},setsar=1,"
                  f"format=nv12,hwupload[v]")
    else:
        vchain = (f"[0:v]setpts=N/({fps}*TB),fps={fps},scale={w}:{h},setsar=1,"
                  f"format=yuv420p[v]")
    n_audio = len(pulse_sources)
    if n_audio >= 2:
        achain = ("[1:a][2:a]amix=inputs=2:duration=longest:dropout_transition=0:normalize=0,"
                  "aresample=async=1000[a]")
    elif n_audio == 1:
        achain = "[1:a]aresample=async=1000[a]"
    else:
        achain = "[1:a]anull[a]"
    cmd += ["-filter_complex", vchain + ";" + achain, "-map", "[v]", "-map", "[a]"]

    # ---- video encoder -----------------------------------------------------
    if low_ram:
        # Low-RAM Mode: fewer encoder threads keep the memory footprint down.
        cmd += ["-threads", "2"]
    if kind == "vaapi":
        cmd += ["-c:v", "h264_vaapi", "-profile:v", "main", "-bf", "0",
                "-b:v", k, "-maxrate", k, "-bufsize", bufsize,
                "-g", str(gop), "-keyint_min", str(gop)]
    else:
        cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
                "-profile:v", "main", "-pix_fmt", "yuv420p",
                "-b:v", k, "-maxrate", k, "-bufsize", bufsize,
                "-g", str(gop), "-keyint_min", str(gop)]

    # ---- audio encoder + FLV/RTMP output ----------------------------------
    cmd += ["-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2", "-f", "flv", rtmp_url]
    return cmd


def build_preview_cmd(ffmpeg: str, source: dict, display: str) -> list[str]:
    """Low-rate MJPEG preview (5 fps, 320 px wide) piped to the Qt window."""
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin"]
    cmd += build_capture_input(source, display, PREVIEW_FPS)
    cmd += ["-an", "-vf", f"fps={PREVIEW_FPS},scale={PREVIEW_WIDTH}:-2:flags=fast_bilinear",
            "-c:v", "mjpeg", "-q:v", "7", "-f", "mjpeg", "pipe:1"]
    return cmd


def rtmp_output_url(server_url: str, stream_key: str) -> str:
    return server_url.strip().rstrip("/") + "/" + stream_key.strip().lstrip("/")
