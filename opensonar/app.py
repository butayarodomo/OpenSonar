"""OpenSonar Linux desktop application entry point (SteelSeries Sonar GG clone)."""

from __future__ import annotations

import argparse
import ctypes
import logging
import os
import sys
import threading
import time
from pathlib import Path

from . import __app_name__, __version__
from .audio_manager import AudioManager
from .ipc import SingleInstanceServer, send_ipc_command
from .store import SonarStore

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("opensonar")


def _set_process_name(name: str = "open-sonar") -> None:
    """Set OS process comm and PulseAudio/PipeWire client metadata to OpenSonar."""
    os.environ.setdefault("PULSE_PROP_application.name", "OpenSonar")
    os.environ.setdefault("PULSE_PROP_application.id", "open-sonar")
    os.environ.setdefault("PULSE_PROP_application.icon_name", "open-sonar-classic")
    os.environ.setdefault("PULSE_PROP_application.process.binary", "open-sonar")
    try:
        libc = ctypes.CDLL("libc.so.6")
        libc.prctl(15, name.encode("ascii", "ignore")[:15], 0, 0, 0)
    except Exception:
        pass


def _ensure_display_env(wait_seconds: float = 0.0) -> bool:
    """Ensure Wayland/X11 env vars exist when launched early from systemd user / autostart."""
    runtime_dir = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    if runtime_dir.exists() and "XDG_RUNTIME_DIR" not in os.environ:
        os.environ["XDG_RUNTIME_DIR"] = str(runtime_dir)

    deadline = time.monotonic() + max(0.0, float(wait_seconds))
    while True:
        has_wayland = bool(os.environ.get("WAYLAND_DISPLAY"))
        has_x11 = bool(os.environ.get("DISPLAY"))
        if not has_wayland and runtime_dir.exists():
            wsocks = sorted(
                p.name for p in runtime_dir.glob("wayland-[0-9]*")
                if p.is_socket() and not p.name.endswith(".lock")
            )
            if wsocks:
                os.environ["WAYLAND_DISPLAY"] = wsocks[0]
                has_wayland = True

        x0 = Path("/tmp/.X11-unix/X0")
        if not has_x11 and x0.is_socket():
            os.environ["DISPLAY"] = ":0"
            has_x11 = True

        if "XAUTHORITY" not in os.environ:
            for candidate in (runtime_dir / "lord-xauth.0", Path.home() / ".Xauthority"):
                if candidate.is_file():
                    os.environ["XAUTHORITY"] = str(candidate)
                    break

        if has_wayland and "QT_QPA_PLATFORM" not in os.environ:
            os.environ["QT_QPA_PLATFORM"] = "wayland;xcb"

        if has_wayland or has_x11:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.5)


def _create_ui_app(ui_mode: str, store: SonarStore, audio: AudioManager, on_quit_cb, allow_background: bool = True):
    """Instantiate the SteelSeries GG Sonar PyQt6 UI (default) or Tkinter fallback."""
    if ui_mode == "tk":
        from .ui_tk import OpenSonarApp

        return OpenSonarApp(store, audio, on_quit_cb=on_quit_cb, allow_background=allow_background), "tk"

    try:
        from .ui_qt import OpenSonarQtApp

        return OpenSonarQtApp(store, audio, on_quit_cb=on_quit_cb, allow_background=allow_background), "qt"
    except Exception as exc:
        if ui_mode == "qt":
            raise
        logger.warning("PyQt6 UI unavailable (%s); falling back to Tkinter UI", exc)
        from .ui_tk import OpenSonarApp

        return OpenSonarApp(store, audio, on_quit_cb=on_quit_cb, allow_background=allow_background), "tk"


