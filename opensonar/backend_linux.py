"""Linux audio backend: PipeWire / PulseAudio virtual sinks, stream routing, and filter-chain export."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import threading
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


def _safe_int(val: Any, default: int = 0) -> int:
    if val is None or isinstance(val, bool):
        return default
    try:
        return int(str(val).strip())
    except (TypeError, ValueError):
        return default


def _quote_pa_val(val: str) -> str:
    """Safely format a PulseAudio module argument value (escaping quotes/spaces/control chars)."""
    clean = str(val or "").replace("\x00", "").replace("\r", " ").replace("\n", " ").strip()
    if not clean:
        return '""'
    if any(ch.isspace() or ch in ('"', "\\", "'") for ch in clean):
        escaped = clean.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return clean


def _quote_spa_str(val: str) -> str:
    """Safely quote a PipeWire SPA string literal."""
    clean = str(val or "").replace("\x00", "").replace("\r", " ").replace("\n", " ").strip()
    escaped = clean.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _run_tool(cmd: str, args: list[str], timeout: float = 3.0) -> tuple[int, str]:
    exe = shutil.which(cmd)
    if not exe:
        return 127, ""
    try:
        proc = subprocess.run(
            [exe, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout
    except Exception as exc:
        logger.debug("%s %s error: %s", cmd, args, exc)
        return 1, ""


def _run_pactl(args: list[str], timeout: float = 3.0) -> tuple[int, str]:
    return _run_tool("pactl", args, timeout=timeout)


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
        self._role_loopback_modules: dict[str, list[int]] = {}

    def _unload_role_loopbacks(self, role: str) -> None:
        for mid in self._role_loopback_modules.pop(role, []):
            _run_pactl(["unload-module", str(mid)])
            try:
                self._module_ids.remove(mid)
            except ValueError:
                pass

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

    def _pw_dump(self) -> list[dict[str, Any]]:
        rc, out = _run_tool("pw-dump", [])
        if rc == 0 and out.strip().startswith("["):
            try:
                data = json.loads(out)
                return data if isinstance(data, list) else []
            except json.JSONDecodeError:
                return []
        return []

    def _pw_defaults(self, objs: list[dict[str, Any]]) -> tuple[str, str]:
        def_sink = ""
        def_source = ""
        for obj in objs:
            if obj.get("type") != "PipeWire:Interface:Metadata":
                continue
            if (obj.get("props") or {}).get("metadata.name") != "default":
                continue
            for entry in obj.get("metadata") or []:
                key = entry.get("key")
                val = entry.get("value")
                name = val.get("name", "") if isinstance(val, dict) else str(val or "")
                if key == "default.audio.sink":
                    def_sink = name
                elif key == "default.audio.source":
                    def_source = name
        return def_sink, def_source

    def _pw_node_id_by_name(self, objs: list[dict[str, Any]], node_name: str) -> int | None:
        for obj in objs:
            if obj.get("type") != "PipeWire:Interface:Node":
                continue
            props = (obj.get("info") or {}).get("props") or {}
            if props.get("node.name") == node_name or str(obj.get("id")) == str(node_name):
                return int(obj["id"])
        return None

    def list_devices(self, include_virtual: bool = True) -> list[AudioDeviceInfo]:
        devices: list[AudioDeviceInfo] = []
        if not shutil.which("pactl") and shutil.which("pw-dump"):
            objs = self._pw_dump()
            def_sink, def_source = self._pw_defaults(objs)
            for obj in objs:
                if obj.get("type") != "PipeWire:Interface:Node":
                    continue
                info = obj.get("info") or {}
                props = info.get("props") or {}
                mclass = str(props.get("media.class", ""))
                if mclass not in ("Audio/Sink", "Audio/Source"):
                    continue
                name = str(props.get("node.name", "") or obj.get("id", ""))
                desc = str(props.get("node.description") or name)
                is_virt = name.startswith(("OpenSonar_", "lordos_voice_")) or "null" in str(props.get("factory.name", ""))
                if not include_virtual and is_virt:
                    continue
                flow = "render" if mclass == "Audio/Sink" else "capture"
                channels = _safe_int(props.get("audio.channels"), 2 if flow == "render" else 1)
                rate = _safe_int(props.get("audio.rate"), 48000)
                devices.append(
                    AudioDeviceInfo(
                        id=name,
                        name=desc,
                        data_flow=flow,
                        channels=channels,
                        sample_rate=rate,
                        is_default=(name == (def_sink if flow == "render" else def_source)),
                        is_virtual=is_virt,
                    )
                )
        else:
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
                    is_virt = name.startswith(("OpenSonar_", "lordos_voice_")) or "null-sink" in str(s.get("driver", ""))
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
                    is_virt = name.startswith(("OpenSonar_", "lordos_voice_")) or "null" in s.get("driver", "")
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
                    if name.endswith(".monitor"):
                        continue
                    desc = str(src.get("description") or name)
                    is_virt = name.startswith(("OpenSonar_", "lordos_voice_"))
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
                    is_virt = name.startswith(("OpenSonar_", "lordos_voice_"))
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
            try:
                sd_devs = sd.query_devices()
            except Exception as exc:
                logger.debug("sounddevice query_devices failed: %s", exc)
                sd_devs = []
            for d in devices:
                cap_key = "max_output_channels" if d.data_flow == "render" else "max_input_channels"
                for idx, sd_d in enumerate(sd_devs):
                    if _safe_int(sd_d.get(cap_key), 0) <= 0:
                        continue
                    sd_name = str(sd_d.get("name", "")).lower()
                    if d.name.lower() in sd_name or d.id.lower() in sd_name:
                        d.backend_index = idx
                        break

        devices.sort(key=lambda x: (x.is_virtual, not x.is_default, x.name.lower()))
        return devices

    def _existing_virtual_names(self) -> set[str]:
        if shutil.which("pactl"):
            sinks = {r["name"] for r in self._parse_short("sinks")}
            sources = {r["name"] for r in self._parse_short("sources") if not r["name"].endswith(".monitor")}
            return sinks | sources
        names: set[str] = set()
        for obj in self._pw_dump():
            if obj.get("type") == "PipeWire:Interface:Node":
                nm = ((obj.get("info") or {}).get("props") or {}).get("node.name", "")
                if nm:
                    names.add(str(nm))
        return names

    def _resolve_default_physical_sink(self) -> str | None:
        devs = self.list_devices(include_virtual=False)
        renders = [d for d in devs if d.data_flow == "render" and not d.id.startswith(("OpenSonar_", "lordos_voice_"))]
        for d in renders:
            if d.is_default:
                return d.id
        # If OS default is a virtual sink, prefer headset/analog speakers over digital S/PDIF or HDMI
        for d in renders:
            low = d.id.lower()
            if "bluez_output" in low or ("analog" in low and "iec958" not in low and "hdmi" not in low):
                return d.id
        for d in renders:
            low = d.id.lower()
            if "iec958" not in low and "hdmi" not in low:
                return d.id
        return renders[0].id if renders else None

    def setup_virtual_routing(
        self,
        target_sink: str | None = None,
        target_source: str | None = None,
        channel_targets: dict[str, str] | None = None,
        link_physical: bool = True,
    ) -> dict[str, Any]:
        """Create OpenSonar virtual sinks & mic source in PipeWire/PulseAudio and link to physical devices."""
        eff_sink = target_sink or (self._resolve_default_physical_sink() if link_physical else None)
        eff_targets = dict(channel_targets or {})

        if not shutil.which("pactl"):
            if shutil.which("pw-cli") and shutil.which("pw-dump"):
                return self._setup_pipewire_native(
                    eff_sink, target_source=target_source, channel_targets=eff_targets, link_physical=link_physical
                )
            return {"supported": False, "reason": "Install pulseaudio-utils or pipewire-bin"}

        existing_names = self._existing_virtual_names()
        created: list[str] = []
        pactl_denied = False

        for role in PLAYBACK_ROLES:
            sname = VIRTUAL_SINK_NAMES[role.value]
            role_sink = eff_targets.get(role.value) or eff_sink
            if sname not in existing_names:
                rc, out = _run_pactl([
                    "load-module",
                    "module-null-sink",
                    f"sink_name={sname}",
                    f"sink_properties=device.description=\"OpenSonar - {_LINUX_ROLE_LABELS.get(role.value, role.value.capitalize())}\"",
                ])
                if rc == 0 and out.strip().isdigit():
                    self._module_ids.append(int(out.strip()))
                    created.append(sname)
                else:
                    pactl_denied = True
                    break
            if link_physical and role_sink and not pactl_denied:
                self._unload_role_loopbacks(role.value)
                rc_lb, out_lb = _run_pactl([
                    "load-module",
                    "module-loopback",
                    f"source={_quote_pa_val(sname + '.monitor')}",
                    f"sink={_quote_pa_val(role_sink)}",
                    "latency_msec=20",
                ])
                if rc_lb == 0 and out_lb.strip().isdigit():
                    mid = int(out_lb.strip())
                    self._module_ids.append(mid)
                    self._role_loopback_modules.setdefault(role.value, []).append(mid)
                else:
                    pactl_denied = True
                    break

        if not pactl_denied and VIRTUAL_MIC_SOURCE not in existing_names:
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
            else:
                pactl_denied = True

        # LordOS & hardened PipeWire configs set pulse.allow-module-loading = false;
        # transparently create lingering virtual devices directly via PipeWire native pw-cli + pw-link.
        if pactl_denied and shutil.which("pw-cli") and shutil.which("pw-dump"):
            return self._setup_pipewire_native(
                eff_sink, target_source=target_source, channel_targets=eff_targets, link_physical=link_physical
            )
        if pactl_denied:
            return {"supported": False, "reason": "pipewire-pulse denied module loading and pw-cli is unavailable"}

        return {
            "supported": True,
            "mode": "pipewire-pulse",
            "created": created,
            "virtualSinks": list(VIRTUAL_SINK_NAMES.values()),
            "virtualMic": VIRTUAL_MIC_SOURCE,
        }

    def _pw_relink_ports(
        self,
        src_node_name: str,
        src_prefix: str,
        dst_node_name: str,
        dst_prefix: str,
        *,
        clear_outbound: bool = True,
        clear_inbound: bool = False,
    ) -> bool:
        if not shutil.which("pw-link") or not src_node_name or not dst_node_name:
            return False
        objs = self._pw_dump()
        nodes_by_id = {int(o["id"]): o for o in objs if o.get("type") == "PipeWire:Interface:Node"}
        src_nid = self._pw_node_id_by_name(objs, src_node_name)
        dst_nid = self._pw_node_id_by_name(objs, dst_node_name)

        already_linked = False
        removed_conflict = False
        for obj in objs:
            if obj.get("type") != "PipeWire:Interface:Link":
                continue
            li = obj.get("info") or {}
            onid = int(li.get("output-node-id") or -1)
            inid = int(li.get("input-node-id") or -1)
            if src_nid is not None and dst_nid is not None and onid == src_nid and inid == dst_nid:
                already_linked = True
            elif clear_outbound and src_nid is not None and onid == src_nid and inid != dst_nid:
                tgt_props = (nodes_by_id.get(inid, {}).get("info") or {}).get("props") or {}
                tgt_class = str(tgt_props.get("media.class", ""))
                tgt_name = str(tgt_props.get("node.name", ""))
                if tgt_class == "Audio/Sink" or (not tgt_class and tgt_name):
                    _run_tool("pw-link", ["-d", str(obj["id"])])
                    removed_conflict = True
            elif clear_inbound and dst_nid is not None and inid == dst_nid and onid != src_nid:
                src_props = (nodes_by_id.get(onid, {}).get("info") or {}).get("props") or {}
                src_class = str(src_props.get("media.class", ""))
                src_name = str(src_props.get("node.name", ""))
                if src_class in ("Audio/Source", "Audio/Source/Virtual") or (not src_class and src_name):
                    _run_tool("pw-link", ["-d", str(obj["id"])])
                    removed_conflict = True

        if already_linked and not removed_conflict:
            return True

        linked = already_linked
        for ch in ("FL", "FR"):
            rc, _ = _run_tool("pw-link", [f"{src_node_name}:{src_prefix}_{ch}", f"{dst_node_name}:{dst_prefix}_{ch}"])
            linked = linked or (rc == 0)

        if not linked and src_nid is not None and dst_nid is not None:
            src_ports = [
                int(o["id"]) for o in objs
                if o.get("type") == "PipeWire:Interface:Port"
                and int(((o.get("info") or {}).get("props") or {}).get("node.id") or -1) == src_nid
                and (o.get("info") or {}).get("direction") == "output"
            ]
            dst_ports = [
                int(o["id"]) for o in objs
                if o.get("type") == "PipeWire:Interface:Port"
                and int(((o.get("info") or {}).get("props") or {}).get("node.id") or -1) == dst_nid
                and (o.get("info") or {}).get("direction") == "input"
            ]
            if len(src_ports) == 1 and len(dst_ports) >= 2:
                for dp in dst_ports[:2]:
                    rc, _ = _run_tool("pw-link", [str(src_ports[0]), str(dp)])
                    linked = linked or (rc == 0)
            else:
                for sp, dp in zip(src_ports, dst_ports):
                    rc, _ = _run_tool("pw-link", [str(sp), str(dp)])
                    linked = linked or (rc == 0)
        return linked

    @staticmethod
    def _monitor_channel_volumes_state(info: dict[str, Any]) -> bool | None:
        props_list = (info.get("params") or {}).get("Props") or []
        for entry in props_list:
            if not isinstance(entry, dict):
                continue
            if "monitor.channel-volumes" in entry:
                return bool(entry["monitor.channel-volumes"])
            params = entry.get("params")
            if isinstance(params, list):
                for i in range(0, len(params) - 1, 2):
                    if params[i] == "monitor.channel-volumes":
                        return bool(params[i + 1])
        return None

    @staticmethod
    def _sink_volume_state(info: dict[str, Any]) -> tuple[float, bool] | None:
        props_list = (info.get("params") or {}).get("Props") or []
        for entry in props_list:
            if not isinstance(entry, dict):
                continue
            cvols = entry.get("channelVolumes")
            if isinstance(cvols, list) and cvols:
                try:
                    min_ch = min(float(v) for v in cvols)
                    raw_master = entry.get("volume")
                    master = float(raw_master) if raw_master is not None else 1.0
                    muted = bool(entry.get("mute", False)) or bool(entry.get("softMute", False))
                    return (max(0.0, min_ch * master), muted)
                except (TypeError, ValueError):
                    return None
        return None

    def inspect_dsp_pipewire_state(self) -> dict[str, Any]:
        """Inspect live PipeWire nodes, node IDs, volumes, pre-fader flags, and DSP/bypass links in one pw-dump."""
        if not shutil.which("pw-dump"):
            return {"supported": False}
        objs = self._pw_dump()
        if not objs:
            return {"supported": False}

        nodes_by_id: dict[int, dict[str, Any]] = {}
        sink_node_ids: dict[str, set[int]] = {}
        source_node_ids: dict[str, set[int]] = {}
        sink_volumes: dict[str, tuple[float, bool]] = {}
        virtual_sinks: set[str] = set()
        virtual_mic = False
        pre_fader_roles: set[str] = set()

        rev_sinks = {v: k for k, v in VIRTUAL_SINK_NAMES.items()}
        dsp_in_to_role = {f"OpenSonar_DSP_In_{r}": r for r in VIRTUAL_SINK_NAMES}
        dsp_out_to_role = {f"OpenSonar_DSP_Out_{r}": r for r in VIRTUAL_SINK_NAMES}

        for obj in objs:
            if obj.get("type") != "PipeWire:Interface:Node":
                continue
            nid = int(obj["id"])
            nodes_by_id[nid] = obj
            info = obj.get("info") or {}
            props = info.get("props") or {}
            mclass = str(props.get("media.class", ""))
            nname = str(props.get("node.name", ""))
            if not nname:
                continue
            if mclass == "Audio/Sink":
                sink_node_ids.setdefault(nname, set()).add(nid)
                vol_st = self._sink_volume_state(info)
                if vol_st is not None:
                    sink_volumes[nname] = vol_st
                if nname in rev_sinks:
                    virtual_sinks.add(nname)
                    if self._monitor_channel_volumes_state(info) is False:
                        pre_fader_roles.add(rev_sinks[nname])
            elif mclass in ("Audio/Source", "Audio/Source/Virtual"):
                source_node_ids.setdefault(nname, set()).add(nid)
                if nname == VIRTUAL_MIC_SOURCE:
                    virtual_mic = True

        direct_links: dict[str, set[str]] = {r: set() for r in VIRTUAL_SINK_NAMES}
        direct_links[VirtualAudioDevice.CHAT_CAPTURE.value] = set()
        playback_linked: dict[str, set[str]] = {r: set() for r in VIRTUAL_SINK_NAMES}
        playback_in_linked: set[str] = set()
        capture_in_linked: set[str] = set()
        capture_out_linked = False

        for obj in objs:
            if obj.get("type") != "PipeWire:Interface:Link":
                continue
            li = obj.get("info") or {}
            onid = li.get("output-node-id")
            inid = li.get("input-node-id")
            if onid is None or inid is None:
                continue
            out_props = (nodes_by_id.get(int(onid), {}).get("info") or {}).get("props") or {}
            in_props = (nodes_by_id.get(int(inid), {}).get("info") or {}).get("props") or {}
            out_name = str(out_props.get("node.name", ""))
            in_name = str(in_props.get("node.name", ""))
            out_class = str(out_props.get("media.class", ""))
            in_class = str(in_props.get("media.class", ""))

            if out_name in rev_sinks:
                rk = rev_sinks[out_name]
                if in_class == "Audio/Sink" and in_name:
                    direct_links[rk].add(in_name)
                elif in_name == f"OpenSonar_DSP_In_{rk}":
                    playback_in_linked.add(rk)
            elif out_name in dsp_out_to_role and in_class == "Audio/Sink" and in_name:
                playback_linked[dsp_out_to_role[out_name]].add(in_name)
            elif in_name == VIRTUAL_MIC_SOURCE:
                if out_class in ("Audio/Source", "Audio/Source/Virtual") and out_name:
                    direct_links[VirtualAudioDevice.CHAT_CAPTURE.value].add(out_name)
                elif out_name == "OpenSonar_DSP_Out_chatCapture":
                    capture_out_linked = True
            elif in_name == "OpenSonar_DSP_In_chatCapture" and out_class in ("Audio/Source", "Audio/Source/Virtual") and out_name:
                capture_in_linked.add(out_name)

        return {
            "supported": True,
            "virtualSinks": virtual_sinks,
            "virtualMic": virtual_mic,
            "preFaderRoles": pre_fader_roles,
            "sinkNodeIds": sink_node_ids,
            "sourceNodeIds": source_node_ids,
            "sinkVolumes": sink_volumes,
            "playbackLinked": playback_linked,
            "playbackInLinked": playback_in_linked,
            "captureInLinked": capture_in_linked,
            "captureOutLinked": capture_out_linked,
            "directBypassLinks": direct_links,
        }

    def get_virtual_channel_link_targets(self) -> dict[str, set[str]]:
        """Return currently linked physical sink/source names per virtual OpenSonar channel."""
        targets: dict[str, set[str]] = {r: set() for r in VIRTUAL_SINK_NAMES}
        targets[VirtualAudioDevice.CHAT_CAPTURE.value] = set()
        if not shutil.which("pw-dump"):
            return targets
        objs = self._pw_dump()
        if not objs:
            return targets
        nodes_by_id = {int(o["id"]): o for o in objs if o.get("type") == "PipeWire:Interface:Node"}
        rev_sinks = {v: k for k, v in VIRTUAL_SINK_NAMES.items()}
        for obj in objs:
            if obj.get("type") != "PipeWire:Interface:Link":
                continue
            li = obj.get("info") or {}
            onid = li.get("output-node-id")
            inid = li.get("input-node-id")
            if onid is None or inid is None:
                continue
            onid_i, inid_i = int(onid), int(inid)
            out_props = (nodes_by_id.get(onid_i, {}).get("info") or {}).get("props") or {}
            in_props = (nodes_by_id.get(inid_i, {}).get("info") or {}).get("props") or {}
            out_name = str(out_props.get("node.name", ""))
            in_name = str(in_props.get("node.name", ""))
            if out_name in rev_sinks and str(in_props.get("media.class", "")) == "Audio/Sink" and in_name:
                targets[rev_sinks[out_name]].add(in_name)
            elif in_name == VIRTUAL_MIC_SOURCE and str(out_props.get("media.class", "")) in ("Audio/Source", "Audio/Source/Virtual") and out_name:
                targets[VirtualAudioDevice.CHAT_CAPTURE.value].add(out_name)
        return targets

    def list_live_sink_and_source_names(self) -> tuple[set[str], set[str]]:
        """Return currently live PulseAudio/PipeWire sink and non-monitor source names."""
        if shutil.which("pactl"):
            sinks = {r["name"] for r in self._parse_short("sinks") if r.get("name")}
            sources = {
                r["name"]
                for r in self._parse_short("sources")
                if r.get("name") and not r["name"].endswith(".monitor")
            }
            return sinks, sources
        sinks = set()
        sources = set()
        for obj in self._pw_dump():
            if obj.get("type") != "PipeWire:Interface:Node":
                continue
            props = (obj.get("info") or {}).get("props") or {}
            mclass = str(props.get("media.class", ""))
            nm = str(props.get("node.name", ""))
            if not nm:
                continue
            if mclass == "Audio/Sink":
                sinks.add(nm)
            elif mclass in ("Audio/Source", "Audio/Source/Virtual"):
                sources.add(nm)
        return sinks, sources

    def set_virtual_sink_monitor_volumes(self, enabled: bool = False) -> set[str]:
        """Toggle PipeWire monitor.channel-volumes on OpenSonar virtual playback sinks.

        Setting this to False keeps OpenSonar_*.monitor at pre-fader 0 dB so EQ, Tone
        Enhancers, Smart Volume, and Spatial Audio receive unattenuated audio, and channel
        volume/ChatMix attenuation is applied post-DSP. Returns roles confirmed updated.
        """
        updated: set[str] = set()
        if not shutil.which("pw-cli") or not shutil.which("pw-dump"):
            return updated
        objs = self._pw_dump()
        val_str = "true" if enabled else "false"
        for role, sname in VIRTUAL_SINK_NAMES.items():
            nid = self._pw_node_id_by_name(objs, sname)
            if nid is None:
                continue
            rc, _ = _run_tool(
                "pw-cli",
                ["s", str(nid), "Props", f'{{ params = [ "monitor.channel-volumes" {val_str} ] }}'],
            )
            if rc == 0:
                updated.add(role)
        return updated

    def clear_direct_bypass_links(self, roles: set[str] | list[str] | None = None) -> None:
        """Remove direct hardware bypass wires so live audio flows exclusively through DSP streams."""
        target_roles = set(roles) if roles is not None else (set(VIRTUAL_SINK_NAMES) | {VirtualAudioDevice.CHAT_CAPTURE.value})
        for role in target_roles:
            self._unload_role_loopbacks(role)

        if not shutil.which("pw-dump") or not shutil.which("pw-link"):
            return
        objs = self._pw_dump()
        if not objs:
            return
        nodes_by_id = {int(o["id"]): o for o in objs if o.get("type") == "PipeWire:Interface:Node"}
        wanted_sinks = {VIRTUAL_SINK_NAMES[r] for r in target_roles if r in VIRTUAL_SINK_NAMES}
        clear_mic = VirtualAudioDevice.CHAT_CAPTURE.value in target_roles

        for obj in objs:
            if obj.get("type") != "PipeWire:Interface:Link":
                continue
            li = obj.get("info") or {}
            onid = li.get("output-node-id")
            inid = li.get("input-node-id")
            if onid is None or inid is None:
                continue
            out_props = (nodes_by_id.get(int(onid), {}).get("info") or {}).get("props") or {}
            in_props = (nodes_by_id.get(int(inid), {}).get("info") or {}).get("props") or {}
            out_name = str(out_props.get("node.name", ""))
            in_name = str(in_props.get("node.name", ""))
            out_class = str(out_props.get("media.class", ""))
            in_class = str(in_props.get("media.class", ""))
            if out_name in wanted_sinks and in_class == "Audio/Sink":
                _run_tool("pw-link", ["-d", str(obj["id"])])
            elif clear_mic and in_name == VIRTUAL_MIC_SOURCE and out_class in ("Audio/Source", "Audio/Source/Virtual"):
                _run_tool("pw-link", ["-d", str(obj["id"])])

    def route_virtual_channel_to_device(self, role: str, target_device_id: str) -> bool:
        """Individually route a single virtual channel (game/chat/media/aux/mic) to a physical device."""
        if not target_device_id or str(target_device_id).startswith(("OpenSonar_", "lordos_voice_")):
            return False
        if role == VirtualAudioDevice.CHAT_CAPTURE.value:
            if shutil.which("pw-link") and shutil.which("pw-dump"):
                return self._pw_relink_ports(
                    target_device_id, "capture", VIRTUAL_MIC_SOURCE, "input",
                    clear_outbound=False, clear_inbound=True,
                )
            return False

        sname = VIRTUAL_SINK_NAMES.get(role)
        if not sname:
            return False

        # Prefer pw-link when pw-link/pw-dump are present (works on both standard PipeWire & LordOS).
        if shutil.which("pw-link") and shutil.which("pw-dump"):
            if self._pw_relink_ports(sname, "monitor", target_device_id, "playback", clear_outbound=True):
                return True

        if shutil.which("pactl"):
            self._unload_role_loopbacks(role)
            rc_lb, out_lb = _run_pactl([
                "load-module",
                "module-loopback",
                f"source={_quote_pa_val(sname + '.monitor')}",
                f"sink={_quote_pa_val(target_device_id)}",
                "latency_msec=20",
            ])
            if rc_lb == 0 and out_lb.strip().isdigit():
                mid = int(out_lb.strip())
                self._module_ids.append(mid)
                self._role_loopback_modules.setdefault(role, []).append(mid)
                return True
        return False

    def _setup_pipewire_native(
        self,
        target_sink: str | None = None,
        target_source: str | None = None,
        channel_targets: dict[str, str] | None = None,
        link_physical: bool = True,
    ) -> dict[str, Any]:
        """Create lingering PipeWire virtual sinks/mic via pw-cli and link each channel to its physical device."""
        existing = self._existing_virtual_names()
        created: list[str] = []
        eff_sink = target_sink or (self._resolve_default_physical_sink() if link_physical else None)
        eff_targets = dict(channel_targets or {})

        for role in PLAYBACK_ROLES:
            sname = VIRTUAL_SINK_NAMES[role.value]
            if sname not in existing:
                desc = f"OpenSonar - {_LINUX_ROLE_LABELS.get(role.value, role.value.capitalize())}"
                props = (
                    f"{{ factory.name=support.null-audio-sink node.name={_quote_spa_str(sname)} "
                    f"node.description={_quote_spa_str(desc)} media.class=Audio/Sink "
                    f"object.linger=true monitor.channel-volumes=true audio.position=[FL FR] }}"
                )
                rc, _ = _run_tool("pw-cli", ["create-node", "adapter", props])
                if rc == 0:
                    created.append(sname)
            role_sink = eff_targets.get(role.value) or eff_sink
            if link_physical and role_sink and not str(role_sink).startswith(("OpenSonar_", "lordos_voice_")):
                self._pw_relink_ports(sname, "monitor", role_sink, "playback", clear_outbound=True)

        if VIRTUAL_MIC_SOURCE not in existing:
            props = (
                f"{{ factory.name=support.null-audio-sink node.name={_quote_spa_str(VIRTUAL_MIC_SOURCE)} "
                f'node.description="OpenSonar - Microphone" media.class=Audio/Source/Virtual '
                f"object.linger=true monitor.channel-volumes=true audio.position=[FL FR] }}"
            )
            rc, _ = _run_tool("pw-cli", ["create-node", "adapter", props])
            if rc == 0:
                created.append(VIRTUAL_MIC_SOURCE)

        mic_src = eff_targets.get(VirtualAudioDevice.CHAT_CAPTURE.value) or target_source
        if link_physical and mic_src and not str(mic_src).startswith(("OpenSonar_", "lordos_voice_")) and shutil.which("pw-link"):
            self._pw_relink_ports(mic_src, "capture", VIRTUAL_MIC_SOURCE, "input", clear_outbound=False, clear_inbound=True)

        return {
            "supported": True,
            "mode": "pipewire-native",
            "created": created,
            "virtualSinks": list(VIRTUAL_SINK_NAMES.values()),
            "virtualMic": VIRTUAL_MIC_SOURCE,
        }

    def discover_virtual_channels(self, custom_bindings: dict[str, str] | None = None) -> dict[str, Any]:
        existing = self._existing_virtual_names()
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
        clean_id = str(device_id or "").strip()
        if not clean_id:
            return {"ok": False, "deviceId": ""}
        if shutil.which("pactl"):
            sub = "set-default-source" if role == 1 else "set-default-sink"
            rc, _ = _run_pactl([sub, clean_id])
            return {"ok": rc == 0, "deviceId": clean_id}
        nid = self._pw_node_id_by_name(self._pw_dump(), clean_id)
        if nid is not None and shutil.which("wpctl"):
            rc, _ = _run_tool("wpctl", ["set-default", str(nid)])
            return {"ok": rc == 0, "deviceId": clean_id}
        return {"ok": False, "deviceId": clean_id}

    def open_sound_settings(self) -> bool:
        for cmd in ("pavucontrol", "gnome-control-center sound"):
            parts = cmd.split()
            if shutil.which(parts[0]):
                try:
                    proc = subprocess.Popen(
                        parts,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                    threading.Thread(target=proc.wait, daemon=True).start()
                    return True
                except OSError as exc:
                    logger.debug("Failed launching %s: %s", cmd, exc)
        return False

    @staticmethod
    def _is_internal_stream(props: dict[str, Any]) -> bool:
        if str(props.get("node.virtual", "")).lower() == "true":
            return True
        if str(props.get("node.passive", "")).lower() == "true":
            return True
        if str(props.get("media.role", "")).lower() == "filter":
            return True
        nname = str(props.get("node.name", ""))
        mname = str(props.get("media.name", ""))
        ngroup = str(props.get("node.group", "")).lower()
        if nname.startswith(("OpenSonar_", "lordos_voice_")) or mname.startswith("Loopback "):
            return True
        if "echo-cancel" in ngroup or "echo-cancel" in mname.lower():
            return True
        return False

    def list_sessions(self, custom_bindings: dict[str, str] | None = None) -> list[dict[str, Any]]:
        """List active audio playback streams with assigned OpenSonar channel."""
        rev_sink_map = {v: k for k, v in VIRTUAL_SINK_NAMES.items()}
        sessions: list[dict[str, Any]] = []

        if not shutil.which("pactl") and shutil.which("pw-dump"):
            objs = self._pw_dump()
            nodes_by_id = {int(o["id"]): o for o in objs if o.get("type") == "PipeWire:Interface:Node"}
            links = [o for o in objs if o.get("type") == "PipeWire:Interface:Link"]
            out_target: dict[int, int] = {}
            for lk in links:
                li = lk.get("info") or {}
                onid = li.get("output-node-id")
                inid = li.get("input-node-id")
                if onid is not None and inid is not None:
                    out_target[int(onid)] = int(inid)

            for nid, obj in nodes_by_id.items():
                info = obj.get("info") or {}
                props = info.get("props") or {}
                if props.get("media.class") != "Stream/Output/Audio":
                    continue
                if self._is_internal_stream(props):
                    continue
                app_name = str(props.get("application.name") or props.get("node.name") or f"Stream {nid}")
                bin_name = str(props.get("application.process.binary") or app_name)
                pid = _safe_int(props.get("application.process.id"), 0)
                target_nid = out_target.get(nid)
                sink_name = ""
                if target_nid and target_nid in nodes_by_id:
                    sink_name = str(((nodes_by_id[target_nid].get("info") or {}).get("props") or {}).get("node.name", ""))
                channel = rev_sink_map.get(sink_name, "unassigned")
                params_props = (info.get("params") or {}).get("Props") or []
                vol = 1.0
                muted = False
                if params_props and isinstance(params_props[0], dict):
                    muted = bool(params_props[0].get("mute", False))
                    cvols = params_props[0].get("channelVolumes") or []
                    if cvols:
                        vol = max(0.0, min(1.5, float(cvols[0]) ** (1.0 / 3.0)))
                sessions.append({
                    "id": str(nid),
                    "pid": pid,
                    "name": bin_name,
                    "displayName": app_name,
                    "volume": round(vol, 3),
                    "muted": muted,
                    "playing": (info.get("state") == "running") and (not muted),
                    "channel": channel,
                    "sinkName": sink_name,
                    "canMoveStream": True,
                })
            return sessions

        inputs = self._pactl_json(["list", "sink-inputs"])
        sinks = {s.get("index"): s.get("name", "") for s in (self._pactl_json(["list", "sinks"]) or [])}

        if isinstance(inputs, list):
            for inp in inputs:
                props = inp.get("properties") or {}
                if self._is_internal_stream(props):
                    continue
                app_name = props.get("application.name") or props.get("media.name") or f"Stream {inp.get('index')}"
                bin_name = props.get("application.process.binary") or app_name
                pid = _safe_int(props.get("application.process.id"), 0)
                sink_name = sinks.get(inp.get("sink"), "")
                channel = rev_sink_map.get(sink_name, "unassigned")
                vol_vals = list((inp.get("volume") or {}).values())
                vol = 1.0
                if vol_vals and isinstance(vol_vals[0], dict):
                    pct_str = str(vol_vals[0].get("value_percent", "100%")).rstrip("%")
                    try:
                        vol = max(0.0, min(1.5, float(pct_str) / 100.0))
                    except ValueError:
                        vol = 1.0
                muted = bool(inp.get("mute", False))
                corked = bool(inp.get("corked", False))
                sessions.append({
                    "id": str(inp.get("index")),
                    "pid": pid,
                    "name": bin_name,
                    "displayName": app_name,
                    "volume": round(vol, 3),
                    "muted": muted,
                    "playing": (not corked) and (not muted),
                    "channel": channel,
                    "sinkName": sink_name,
                    "canMoveStream": True,
                })
        return sessions

    def move_session_to_channel(self, sink_input_id: str, channel: str) -> bool:
        target_sink = "@DEFAULT_SINK@" if channel == "unassigned" else VIRTUAL_SINK_NAMES.get(channel)
        if not target_sink:
            return False
        if shutil.which("pactl"):
            rc, _ = _run_pactl(["move-sink-input", str(sink_input_id), target_sink])
            return rc == 0
        if shutil.which("pw-link") and shutil.which("pw-dump"):
            objs = self._pw_dump()
            if channel == "unassigned":
                def_sink, _ = self._pw_defaults(objs)
                target_sink = def_sink
            if not target_sink:
                return False
            for obj in objs:
                if obj.get("type") == "PipeWire:Interface:Link":
                    li = obj.get("info") or {}
                    if str(li.get("output-node-id")) == str(sink_input_id):
                        _run_tool("pw-link", ["-d", str(obj.get("id"))])
            src_ports = [
                int(o["id"]) for o in objs
                if o.get("type") == "PipeWire:Interface:Port"
                and str(((o.get("info") or {}).get("props") or {}).get("node.id")) == str(sink_input_id)
                and (o.get("info") or {}).get("direction") == "output"
            ]
            tgt_nid = self._pw_node_id_by_name(objs, target_sink)
            if tgt_nid is None or not src_ports:
                return False
            tgt_ports = [
                int(o["id"]) for o in objs
                if o.get("type") == "PipeWire:Interface:Port"
                and ((o.get("info") or {}).get("props") or {}).get("node.id") == tgt_nid
                and (o.get("info") or {}).get("direction") == "input"
            ]
            ok = False
            for sp, tp in zip(src_ports, tgt_ports):
                rc, _ = _run_tool("pw-link", [str(sp), str(tp)])
                ok = ok or (rc == 0)
            return ok
        return False

    def set_session_volume(self, sink_input_id: str, volume: float | None = None, muted: bool | None = None) -> bool:
        if not shutil.which("pactl") and shutil.which("wpctl"):
            ok = True
            if volume is not None:
                val = max(0.0, min(1.5, float(volume)))
                rc, _ = _run_tool("wpctl", ["set-volume", str(sink_input_id), f"{val:.3f}"])
                ok = ok and (rc == 0)
            if muted is not None:
                rc, _ = _run_tool("wpctl", ["set-mute", str(sink_input_id), "1" if muted else "0"])
                ok = ok and (rc == 0)
            return ok
        ok = True
        if volume is not None:
            pct = int(max(0.0, min(1.5, float(volume))) * 100)
            rc, _ = _run_pactl(["set-sink-input-volume", str(sink_input_id), f"{pct}%"])
            ok = ok and (rc == 0)
        if muted is not None:
            rc, _ = _run_pactl(["set-sink-input-mute", str(sink_input_id), "1" if muted else "0"])
            ok = ok and (rc == 0)
        return ok

    def get_active_audio_activity(self) -> dict[str, Any]:
        """Detect which channels and app streams currently have live audio playing."""
        active_channels = {
            "master": False,
            "game": False,
            "chatRender": False,
            "media": False,
            "aux": False,
            "chatCapture": False,
        }
        active_sessions: set[str] = set()
        rev_sink_map = {v: k for k, v in VIRTUAL_SINK_NAMES.items()}

        if shutil.which("pactl"):
            sinks_list = self._pactl_json(["list", "sinks"]) or []
            sinks_by_idx = {s.get("index"): str(s.get("name", "")) for s in sinks_list}
            muted_sinks = {str(s.get("name", "")) for s in sinks_list if s.get("mute", False)}

            for inp in (self._pactl_json(["list", "sink-inputs"]) or []):
                props = inp.get("properties") or {}
                if self._is_internal_stream(props):
                    continue
                if inp.get("corked", False) or inp.get("mute", False):
                    continue
                sname = sinks_by_idx.get(inp.get("sink"), "")
                if sname in muted_sinks:
                    continue
                sid = str(inp.get("index", ""))
                if sid:
                    active_sessions.add(sid)
                active_channels["master"] = True
                role = rev_sink_map.get(sname)
                if role:
                    active_channels[role] = True

            sources_list = self._pactl_json(["list", "sources"]) or []
            sources_by_idx = {s.get("index"): str(s.get("name", "")) for s in sources_list}
            muted_sources = {str(s.get("name", "")) for s in sources_list if s.get("mute", False)}
            for sout in (self._pactl_json(["list", "source-outputs"]) or []):
                props = sout.get("properties") or {}
                if self._is_internal_stream(props):
                    continue
                if sout.get("corked", False) or sout.get("mute", False):
                    continue
                sname = sources_by_idx.get(sout.get("source"), "")
                if sname == VIRTUAL_MIC_SOURCE and sname not in muted_sources:
                    active_channels["chatCapture"] = True
            return {"channels": active_channels, "sessions": active_sessions}

        if shutil.which("pw-dump"):
            objs = self._pw_dump()
            nodes_by_id = {int(o["id"]): o for o in objs if o.get("type") == "PipeWire:Interface:Node"}
            links = [o for o in objs if o.get("type") == "PipeWire:Interface:Link"]
            out_target = {
                int((lk.get("info") or {}).get("output-node-id")): int((lk.get("info") or {}).get("input-node-id"))
                for lk in links
                if (lk.get("info") or {}).get("output-node-id") is not None and (lk.get("info") or {}).get("input-node-id") is not None
            }
            in_source = {
                int((lk.get("info") or {}).get("input-node-id")): int((lk.get("info") or {}).get("output-node-id"))
                for lk in links
                if (lk.get("info") or {}).get("output-node-id") is not None and (lk.get("info") or {}).get("input-node-id") is not None
            }
            for nid, obj in nodes_by_id.items():
                info = obj.get("info") or {}
                props = info.get("props") or {}
                if info.get("state") != "running":
                    continue
                if self._is_internal_stream(props):
                    continue
                params_props = (info.get("params") or {}).get("Props") or []
                if params_props and isinstance(params_props[0], dict) and bool(params_props[0].get("mute", False)):
                    continue
                mclass = props.get("media.class")
                if mclass == "Stream/Output/Audio":
                    active_sessions.add(str(nid))
                    active_channels["master"] = True
                    tgt_id = out_target.get(nid)
                    if tgt_id in nodes_by_id:
                        tname = str(((nodes_by_id[tgt_id].get("info") or {}).get("props") or {}).get("node.name", ""))
                        role = rev_sink_map.get(tname)
                        if role:
                            active_channels[role] = True
                elif mclass == "Stream/Input/Audio":
                    src_id = in_source.get(nid)
                    if src_id in nodes_by_id:
                        sname = str(((nodes_by_id[src_id].get("info") or {}).get("props") or {}).get("node.name", ""))
                        if sname == VIRTUAL_MIC_SOURCE:
                            active_channels["chatCapture"] = True
        return {"channels": active_channels, "sessions": active_sessions}

    def ensure_physical_sink_unity(
        self,
        sink_name: str,
        *,
        min_ratio: float = 0.99,
        known_state: tuple[float, bool] | None = None,
    ) -> bool:
        """Ensure a physical playback sink is unmuted and at >=100% so OpenSonar Master controls full range.

        Bluetooth A2DP sinks (HW_VOLUME_CTRL / AVRCP) and newly created PipeWire routes often
        initialize at 40% (-23.88 dB / 0.064) or 80%, while OS volume keys and OpenSonar faders
        only act on OpenSonar's virtual sinks. Returns True if volume/mute was updated.
        """
        if not sink_name or str(sink_name).startswith(("OpenSonar_", "lordos_voice_")):
            return False
        if known_state is not None:
            lin_vol, is_muted = known_state
            if not is_muted and float(lin_vol) >= (min_ratio ** 3):
                return False

        changed = False
        if shutil.which("pactl"):
            rc_v, out_v = _run_pactl(["get-sink-volume", sink_name])
            if rc_v != 0:
                return False
            pct_matches = re.findall(r"(\d+(?:[.,]\d+)?)\s*%", out_v)
            ratio = (
                min(float(m.replace(",", ".")) for m in pct_matches) / 100.0
                if pct_matches
                else None
            )
            rc_m, out_m = _run_pactl(["get-sink-mute", sink_name])
            muted = rc_m == 0 and ("yes" in out_m.lower() or ": true" in out_m.lower())

            if ratio is None or ratio < min_ratio:
                rc_set, _ = _run_pactl(["set-sink-volume", sink_name, "100%"])
                changed = changed or (rc_set == 0)
            if muted:
                rc_um, _ = _run_pactl(["set-sink-mute", sink_name, "0"])
                changed = changed or (rc_um == 0)
            return changed

        if shutil.which("wpctl") and shutil.which("pw-dump"):
            nid = self._pw_node_id_by_name(self._pw_dump(), sink_name)
            if nid is None:
                return False
            rc_v, out_v = _run_tool("wpctl", ["get-volume", str(nid)])
            if rc_v != 0:
                return False
            m_vol = re.search(r"Volume:\s*([0-9]+(?:[.,][0-9]+)?)", out_v)
            vol = float(m_vol.group(1).replace(",", ".")) if m_vol else None
            muted = "MUTED" in out_v.upper()

            if vol is None or vol < min_ratio:
                rc_set, _ = _run_tool("wpctl", ["set-volume", str(nid), "1.000"])
                changed = changed or (rc_set == 0)
            if muted:
                rc_um, _ = _run_tool("wpctl", ["set-mute", str(nid), "0"])
                changed = changed or (rc_um == 0)
            return changed
        return False

    def apply_channel_volume(self, role: str, linear_gain: float, muted: bool) -> None:
        is_mic = role == VirtualAudioDevice.CHAT_CAPTURE.value
        sname = VIRTUAL_MIC_SOURCE if is_mic else VIRTUAL_SINK_NAMES.get(role)
        if not sname:
            return
        if not shutil.which("pactl") and shutil.which("wpctl") and shutil.which("pw-dump"):
            nid = self._pw_node_id_by_name(self._pw_dump(), sname)
            if nid is not None:
                val = max(0.0, min(1.5, float(linear_gain)))
                _run_tool("wpctl", ["set-volume", str(nid), f"{val:.3f}"])
                _run_tool("wpctl", ["set-mute", str(nid), "1" if muted else "0"])
            return
        pct = int(max(0.0, min(1.5, float(linear_gain))) * 100)
        if is_mic:
            _run_pactl(["set-source-volume", sname, f"{pct}%"])
            _run_pactl(["set-source-mute", sname, "1" if muted else "0"])
        else:
            _run_pactl(["set-sink-volume", sname, f"{pct}%"])
            _run_pactl(["set-sink-mute", sname, "1" if muted else "0"])

    def write_pipewire_filter_chain(self, config: dict[str, Any], role: str = "game") -> Path:
        """Write a PipeWire filter-chain biquad config matching the active Sonar EQ & tone stages."""
        safe_role = re.sub(r"[^a-zA-Z0-9_-]", "_", str(role or "game")) or "game"
        xdg_cfg = os.environ.get("XDG_CONFIG_HOME", "").strip()
        base_cfg = Path(xdg_cfg) if xdg_cfg else (Path.home() / ".config")
        conf_dir = base_cfg / "pipewire" / "filter-chain.conf.d"
        conf_dir.mkdir(parents=True, exist_ok=True)
        out_path = conf_dir / f"opensonar-{safe_role}.conf"

        eq = config.get("parametricEQ", {})
        nodes: list[str] = []
        links: list[str] = []
        label_map = {
            FilterType.PEAKING_EQ.value: "bq_peaking",
            FilterType.LOW_SHELVING.value: "bq_lowshelf",
            FilterType.HIGH_SHELVING.value: "bq_highshelf",
            FilterType.LOW_PASS.value: "bq_lowpass",
            FilterType.HIGH_PASS.value: "bq_highpass",
            FilterType.BAND_PASS_PEAK_Q.value: "bq_bandpass",
            FilterType.BAND_PASS_PEAK_0DB.value: "bq_bandpass",
            FilterType.NOTCH.value: "bq_notch",
            FilterType.ALL_PASS.value: "bq_allpass",
        }
        prev_name = None

        def _append_bq(nname: str, lbl: str, freq: float, q: float, gain: float) -> None:
            nonlocal prev_name
            nodes.append(
                f'                {{ type = builtin name = {nname} label = {lbl} '
                f'control = {{ "Freq" = {freq:.2f} "Q" = {q:.3f} "Gain" = {gain:.2f} }} }}'
            )
            if prev_name:
                links.append(f'                {{ output = "{prev_name}:Out" input = "{nname}:In" }}')
            prev_name = nname

        if config.get("globalEnableState", True):
            if eq.get("enabled", True):
                for idx in range(1, 11):
                    flt = eq.get(f"filter{idx}")
                    if not flt or not flt.get("enabled", True):
                        continue
                    lbl = label_map.get(flt.get("type", ""))
                    if not lbl:
                        continue
                    _append_bq(
                        f"eq_band_{idx}",
                        lbl,
                        float(flt.get("frequency", 1000.0)),
                        float(flt.get("qFactor", 0.707)),
                        float(flt.get("gain", 0.0)),
                    )
            if safe_role != VirtualAudioDevice.CHAT_CAPTURE.value:
                for tkey, nname, lbl, freq, q in (
                    ("bassBoostState", "tone_bass", "bq_lowshelf", 105.0, 0.707),
                    ("voiceClarityState", "tone_voice", "bq_peaking", 2800.0, 1.200),
                    ("trebleBoostState", "tone_treble", "bq_highshelf", 6500.0, 0.707),
                ):
                    st = config.get(tkey) or {}
                    if isinstance(st, dict) and st.get("enabled") and abs(float(st.get("value", 0.0))) > 1e-3:
                        _append_bq(nname, lbl, freq, q, float(st["value"]))

        if not nodes:
            nodes.append("                { type = builtin name = eq_unity label = copy }")

        desc_txt = _quote_spa_str(f"OpenSonar {safe_role.capitalize()} DSP")
        body = (
            "# Generated by OpenSonar\n"
            "context.modules = [\n"
            "  { name = libpipewire-module-filter-chain\n"
            "    args = {\n"
            f"      node.description = {desc_txt}\n"
            f"      media.name = {desc_txt}\n"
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
