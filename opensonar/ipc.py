"""Single-instance Unix domain socket IPC for OpenSonar background & reopen lifecycle."""

from __future__ import annotations

import os
import socket
import tempfile
import threading
from pathlib import Path
from typing import Callable


def default_socket_path() -> Path:
    override = os.environ.get("OPENSONAR_SOCKET_PATH", "").strip()
    if override:
        return Path(override)
    base = Path(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir())
    return base / f"open-sonar-{os.getuid()}.sock"


def send_ipc_command(cmd: str, sock_path: Path | None = None, timeout: float = 0.6) -> str | None:
    """Send a control command ('SHOW', 'QUIT', 'PING') to a running OpenSonar instance."""
    target = Path(sock_path) if sock_path else default_socket_path()
    if not target.exists():
        return None
    cli = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        cli.settimeout(timeout)
        cli.connect(str(target))
        cli.sendall((cmd.strip() + "\n").encode("utf-8"))
        resp = cli.recv(256).decode("utf-8", errors="ignore").strip()
        return resp or "OK"
    except OSError:
        return None
    finally:
        try:
            cli.close()
        except OSError:
            pass


class SingleInstanceServer:
    """Listens on a user-scoped Unix socket so relaunching OpenSonar raises the existing window."""

    def __init__(
        self,
        on_show: Callable[[], None],
        on_quit: Callable[[], None],
        sock_path: Path | None = None,
        on_status: Callable[[], str] | None = None,
        on_upgrade_bg: Callable[[], None] | None = None,
    ) -> None:
        self._on_show = on_show
        self._on_quit = on_quit
        self._on_status = on_status
        self._on_upgrade_bg = on_upgrade_bg
        self.sock_path = Path(sock_path) if sock_path else default_socket_path()
        self._sock: socket.socket | None = None
        self._bound = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> bool:
        """Bind IPC socket cleanly; returns False if another healthy instance already holds it."""
        if self.sock_path.exists():
            if send_ipc_command("PING", sock_path=self.sock_path, timeout=0.25) == "PONG":
                return False
            try:
                self.sock_path.unlink()
            except OSError:
                pass

        self.sock_path.parent.mkdir(parents=True, exist_ok=True)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            srv.bind(str(self.sock_path))
            try:
                os.chmod(self.sock_path, 0o600)
            except OSError:
                pass
            srv.listen(8)
            srv.settimeout(0.4)
        except OSError:
            try:
                srv.close()
            except OSError:
                pass
            return False

        self._sock = srv
        self._bound = True
        self._stop.clear()
        self._thread = threading.Thread(target=self._serve_loop, daemon=True)
        self._thread.start()
        return True

    def _serve_loop(self) -> None:
        while not self._stop.is_set() and self._sock is not None:
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                conn.settimeout(0.5)
                msg = conn.recv(256).decode("utf-8", errors="ignore").strip().upper()
                if msg == "PING":
                    conn.sendall(b"PONG\n")
                elif msg == "STATUS":
                    st = self._on_status() if self._on_status else "GUI"
                    conn.sendall((str(st or "GUI").strip() + "\n").encode("utf-8"))
                elif msg == "UPGRADE_BG":
                    conn.sendall(b"OK\n")
                    if self._on_upgrade_bg:
                        self._on_upgrade_bg()
                elif msg == "SHOW":
                    conn.sendall(b"OK\n")
                    self._on_show()
                elif msg == "QUIT":
                    conn.sendall(b"OK\n")
                    self._on_quit()
                else:
                    conn.sendall(b"UNKNOWN\n")
            except OSError:
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    def stop(self) -> None:
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        if self._thread is not None and self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout=1.0)
        self._thread = None
        if self._bound:
            self._bound = False
            try:
                if self.sock_path.exists():
                    self.sock_path.unlink()
            except OSError:
                pass
