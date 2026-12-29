"""Live chat readers: Twitch IRC and TikTok (Euler Stream WebSocket).

Both readers run in daemon threads and never block the UI.  The message
history is a deque with maxlen=50, so it cannot grow during long streams.
"""
from __future__ import annotations

import asyncio
import json
import random
import re
import socket
import threading
import time
from collections import deque

CHAT_MAX = 50
TWITCH_HOST = "irc.chat.twitch.tv"
TWITCH_PORT = 6667


class ChatHub:
    def __init__(self, on_update=None):
        self.messages: deque = deque(maxlen=CHAT_MAX)
        self.status: dict[str, str] = {"twitch": "off", "tiktok": "off"}
        self.lock = threading.Lock()
        self.on_update = on_update
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._cfg: dict = {}

    # ---- message bus -----------------------------------------------------
    def set_status(self, platform: str, text: str) -> None:
        with self.lock:
            self.status[platform] = text
        self._changed()

    def add(self, platform: str, user: str, text: str) -> None:
        text = re.sub(r"\s+", " ", str(text or "")).strip()[:300]
        user = str(user or "?").strip()[:60] or "?"
        if not text:
            return
        with self.lock:
            self.messages.append({"platform": platform, "user": user, "text": text, "ts": time.time()})
        self._changed()

    def _changed(self) -> None:
        if self.on_update:
            try:
                self.on_update()
            except Exception:
                pass

    def snapshot(self) -> tuple[list[dict], dict[str, str]]:
        with self.lock:
            return list(self.messages), dict(self.status)

    # ---- lifecycle -------------------------------------------------------
    def configure(self, cfg: dict) -> None:
        """(Re)start readers from settings.  Called by the UI when chat changes."""
        self.stop()
        self._stop = threading.Event()
        self._cfg = dict(cfg)
        self.set_status("twitch", "off")
        self.set_status("tiktok", "off")
        if not cfg.get("chat_enabled"):
            return
        channel = (cfg.get("twitch_channel") or "").strip().lstrip("#")
        if channel:
            t = threading.Thread(target=_twitch_loop, args=(self, channel, cfg.get("twitch_token") or "",
                                                           cfg.get("twitch_nick") or "", self._stop),
                                 daemon=True, name="chat-twitch")
            self._threads.append(t)
            t.start()
        tiktok_user = (cfg.get("tiktok_user") or "").strip().lstrip("@")
        if tiktok_user:
            template = cfg.get("tiktok_ws_url") or ""
            api_key = (cfg.get("tiktok_api_key") or "").strip()
            if not template:
                self.set_status("tiktok", "no WebSocket URL configured")
            elif "{key}" in template and not api_key:
                self.set_status("tiktok", "API key needed (Euler Stream)")
            else:
                t = threading.Thread(target=_tiktok_thread, args=(self, tiktok_user, api_key, template, self._stop),
                                     daemon=True, name="chat-tiktok")
                self._threads.append(t)
                t.start()

    def stop(self) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout=0.2)
        self._threads = []


# ---------------------------------------------------------------------------
# Twitch IRC (read-only; works anonymously with a justinfan nick)
# ---------------------------------------------------------------------------
def _twitch_loop(hub: ChatHub, channel: str, token: str, nick: str, stop: threading.Event) -> None:
    backoff = 3.0
    while not stop.is_set():
        sock = None
        try:
            hub.set_status("twitch", "connecting")
            sock = socket.create_connection((TWITCH_HOST, TWITCH_PORT), timeout=15)
            sock.settimeout(1.0)
            token = token.strip()
            if token.lower().startswith("oauth:"):
                token = token[6:]
            if token:
                login = nick.strip() or channel
                _send(sock, f"PASS oauth:{token}")
                _send(sock, f"NICK {login}")
            else:
                login = "justinfan" + str(random.randint(10000, 99999))
                _send(sock, f"NICK {login}")
            _send(sock, "CAP REQ :twitch.tv/commands")
            _send(sock, f"JOIN #{channel}")
            hub.set_status("twitch", f"connecting #{channel}")
            buf = ""
            backoff = 3.0
            while not stop.is_set():
                try:
                    data = sock.recv(8192)
                except socket.timeout:
                    continue
                if not data:
                    break
                buf += data.decode("utf-8", "replace")
                while "\r\n" in buf:
                    line, buf = buf.split("\r\n", 1)
                    _twitch_line(hub, channel, line, sock)
        except OSError as exc:
            hub.set_status("twitch", f"retrying ({exc.__class__.__name__})")
        finally:
            try:
                if sock:
                    sock.close()
            except OSError:
                pass
        if stop.wait(backoff):
            break
        backoff = min(backoff * 1.6, 30.0)
    hub.set_status("twitch", "off")


