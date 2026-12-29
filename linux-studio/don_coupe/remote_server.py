"""Local Wi-Fi control server for Don Coupé Remote.

  * HTTP  :8080  GET /  (info)   GET /api/state (JSON)   GET /ws (WebSocket control)
  * UDP   :8089  discovery: answers "DCS_DISCOVER" and announces itself every 5 s
  * LAN IP detection: skips loopback and virtual bridges (docker, virbr, veth, ...)

The server runs an asyncio loop in one daemon thread; the engine calls
notify() from any thread and the state is pushed to all WebSocket clients.
"""
from __future__ import annotations

import asyncio
import json
import re
import socket
import subprocess
import threading
import time

from . import APP_NAME, __version__

DISCOVERY_MAGIC = "DCS_DISCOVER"
VIRTUAL_PREFIXES = ("lo", "docker", "br-", "veth", "virbr", "vmnet", "tun", "tap", "wg", "tailscale",
                    "zt", "podman", "cni", "flannel", "kube", "dummy", "sit", "bond")
PHYSICAL_PREFIXES = ("wl", "wlan", "en", "eth", "ww")


def _iface_ok(name: str) -> bool:
    low = name.lower()
    return bool(low) and not low.startswith(VIRTUAL_PREFIXES)


def _iface_ip(iface: str) -> str | None:
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show", "dev", iface],
                             capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"inet\s+(\d+\.\d+\.\d+\.\d+)/", out)
    if m and not m.group(1).startswith(("127.", "169.254.")):
        return m.group(1)
    return None


def detect_lan_ip() -> str:
    """Best guess for the real Wi-Fi / Ethernet IPv4 address of this machine."""
    # 1) interface that carries the default route
    try:
        out = subprocess.run(["ip", "-4", "route", "show", "default"], capture_output=True, text=True, timeout=3).stdout
        for line in out.splitlines():
            m = re.search(r"\bdev\s+(\S+)", line)
            if m and _iface_ok(m.group(1)):
                ip = _iface_ip(m.group(1))
                if ip:
                    return ip
    except (OSError, subprocess.SubprocessError):
        pass
    # 2) any global IPv4 on a physical-looking interface
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show", "scope", "global"],
                             capture_output=True, text=True, timeout=3).stdout
        candidates: list[tuple[int, str]] = []
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 4 and parts[2] == "inet":
                iface = parts[1].split("@")[0]
                ip = parts[3].split("/")[0]
                if not _iface_ok(iface) or ip.startswith(("127.", "169.254.")):
                    continue
                prio = 0 if iface.lower().startswith(PHYSICAL_PREFIXES) else 1
                candidates.append((prio, ip))
        if candidates:
            candidates.sort()
            return candidates[0][1]
    except (OSError, subprocess.SubprocessError):
        pass
    # 3) routing-table trick (no packet is sent)
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("8.8.8.8", 80))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith(("127.", "169.254.")):
                return ip
        finally:
            sock.close()
    except OSError:
        pass
    return "127.0.0.1"


