"""Streaming engine: scene capture, bridge, single encoder, audio and telemetry."""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from collections import deque
from pathlib import Path

from . import APP_NAME, __version__, capture, ffmpeg_cmd, telemetry
from .audio import PulseAudio
from .chat import ChatHub
from .config import Config, bundled_assets_dir, pictures_dir

IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
PICTURE_LIST_MAX = 50
WINDOW_LIST_MAX = 50


class StudioError(Exception):
    """A problem the user can fix (shown in the UI / sent to the phone)."""


class PreviewSource:
    """Low-rate MJPEG preview process.  Keeps only the newest frame."""

    def __init__(self, cmd: list[str], key, env: dict | None = None):
        self.cmd = cmd
        self.key = key
        self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
        self.frame: bytes | None = None
        self.lock = threading.Lock()
        self._stop = threading.Event()
        threading.Thread(target=self._read, daemon=True, name="preview").start()

    def alive(self) -> bool:
        return self.proc.poll() is None and not self._stop.is_set()

    def latest(self) -> bytes | None:
        with self.lock:
            return self.frame

    def _read(self) -> None:
        buf = bytearray()
        stream = self.proc.stdout
        try:
            while not self._stop.is_set():
                chunk = stream.read(65536)
                if not chunk:
                    break
                buf += chunk
                while True:
                    start = buf.find(b"\xff\xd8")
                    if start < 0:
                        if len(buf) > 2:
                            del buf[:-2]
                        break
                    end = buf.find(b"\xff\xd9", start + 2)
                    if end < 0:
                        if len(buf) > 1_500_000:
                            del buf[:-2]
                        break
                    frame = bytes(buf[start:end + 2])
                    del buf[:end + 2]
                    with self.lock:
                        self.frame = frame
        except (OSError, ValueError):
            pass

    def stop(self) -> None:
        self._stop.set()
        try:
            self.proc.terminate()
            self.proc.wait(timeout=2)
        except (OSError, subprocess.SubprocessError):
            try:
                self.proc.kill()
            except OSError:
                pass
        try:
            if self.proc.stdout:
                self.proc.stdout.close()
        except OSError:
            pass


