"""X11 helpers: open windows, window geometry and screen size."""
from __future__ import annotations

import os
import re
import shutil
import subprocess


def _run(cmd: list[str], timeout: float = 3.0) -> str:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return res.stdout if res.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def display_name() -> str:
    """Return the X display in x11grab form, e.g. ':0.0'."""
    disp = (os.environ.get("DISPLAY") or ":0").strip()
    m = re.match(r"^([^:]*):(\d+)(?:\.(\d+))?$", disp)
    if not m:
        return disp
    host, num, screen = m.group(1), m.group(2), m.group(3) or "0"
    return f"{host}:{num}.{screen}"


def screen_size(display: str | None = None) -> tuple[int, int] | None:
    """Size of the whole X screen (all monitors), or None when it cannot be read."""
    env = dict(os.environ)
    if display:
        env["DISPLAY"] = display
    if shutil.which("xrandr"):
        try:
            out = subprocess.run(["xrandr", "--current"], capture_output=True, text=True, timeout=3, env=env).stdout
            m = re.search(r"current\s+(\d+)\s*x\s*(\d+)", out)
            if m:
                return int(m.group(1)), int(m.group(2))
        except (OSError, subprocess.SubprocessError):
            pass
    if shutil.which("xdpyinfo"):
        try:
            out = subprocess.run(["xdpyinfo"], capture_output=True, text=True, timeout=3, env=env).stdout
            m = re.search(r"dimensions:\s+(\d+)x(\d+)\s+pixels", out)
            if m:
                return int(m.group(1)), int(m.group(2))
        except (OSError, subprocess.SubprocessError):
            pass
    return None


def list_windows() -> list[dict]:
    """Open top-level windows: [{'id': '0x03a00007', 'title': ..., 'x','y','width','height'}] ."""
    windows: list[dict] = []
    seen: set[str] = set()
    out = _run(["wmctrl", "-lG"])
    for line in out.splitlines():
        parts = line.split(None, 7)
        if len(parts) < 7:
            continue
        wid = parts[0].lower()
        try:
            x, y, w, h = int(parts[2]), int(parts[3]), int(parts[4]), int(parts[5])
        except ValueError:
            continue
        title = parts[7].strip() if len(parts) > 7 else ""
        if w < 16 or h < 16 or wid in seen:
            continue
        seen.add(wid)
        windows.append({"id": wid, "title": title or wid, "x": x, "y": y, "width": w, "height": h})
    if windows:
        return sorted(windows, key=lambda item: item["title"].lower())

    # Fallback: xwininfo -root -tree
    out = _run(["xwininfo", "-root", "-tree"])
    for line in out.splitlines():
        m = re.match(r'^\s*(0x[0-9a-fA-F]+)\s+"(.*)":\s+\([^)]*\)\s+(\d+)x(\d+)\+(-?\d+)\+(-?\d+)\s+\+(-?\d+)\+(-?\d+)\s*$', line)
        if not m:
            continue
        wid = m.group(1).lower()
        title = m.group(2)
        w, h, x, y = int(m.group(3)), int(m.group(4)), int(m.group(7)), int(m.group(8))
        if w < 16 or h < 16 or wid in seen or title in ("", "xwininfo"):
            continue
        seen.add(wid)
        windows.append({"id": wid, "title": title, "x": x, "y": y, "width": w, "height": h})
    return sorted(windows, key=lambda item: item["title"].lower())


def window_geometry(window_id: str, display: str | None = None) -> dict | None:
    """Absolute position and size of one window, read with xwininfo (fallback wmctrl)."""
    wid = window_id.strip()
    if not wid:
        return None
    if not wid.lower().startswith("0x"):
        try:
            wid = hex(int(wid, 10))
        except ValueError:
            return None
    env = dict(os.environ)
    if display:
        env["DISPLAY"] = display
    title = ""
    try:
        res = subprocess.run(["xwininfo", "-id", wid], capture_output=True, text=True, timeout=3, env=env)
        out = res.stdout if res.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        out = ""
    if out:
        def grab(label: str) -> int | None:
            m = re.search(rf"{label}:\s+(-?\d+)", out)
            return int(m.group(1)) if m else None

        x = grab(r"Absolute upper-left X")
        y = grab(r"Absolute upper-left Y")
        w = grab(r"Width")
        h = grab(r"Height")
        name = re.search(r'xwininfo: Window id: \S+ "(.*)"', out)
        if name:
            title = name.group(1)
        if None not in (x, y, w, h) and w >= 16 and h >= 16:
            return {"id": wid.lower(), "title": title, "x": max(0, x), "y": max(0, y), "width": w, "height": h}
    for win in list_windows():
        if win["id"] == wid.lower():
            return win
    return None
