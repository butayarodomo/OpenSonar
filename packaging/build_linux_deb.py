"""Pure-Python Debian .deb archive builder for OpenSonar (Linux PipeWire/PulseAudio)."""

from __future__ import annotations

import gzip
import io
import os
import tarfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST_DIR = ROOT / "dist"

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
Icon=open-sonar
Terminal=false
Categories=AudioVideo;Audio;Mixer;Settings;
StartupNotify=true
"""

LAUNCHER_SH = """#!/usr/bin/env bash
set -euo pipefail
export PYTHONPATH="/opt/open-sonar${PYTHONPATH:+:$PYTHONPATH}"
exec python3 /opt/open-sonar/run_opensonar.py "$@"
"""

POSTINST_SH = """#!/bin/sh
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
fi
exit 0
"""

PRERM_SH = """#!/bin/sh
set -e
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


def build_deb(version: str = "2.0.0") -> Path:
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

    for arc, txt, mode in (
        ("./usr/bin/open-sonar", LAUNCHER_SH.encode("utf-8"), 0o755),
        ("./usr/share/applications/open-sonar.desktop", DESKTOP_ENTRY.encode("utf-8"), 0o644),
        ("./usr/share/icons/hicolor/scalable/apps/open-sonar.svg", SVG_ICON.encode("utf-8"), 0o644),
    ):
        total_payload_bytes += len(txt)
        data_files.append((arc, txt, mode))

    def _build_data(tf: tarfile.TarFile) -> None:
        dirs: set[str] = {"."}
        for arc, _data, _mode in data_files:
            parent = os.path.dirname(arc)
            while parent and parent not in dirs:
                dirs.add(parent)
                parent = os.path.dirname(parent)
        for d in sorted(dirs):
            _add_tar_dir(tf, d if d == "." else d + "/", mtime)
        for arc, data, mode in data_files:
            _add_tar_bytes(tf, arc, data, mode, mtime)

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
        f"Depends: python3 (>= 3.10), python3-tk, python3-numpy, pulseaudio-utils | pipewire-pulse\n"
        f"Recommends: python3-scipy, python3-sounddevice, libportaudio2, pipewire\n"
        f"Description: Pure native Sonar spatial audio mixer and 10-band parametric DSP\n"
        f" Standalone pure native Tkinter desktop audio mixer and DSP suite (without\n"
        f" Electron, browser, or local web servers) providing Classic/Streamer multi-channel\n"
        f" mixer, ChatMix dial, 10-band parametric EQ, 7.1 virtual surround spatializer,\n"
        f" Smart Volume, ClearCast-style mic noise suppression, and native PipeWire/\n"
        f" PulseAudio virtual devices (OpenSonar_Game/Chat/Media/Aux/Mic).\n"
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
