"""Application entry point for Don Coupé Studios."""
from __future__ import annotations

import argparse
import signal
import sys

from . import APP_NAME, __version__
from .config import Config, bundled_assets_dir
from .engine import StudioEngine
from .remote_server import RemoteServer


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="don-coupe-studios", description=APP_NAME)
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    parser.add_argument("--config-dir", default=None, help="settings folder (default ~/.config/don-coupe-studios)")
    parser.add_argument("--http-port", type=int, default=None, help="remote control port (default 8080)")
    parser.add_argument("--discovery-port", type=int, default=None, help="UDP discovery port (default 8089)")
    args = parser.parse_args(argv)

    from PyQt6.QtGui import QIcon
    from PyQt6.QtWidgets import QApplication

    from .ui import MainWindow

    app = QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setDesktopFileName("don-coupe-studios")
    app.setOrganizationName("Don Coupe Studios")
    icon_path = bundled_assets_dir() / "icon.png"
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))

    cfg = Config(args.config_dir)
    engine = StudioEngine(cfg)
    http_port = args.http_port or int(cfg["http_port"])
    discovery_port = args.discovery_port or int(cfg["discovery_port"])
    remote = RemoteServer(engine, http_port=http_port, discovery_port=discovery_port)
    engine.remote = remote
    try:
        remote.start()
    except Exception as exc:  # the studio still works without the phone bridge
        remote.error = f"{exc.__class__.__name__}: {exc}"

    engine.chat.configure(cfg.data)

    window = MainWindow(engine, remote)
    window.show()

    # clean shutdown on Ctrl+C / SIGTERM (systemd, terminal)
    def _quit(*_args):
        app.quit()

    signal.signal(signal.SIGINT, _quit)
    signal.signal(signal.SIGTERM, _quit)

    try:
        return app.exec()
    finally:
        engine.shutdown()
        remote.stop()


if __name__ == "__main__":
    raise SystemExit(main())