class RemoteServer:
    def __init__(self, engine, bind: str = "0.0.0.0", http_port: int = 8080, discovery_port: int = 8089):
        self.engine = engine
        self.bind = bind
        self.http_port = int(http_port)
        self.discovery_port = int(discovery_port)
        self.lan_ip = detect_lan_ip()
        self.error = ""
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._clients: set = set()
        self._runner = None
        self._udp = None
        self._started = threading.Event()
        self._dirty = threading.Event()
        self._last_send = 0.0
        self._stopping = False
        self._state_lock = threading.Lock()

    # ---- public API ------------------------------------------------------
    def info(self) -> dict:
        return {"running": bool(self._started.is_set() and not self._stopping and not self.error),
                "ip": self.lan_ip, "port": self.http_port, "discovery_port": self.discovery_port,
                "error": self.error}

    def pair_payload(self) -> dict:
        return {"v": 1, "h": self.lan_ip, "p": self.http_port, "t": self.engine.cfg["pair_token"],
                "n": socket.gethostname()}

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True, name="remote-server")
        self._thread.start()
        self._started.wait(timeout=5.0)

    def stop(self) -> None:
        self._stopping = True
        loop = self._loop
        if loop is not None:
            try:
                loop.call_soon_threadsafe(self._cancel_tasks)
            except RuntimeError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=3.0)

    def _cancel_tasks(self) -> None:
        loop = self._loop
        if loop is None:
            return
        try:
            for task in asyncio.all_tasks(loop):
                task.cancel()
        except RuntimeError:
            pass

    def notify(self) -> None:
        self._dirty.set()

    # ---- event loop ------------------------------------------------------
    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            from aiohttp import web
            app = web.Application()
            app.router.add_get("/", self._http_root)
            app.router.add_get("/api/state", self._http_state)
            app.router.add_get("/ws", self._ws_handler)
            runner = web.AppRunner(app, access_log=None)
            loop.run_until_complete(runner.setup())
            site = web.TCPSite(runner, self.bind, self.http_port)
            loop.run_until_complete(site.start())
            self._runner = runner
            transport, _proto = loop.run_until_complete(loop.create_datagram_endpoint(
                lambda: _DiscoveryProtocol(self), local_addr=(self.bind, self.discovery_port), allow_broadcast=True))
            self._udp = transport
            loop.create_task(self._broadcaster())
            loop.create_task(self._announcer())
            self.engine.add_listener(self.notify)
            self._started.set()
            loop.run_forever()
        except Exception as exc:  # port in use, etc.
            self.error = f"{exc.__class__.__name__}: {exc}"
            self._started.set()
        finally:
            try:
                pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception:
                pass
            try:
                if self._udp is not None:
                    self._udp.close()
                if self._runner is not None:
                    loop.run_until_complete(self._runner.cleanup())
            except Exception:
                pass
            try:
                loop.close()
            except Exception:
                pass

    async def _broadcaster(self) -> None:
        """Push state on every change, and at least every 0.5 s while live."""
        while True:
            await asyncio.sleep(0.25)
            try:
                self.engine.check_health()
            except Exception:
                pass
            dirty = self._dirty.is_set()
            live = self.engine.live
            interval = 0.5 if live else 2.0
            if dirty or (time.time() - self._last_send) >= interval:
                self._dirty.clear()
                await self._broadcast()

    async def _broadcast(self) -> None:
        self._last_send = time.time()
        if not self._clients:
            return
        try:
            text = json.dumps({"type": "state", "data": self.engine.state_snapshot()})
        except Exception:
            return
        for ws in list(self._clients):
            try:
                if ws.closed:
                    self._clients.discard(ws)
                    continue
                await ws.send_str(text)
            except Exception:
                self._clients.discard(ws)

    async def _announcer(self) -> None:
        payload = json.dumps(self._announce_payload()).encode("utf-8")
        while True:
            await asyncio.sleep(5.0)
            try:
                self._udp.sendto(payload, ("255.255.255.255", self.discovery_port))
            except Exception:
                pass

    def _announce_payload(self) -> dict:
        return {"app": APP_NAME, "type": "dcs-here", "v": 1, "h": self.lan_ip, "p": self.http_port,
                "t": self.engine.cfg["pair_token"], "n": socket.gethostname(), "ver": __version__}

    # ---- HTTP ------------------------------------------------------------
    async def _http_root(self, request):
        from aiohttp import web
        return web.json_response({"app": APP_NAME, "version": __version__, "host": self.lan_ip,
                                  "port": self.http_port, "ws": "/ws", "state": "/api/state"})

    async def _http_state(self, request):
        from aiohttp import web
        return web.json_response(self.engine.state_snapshot())

    # ---- WebSocket -------------------------------------------------------
    async def _ws_handler(self, request):
        from aiohttp import web, WSMsgType
        token = request.query.get("token", "")
        if token != self.engine.cfg["pair_token"]:
            return web.Response(status=403, text="bad pair token")
        ws = web.WebSocketResponse(heartbeat=20.0, max_msg_size=65536)
        await ws.prepare(request)
        self._clients.add(ws)
        try:
            await ws.send_str(json.dumps({"type": "state", "data": self.engine.state_snapshot()}))
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    await self._handle_text(ws, msg.data)
                elif msg.type == WSMsgType.ERROR:
                    break
        finally:
            self._clients.discard(ws)
        return ws

    async def _handle_text(self, ws, text: str) -> None:
        loop = asyncio.get_running_loop()
        try:
            data = json.loads(text)
        except ValueError:
            await ws.send_str(json.dumps({"type": "ack", "ok": False, "error": "invalid JSON"}))
            return
        if not isinstance(data, dict) or data.get("token", self.engine.cfg["pair_token"]) != self.engine.cfg["pair_token"]:
            await ws.send_str(json.dumps({"type": "ack", "ok": False, "error": "bad pair token"}))
            return
        ok, err = await loop.run_in_executor(None, self.engine.apply_command, data)
        ack = {"type": "ack", "ok": ok, "command": data.get("type")}
        if not ok:
            ack["error"] = err
        try:
            await ws.send_str(json.dumps(ack))
        except Exception:
            pass
        await self._broadcast()


class _DiscoveryProtocol(asyncio.DatagramProtocol):
    def __init__(self, server: RemoteServer):
        self.server = server
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr) -> None:
        text = data.decode("utf-8", "ignore")
        if DISCOVERY_MAGIC in text or "dcs-who" in text.lower():
            payload = json.dumps(self.server._announce_payload()).encode("utf-8")
            try:
                self.transport.sendto(payload, addr)
            except Exception:
                pass