class StudioEngine:
    def __init__(self, cfg: Config, ffmpeg: str | None = None):
        self.cfg = cfg
        self.ffmpeg = ffmpeg or os.environ.get("DCS_FFMPEG") or cfg["ffmpeg"] or "ffmpeg"
        self.lock = threading.RLock()
        self._listeners: list = []

        # runtime state (guarded by self.lock)
        self.live = False
        self.encoder: subprocess.Popen | None = None
        self.feeder: subprocess.Popen | None = None
        self.encoder_kind: str | None = None
        self.progress_reader: telemetry.ProgressReader | None = None
        self.bridge_kind = "udp"
        self.v4l2_device = ""
        self.udp_port: int | None = None
        self.ts_offset = 0.0
        self.feeder_started_at = 0.0
        self.stream_started_at: float | None = None
        self.progress: dict = {"fps": 0.0, "bitrate_kbps": 0.0, "out_time_s": 0.0, "frame": 0, "speed": ""}
        self.telemetry: deque = deque(maxlen=telemetry.SAMPLE_MAX)
        self.logs: deque = deque(maxlen=50)
        self.stderr_tail: deque = deque(maxlen=30)
        self.windows: list[dict] = []
        self.windows_at = 0.0
        self.pictures: list[dict] = []
        self.pictures_at = 0.0
        self.last_error = ""
        self._vaapi_ok: bool | None = None
        self._pulse_map: dict[str, str] = {}
        self._pulse_used = False
        self.remote = None  # RemoteServer, set by the app
        self.preview: PreviewSource | None = None

        self.pulse = PulseAudio()
        self.chat = ChatHub(self.notify)

    # ---- helpers ---------------------------------------------------------
    def add_listener(self, cb) -> None:
        if cb not in self._listeners:
            self._listeners.append(cb)

    def notify(self) -> None:
        for cb in list(self._listeners):
            try:
                cb()
            except Exception:
                pass

    def _log(self, line: str) -> None:
        with self.lock:
            self.logs.append(time.strftime("%H:%M:%S ") + line)

    def display(self) -> str:
        return (self.cfg["display"] or "").strip() or capture.display_name()

    @staticmethod
    def _ffmpeg_env() -> dict:
        """Environment for FFmpeg children.  Fewer malloc arenas = less RAM."""
        env = dict(os.environ)
        env.setdefault("MALLOC_ARENA_MAX", "2")
        return env

    def target(self) -> dict:
        return ffmpeg_cmd.ASPECTS[self.cfg["aspect"]]

    def _free_udp_port(self) -> int:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]
        finally:
            s.close()

    def _tail_text(self, start: int = 0) -> str:
        with self.lock:
            lines = list(self.stderr_tail)[start:] if start else list(self.stderr_tail)
        text = " | ".join(line.strip() for line in lines if line.strip())
        return text[-600:]

    # ---- scenes ----------------------------------------------------------
    def resolve_picture(self, path: str | None) -> str | None:
        """Return an existing image path; empty path = bundled BRB screen."""
        path = (path or "").strip()
        if not path:
            default = bundled_assets_dir() / "brb.png"
            return str(default) if default.exists() else None
        candidates = [Path(os.path.expanduser(path))]
        candidates.append(bundled_assets_dir() / path)
        candidates.append(pictures_dir() / path)
        for cand in candidates:
            if cand.is_file() and cand.suffix.lower() in IMAGE_SUFFIXES:
                return str(cand.resolve())
        return None

    def default_picture(self) -> str:
        return self.resolve_picture("") or ""

    def _validate_scene(self, stype: str, window_id=None, picture=None) -> dict:
        if stype == "desktop":
            return {"type": "desktop", "window_id": "", "picture": "", "title": "Desktop"}
        if stype == "window":
            wid = str(window_id if window_id is not None else self.cfg["scene"].get("window_id", "")) or ""
            if not wid:
                raise StudioError("Select a window first.")
            geo = capture.window_geometry(wid, self.display())
            if not geo:
                raise StudioError("Window not found. Refresh the window list and select it again.")
            return {"type": "window", "window_id": geo["id"], "picture": "", "title": geo.get("title") or geo["id"]}
        if stype == "picture":
            path = self.resolve_picture(picture if picture is not None else self.cfg["scene"].get("picture", ""))
            if not path:
                raise StudioError("Picture file not found. Choose a PNG or JPG image first.")
            return {"type": "picture", "window_id": "", "picture": path, "title": Path(path).name}
        raise StudioError("Unknown scene. Use desktop, window or picture.")

    def _source_for(self, scene: dict) -> dict:
        stype = scene.get("type")
        if stype == "desktop":
            src: dict = {"kind": "grab", "x": 0, "y": 0, "cursor": bool(self.cfg["cursor"])}
            size = capture.screen_size(self.display())
            if size:
                src["width"], src["height"] = size
            return src
        if stype == "window":
            geo = capture.window_geometry(scene.get("window_id", ""), self.display())
            if not geo:
                raise StudioError("The selected window is closed. Select another window.")
            return {"kind": "grab", "x": geo["x"], "y": geo["y"], "width": geo["width"],
                    "height": geo["height"], "cursor": False}
        if stype == "picture":
            path = self.resolve_picture(scene.get("picture", ""))
            if not path:
                raise StudioError("Picture file not found.")
            return {"kind": "picture", "path": path}
        raise StudioError("Unknown scene.")

    def current_scene(self) -> dict:
        return dict(self.cfg["scene"])

    def current_picture(self) -> str | None:
        scene = self.cfg["scene"]
        if scene.get("type") == "picture":
            return self.resolve_picture(scene.get("picture", ""))
        return None

    def set_scene(self, scene_type: str, window_id=None, picture=None) -> None:
        with self.lock:
            new = self._validate_scene(scene_type, window_id=window_id, picture=picture)
            old = dict(self.cfg["scene"])
            changed = new != old
            if self.live:
                if changed or self.feeder is None or self.feeder.poll() is not None:
                    self._advance_offset()
                    self._stop_feeder()
                    try:
                        self._start_feeder(new)
                    except StudioError:
                        # roll back to the previous scene so the stream keeps going
                        try:
                            self._advance_offset()
                            self._start_feeder(old)
                        except StudioError:
                            pass
                        raise
            self.cfg["scene"] = new
            self.cfg.save()
            if changed:
                self.last_error = ""
        self.notify()

    def _advance_offset(self) -> None:
        if self.feeder_started_at:
            self.ts_offset += max(0.0, time.time() - self.feeder_started_at) + 2.0

    # ---- preview ---------------------------------------------------------
    def preview_stop(self) -> None:
        if self.preview is not None:
            self.preview.stop()
            self.preview = None

    def preview_update(self, enabled: bool) -> bool:
        """Start/stop the preview process.  Returns True when an FFmpeg preview runs."""
        with self.lock:
            want = bool(enabled) and not self.cfg["low_ram"]
            scene = dict(self.cfg["scene"])
            key = None
            src = None
            if want and scene.get("type") != "picture":
                try:
                    src = self._source_for(scene)
                    src["cursor"] = False
                    key = (self.display(), json.dumps(src, sort_keys=True))
                except StudioError:
                    key = None
            if key is None or src is None:
                self.preview_stop()
                return False
            if self.preview is not None and self.preview.key == key and self.preview.alive():
                return True
            self.preview_stop()
            try:
                cmd = ffmpeg_cmd.build_preview_cmd(self.ffmpeg, src, self.display())
                self.preview = PreviewSource(cmd, key, env=self._ffmpeg_env())
            except OSError:
                self.preview = None
                return False
            return True

    # ---- process plumbing ------------------------------------------------
    def _drain_stderr(self, proc: subprocess.Popen, name: str) -> None:
        try:
            for raw in iter(proc.stderr.readline, b""):
                line = raw.decode("utf-8", "replace").strip() if isinstance(raw, bytes) else raw.strip()
                if not line:
                    continue
                with self.lock:
                    self.stderr_tail.append(f"{name}: {line}")
        except (OSError, ValueError):
            pass

    def _close_proc(self, proc: subprocess.Popen | None) -> None:
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2)
        except (OSError, subprocess.SubprocessError):
            pass
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            try:
                if stream:
                    stream.close()
            except OSError:
                pass

    def _stop_encoder(self) -> None:
        reader = self.progress_reader
        self.progress_reader = None
        if reader:
            reader.stop()
        self._close_proc(self.encoder)
        self.encoder = None

    def _stop_feeder(self) -> None:
        self._close_proc(self.feeder)
        self.feeder = None

    def _prepare_bridge(self) -> None:
        mode = self.cfg["bridge"]
        device = (self.cfg["v4l2_device"] or "").strip()
        if not device:
            device = ffmpeg_cmd.find_v4l2_loopback() or ""
        if mode in ("auto", "v4l2") and device:
            self.bridge_kind = "v4l2"
            self.v4l2_device = device
            self.udp_port = None
        elif mode == "v4l2":
            raise StudioError("No v4l2loopback device found. Load it with: sudo modprobe v4l2loopback exclusive_caps=1")
        else:
            self.bridge_kind = "udp"
            self.v4l2_device = ""
            self.udp_port = self._free_udp_port()

    def _start_feeder(self, scene: dict) -> None:
        source = self._source_for(scene)
        cmd = ffmpeg_cmd.build_feeder_cmd(
            self.ffmpeg, source, self.target(), self.bridge_kind, self.ts_offset,
            self.udp_port or 0, self.v4l2_device, self.display(),
        )
        tail_start = len(self.stderr_tail)
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                    env=self._ffmpeg_env())
        except OSError as exc:
            raise StudioError(f"Could not start FFmpeg: {exc}") from exc
        threading.Thread(target=self._drain_stderr, args=(proc, "feeder"), daemon=True, name="feeder-log").start()
        time.sleep(0.5)
        if proc.poll() is not None:
            time.sleep(0.15)
            tail = self._tail_text(tail_start)
            self._close_proc(proc)
            raise StudioError("Could not capture this scene. " + (tail or "FFmpeg exited immediately."))
        self.feeder = proc
        self.feeder_started_at = time.time()

    def _on_progress(self, sample: dict) -> None:
        with self.lock:
            self.progress = sample
            self.telemetry.append(sample)

    def _reset_progress(self) -> None:
        self.progress = {"fps": 0.0, "bitrate_kbps": 0.0, "out_time_s": 0.0, "frame": 0, "speed": ""}

    def _start_encoder(self) -> str:
        target = self.target()
        sources = self.pulse.capture_sources()
        self._pulse_map = {label: name for label, name in sources}
        pulse_sources = [name for _label, name in sources]
        self._pulse_used = bool(pulse_sources)
        url = ffmpeg_cmd.rtmp_output_url(self.cfg["server_url"], self.cfg["stream_key"])
        kbps = int(self.cfg["bitrate"])
        kinds: list[str] = []
        if self.cfg["vaapi"]:
            if self._vaapi_ok is None:
                self._vaapi_ok = ffmpeg_cmd.probe_vaapi(self.ffmpeg, self.cfg["vaapi_device"])
            if self._vaapi_ok:
                kinds.append("vaapi")
        kinds.append("x264")

        last_err = ""
        for kind in kinds:
            cmd = ffmpeg_cmd.build_encoder_cmd(
                self.ffmpeg, kind, target, self.bridge_kind, self.udp_port or 0, self.v4l2_device,
                pulse_sources, kbps, url, self.cfg["vaapi_device"], low_ram=bool(self.cfg["low_ram"]),
            )
            tail_start = len(self.stderr_tail)
            try:
                proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        env=self._ffmpeg_env())
            except OSError as exc:
                raise StudioError(f"Could not start FFmpeg: {exc}") from exc
            threading.Thread(target=self._drain_stderr, args=(proc, "encoder"), daemon=True, name="encoder-log").start()
            reader = telemetry.ProgressReader(proc.stdout, self._on_progress)
            reader.start()
            time.sleep(1.0 if kind == "vaapi" else 0.9)
            if proc.poll() is None:
                self.encoder = proc
                self.progress_reader = reader
                self._reset_progress()
                self._log(f"Encoder started ({kind}, bridge {self.bridge_kind}, {kbps} kbps)")
                return kind
            last_err = self._tail_text(tail_start)
            reader.stop()
            self._close_proc(proc)
            if kind == "vaapi":
                self._vaapi_ok = False
                self._log("VAAPI failed, falling back to libx264: " + last_err[-160:])
        raise StudioError("Could not start the stream encoder. " + (last_err or "FFmpeg exited."))

    def _apply_saved_audio_async(self) -> None:
        if not self._pulse_used:
            return

        def worker() -> None:
            for _ in range(15):
                if not self.live or self.encoder is None or self.encoder.poll() is not None:
                    return
                ok = True
                for label, source in self._pulse_map.items():
                    if label == "desktop":
                        ok = self.pulse.apply("desktop", source, self.cfg["desktop_volume"], self.cfg["desktop_muted"]) and ok
                    elif label == "mic":
                        ok = self.pulse.apply("mic", source, self.cfg["mic_volume"], self.cfg["mic_muted"]) and ok
                if ok:
                    return
                time.sleep(0.4)

        threading.Thread(target=worker, daemon=True, name="audio-apply").start()

    # ---- stream control --------------------------------------------------
    def start_stream(self) -> None:
        with self.lock:
            if self.live:
                return
            url = (self.cfg["server_url"] or "").strip()
            key = (self.cfg["stream_key"] or "").strip()
            if not re.match(r"^rtmps?://", url):
                raise StudioError("Server URL must start with rtmp:// or rtmps://")
            if not key:
                raise StudioError("Stream key is empty")
            scene = dict(self.cfg["scene"])
            self.ts_offset = 0.0
            self.last_error = ""
            self._prepare_bridge()
            try:
                # Encoder first: it must listen on the bridge before the feeder
                # sends the first MPEG-TS packet, otherwise it joins the stream
                # mid-GOP and can fail on a partial frame.
                kind = self._start_encoder()
                self._start_feeder(scene)
            except Exception:
                self._stop_encoder()
                self._stop_feeder()
                raise
            self.live = True
            self.encoder_kind = kind
            self.stream_started_at = time.time()
            self._apply_saved_audio_async()
        self.notify()

    def stop_stream(self) -> None:
        with self.lock:
            was_live = self.live
            self.live = False
            self._stop_encoder()
            self._stop_feeder()
            self.stream_started_at = None
            self.encoder_kind = None
            self._reset_progress()
            if was_live:
                self._log("Stream stopped")
        self.notify()

    def check_health(self) -> None:
        """Called ~2x per second: notice a dead encoder or feeder and report it."""
        changed = False
        with self.lock:
            if not self.live:
                return
            if self.encoder is not None and self.encoder.poll() is not None:
                tail = self._tail_text(0)
                self.live = False
                self._stop_encoder()
                self._stop_feeder()
                self.stream_started_at = None
                self.encoder_kind = None
                self._reset_progress()
                self.last_error = "Stream ended: " + (tail[-200:] or "encoder exited")
                self._log(self.last_error)
                changed = True
            elif self.feeder is not None and self.feeder.poll() is not None:
                old_tail = self._tail_text(0)
                self._advance_offset()
                self._stop_feeder()
                try:
                    self._start_feeder(dict(self.cfg["scene"]))
                    self._log("Scene capture restarted")
                except StudioError as exc:
                    self.last_error = str(exc)
                    self._log(self.last_error)
                changed = True
        if changed:
            self.notify()

    def set_aspect(self, aspect: str) -> None:
        if aspect not in ffmpeg_cmd.ASPECTS:
            raise StudioError("Aspect must be 9:16 or 16:9")
        with self.lock:
            if self.cfg["aspect"] == aspect:
                self.notify()
                return
            self.cfg["aspect"] = aspect
            self.cfg.save()
            if self.live:
                self._restart_pipeline_locked()
        self.notify()

    def set_bitrate(self, kbps: int) -> None:
        try:
            kbps = int(kbps)
        except (TypeError, ValueError) as exc:
            raise StudioError("Bitrate must be a number") from exc
        if not (1000 <= kbps <= 8000):
            raise StudioError("Bitrate must be between 1000 and 8000 kbps")
        with self.lock:
            if self.cfg["bitrate"] == kbps:
                self.notify()
                return
            self.cfg["bitrate"] = kbps
            self.cfg.save()
            if self.live:
                self._restart_encoder_locked()
        self.notify()

    def _restart_encoder_locked(self) -> None:
        """Reconnect the encoder with a fresh bridge (bitrate change).  Not used for scene switches."""
        self._stop_encoder()
        self._stop_feeder()
        self.ts_offset = 0.0
        try:
            self.encoder_kind = self._start_encoder()
            self._start_feeder(dict(self.cfg["scene"]))
        except StudioError:
            self.live = False
            self.stream_started_at = None
            self.encoder_kind = None
            self._stop_encoder()
            self._stop_feeder()
            raise
        self._apply_saved_audio_async()

    def _restart_pipeline_locked(self) -> None:
        """Restart feeder + encoder (aspect change; RTMP reconnects with new size)."""
        self._stop_encoder()
        self._stop_feeder()
        self.ts_offset = 0.0
        try:
            self.encoder_kind = self._start_encoder()
            self._start_feeder(dict(self.cfg["scene"]))
            self.stream_started_at = time.time()
        except StudioError:
            self.live = False
            self.stream_started_at = None
            self.encoder_kind = None
            self._stop_encoder()
            self._stop_feeder()
            raise
        self._apply_saved_audio_async()

    def set_audio(self, target: str, volume: int | None = None, muted: bool | None = None) -> None:
        if target not in ("desktop", "mic"):
            raise StudioError("target must be desktop or mic")
        key_v, key_m = ("desktop_volume", "desktop_muted") if target == "desktop" else ("mic_volume", "mic_muted")
        with self.lock:
            if volume is not None:
                self.cfg[key_v] = max(0, min(100, int(volume)))
            if muted is not None:
                self.cfg[key_m] = bool(muted)
            self.cfg.save()
            if self.live and target in self._pulse_map:
                self.pulse.apply(target, self._pulse_map[target], self.cfg[key_v], self.cfg[key_m])
        self.notify()

    def set_low_ram(self, enabled: bool) -> None:
        with self.lock:
            self.cfg["low_ram"] = bool(enabled)
            self.cfg.save()
        if enabled:
            self.preview_stop()
        self.notify()

    def set_cursor(self, enabled: bool) -> None:
        with self.lock:
            self.cfg["cursor"] = bool(enabled)
            self.cfg.save()
        if self.live and self.cfg["scene"].get("type") == "desktop":
            try:
                self.set_scene("desktop")
            except StudioError as exc:
                self.last_error = str(exc)
        self.notify()

    def update_settings(self, **values) -> None:
        """Persist settings changed in the desktop UI (server URL, key, ...)."""
        with self.lock:
            for key, value in values.items():
                if key in self.cfg.data:
                    self.cfg[key] = value
            self.cfg.save()
        self.notify()

    # ---- listings --------------------------------------------------------
    def refresh_windows(self) -> list[dict]:
        wins = capture.list_windows()[:WINDOW_LIST_MAX]
        with self.lock:
            self.windows = wins
            self.windows_at = time.time()
        return wins

    def windows_snapshot(self) -> list[dict]:
        with self.lock:
            if time.time() - self.windows_at > 2.0:
                wins = capture.list_windows()[:WINDOW_LIST_MAX]
                self.windows = wins
                self.windows_at = time.time()
            return [dict(w) for w in self.windows]

    def picture_list(self) -> list[dict]:
        with self.lock:
            if time.time() - self.pictures_at > 3.0:
                items: list[dict] = []
                seen: set[str] = set()

                def add(path: Path) -> None:
                    try:
                        if len(items) >= PICTURE_LIST_MAX or not path.is_file():
                            return
                        if path.suffix.lower() not in IMAGE_SUFFIXES:
                            return
                        real = str(path.resolve())
                    except OSError:
                        return
                    if real in seen:
                        return
                    seen.add(real)
                    items.append({"name": path.name, "path": real})

                assets = bundled_assets_dir()
                for name in ("starting-soon.png", "brb.png"):
                    add(assets / name)
                for folder, limit in ((pictures_dir(), PICTURE_LIST_MAX), (Path.home() / "Pictures", 20)):
                    try:
                        for path in sorted(folder.iterdir(), key=lambda p: p.name.lower()):
                            if len(items) >= PICTURE_LIST_MAX:
                                break
                            add(path)
                    except OSError:
                        continue
                self.pictures = items
                self.pictures_at = time.time()
            return [dict(item) for item in self.pictures]

    # ---- state -----------------------------------------------------------
    def state_snapshot(self) -> dict:
        with self.lock:
            live = self.live
            prog = dict(self.progress)
            uptime = int(max(0.0, time.time() - self.stream_started_at)) if live and self.stream_started_at else 0
            scene = dict(self.cfg["scene"])
            chat_msgs, chat_status = self.chat.snapshot()
            remote_info = {"running": False, "ip": "", "port": int(self.cfg["http_port"]),
                           "discovery_port": int(self.cfg["discovery_port"]), "error": ""}
            if self.remote is not None:
                remote_info.update(self.remote.info())
            snapshot = {
                "app": APP_NAME,
                "version": __version__,
                "hostname": socket.gethostname(),
                "live": live,
                "scene": scene,
                "aspect": self.cfg["aspect"],
                "width": self.target()["width"],
                "height": self.target()["height"],
                "fps_target": self.target()["fps"],
                "bitrate_kbps": int(self.cfg["bitrate"]),
                "server_url": self.cfg["server_url"],
                "stream_key_set": bool((self.cfg["stream_key"] or "").strip()),
                "encoder": self.encoder_kind if live else None,
                "bridge": self.bridge_kind,
                "low_ram": bool(self.cfg["low_ram"]),
                "cursor": bool(self.cfg["cursor"]),
                "vaapi": bool(self._vaapi_ok) if self._vaapi_ok is not None else None,
                "audio": {
                    "desktop_volume": int(self.cfg["desktop_volume"]),
                    "desktop_muted": bool(self.cfg["desktop_muted"]),
                    "mic_volume": int(self.cfg["mic_volume"]),
                    "mic_muted": bool(self.cfg["mic_muted"]),
                },
                "status": {
                    "uptime": uptime,
                    "fps": round(float(prog.get("fps", 0.0)), 1) if live else 0.0,
                    "bitrate_kbps": round(float(prog.get("bitrate_kbps", 0.0)), 1) if live else 0.0,
                    "ram_mb": telemetry.ram_mb(),
                    "frame": int(prog.get("frame", 0)) if live else 0,
                },
                "chat": chat_msgs,
                "chat_status": chat_status,
                "remote": remote_info,
                "error": self.last_error,
            }
            pictures = self.picture_list()
            snapshot["pictures"] = pictures
            snapshot["picture"] = self.resolve_picture(scene.get("picture", "")) or ""
            snapshot["windows"] = self.windows_snapshot()
            return snapshot

    def apply_command(self, msg: dict) -> tuple[bool, str]:
        """Handle one JSON command from the phone (or any WebSocket client)."""
        if not isinstance(msg, dict):
            return False, "bad message"
        ctype = str(msg.get("type") or "")
        try:
            if ctype == "start_stream":
                self.start_stream()
            elif ctype == "stop_stream":
                self.stop_stream()
            elif ctype == "set_scene":
                self.set_scene(str(msg.get("scene") or ""), window_id=msg.get("window_id"), picture=msg.get("picture"))
            elif ctype in ("set_mute", "set_volume"):
                target = str(msg.get("target") or "")
                if target not in ("desktop", "mic"):
                    raise StudioError("target must be desktop or mic")
                if ctype == "set_mute":
                    self.set_audio(target, muted=bool(msg.get("muted")))
                else:
                    try:
                        volume = int(msg.get("volume"))
                    except (TypeError, ValueError) as exc:
                        raise StudioError("volume must be a number from 0 to 100") from exc
                    self.set_audio(target, volume=volume)
            elif ctype == "set_aspect":
                self.set_aspect(str(msg.get("aspect") or ""))
            elif ctype == "set_bitrate":
                self.set_bitrate(int(msg.get("kbps")))
            elif ctype == "set_low_ram":
                self.set_low_ram(bool(msg.get("enabled")))
            elif ctype == "refresh":
                self.refresh_windows()
                self.notify()
            elif ctype == "ping":
                pass
            else:
                raise StudioError("unknown command: " + ctype)
            return True, ""
        except StudioError as exc:
            return False, str(exc)
        except Exception as exc:  # keep the server alive on unexpected errors
            return False, f"{exc.__class__.__name__}: {exc}"

    def shutdown(self) -> None:
        self.chat.stop()
        self.preview_stop()
        self.stop_stream()
