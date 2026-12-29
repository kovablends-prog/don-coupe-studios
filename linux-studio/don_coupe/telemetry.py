"""Memory usage and FFmpeg progress telemetry (all history capped at 50 entries)."""
from __future__ import annotations

import os
import re
import threading
import time
from collections import deque

SAMPLE_MAX = 50


def _rss_kb(pid: int) -> int:
    try:
        with open(f"/proc/{pid}/status", "r", encoding="ascii", errors="ignore") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return 0


def process_tree(root: int | None = None) -> list[int]:
    """root plus all of its descendants."""
    root = root or os.getpid()
    children: dict[int, list[int]] = {}
    try:
        entries = os.listdir("/proc")
    except OSError:
        return [root]
    for name in entries:
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", "r", encoding="ascii", errors="ignore") as fh:
                stat = fh.read()
            # comm may contain spaces/parentheses; ppid follows the last ')'
            rest = stat[stat.rfind(")") + 2:].split()
            ppid = int(rest[1])
            children.setdefault(ppid, []).append(int(name))
        except (OSError, ValueError, IndexError):
            continue
    pids: list[int] = []
    stack = [root]
    seen: set[int] = set()
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        pids.append(pid)
        stack.extend(children.get(pid, []))
    return pids


def ram_mb(root: int | None = None) -> float:
    """Resident memory of this process and its FFmpeg children, in MB."""
    total_kb = 0
    for pid in process_tree(root):
        total_kb += _rss_kb(pid)
    return round(total_kb / 1024.0, 1)


def parse_bitrate_kbps(value: str) -> float:
    """Parse FFmpeg progress 'bitrate' values such as '2500.3kbits/s' or '2.5Mbits/s'."""
    if not value:
        return 0.0
    m = re.match(r"^\s*([0-9.]+)\s*([kKmM]?)", value)
    if not m:
        return 0.0
    try:
        num = float(m.group(1))
    except ValueError:
        return 0.0
    unit = m.group(2).lower()
    if unit == "m":
        num *= 1000.0
    return round(num, 1)


class ProgressReader(threading.Thread):
    """Reads `-progress pipe:1` key=value lines from an FFmpeg process."""

    def __init__(self, stream, on_sample):
        super().__init__(daemon=True, name="ffmpeg-progress")
        self.stream = stream
        self.on_sample = on_sample
        self.lock = threading.Lock()
        self.current: dict = {"fps": 0.0, "bitrate_kbps": 0.0, "out_time_s": 0.0, "frame": 0, "speed": ""}
        self.history: deque = deque(maxlen=SAMPLE_MAX)
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def latest(self) -> dict:
        with self.lock:
            return dict(self.current)

    def run(self) -> None:
        try:
            for raw in iter(self.stream.readline, b""):
                if self._stop.is_set():
                    break
                line = raw.decode("utf-8", "replace").strip() if isinstance(raw, bytes) else raw.strip()
                if "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip()
                if key == "progress":
                    self._emit()
                elif key == "fps":
                    self._set("fps", _safe_float(value))
                elif key == "bitrate":
                    self._set("bitrate_kbps", parse_bitrate_kbps(value))
                elif key == "out_time_us":
                    self._set("out_time_s", _safe_float(value) / 1_000_000.0)
                elif key == "out_time_ms":
                    # older builds report microseconds under the _ms name
                    if self.current.get("out_time_s", 0.0) == 0.0:
                        self._set("out_time_s", _safe_float(value) / 1_000_000.0)
                elif key == "frame":
                    self._set("frame", int(_safe_float(value)))
                elif key == "speed":
                    self._set("speed", value)
        except (OSError, ValueError):
            pass
        finally:
            self._emit()

    def _set(self, key: str, value) -> None:
        with self.lock:
            self.current[key] = value

    def _emit(self) -> None:
        with self.lock:
            sample = dict(self.current)
            sample["ts"] = time.time()
            if sample["bitrate_kbps"] == 0.0 and sample["out_time_s"] > 0.1 and self.current.get("total_size"):
                pass
            self.history.append(sample)
        try:
            self.on_sample(sample)
        except Exception:
            pass


def _safe_float(value: str) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0