def _start_tray_icon(on_show, on_quit) -> None:
    """Start optional system tray icon for quick Show/Quit."""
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
    parser.add_argument("--version", "-V", action="version", version=f"{__app_name__} {__version__}")
    parser.add_argument("--headless", action="store_true", help="Run background audio DSP engine without GUI window")
    parser.add_argument("--background", "--tray", action="store_true", help="Start hidden in background on boot/login")
    parser.add_argument("--quit", action="store_true", help="Quit a running background OpenSonar instance")
    parser.add_argument("--db", type=str, default=None, help="Custom SQLite database path")
    parser.add_argument("--socket", type=str, default=None, help="Custom single-instance Unix socket path")
    parser.add_argument("--no-ipc", action="store_true", help="Disable single-instance IPC check/server (sandbox mode)")
    parser.add_argument("--no-bridge", action="store_true", help="Run in read-only sandbox mode without modifying OS virtual sinks")
    parser.add_argument("--ui", choices=("auto", "qt", "tk"), default="auto", help="Select desktop UI toolkit")
    args = parser.parse_args(argv)
    _set_process_name("open-sonar")

    sock_path = Path(args.socket) if args.socket else None

    if args.quit:
        send_ipc_command("QUIT", sock_path=sock_path, timeout=0.6)
        return 0

    if not args.no_ipc:
        if args.headless:
            if send_ipc_command("PING", sock_path=sock_path, timeout=0.35) == "PONG":
                logger.info("OpenSonar is already running; exiting duplicate --headless launch")
                return 0
        elif args.background:
            if send_ipc_command("PING", sock_path=sock_path, timeout=0.35) == "PONG":
                status = send_ipc_command("STATUS", sock_path=sock_path, timeout=0.35) or "GUI"
                if status.upper() == "HEADLESS" and _ensure_display_env(wait_seconds=0.0):
                    send_ipc_command("UPGRADE_BG", sock_path=sock_path, timeout=0.45)
                logger.info("OpenSonar is already running in background (%s)", status)
                return 0
        else:
            if send_ipc_command("SHOW", sock_path=sock_path, timeout=0.45) == "OK":
                logger.info("Raised existing OpenSonar background window")
                return 0

    store = SonarStore(db_path=args.db)
    audio = AudioManager(store, read_only=bool(args.no_bridge))
    autostart_bridge = (not args.no_bridge) and store.get_bool("VIRTUAL_BRIDGE_AUTOSTART", True)
    bridge_ready_all = False
    if autostart_bridge:
        st = audio.start_virtual_bridge()
        chans = (st.get("channels") or {}) if isinstance(st, dict) else {}
        bridge_ready_all = bool(st.get("bridgeActive")) and len(chans) == 5 and all(c.get("bridgeReady") for c in chans.values())
    logger.info("OpenSonar v%s pure native engine started", __version__)

    explicit_headless = bool(args.headless)
    start_hidden = bool(args.background)
    display_ok = False
    if not explicit_headless:
        # Check briefly for display on boot without delaying headless audio readiness,
        # and auto-upgrade to GUI+Tray as soon as the desktop session appears.
        display_ok = _ensure_display_env(wait_seconds=2.5 if args.background else 1.5)
        if not display_ok:
            logger.warning("No graphical display detected yet; running background audio engine (will attach tray/GUI when desktop starts)")

    if explicit_headless or not display_ok:
        headless_stop = threading.Event()
        upgrade_state = {"gui": False, "show": False, "quit": False}

        def _on_headless_show() -> None:
            upgrade_state["gui"] = True
            upgrade_state["show"] = True
            headless_stop.set()

        def _on_headless_upgrade_bg() -> None:
            upgrade_state["gui"] = True
            headless_stop.set()

        def _on_headless_quit() -> None:
            upgrade_state["quit"] = True
            headless_stop.set()

        headless_ipc: SingleInstanceServer | None = None
        if not args.no_ipc:
            headless_ipc = SingleInstanceServer(
                on_show=_on_headless_show,
                on_quit=_on_headless_quit,
                sock_path=sock_path,
                on_status=lambda: "HEADLESS",
                on_upgrade_bg=_on_headless_upgrade_bg,
            )
            headless_ipc.start()

        if autostart_bridge and not bridge_ready_all:
            def _headless_bridge_retry() -> None:
                for _ in range(12):
                    if headless_stop.wait(1.0) or upgrade_state["quit"] or upgrade_state["gui"]:
                        return
                    try:
                        st_r = audio.start_virtual_bridge()
                    except Exception:
                        return
                    chans_r = (st_r.get("channels") or {}) if isinstance(st_r, dict) else {}
                    if st_r.get("bridgeActive") and len(chans_r) == 5 and all(c.get("bridgeReady") for c in chans_r.values()):
                        return

            threading.Thread(target=_headless_bridge_retry, daemon=True).start()

        try:
            while not headless_stop.wait(2.0):
                if not explicit_headless and _ensure_display_env(wait_seconds=0.0):
                    # Wait briefly after Wayland/X11 socket appears so compositor outputs & tray finish init
                    if not headless_stop.wait(1.5):
                        upgrade_state["gui"] = True
                    break
        except KeyboardInterrupt:
            upgrade_state["quit"] = True

        if headless_ipc is not None:
            headless_ipc.stop()
        if upgrade_state["quit"] or not upgrade_state["gui"]:
            audio.shutdown()
            store.close()
            return 0
        if not _ensure_display_env(wait_seconds=2.0):
            logger.warning("Display still unavailable; shutting down cleanly")
            audio.shutdown()
            store.close()
            return 0
        start_hidden = not upgrade_state["show"]
        logger.info("Graphical display detected; attaching OpenSonar desktop studio (hidden=%s)", start_hidden)

    cleaned = threading.Event()
    ipc_server_holder: list[SingleInstanceServer] = []

    def _cleanup() -> None:
        if cleaned.is_set():
            return
        cleaned.set()
        for srv in ipc_server_holder:
            srv.stop()
        audio.shutdown()
        store.close()

    app, active_ui = _create_ui_app(args.ui, store, audio, _cleanup, allow_background=True)

    def _show_window() -> None:
        try:
            app.request_show()
        except Exception:
            pass

    def _quit_app() -> None:
        try:
            app.request_quit()
        except Exception:
            _cleanup()

    if autostart_bridge and not bridge_ready_all:
        def _boot_bridge_retry() -> None:
            for _ in range(12):
                if cleaned.wait(1.0):
                    return
                try:
                    st = audio.start_virtual_bridge()
                except Exception:
                    return
                chans = (st.get("channels") or {}) if isinstance(st, dict) else {}
                if st.get("bridgeActive") and len(chans) == 5 and all(c.get("bridgeReady") for c in chans.values()):
                    try:
                        app.request_refresh()
                    except Exception:
                        pass
                    return

        threading.Thread(target=_boot_bridge_retry, daemon=True).start()

    if not args.no_ipc:
        ipc = SingleInstanceServer(
            on_show=_show_window,
            on_quit=_quit_app,
            sock_path=sock_path,
            on_status=lambda: "GUI",
        )
        if ipc.start():
            ipc_server_holder.append(ipc)
    if active_ui == "tk":
        _start_tray_icon(_show_window, _quit_app)

    rc = app.run(start_hidden=start_hidden)
    _cleanup()
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
