#!/usr/bin/env python3
"""Tests for the Don Coupé Remote server (HTTP, WebSocket, UDP discovery) and chat readers.

No X display, FFmpeg or RTMP server is needed for this test.
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from don_coupe import chat as chatmod  # noqa: E402
from don_coupe.config import Config  # noqa: E402
from don_coupe.engine import StudioEngine  # noqa: E402
from don_coupe.remote_server import RemoteServer  # noqa: E402

FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("PASS  " if cond else "FAIL  ") + name + (f"  [{detail}]" if detail else ""), flush=True)
    if not cond:
        FAILS.append(name)


def free_port(kind=socket.SOCK_STREAM) -> int:
    s = socket.socket(socket.AF_INET, kind)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


async def ws_command(ws, message) -> tuple[dict | None, dict | None]:
    """Send one command, collect its ack and the next state push."""
    await ws.send_str(message if isinstance(message, str) else json.dumps(message))
    ack = None
    state = None
    end = time.time() + 6
    while time.time() < end and (ack is None or state is None):
        try:
            msg = json.loads((await ws.receive(timeout=0.5)).data)
        except asyncio.TimeoutError:
            continue
        if msg.get("type") == "ack" and ack is None:
            ack = msg
        elif msg.get("type") == "state":
            state = msg.get("data")
    return ack, state


async def server_checks(http_port: int, discovery_port: int, token: str) -> None:
    import aiohttp

    async with aiohttp.ClientSession() as session:
        async with session.get(f"http://127.0.0.1:{http_port}/") as r:
            root = await r.json()
            check("HTTP / lists the server", r.status == 200 and root.get("app") == "Don Coupé Studios", str(root)[:90])
        async with session.get(f"http://127.0.0.1:{http_port}/api/state") as r:
            st = await r.json()
            check("HTTP /api/state returns a state snapshot", r.status == 200 and "live" in st and "audio" in st and "windows" in st)

        bad_status = None
        try:
            async with session.ws_connect(f"http://127.0.0.1:{http_port}/ws?token=wrong", max_msg_size=65536) as ws:
                await ws.receive()
        except aiohttp.WSServerHandshakeError as exc:
            bad_status = exc.status
        check("WebSocket rejects a wrong token with 403", bad_status == 403, str(bad_status))

        async with session.ws_connect(f"http://127.0.0.1:{http_port}/ws?token={token}", max_msg_size=65536) as ws:
            first = json.loads((await ws.receive(timeout=5)).data)
            check("WebSocket sends state on connect", first.get("type") == "state" and "scene" in first.get("data", {}))

            ack, state = await ws_command(ws, {"type": "set_mute", "target": "mic", "muted": True})
            check("set_mute acknowledged", bool(ack and ack.get("ok")), str(ack))
            check("mic mute appears in pushed state", bool(state and state["audio"]["mic_muted"]))

            ack, state = await ws_command(ws, {"type": "set_mute", "target": "desktop", "muted": True})
            check("desktop mute acknowledged", bool(ack and ack.get("ok")), str(ack))
            check("desktop mute appears in pushed state", bool(state and state["audio"]["desktop_muted"]))

            ack, state = await ws_command(ws, {"type": "set_scene", "scene": "picture", "picture": "brb.png"})
            check("set_scene picture acknowledged", bool(ack and ack.get("ok")), str(ack))
            check("picture scene in pushed state", bool(state and state["scene"]["type"] == "picture"), str(state and state["scene"]))

            ack, state = await ws_command(ws, {"type": "set_aspect", "aspect": "16:9"})
            check("set_aspect acknowledged", bool(ack and ack.get("ok")), str(ack))
            check("aspect in pushed state", bool(state and state["width"] == 1280 and state["height"] == 720))

            ack, state = await ws_command(ws, {"type": "set_scene", "scene": "window", "window_id": "0x0badf00d"})
            check("missing window is refused", bool(ack and ack.get("ok") is False and "window" in ack.get("error", "").lower()), str(ack))

            ack, state = await ws_command(ws, {"type": "start_stream"})
            check("start_stream without stream key is refused", bool(ack and ack.get("ok") is False and "key" in ack.get("error", "").lower()), str(ack))

            ack, _ = await ws_command(ws, {"type": "ping"})
            check("ping acknowledged", bool(ack and ack.get("ok")), str(ack))

            ack, _ = await ws_command(ws, {"type": "bogus"})
            check("unknown command refused", bool(ack and ack.get("ok") is False), str(ack))

            ack, _ = await ws_command(ws, "not json")
            check("invalid JSON refused", bool(ack and ack.get("ok") is False and "JSON" in ack.get("error", "")), str(ack))

            ack, _ = await ws_command(ws, {"type": "ping", "token": "wrong"})
            check("wrong token inside a command is refused", bool(ack and ack.get("ok") is False), str(ack))


def udp_discovery_check(discovery_port: int, token: str) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(2.0)
    try:
        sock.sendto(b"DCS_DISCOVER", ("127.0.0.1", discovery_port))
        data, _addr = sock.recvfrom(4096)
        info = json.loads(data.decode("utf-8"))
        check("UDP discovery replies with dcs-here", info.get("type") == "dcs-here" and info.get("t") == token, str(info)[:90])
        check("UDP discovery carries host, port and name", bool(info.get("h")) and info.get("p") and info.get("n"), str(info)[:90])
    except OSError as exc:
        check("UDP discovery replies with dcs-here", False, str(exc))
    finally:
        sock.close()


def fake_twitch_server(port: int, count: int, ready: threading.Event, stop: threading.Event) -> None:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(1)
    srv.settimeout(5)
    ready.set()
    conn = None
    try:
        conn, _ = srv.accept()
        conn.settimeout(1)
        buf = b""
        while b"JOIN" not in buf and not stop.is_set():
            try:
                chunk = conn.recv(1024)
            except socket.timeout:
                continue
            if not chunk:
                break
            buf += chunk
        conn.sendall(b":tmi.twitch.tv 366 justinfan12345 #chan :End of /NAMES list\r\n")
        for i in range(count):
            line = f":user{i}!user{i}@user{i}.tmi.twitch.tv PRIVMSG #chan :hello number {i}\r\n"
            conn.sendall(line.encode("utf-8"))
        while not stop.is_set():
            time.sleep(0.1)
    except OSError:
        pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass
        srv.close()


def chat_checks() -> None:
    # ---- Twitch: 120 lines, history stays capped at 50 ----
    port = free_port()
    ready, stop = threading.Event(), threading.Event()
    srv_thread = threading.Thread(target=fake_twitch_server, args=(port, 120, ready, stop), daemon=True)
    srv_thread.start()
    ready.wait(timeout=3)

    old_host, old_port = chatmod.TWITCH_HOST, chatmod.TWITCH_PORT
    chatmod.TWITCH_HOST, chatmod.TWITCH_PORT = "127.0.0.1", port
    hub = chatmod.ChatHub()
    try:
        hub.configure({"chat_enabled": True, "twitch_channel": "chan", "twitch_token": "", "tiktok_user": ""})
        end = time.time() + 8
        while time.time() < end:
            msgs, _status = hub.snapshot()
            if len(msgs) >= 50 and msgs[-1]["text"] == "hello number 119":
                break
            time.sleep(0.1)
        msgs, status = hub.snapshot()
        check("Twitch reader connects and reads messages", len(msgs) == 50 and msgs[-1]["text"] == "hello number 119",
              f"{len(msgs)} msgs, last={msgs[-1]['text'] if msgs else '-'}")
        check("Twitch chat history is capped at 50", len(msgs) == 50, str(len(msgs)))
        check("Twitch reader reports live", "live" in status.get("twitch", ""), status.get("twitch", ""))
        check("Twitch message has platform and user", msgs[-1]["platform"] == "twitch" and msgs[-1]["user"] == "user119")
    finally:
        stop.set()
        hub.stop()
        chatmod.TWITCH_HOST, chatmod.TWITCH_PORT = old_host, old_port
        srv_thread.join(timeout=2)

    # ---- TikTok: Euler Stream event parser ----
    hub2 = chatmod.ChatHub()
    chatmod._tiktok_message(hub2, json.dumps({"type": 2, "data": {"comment": "hi from tiktok", "user": {"uniqueId": "alice"}}}))
    chatmod._tiktok_message(hub2, json.dumps({"type": 1, "data": {"comment": "not a chat event"}}))
    chatmod._tiktok_message(hub2, json.dumps({"type": "WebcastChatMessage", "data": {"comment": "second", "user": {"nickname": "Bob"}}}))
    chatmod._tiktok_message(hub2, "not json")
    msgs2, _ = hub2.snapshot()
    check("TikTok parser reads chat comments only",
          len(msgs2) == 2 and msgs2[0]["user"] == "alice" and msgs2[0]["platform"] == "tiktok" and msgs2[1]["user"] == "Bob",
          str(msgs2))


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="dcs-remote-test-")
    os.environ["DCS_CONFIG_DIR"] = tmp
    os.environ["DCS_PICTURES_DIR"] = os.path.join(tmp, "pictures")
    os.environ.pop("DISPLAY", None)

    http_port = free_port()
    discovery_port = free_port(socket.SOCK_DGRAM)
    cfg = Config(tmp)
    cfg["http_port"] = http_port
    cfg["discovery_port"] = discovery_port
    cfg["server_url"] = "rtmp://127.0.0.1:1935/live"
    cfg["stream_key"] = ""
    cfg["low_ram"] = True
    cfg["chat_enabled"] = False
    cfg.save()

    engine = StudioEngine(cfg)
    remote = RemoteServer(engine, bind="127.0.0.1", http_port=http_port, discovery_port=discovery_port)
    engine.remote = remote
    remote.start()
    time.sleep(0.5)
    try:
        check("remote server is running", remote.info()["running"] is True, str(remote.info()))
        token = cfg["pair_token"]
        asyncio.run(server_checks(http_port, discovery_port, token))
        udp_discovery_check(discovery_port, token)
        check("QR payload has host, port and token",
              remote.pair_payload()["p"] == http_port and remote.pair_payload()["t"] == token and bool(remote.pair_payload()["h"]),
              str(remote.pair_payload()))
    finally:
        remote.stop()
        engine.shutdown()

    chat_checks()

    print("\nRESULT:", "ALL PASSED" if not FAILS else f"{len(FAILS)} FAILED: {FAILS}")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(main())
