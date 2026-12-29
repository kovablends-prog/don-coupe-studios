"""Persistent settings for Don Coupé Studios."""
from __future__ import annotations

import json
import os
import secrets
from pathlib import Path

from . import __version__

APP_ID = "don-coupe-studios"


def config_dir() -> Path:
    base = os.environ.get("DCS_CONFIG_DIR")
    if base:
        return Path(base)
    return Path.home() / ".config" / APP_ID


def pictures_dir() -> Path:
    base = os.environ.get("DCS_PICTURES_DIR")
    if base:
        return Path(base)
    return Path.home() / "Pictures" / "Don Coupé"


def bundled_assets_dir() -> Path:
    here = Path(__file__).resolve().parent / "assets"
    if here.is_dir():
        return here
    return Path("/usr/share/don-coupe-studios/assets")


TIKTOK_WS_TEMPLATE = "wss://ws.eulerstream.com?uniqueId={user}&apiKey={key}"

DEFAULTS: dict = {
    "version": __version__,
    # stream output
    "server_url": "",
    "stream_key": "",
    "aspect": "9:16",
    "bitrate": 2500,
    # scene
    "scene": {"type": "desktop", "window_id": "", "picture": "", "title": ""},
    "cursor": True,
    # audio mixer
    "desktop_volume": 80,
    "desktop_muted": False,
    "mic_volume": 100,
    "mic_muted": False,
    # performance
    "low_ram": False,
    "vaapi": True,
    "vaapi_device": "/dev/dri/renderD128",
    "bridge": "auto",          # auto | v4l2 | udp
    "v4l2_device": "",
    "ffmpeg": "",              # empty = "ffmpeg" from PATH
    "display": "",             # empty = $DISPLAY
    # remote control server
    "http_port": 8080,
    "discovery_port": 8089,
    "pair_token": "",
    # chat dock
    "chat_enabled": False,
    "twitch_channel": "",
    "twitch_token": "",
    "twitch_nick": "",
    "tiktok_user": "",
    "tiktok_api_key": "",
    "tiktok_ws_url": TIKTOK_WS_TEMPLATE,
}


class Config:
    """Tiny JSON-backed settings store (file mode 0600 because it holds the stream key)."""

    def __init__(self, directory: str | Path | None = None):
        self.dir = Path(directory) if directory else config_dir()
        self.path = self.dir / "config.json"
        self.data: dict = json.loads(json.dumps(DEFAULTS))
        self.load()
        if not self.data.get("pair_token"):
            self.data["pair_token"] = secrets.token_hex(4)
            self.save()

    def load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict):
            return
        for key, default in DEFAULTS.items():
            if key not in raw:
                continue
            value = raw[key]
            if key == "scene" and isinstance(value, dict):
                merged = dict(DEFAULTS["scene"])
                merged.update({k: value.get(k, merged[k]) for k in merged})
                self.data["scene"] = merged
            elif isinstance(value, type(default)) or default in ("", 0) or isinstance(default, (str, int, bool, dict)):
                self.data[key] = value
        # keep ports sane
        for key in ("http_port", "discovery_port"):
            try:
                port = int(self.data[key])
                if not (1024 <= port <= 65535):
                    raise ValueError
                self.data[key] = port
            except (TypeError, ValueError):
                self.data[key] = DEFAULTS[key]
        self.data["bitrate"] = int(self.data["bitrate"])
        if self.data["aspect"] not in ("9:16", "16:9"):
            self.data["aspect"] = DEFAULTS["aspect"]
        if self.data["bridge"] not in ("auto", "v4l2", "udp"):
            self.data["bridge"] = "auto"
        for key in ("desktop_volume", "mic_volume"):
            self.data[key] = max(0, min(100, int(self.data[key])))

    def save(self) -> None:
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            tmp.replace(self.path)
        except OSError:
            pass

    def __getitem__(self, key):
        return self.data[key]

    def __setitem__(self, key, value):
        self.data[key] = value

    def get(self, key, default=None):
        return self.data.get(key, default)
