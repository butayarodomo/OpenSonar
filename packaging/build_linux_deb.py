"""Pure-Python Debian .deb archive builder for OpenSonar (Linux PipeWire/PulseAudio)."""

from __future__ import annotations

import gzip
import io
import math
import os
import struct
import sys
import tarfile
import time
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST_DIR = ROOT / "dist"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from opensonar import __version__

SVG_ICON = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">
  <rect width="128" height="128" rx="28" fill="#0c0f14"/>
  <rect x="8" y="8" width="112" height="112" rx="24" fill="#ff6b1a"/>
  <circle cx="64" cy="64" r="34" fill="none" stroke="#ffffff" stroke-width="10" stroke-dasharray="110 100"/>
  <circle cx="64" cy="64" r="10" fill="#ffffff"/>
</svg>
"""

DESKTOP_ENTRY = """[Desktop Entry]
Type=Application
Name=OpenSonar
GenericName=Spatial Audio Mixer & DSP
Comment=Standalone Sonar audio mixer, 10-band parametric EQ, spatial audio, and ClearCast-style mic denoiser
Exec=/usr/bin/open-sonar
TryExec=/usr/bin/open-sonar
Icon=open-sonar-classic
Terminal=false
Categories=AudioVideo;Audio;Mixer;Settings;
StartupNotify=true
StartupWMClass=open-sonar
"""

AUTOSTART_ENTRY = """[Desktop Entry]
Type=Application
Version=1.0
Name=OpenSonar
Comment=OpenSonar Audio Mixer & PipeWire Virtual Sinks (Background Service)
Exec=/usr/bin/open-sonar --background
TryExec=/usr/bin/open-sonar
Icon=open-sonar-classic
Terminal=false
Categories=AudioVideo;Audio;Mixer;
X-GNOME-Autostart-enabled=true
StartupWMClass=open-sonar
"""

SYSTEMD_USER_UNIT = """[Unit]
Description=OpenSonar Audio Mixer & PipeWire Virtual Sinks (Background Service)
After=pipewire.service pipewire-pulse.service wireplumber.service dbus.service
Wants=pipewire.service pipewire-pulse.service wireplumber.service

[Service]
Type=simple
ExecStart=/usr/bin/open-sonar --background
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
"""

LAUNCHER_SH = """#!/usr/bin/env bash
set -euo pipefail
export PYTHONPATH="/opt/open-sonar${PYTHONPATH:+:$PYTHONPATH}"
exec -a open-sonar python3 /opt/open-sonar/run_opensonar.py "$@"
"""


def _render_icon_png(size: int) -> bytes:
    """Render an anti-aliased OpenSonar PNG icon matching the classic SVG icon 1:1."""
    ss = 3
    w = size * ss
    outer_r = w * (28.0 / 128.0)
    in_pad = w * (8.0 / 128.0)
    in_r = w * (24.0 / 128.0)
    cx = cy = w * 0.5
    ring_r = w * (34.0 / 128.0)
    half_sw = w * (5.0 / 128.0)
    dot_r = w * (10.0 / 128.0)

    def _in_round_rect(x: float, y: float, x0: float, y0: float, x1: float, y1: float, r: float) -> bool:
        if x < x0 or x > x1 or y < y0 or y > y1:
            return False
        dx = max(x0 + r - x, 0.0, x - (x1 - r))
        dy = max(y0 + r - y, 0.0, y - (y1 - r))
        return dx * dx + dy * dy <= r * r

    rows = bytearray()
    n = ss * ss
    for py in range(size):
        rows.append(0)
        for px in range(size):
            r_acc = g_acc = b_acc = a_acc = 0
            for sy in range(ss):
                for sx in range(ss):
                    x = px * ss + sx + 0.5
                    y = py * ss + sy + 0.5
                    if not _in_round_rect(x, y, 0.0, 0.0, float(w), float(w), outer_r):
                        continue
                    a_acc += 255
                    if not _in_round_rect(x, y, in_pad, in_pad, w - in_pad, w - in_pad, in_r):
                        r_acc += 12
                        g_acc += 15
                        b_acc += 20
                        continue
                    dx, dy = x - cx, y - cy
                    dist = math.hypot(dx, dy)
                    # SVG circle stroke-dasharray="110 100" spans ~185.4 deg clockwise from 3 o'clock
                    ang = math.degrees(math.atan2(dy, dx)) % 360.0
                    on_arc = abs(dist - ring_r) <= half_sw and (ang <= 185.4)
                    if on_arc or dist <= dot_r:
                        r_acc += 255
                        g_acc += 255
                        b_acc += 255
                    else:
                        r_acc += 255
                        g_acc += 107
                        b_acc += 26
            rows.extend((r_acc // n, g_acc // n, b_acc // n, a_acc // n))

    def _chunk(ctype: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(rows), 9)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")

POSTINST_SH = """#!/bin/sh
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
fi
if [ "$1" = "configure" ] && command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
  for rdir in /run/user/[0-9]*; do
    [ -S "$rdir/bus" ] || continue
    uid="${rdir##*/}"
    uname="$(id -nu "$uid" 2>/dev/null || true)"
    [ -n "$uname" ] || continue
    if command -v runuser >/dev/null 2>&1; then
      runuser -u "$uname" -- env XDG_RUNTIME_DIR="$rdir" DBUS_SESSION_BUS_ADDRESS="unix:path=$rdir/bus" \
        systemctl --user daemon-reload >/dev/null 2>&1 || true
      runuser -u "$uname" -- env XDG_RUNTIME_DIR="$rdir" DBUS_SESSION_BUS_ADDRESS="unix:path=$rdir/bus" \
        systemctl --user restart open-sonar.service >/dev/null 2>&1 || true
    fi
  done
