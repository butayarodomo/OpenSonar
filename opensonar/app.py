"""OpenSonar pure native desktop application entry point (0 Electron, 0 browser, 0 HTTP server)."""

from __future__ import annotations

import argparse
import logging
import threading
import time

from . import __app_name__, __version__
from .audio_manager import AudioManager
from .store import SonarStore
from .ui_tk import OpenSonarApp

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("opensonar")


def _start_tray_icon(on_show, on_quit) -> None:
    """Start optional system tray icon for quick Show/Quit without any browser."""
    try:
        import pystray
        from PIL import Image, ImageDraw
    except Exception:
        return

    img = Image.new("RGBA", (64, 64), (12, 15, 20, 255))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([4, 4, 60, 60], radius=14, fill=(255, 107, 26, 255))
    draw.arc([16, 16, 48, 48], start=30, end=210, fill=(255, 255, 255, 255), width=5)
    draw.arc([16, 16, 48, 48], start=210, end=30, fill=(12, 15, 20, 255), width=5)

    def _show(_icon, _item):
        on_show()

    def _exit(icon, _item):
        icon.stop()
        on_quit()

    menu = pystray.Menu(
        pystray.MenuItem("Open OpenSonar", _show, default=True),
        pystray.MenuItem("Quit", _exit),
    )
    icon = pystray.Icon("opensonar", img, f"{__app_name__} v{__version__}", menu)
    threading.Thread(target=icon.run, daemon=True).start()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OpenSonar Pure Native Linux Audio Mixer & DSP")
    parser.add_argument("--headless", action="store_true", help="Run background audio DSP engine without GUI window")
    parser.add_argument("--db", type=str, default=None, help="Custom SQLite database path")
    args = parser.parse_args(argv)

    store = SonarStore(db_path=args.db)
    audio = AudioManager(store)
    logger.info("OpenSonar v%s pure native engine started", __version__)

    if args.headless:
        try:
            while True:
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        audio.shutdown()
        store.close()
        return 0

    cleaned = threading.Event()

    def _cleanup() -> None:
        if cleaned.is_set():
            return
        cleaned.set()
        audio.shutdown()
        store.close()

    app = OpenSonarApp(store, audio, on_quit_cb=_cleanup)

    def _show_window() -> None:
        try:
            app.root.after(0, lambda: (app.root.deiconify(), app.root.lift()))
        except Exception:
            pass

    def _quit_app() -> None:
        try:
            app.root.after(0, app.close)
        except Exception:
            _cleanup()

    _start_tray_icon(_show_window, _quit_app)
    rc = app.run()
    _cleanup()
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