def _send(sock: socket.socket, line: str) -> None:
    sock.sendall((line + "\r\n").encode("utf-8"))


def _twitch_line(hub: ChatHub, channel: str, line: str, sock: socket.socket) -> None:
    if line.startswith("PING"):
        try:
            _send(sock, "PONG :tmi.twitch.tv")
        except OSError:
            pass
        return
    m = re.match(r"^:([^!\s]+)![^\s]+ PRIVMSG #[^\s]+ :(.*)$", line)
    if m:
        hub.add("twitch", m.group(1), m.group(2))
        return
    if " 366 " in line and "End of /NAMES list" in line:
        hub.set_status("twitch", f"live #{channel}")
        return
    m = re.match(r"^:tmi\.twitch\.tv NOTICE \S+ :(.*)$", line)
    if m:
        note = m.group(1).strip()
        hub.set_status("twitch", note[:80])
        return
    if "RECONNECT" in line:
        try:
            sock.close()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# TikTok chat: Euler Stream WebSocket (https://www.eulerstream.com)
# ---------------------------------------------------------------------------
def _tiktok_thread(hub: ChatHub, user: str, api_key: str, template: str, stop: threading.Event) -> None:
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(_tiktok_loop(hub, user, api_key, template, stop))
    except Exception as exc:  # never kill the chat thread silently
        hub.set_status("tiktok", f"error ({exc.__class__.__name__})")
    finally:
        try:
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        except Exception:
            pass
        loop.close()
        hub.set_status("tiktok", "off")


async def _tiktok_loop(hub: ChatHub, user: str, api_key: str, template: str, stop: threading.Event) -> None:
    import aiohttp

    url = template.format(user=user, key=api_key)
    backoff = 3.0
    while not stop.is_set():
        try:
            hub.set_status("tiktok", f"connecting @{user}")
            timeout = aiohttp.ClientTimeout(total=None, sock_connect=15)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.ws_connect(url, heartbeat=25, max_msg_size=512 * 1024) as ws:
                    hub.set_status("tiktok", f"live @{user}")
                    backoff = 3.0
                    while not stop.is_set():
                        try:
                            msg = await asyncio.wait_for(ws.receive(), timeout=1.0)
                        except asyncio.TimeoutError:
                            continue
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            _tiktok_message(hub, msg.data)
                        elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSE,
                                          aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.ERROR):
                            break
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            hub.set_status("tiktok", f"retrying ({exc.__class__.__name__})")
        if stop.is_set():
            break
        await asyncio.sleep(backoff)
        backoff = min(backoff * 1.6, 30.0)


def _tiktok_message(hub: ChatHub, raw: str) -> None:
    """Parse one Euler Stream event.  Chat comments carry data.comment."""
    try:
        event = json.loads(raw)
    except ValueError:
        return
    if not isinstance(event, dict):
        return
    mtype = event.get("type")
    data = event.get("data") if isinstance(event.get("data"), dict) else event
    if not isinstance(data, dict):
        return
    text = data.get("comment") if isinstance(data.get("comment"), str) else None
    if text is None:
        for key in ("content", "text", "message"):
            if isinstance(data.get(key), str):
                text = data[key]
                break
    is_chat = mtype in (2, "2", "comment", "WebcastChatMessage", "chat") or (isinstance(text, str) and mtype is None)
    if not is_chat or not isinstance(text, str):
        return
    user_obj = data.get("user") if isinstance(data.get("user"), dict) else {}
    uname = (user_obj.get("uniqueId") or user_obj.get("nickname") or user_obj.get("id")
             or data.get("uniqueId") or data.get("username") or "tiktok")
    hub.add("tiktok", str(uname), text)