fi
exit 0
"""

PRERM_SH = """#!/bin/sh
set -e
if [ -x /usr/bin/open-sonar ]; then
  /usr/bin/open-sonar --quit >/dev/null 2>&1 || true
fi
if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
  for rdir in /run/user/[0-9]*; do
    [ -S "$rdir/bus" ] || continue
    uid="${rdir##*/}"
    uname="$(id -nu "$uid" 2>/dev/null || true)"
    [ -n "$uname" ] || continue
    if command -v runuser >/dev/null 2>&1; then
      runuser -u "$uname" -- env XDG_RUNTIME_DIR="$rdir" DBUS_SESSION_BUS_ADDRESS="unix:path=$rdir/bus" \
        systemctl --user stop open-sonar.service >/dev/null 2>&1 || true
    fi
  done
fi
if [ "$1" = "remove" ] || [ "$1" = "purge" ]; then
  find /opt/open-sonar -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
fi
exit 0
"""


def _add_tar_bytes(tf: tarfile.TarFile, arcname: str, data: bytes, mode: int, mtime: int) -> None:
    ti = tarfile.TarInfo(name=arcname)
    ti.size = len(data)
    ti.mode = mode
    ti.uid = 0
    ti.gid = 0
    ti.uname = "root"
    ti.gname = "root"
    ti.mtime = mtime
    tf.addfile(ti, io.BytesIO(data))


def _add_tar_dir(tf: tarfile.TarFile, arcname: str, mtime: int) -> None:
    ti = tarfile.TarInfo(name=arcname)
    ti.type = tarfile.DIRTYPE
    ti.mode = 0o755
    ti.uid = 0
    ti.gid = 0
    ti.uname = "root"
    ti.gname = "root"
    ti.mtime = mtime
    tf.addfile(ti)


def _add_tar_symlink(tf: tarfile.TarFile, arcname: str, linkname: str, mtime: int) -> None:
    ti = tarfile.TarInfo(name=arcname)
    ti.type = tarfile.SYMTYPE
    ti.linkname = linkname
    ti.mode = 0o777
    ti.uid = 0
    ti.gid = 0
    ti.uname = "root"
    ti.gname = "root"
    ti.mtime = mtime
    tf.addfile(ti)


def _tar_gz_bytes(builder_fn) -> bytes:
    raw_tar = io.BytesIO()
    with tarfile.open(fileobj=raw_tar, mode="w", format=tarfile.USTAR_FORMAT) as tf:
        builder_fn(tf)
    gz_buf = io.BytesIO()
    with gzip.GzipFile(fileobj=gz_buf, mode="wb", mtime=0) as gz:
        gz.write(raw_tar.getvalue())
    return gz_buf.getvalue()


def _ar_pack(members: list[tuple[str, bytes]], mtime: int) -> bytes:
    buf = bytearray(b"!<arch>\n")
    for name, data in members:
        header = (
            f"{name:<16}"
            f"{mtime:<12}"
            f"{0:<6}"
            f"{0:<6}"
            f"{'100644':<8}"
            f"{len(data):<10}"
            "`\n"
        ).encode("ascii")
        assert len(header) == 60
        buf.extend(header)
        buf.extend(data)
        if len(data) % 2 == 1:
            buf.append(ord("\n"))
    return bytes(buf)


def build_deb(version: str = __version__) -> Path:
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    mtime = int(time.time())
    total_payload_bytes = 0

    data_files: list[tuple[str, bytes, int]] = []
    pkg_src = ROOT / "opensonar"
    for p in sorted(pkg_src.rglob("*")):
        if "__pycache__" in p.parts or p.is_dir():
            continue
        rel = p.relative_to(ROOT).as_posix()
        raw = p.read_bytes()
        if p.suffix in (".py", ".html", ".css", ".js", ".json", ".md"):
            raw = raw.replace(b"\r\n", b"\n")
        total_payload_bytes += len(raw)
        data_files.append((f"./opt/open-sonar/{rel}", raw, 0o644))

    launcher_src = (ROOT / "run_opensonar.py").read_bytes().replace(b"\r\n", b"\n")
    total_payload_bytes += len(launcher_src)
    data_files.append(("./opt/open-sonar/run_opensonar.py", launcher_src, 0o644))

    svg_bytes = SVG_ICON.encode("utf-8")
    icon_entries: list[tuple[str, bytes, int]] = [
        ("./usr/bin/open-sonar", LAUNCHER_SH.encode("utf-8"), 0o755),
        ("./usr/share/applications/open-sonar.desktop", DESKTOP_ENTRY.encode("utf-8"), 0o644),
        ("./etc/xdg/autostart/open-sonar.desktop", AUTOSTART_ENTRY.encode("utf-8"), 0o644),
        ("./usr/lib/systemd/user/open-sonar.service", SYSTEMD_USER_UNIT.encode("utf-8"), 0o644),
        ("./usr/share/icons/hicolor/scalable/apps/open-sonar.svg", svg_bytes, 0o644),
        ("./usr/share/icons/hicolor/scalable/apps/open-sonar-classic.svg", svg_bytes, 0o644),
        ("./usr/share/pixmaps/open-sonar.png", _render_icon_png(128), 0o644),
        ("./usr/share/pixmaps/open-sonar.svg", svg_bytes, 0o644),
        ("./usr/share/pixmaps/open-sonar-classic.png", _render_icon_png(128), 0o644),
    ]
    for sz in (16, 24, 32, 48, 64, 128, 256):
        png_bytes = _render_icon_png(sz)
        icon_entries.append((f"./usr/share/icons/hicolor/{sz}x{sz}/apps/open-sonar.png", png_bytes, 0o644))
        icon_entries.append((f"./usr/share/icons/hicolor/{sz}x{sz}/apps/open-sonar-classic.png", png_bytes, 0o644))

    for arc, txt, mode in icon_entries:
        total_payload_bytes += len(txt)
        data_files.append((arc, txt, mode))

    symlinks: list[tuple[str, str]] = [
        ("./etc/systemd/user/default.target.wants/open-sonar.service", "/usr/lib/systemd/user/open-sonar.service"),
    ]

    def _build_data(tf: tarfile.TarFile) -> None:
        dirs: set[str] = {"."}
        for arc, _data, _mode in data_files:
            parent = os.path.dirname(arc)
            while parent and parent not in dirs:
                dirs.add(parent)
                parent = os.path.dirname(parent)
        for arc, _lnk in symlinks:
            parent = os.path.dirname(arc)
            while parent and parent not in dirs:
                dirs.add(parent)
                parent = os.path.dirname(parent)
        for d in sorted(dirs):
            _add_tar_dir(tf, d if d == "." else d + "/", mtime)
        for arc, data, mode in data_files:
            _add_tar_bytes(tf, arc, data, mode, mtime)
        for arc, lnk in symlinks:
            _add_tar_symlink(tf, arc, lnk, mtime)

    data_tar_gz = _tar_gz_bytes(_build_data)
    installed_kb = max(1, (total_payload_bytes + 1023) // 1024)

    control_txt = (
        f"Package: open-sonar\n"
        f"Version: {version}\n"
        f"Section: sound\n"
        f"Priority: optional\n"
        f"Architecture: all\n"
        f"Installed-Size: {installed_kb}\n"
        f"Maintainer: OpenSonar Contributors <opensonar@localhost>\n"
        f"Depends: python3 (>= 3.10), python3-pyqt6, python3-numpy, pulseaudio-utils | pipewire-bin\n"
        f"Recommends: python3-scipy, python3-sounddevice, libportaudio2, pipewire, python3-tk\n"
        f"Description: Linux clone of SteelSeries GG Sonar audio mixer & 10-band EQ\n"
        f" Clean-room open-source Linux clone of SteelSeries GG Sonar providing\n"
        f" Classic/Streamer multi-channel mixer, ChatMix dial, 10-band parametric EQ,\n"
        f" 7.1 virtual surround spatializer, Smart Volume, ClearCast-style mic noise\n"
        f" suppression, and PipeWire/PulseAudio virtual sinks (OpenSonar_Game/Chat/Media/Aux/Mic).\n"
    ).encode("utf-8")

    def _build_control(tf: tarfile.TarFile) -> None:
        _add_tar_dir(tf, ".", mtime)
        _add_tar_bytes(tf, "./control", control_txt, 0o644, mtime)
        _add_tar_bytes(tf, "./postinst", POSTINST_SH.encode("utf-8"), 0o755, mtime)
        _add_tar_bytes(tf, "./prerm", PRERM_SH.encode("utf-8"), 0o755, mtime)

    control_tar_gz = _tar_gz_bytes(_build_control)
    deb_bytes = _ar_pack(
        [
            ("debian-binary", b"2.0\n"),
            ("control.tar.gz", control_tar_gz),
            ("data.tar.gz", data_tar_gz),
        ],
        mtime,
    )
    out_deb = DIST_DIR / f"open-sonar_{version}_all.deb"
    out_deb.write_bytes(deb_bytes)
    print(f"Built Linux Debian package: {out_deb} ({len(deb_bytes)} bytes)")
    return out_deb


if __name__ == "__main__":
    build_deb()
