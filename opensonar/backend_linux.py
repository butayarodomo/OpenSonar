"""Linux audio backend: PipeWire / PulseAudio virtual sinks, stream routing, and filter-chain export."""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .models import AudioDeviceInfo, FilterType, PLAYBACK_ROLES, VirtualAudioDevice

logger = logging.getLogger("opensonar.linux")

try:
    import sounddevice as sd
    _HAS_SD = True
except Exception:
    sd = None
    _HAS_SD = False


VIRTUAL_SINK_NAMES = {
    VirtualAudioDevice.GAME.value: "OpenSonar_Game",
    VirtualAudioDevice.CHAT_RENDER.value: "OpenSonar_Chat",
    VirtualAudioDevice.MEDIA.value: "OpenSonar_Media",
    VirtualAudioDevice.AUX.value: "OpenSonar_Aux",
}
VIRTUAL_MIC_SINK = "OpenSonar_Mic_Sink"
VIRTUAL_MIC_SOURCE = "OpenSonar_Mic"


def _run_pactl(args: list[str], timeout: float = 3.0) -> tuple[int, str]:
    pactl = shutil.which("pactl")
    if not pactl:
        return 127, ""
    try:
        proc = subprocess.run(
            [pactl, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout
    except Exception as exc:
        logger.debug("pactl %s error: %s", args, exc)
        return 1, ""


_LINUX_ROLE_LABELS = {
    VirtualAudioDevice.GAME.value: "Gaming",
    VirtualAudioDevice.CHAT_RENDER.value: "Chat",
    VirtualAudioDevice.MEDIA.value: "Media",
    VirtualAudioDevice.AUX.value: "Aux",
}


class LinuxAudioBackend:
    """PipeWire / PulseAudio virtual sink/source and per-app stream router."""

    platform_name = "linux"

    def __init__(self) -> None:
        self._module_ids: list[int] = []

    def _pactl_json(self, subcmd: list[str]) -> Any | None:
        rc, out = _run_pactl(["-f", "json", *subcmd])
        if rc == 0 and out.strip().startswith(("[", "{")):
            try:
                return json.loads(out)
            except json.JSONDecodeError:
                return None
        return None

    def _parse_short(self, kind: str) -> list[dict[str, str]]:
        rc, out = _run_pactl(["list", "short", kind])
        if rc != 0:
            return []
        rows: list[dict[str, str]] = []
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2:
                rows.append({"index": parts[0], "name": parts[1], "driver": parts[2] if len(parts) > 2 else ""})
        return rows

    def list_devices(self, include_virtual: bool = True) -> list[AudioDeviceInfo]:
        devices: list[AudioDeviceInfo] = []
        _, info_out = _run_pactl(["info"])
        def_sink = ""
        def_source = ""
        for line in info_out.splitlines():
            if line.startswith("Default Sink:"):
                def_sink = line.split(":", 1)[1].strip()
            elif line.startswith("Default Source:"):
                def_source = line.split(":", 1)[1].strip()

        sinks = self._pactl_json(["list", "sinks"])
        if isinstance(sinks, list):
            for s in sinks:
                name = str(s.get("name", ""))
                desc = str(s.get("description") or name)
                is_virt = name.startswith("OpenSonar_") or "null-sink" in str(s.get("driver", ""))
                if not include_virtual and is_virt:
                    continue
                spec = s.get("sample_spec") or {}
                devices.append(
                    AudioDeviceInfo(
                        id=name,
                        name=desc,
                        data_flow="render",
                        channels=int(spec.get("channels", 2)),
                        sample_rate=int(spec.get("rate", 48000)),
                        is_default=(name == def_sink),
                        is_virtual=is_virt,
                    )
                )
        else:
            for s in self._parse_short("sinks"):
                name = s["name"]
                is_virt = name.startswith("OpenSonar_") or "null" in s.get("driver", "")
                if not include_virtual and is_virt:
                    continue
                devices.append(
                    AudioDeviceInfo(
                        id=name,
                        name=name,
                        data_flow="render",
                        is_default=(name == def_sink),
                        is_virtual=is_virt,
                    )
                )

        sources = self._pactl_json(["list", "sources"])
        if isinstance(sources, list):
            for src in sources:
                name = str(src.get("name", ""))
                if name.endswith(".monitor") and not name.startswith("OpenSonar_"):
                    continue
                desc = str(src.get("description") or name)
                is_virt = name.startswith("OpenSonar_")
                if not include_virtual and is_virt:
                    continue
                spec = src.get("sample_spec") or {}
                devices.append(
                    AudioDeviceInfo(
                        id=name,
                        name=desc,
                        data_flow="capture",
                        channels=int(spec.get("channels", 1)),
                        sample_rate=int(spec.get("rate", 48000)),
                        is_default=(name == def_source),
                        is_virtual=is_virt,
                    )
                )
        else:
            for src in self._parse_short("sources"):
                name = src["name"]
                if name.endswith(".monitor"):
                    continue
                is_virt = name.startswith("OpenSonar_")
                if not include_virtual and is_virt:
                    continue
                devices.append(
                    AudioDeviceInfo(
                        id=name,
                        name=name,
                        data_flow="capture",
                        channels=1,
                        is_default=(name == def_source),
                        is_virtual=is_virt,
                    )
                )

        if _HAS_SD:
            sd_devs = sd.query_devices()
            for d in devices:
                for idx, sd_d in enumerate(sd_devs):
                    if d.name.lower() in str(sd_d.get("name", "")).lower() or d.id.lower() in str(sd_d.get("name", "")).lower():
                        d.backend_index = idx
                        break

        devices.sort(key=lambda x: (x.is_virtual, not x.is_default, x.name.lower()))
        return devices

    def setup_virtual_routing(self, target_sink: str | None = None) -> dict[str, Any]:
        """Create OpenSonar virtual sinks & mic source in PipeWire/PulseAudio if absent."""
        if not shutil.which("pactl"):
            return {"supported": False, "reason": "pactl not found (install pipewire-pulse or pulseaudio-utils)"}

        existing_sinks = {r["name"] for r in self._parse_short("sinks")}
        created: list[str] = []

        for role in PLAYBACK_ROLES:
            sname = VIRTUAL_SINK_NAMES[role.value]
            if sname not in existing_sinks:
                rc, out = _run_pactl([
                    "load-module",
                    "module-null-sink",
                    f"sink_name={sname}",
                    f"sink_properties=device.description=\"OpenSonar - {_LINUX_ROLE_LABELS.get(role.value, role.value.capitalize())}\"",
                ])
                if rc == 0 and out.strip().isdigit():
                    self._module_ids.append(int(out.strip()))
                    created.append(sname)
                if target_sink:
                    rc_lb, out_lb = _run_pactl([
                        "load-module",
                        "module-loopback",
                        f"source={sname}.monitor",
                        f"sink={target_sink}",
                        "latency_msec=20",
                    ])
                    if rc_lb == 0 and out_lb.strip().isdigit():
                        self._module_ids.append(int(out_lb.strip()))

        if VIRTUAL_MIC_SOURCE not in existing_sinks:
            rc, out = _run_pactl([
                "load-module",
                "module-null-sink",
                "media.class=Audio/Source/Virtual",
                f"sink_name={VIRTUAL_MIC_SOURCE}",
                "sink_properties=device.description=\"OpenSonar - Microphone\"",
            ])
            if rc == 0 and out.strip().isdigit():
                self._module_ids.append(int(out.strip()))
                created.append(VIRTUAL_MIC_SOURCE)

        return {
            "supported": True,
            "mode": "pipewire-pulse",
            "created": created,
            "virtualSinks": list(VIRTUAL_SINK_NAMES.values()),
            "virtualMic": VIRTUAL_MIC_SOURCE,
        }

    def discover_virtual_channels(self, custom_bindings: dict[str, str] | None = None) -> dict[str, Any]:
        existing = {r["name"] for r in self._parse_short("sinks")}
        channels: dict[str, dict[str, Any]] = {}
        ready = 0
        for role, sname in VIRTUAL_SINK_NAMES.items():
            ok = sname in existing
            if ok:
                ready += 1
            channels[role] = {
                "role": role,
                "detected": ok,
                "bridgeReady": ok,
                "deviceId": sname,
                "deviceName": f"OpenSonar - {_LINUX_ROLE_LABELS.get(role, role.capitalize())} ({sname})",
                "channels": 2,
                "sampleRate": 48000,
            }
        mic_ok = VIRTUAL_MIC_SOURCE in existing
        if mic_ok:
            ready += 1
        channels[VirtualAudioDevice.CHAT_CAPTURE.value] = {
            "role": VirtualAudioDevice.CHAT_CAPTURE.value,
            "detected": mic_ok,
            "bridgeReady": mic_ok,
            "deviceId": VIRTUAL_MIC_SOURCE,
            "deviceName": f"OpenSonar - Microphone ({VIRTUAL_MIC_SOURCE})",
            "channels": 1,
            "sampleRate": 48000,
        }
        return {
            "platform": "linux",
            "driverDetected": ready > 0,
            "readyChannels": ready,
            "totalChannels": 5,
            "channels": channels,
            "guidance": "PipeWire / PulseAudio virtual sinks ready. Use 'Setup Virtual Sinks' if not initialized.",
        }

    def set_default_endpoint(self, device_id: str, role: int = 0) -> dict[str, Any]:
        rc, _ = _run_pactl(["set-default-sink", device_id])
        return {"ok": rc == 0, "deviceId": device_id}

    def open_sound_settings(self) -> bool:
        for cmd in ("pavucontrol", "gnome-control-center sound"):
            parts = cmd.split()
            if shutil.which(parts[0]):
                subprocess.Popen(parts)
                return True
        return False

    def list_sessions(self, custom_bindings: dict[str, str] | None = None) -> list[dict[str, Any]]:
        """List active sink-inputs (running Linux audio apps) with assigned OpenSonar channel."""
        inputs = self._pactl_json(["list", "sink-inputs"])
        sinks = {s.get("index"): s.get("name", "") for s in (self._pactl_json(["list", "sinks"]) or [])}
        rev_sink_map = {v: k for k, v in VIRTUAL_SINK_NAMES.items()}
        sessions: list[dict[str, Any]] = []

        if isinstance(inputs, list):
            for inp in inputs:
                props = inp.get("properties") or {}
                app_name = props.get("application.name") or props.get("media.name") or f"Stream {inp.get('index')}"
                bin_name = props.get("application.process.binary") or app_name
                pid = int(props.get("application.process.id") or 0)
                sink_name = sinks.get(inp.get("sink"), "")
                channel = rev_sink_map.get(sink_name, VirtualAudioDevice.GAME.value)
                vol_vals = list((inp.get("volume") or {}).values())
                vol = 1.0
                if vol_vals and isinstance(vol_vals[0], dict):
                    pct_str = str(vol_vals[0].get("value_percent", "100%")).rstrip("%")
                    try:
                        vol = max(0.0, min(1.5, float(pct_str) / 100.0))
                    except ValueError:
                        vol = 1.0
                sessions.append({
                    "id": str(inp.get("index")),
                    "pid": pid,
                    "name": bin_name,
                    "displayName": app_name,
                    "volume": round(vol, 3),
                    "muted": bool(inp.get("mute", False)),
                    "channel": channel,
                    "sinkName": sink_name,
                    "canMoveStream": True,
                })
        return sessions

    def move_session_to_channel(self, sink_input_id: str, channel: str) -> bool:
        target_sink = VIRTUAL_SINK_NAMES.get(channel)
        if not target_sink:
            return False
        rc, _ = _run_pactl(["move-sink-input", str(sink_input_id), target_sink])
        return rc == 0

    def set_session_volume(self, sink_input_id: str, volume: float | None = None, muted: bool | None = None) -> bool:
        ok = True
        if volume is not None:
            pct = int(max(0.0, min(1.5, float(volume))) * 100)
            rc, _ = _run_pactl(["set-sink-input-volume", str(sink_input_id), f"{pct}%"])
            ok = ok and (rc == 0)
        if muted is not None:
            rc, _ = _run_pactl(["set-sink-input-mute", str(sink_input_id), "1" if muted else "0"])
            ok = ok and (rc == 0)
        return ok

    def apply_channel_volume(self, role: str, linear_gain: float, muted: bool) -> None:
        sname = VIRTUAL_SINK_NAMES.get(role)
        if not sname:
            return
        pct = int(max(0.0, min(1.5, float(linear_gain))) * 100)
        _run_pactl(["set-sink-volume", sname, f"{pct}%"])
        _run_pactl(["set-sink-mute", sname, "1" if muted else "0"])

    def write_pipewire_filter_chain(self, config: dict[str, Any], role: str = "game") -> Path:
        """Write a PipeWire filter-chain biquad config matching the active Sonar EQ."""
        conf_dir = Path.home() / ".config" / "pipewire" / "filter-chain.conf.d"
        conf_dir.mkdir(parents=True, exist_ok=True)
        out_path = conf_dir / f"opensonar-{role}.conf"

        eq = config.get("parametricEQ", {})
        nodes: list[str] = []
        links: list[str] = []
        label_map = {
            FilterType.PEAKING_EQ.value: "bq_peaking",
            FilterType.LOW_SHELVING.value: "bq_lowshelf",
            FilterType.HIGH_SHELVING.value: "bq_highshelf",
            FilterType.LOW_PASS.value: "bq_lowpass",
            FilterType.HIGH_PASS.value: "bq_highpass",
            FilterType.NOTCH.value: "bq_notch",
            FilterType.ALL_PASS.value: "bq_allpass",
        }
        prev_name = None
        if eq.get("enabled", True) and config.get("globalEnableState", True):
            for idx in range(1, 11):
                flt = eq.get(f"filter{idx}")
                if not flt or not flt.get("enabled", True):
                    continue
                lbl = label_map.get(flt.get("type", ""))
                if not lbl:
                    continue
                nname = f"eq_band_{idx}"
                freq = float(flt.get("frequency", 1000.0))
                q = float(flt.get("qFactor", 0.707))
                gain = float(flt.get("gain", 0.0))
                nodes.append(
                    f'                {{ type = builtin name = {nname} label = {lbl} '
                    f'control = {{ "Freq" = {freq:.2f} "Q" = {q:.3f} "Gain" = {gain:.2f} }} }}'
                )
                if prev_name:
                    links.append(f'                {{ output = "{prev_name}:Out" input = "{nname}:In" }}')
                prev_name = nname

        body = (
            "# Generated by OpenSonar\n"
            "context.modules = [\n"
            "  { name = libpipewire-module-filter-chain\n"
            "    args = {\n"
            f'      node.description = "OpenSonar {role.capitalize()} DSP"\n'
            f'      media.name = "OpenSonar {role.capitalize()} DSP"\n'
            "      filter.graph = {\n"
            "        nodes = [\n" + "\n".join(nodes) + "\n        ]\n"
            "        links = [\n" + "\n".join(links) + "\n        ]\n"
            "      }\n"
            "      audio.channels = 2\n"
            '      audio.position = [ FL FR ]\n'
            "    }\n"
            "  }\n"
            "]\n"
        )
        out_path.write_text(body, encoding="utf-8")
        return out_path
