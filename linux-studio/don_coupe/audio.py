"""PulseAudio / PipeWire-Pulse mixing through pactl.

The mixer never changes the level of the speakers or the microphone itself.
It changes the volume and mute state of FFmpeg's own recording streams
("source outputs" in PulseAudio terms).  If FFmpeg's streams cannot be found
the monitor/microphone source is used as a fallback.
"""
from __future__ import annotations

import re
import shutil
import subprocess


def _pactl(*args: str, timeout: float = 3.0) -> tuple[int, str]:
    try:
        res = subprocess.run(["pactl", *args], capture_output=True, text=True, timeout=timeout)
        return res.returncode, res.stdout
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def _parse_blocks(text: str, header_re: str) -> list[dict]:
    """Split `pactl list ...` output into blocks keyed by their '#N' header."""
    blocks: list[dict] = []
    current: dict | None = None
    for line in text.splitlines():
        m = re.match(header_re, line)
        if m:
            current = {"index": int(m.group(1)), "raw": []}
            blocks.append(current)
            continue
        if current is not None:
            current["raw"].append(line)
            fm = re.match(r"^\s*([A-Za-z ]+):\s*(.*)$", line)
            if fm and fm.group(1).strip() not in current:
                current[fm.group(1).strip().lower()] = fm.group(2).strip()
            pm = re.search(r'application\.name\s*=\s*"([^"]*)"', line)
            if pm:
                current["app_name"] = pm.group(1)
    return blocks


class PulseAudio:
    def __init__(self) -> None:
        self._default_sink: str | None = None
        self._default_source: str | None = None

    # ---- discovery -------------------------------------------------------
    def available(self) -> bool:
        if not shutil.which("pactl"):
            return False
        code, out = _pactl("info")
        return code == 0 and "Server Name" in out

    def refresh_defaults(self) -> None:
        self._default_sink = None
        self._default_source = None
        code, out = _pactl("get-default-sink")
        if code == 0 and out.strip():
            self._default_sink = out.strip().splitlines()[0]
        code, out = _pactl("get-default-source")
        if code == 0 and out.strip():
            self._default_source = out.strip().splitlines()[0]
        if not self._default_sink or not self._default_source:
            code, info = _pactl("info")
            for line in info.splitlines():
                if line.startswith("Default Sink:") and not self._default_sink:
                    self._default_sink = line.split(":", 1)[1].strip()
                elif line.startswith("Default Source:") and not self._default_source:
                    self._default_source = line.split(":", 1)[1].strip()

    def default_sink(self) -> str | None:
        if self._default_sink is None and self.available():
            self.refresh_defaults()
        return self._default_sink

    def sources(self) -> list[tuple[int, str]]:
        code, out = _pactl("list", "short", "sources")
        result: list[tuple[int, str]] = []
        if code != 0:
            return result
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2:
                try:
                    result.append((int(parts[0]), parts[1]))
                except ValueError:
                    continue
        return result

    def monitor_source(self) -> str | None:
        sink = self.default_sink()
        if sink:
            return sink + ".monitor"
        names = [name for _, name in self.sources() if name.endswith(".monitor")]
        return names[0] if names else None

    def mic_source(self) -> str | None:
        if self._default_source is None:
            self.refresh_defaults()
        src = self._default_source
        names = [name for _, name in self.sources() if not name.endswith(".monitor")]
        if src and not src.endswith(".monitor"):
            return src
        return names[0] if names else None

    def capture_sources(self) -> list[tuple[str, str]]:
        """Ordered [(label, pulse source name)] for the FFmpeg mixer: desktop first, then mic."""
        if not self.available():
            return []
        self.refresh_defaults()
        out: list[tuple[str, str]] = []
        monitor = self.monitor_source()
        if monitor:
            out.append(("desktop", monitor))
        mic = self.mic_source()
        if mic and mic != monitor:
            out.append(("mic", mic))
        return out

    # ---- FFmpeg recording streams ---------------------------------------
    def source_outputs(self) -> list[dict]:
        code, out = _pactl("list", "source-outputs")
        if code != 0:
            return []
        return _parse_blocks(out, r"^Source Output #(\d+)\s*$")

    def _ffmpeg_outputs_for(self, source_name: str) -> list[dict]:
        idx_to_name = {idx: name for idx, name in self.sources()}
        matches: list[dict] = []
        for block in self.source_outputs():
            src = block.get("source", "")
            if src == source_name or idx_to_name.get(_to_int(src)) == source_name:
                matches.append(block)
        ff = [b for b in matches if "ffmpeg" in (b.get("app_name") or "").lower()]
        return ff or matches

    def apply(self, target: str, source_name: str | None, volume: int, muted: bool) -> bool:
        """Apply volume/mute to the FFmpeg capture stream for 'desktop' or 'mic'."""
        if not source_name:
            return False
        volume = max(0, min(100, int(volume)))
        outputs = self._ffmpeg_outputs_for(source_name)
        if outputs:
            ok = True
            for block in outputs:
                idx = str(block["index"])
                code, _ = _pactl("set-source-output-volume", idx, f"{volume}%")
                ok = ok and code == 0
                code, _ = _pactl("set-source-output-mute", idx, "1" if muted else "0")
                ok = ok and code == 0
            return ok
        # fallback: volume of the monitor / microphone source itself
        code, _ = _pactl("set-source-volume", source_name, f"{volume}%")
        code2, _ = _pactl("set-source-mute", source_name, "1" if muted else "0")
        return code == 0 and code2 == 0


def _to_int(value: str) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None
