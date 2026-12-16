"""Linux audio engine controller: real-time DSP, PipeWire/PulseAudio virtual routing, meters, fallback."""

from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Any, Callable

import numpy as np

from .audio_samples import SAMPLE_IDS, generate_sample_loop
from .backend_linux import LinuxAudioBackend, VIRTUAL_MIC_SOURCE, VIRTUAL_SINK_NAMES
from .dsp import (
    CaptureDSPProcessor,
    RenderDSPProcessor,
    chatmix_gains,
    compute_eq_curve,
)
from .models import ALL_ROLES, PLAYBACK_ROLES, VirtualAudioDevice, clamp
from .pulse_dsp import PulseDSPBridge, PulseStreamHelper
from .store import SonarStore

try:
    import sounddevice as sd
    _HAS_SD = True
except Exception:
    sd = None
    _HAS_SD = False

logger = logging.getLogger("opensonar.audio")


class AudioManager:
    """Coordinates DSP processors, virtual audio bridge, sample auditioning, mic test, meters, and fallback."""

    def __init__(
        self,
        store: SonarStore,
        sample_rate: int = 48000,
        backend: LinuxAudioBackend | None = None,
        dsp_bridge: PulseDSPBridge | None = None,
        read_only: bool = False,
    ) -> None:
        self.store = store
        self.sample_rate = sample_rate
        self.read_only = bool(read_only)
        self.backend = backend if backend is not None else LinuxAudioBackend()

        if not self.store.get_bool("IS_FALLBACK_ON_REBOOT_ENABLED", True):
            self.store.set_kv_many({"FALLBACK_DEVICES_RENDER": [], "FALLBACK_DEVICES_CAPTURE": []})

        self.render_dsps: dict[str, RenderDSPProcessor] = {
            r.value: RenderDSPProcessor(sample_rate) for r in PLAYBACK_ROLES
        }
        self.capture_dsp = CaptureDSPProcessor(sample_rate)
        self._audition_render_dsps: dict[str, RenderDSPProcessor] = {
            r.value: RenderDSPProcessor(sample_rate) for r in PLAYBACK_ROLES
        }
        self._audition_capture_dsp = CaptureDSPProcessor(sample_rate)

        self._lock = threading.RLock()
        self._sample_stream: Any = None
        self._sample_id: str | None = None
        self._sample_role: str = VirtualAudioDevice.GAME.value
        self._sample_buf: np.ndarray | None = None
        self._sample_pos: int = 0
        self._sample_bypass: bool = False

        self._mic_stream: Any = None
        self._mic_monitoring: bool = False
        self._mic_recording: bool = False
        self._mic_recorded_chunks: list[np.ndarray] = []
        self._mic_playback_buf: np.ndarray | None = None
        self._mic_playback_pos: int = 0
        self._mic_playback_active: bool = False
        self._mic_playback_bypass: bool = False

        self._bridge_active: bool = False
        self._bridge_error: str = ""
        self._pre_fader_roles: set[str] = set()
        self._dsp_managed_roles: set[str] = set()
        self._meter_emit_ts: float = 0.0

        self._meters: dict[str, float] = {r.value: 0.0 for r in ALL_ROLES}
        self._meters["master"] = 0.0
        self._meters["micProcessed"] = 0.0
        self._meter_listeners: list[Callable[[dict[str, Any]], None]] = []
        self._device_listeners: list[Callable[[dict[str, Any]], None]] = []

        self._dsp_bridge = (
            dsp_bridge
            if dsp_bridge is not None
            else PulseDSPBridge(
                self.render_dsps,
                self.capture_dsp,
                on_meter=self._on_dsp_meter,
                on_topology_event=self._on_dsp_topology_event,
            )
        )
        self._pulse_audition = PulseStreamHelper()
        self._mic_mon_q: queue.Queue[np.ndarray] = queue.Queue(maxsize=8)

        self._stop_event = threading.Event()
        self._device_sync_event = threading.Event()
        self._sync_lock = threading.RLock()
        self._vol_event = threading.Event()
        self._vol_lock = threading.Lock()
        self._vol_pending_kv: dict[str, str] = {}
        self._vol_pending_sessions: dict[str, float] = {}
        self._vol_apply_needed = False

        self._bridge_requested = False
        self._device_baseline_ready = False
        self._known_render_ids: set[str] = set()
        self._known_cap_ids: set[str] = set()
        self._last_os_default: dict[str, str | None] = {"render": None, "capture": None}
        self._last_effective_default: dict[str, str | None] = {"render": None, "capture": None}
        self._last_render_node_ids: dict[str, tuple[int, ...]] = {}
        self._last_cap_node_ids: dict[str, tuple[int, ...]] = {}
        self._sink_unity_settle_until: dict[str, float] = {}
        self._last_ui_sig: Any = None

        self._fallback_thread = threading.Thread(target=self._fallback_loop, daemon=True)
        self._vol_thread = threading.Thread(target=self._volume_worker_loop, daemon=True)

        self.sync_dsps_from_store()
        self._fallback_thread.start()
        self._vol_thread.start()

    def shutdown(self) -> None:
        self._stop_event.set()
        self._device_sync_event.set()
        self._vol_event.set()
        if self._fallback_thread.is_alive():
            self._fallback_thread.join(timeout=2.0)
        if self._vol_thread.is_alive():
            self._vol_thread.join(timeout=2.0)
        with self._sync_lock:
            self.stop_virtual_bridge(restore_passthrough=not self.read_only, _query_status=False)
        self.stop_sample()
        self.stop_mic_test()
        self._pulse_audition.shutdown()

    def _on_dsp_topology_event(self, _reason: str = "") -> None:
        self._device_sync_event.set()

    def add_device_listener(self, fn: Callable[[dict[str, Any]], None]) -> None:
        with self._lock:
            if fn not in self._device_listeners:
                self._device_listeners.append(fn)

    def remove_device_listener(self, fn: Callable[[dict[str, Any]], None]) -> None:
        with self._lock:
            if fn in self._device_listeners:
                self._device_listeners.remove(fn)

    def _emit_device_change(self, payload: dict[str, Any]) -> None:
        with self._lock:
            listeners = list(self._device_listeners)
        for fn in listeners:
            try:
                fn(payload)
            except Exception:
                pass

    def _on_dsp_meter(self, key: str, value: float) -> None:
        now = time.monotonic()
        with self._lock:
            self._meters[key] = round(clamp(value, 0.0, 1.0), 4)
            if key in self.render_dsps:
                self._meters["master"] = max(self._meters.get(r.value, 0.0) for r in PLAYBACK_ROLES)
            if now - self._meter_emit_ts < 0.04:
                return
            self._meter_emit_ts = now
        self._emit_meters()

    def add_meter_listener(self, fn: Callable[[dict[str, Any]], None]) -> None:
        with self._lock:
            self._meter_listeners.append(fn)

    def remove_meter_listener(self, fn: Callable[[dict[str, Any]], None]) -> None:
        with self._lock:
            if fn in self._meter_listeners:
                self._meter_listeners.remove(fn)

    def _emit_meters(self) -> None:
        with self._lock:
            payload = {
                "type": "meters",
                "meters": dict(self._meters),
                "samplePlaying": self._sample_id,
                "bridgeActive": self._bridge_active,
                "micRecording": self._mic_recording,
                "micPlayback": self._mic_playback_active,
                "micMonitoring": self._mic_monitoring,
            }
            listeners = list(self._meter_listeners)
        for fn in listeners:
            try:
                fn(payload)
            except Exception:
                pass

    def sync_dsps_from_store(self) -> None:
        selected = self.store.get_selected_configs()
        for vad, cfg_row in selected.items():
            data = cfg_row["data"]
            if vad == VirtualAudioDevice.CHAT_CAPTURE.value:
                self.capture_dsp.update_config(data)
                self._audition_capture_dsp.update_config(data)
            elif vad in self.render_dsps:
                self.render_dsps[vad].update_config(data)
                self._audition_render_dsps[vad].update_config(data)

    def sync_role_dsp(self, role: str, data: dict[str, Any]) -> None:
        if role == VirtualAudioDevice.CHAT_CAPTURE.value:
            self.capture_dsp.update_config(data)
            self._audition_capture_dsp.update_config(data)
        elif role in self.render_dsps:
            self.render_dsps[role].update_config(data)
            self._audition_render_dsps[role].update_config(data)

    def _effective_channel_gain(self, role: str) -> float:
        vols = self.store.get_volume_snapshot()
        mode = vols["mode"]
        is_mic = role == VirtualAudioDevice.CHAT_CAPTURE.value
        balance = float(vols["chatMix"])
        g_cm, c_cm = chatmix_gains(balance)
        cm_scale = g_cm if role == VirtualAudioDevice.GAME.value else (c_cm if role == VirtualAudioDevice.CHAT_RENDER.value else 1.0)

        if mode == "stream":
            bus_name = "streaming" if is_mic else "monitoring"
            bus = vols["stream"][bus_name]
            if bus["master"]["muted"]:
                return 0.0
            ch = bus["channels"][role]
            if ch["muted"] or not ch["enabled"]:
                return 0.0
            return float(bus["master"]["volume"]) * float(ch["volume"]) * (1.0 if is_mic else cm_scale)

        classic = vols["classic"]
        ch = classic["channels"][role]
        if ch["muted"]:
            return 0.0
        if is_mic:
            return float(ch["volume"])
        if classic["master"]["muted"]:
            return 0.0
        return float(classic["master"]["volume"]) * float(ch["volume"]) * cm_scale

    def adjust_linked_render_volumes(
        self,
        mode: str,
        changed_role: str,
        new_vol: float,
        muted: bool,
        bus: str = "monitoring",
    ) -> dict[str, float]:
        """Persist render channel volume and proportionally link sibling render channels if enabled."""
        nv = clamp(new_vol, 0.0, 1.0)
        is_stream = mode == "stream"
        prefix_fn = (lambda rk: f"STREAM_{bus}_{rk}") if is_stream else (lambda rk: f"CLASSIC_{rk}")
        p_main = prefix_fn(changed_role)
        updates: dict[str, str] = {
            f"{p_main}_VOLUME": f"{nv:.3f}",
            f"{p_main}_MUTE": "true" if muted else "false",
        }
        out_vols: dict[str, float] = {changed_role: nv}

        playback_keys = {r.value for r in PLAYBACK_ROLES}
        if changed_role in playback_keys and self.store.get_bool("IS_RENDER_LINK_ALL_ENABLED", False):
            old_vol = clamp(self.store.get_float(f"{p_main}_VOLUME", 1.0), 0.0, 1.0)
            delta = nv - old_vol
            for r in PLAYBACK_ROLES:
                rk = r.value
                if rk == changed_role:
                    continue
                pk = prefix_fn(rk)
                cur_other = clamp(self.store.get_float(f"{pk}_VOLUME", 1.0), 0.0, 1.0)
                if old_vol > 0.03 and cur_other > 0.0:
                    linked = clamp(cur_other * (nv / old_vol), 0.0, 1.0)
                else:
                    linked = clamp(cur_other + delta, 0.0, 1.0)
                updates[f"{pk}_VOLUME"] = f"{linked:.3f}"
                out_vols[rk] = round(linked, 3)

        self.store.set_kv_many(updates)
        self.queue_channel_volume({})
        return out_vols

    def apply_os_volumes(self) -> None:
        if self.read_only:
            return
        for role in ALL_ROLES:
            g = self._effective_channel_gain(role.value)
            if role.value in self.render_dsps:
                lin = 0.0 if g <= 1e-4 else (g ** 3)
                self._dsp_bridge.set_channel_gain(role.value, lin)
            self.backend.apply_channel_volume(role.value, g, g <= 1e-4)

    def queue_channel_volume(self, kv_updates: dict[str, str]) -> None:
        """Coalesce rapid UI slider drags onto a background worker so GUI stays 60fps."""
        with self._vol_lock:
            self._vol_pending_kv.update(kv_updates)
            self._vol_apply_needed = True
        self._vol_event.set()

    def queue_session_volume(self, sid: str, vol: float) -> None:
        """Coalesce rapid per-app volume slider drags onto a background worker."""
        with self._vol_lock:
            self._vol_pending_sessions[str(sid)] = float(vol)
        self._vol_event.set()

    def _volume_worker_loop(self) -> None:
        while not self._stop_event.is_set():
            self._vol_event.wait()
            if self._stop_event.is_set():
                break
            # Brief coalesce window (25ms) to batch fast mouse drag events cleanly
            if self._stop_event.wait(0.025):
                break
            self._vol_event.clear()
            with self._vol_lock:
                kvs = dict(self._vol_pending_kv)
                self._vol_pending_kv.clear()
                sess = dict(self._vol_pending_sessions)
                self._vol_pending_sessions.clear()
                do_apply = self._vol_apply_needed
                self._vol_apply_needed = False
            try:
                if kvs:
                    self.store.set_kv_many(kvs)
                if do_apply and not self.read_only:
                    self.apply_os_volumes()
                if not self.read_only:
                    for sid, vol in sess.items():
                        self.backend.set_session_volume(sid, volume=vol)
            except Exception as exc:
                logger.debug("Async volume apply error: %s", exc)

    def _resolve_sd_output_index(self) -> int | None:
        if not _HAS_SD:
            return None
        sel_id = self.store.get_kv("SELECTED_OUTPUT_DEVICE", "")
        if sel_id:
            for d in self.backend.list_devices(include_virtual=True):
                if d.id == sel_id and d.backend_index is not None:
                    return d.backend_index
        for d in self.backend.list_devices(include_virtual=False):
            if d.data_flow == "render" and d.is_default and d.backend_index is not None:
                return d.backend_index
        for d in self.backend.list_devices(include_virtual=False):
            if d.data_flow == "render" and d.backend_index is not None:
                return d.backend_index
        try:
            idx = sd.default.device[1]
            return int(idx) if idx is not None and idx >= 0 else None
        except Exception:
            return None

    def _resolve_sd_input_index(self) -> int | None:
        if not _HAS_SD:
            return None
        sel_id = self.store.get_kv("SELECTED_CAPTURE_DEVICE", "")
        if sel_id:
            for d in self.backend.list_devices(include_virtual=True):
                if d.id == sel_id and d.backend_index is not None:
                    return d.backend_index
        for d in self.backend.list_devices(include_virtual=False):
            if d.data_flow == "capture" and d.is_default and d.backend_index is not None:
                return d.backend_index
        for d in self.backend.list_devices(include_virtual=False):
            if d.data_flow == "capture" and d.backend_index is not None:
                return d.backend_index
        try:
            idx = sd.default.device[0]
            return int(idx) if idx is not None and idx >= 0 else None
        except Exception:
            return None

    @staticmethod
    def _is_virtual_or_internal_id(dev_id: str) -> bool:
        return str(dev_id or "").startswith(("OpenSonar_", "lordos_voice_"))

    def _scrub_invalid_saved_devices(self) -> None:
        raw = self.store.get_json("CHANNEL_PHYSICAL_DEVICES", {})
        if isinstance(raw, dict):
            cleaned_map = {k: v for k, v in raw.items() if v and not self._is_virtual_or_internal_id(v)}
            if cleaned_map != raw:
                self.store.set_kv("CHANNEL_PHYSICAL_DEVICES", cleaned_map)
        for kv_key in ("SELECTED_OUTPUT_DEVICE", "SELECTED_CAPTURE_DEVICE"):
            val = self.store.get_kv(kv_key, "")
            if val and self._is_virtual_or_internal_id(val):
                self.store.set_kv(kv_key, "")

    @staticmethod
    def _render_device_rank(dev: Any) -> tuple[int, str]:
        low = str(getattr(dev, "id", "")).lower()
        name_low = str(getattr(dev, "name", "")).lower()
        if "bluez_output" in low:
            tier = 0
        elif "usb" in low and "iec958" not in low and "hdmi" not in low:
            tier = 1
        elif "analog" in low and "iec958" not in low and "hdmi" not in low:
            tier = 2
        elif "iec958" not in low and "hdmi" not in low:
            tier = 3
        else:
            tier = 4
        return (tier, name_low)

    @staticmethod
    def _capture_device_rank(dev: Any) -> tuple[int, str]:
        low = str(getattr(dev, "id", "")).lower()
        name_low = str(getattr(dev, "name", "")).lower()
        if "bluez_input" in low:
            tier = 0
        elif "usb" in low:
            tier = 1
        elif "analog" in low:
            tier = 2
        else:
            tier = 3
        return (tier, name_low)

    def _default_physical_device(self, flow: str, devs: list[Any] | None = None) -> str | None:
        excluded = set(self.store.get_json("EXCLUDED_DEVICES", []))
        src_devs = devs if devs is not None else self.backend.list_devices(include_virtual=False)
        filtered = [
            d for d in src_devs
            if d.data_flow == flow and not self._is_virtual_or_internal_id(d.id) and d.id not in excluded
        ]
        avail_ids = {d.id for d in filtered}
        key = "SELECTED_CAPTURE_DEVICE" if flow == "capture" else "SELECTED_OUTPUT_DEVICE"
        saved = self.store.get_kv(key, "")
        if saved and not self._is_virtual_or_internal_id(saved) and (not avail_ids or saved in avail_ids):
            return saved

        fb_key = "FALLBACK_DEVICES_CAPTURE" if flow == "capture" else "FALLBACK_DEVICES_RENDER"
        for fid in self.store.get_json(fb_key, []):
            if fid in avail_ids:
                return fid

        for d in filtered:
            if d.is_default:
                return d.id
        if not filtered:
            return None
        rank_fn = self._capture_device_rank if flow == "capture" else self._render_device_rank
        return min(filtered, key=rank_fn).id

    def get_channel_physical_devices(self) -> dict[str, str]:
        raw = self.store.get_json("CHANNEL_PHYSICAL_DEVICES", {})
        if not isinstance(raw, dict):
            return {}
        return {k: v for k, v in raw.items() if v and not self._is_virtual_or_internal_id(v)}

    def get_effective_channel_target(
        self,
        role: str,
        available_ids: set[str] | None = None,
        devs: list[Any] | None = None,
    ) -> str | None:
        custom = self.get_channel_physical_devices().get(role, "")
        if custom and not self._is_virtual_or_internal_id(custom):
            if available_ids is None:
                flow = "capture" if role == VirtualAudioDevice.CHAT_CAPTURE.value else "render"
                src_devs = devs if devs is not None else self.backend.list_devices(include_virtual=False)
                live_ids = {
                    d.id for d in src_devs
                    if d.data_flow == flow and not self._is_virtual_or_internal_id(d.id)
                }
                if not live_ids or custom in live_ids:
                    return custom
            elif custom in available_ids:
                return custom
        flow = "capture" if role == VirtualAudioDevice.CHAT_CAPTURE.value else "render"
        return self._default_physical_device(flow, devs=devs)

    def _ensure_physical_sinks_unity(
        self,
        sink_names: set[str] | list[str],
        *,
        register_settle: bool = False,
        sink_volumes: dict[str, tuple[float, bool]] | None = None,
    ) -> None:
        if self.read_only:
            return
        now = time.monotonic()
        seen: set[str] = set()
        for raw_name in sink_names:
            sname = str(raw_name or "").strip()
            if not sname or sname in seen or self._is_virtual_or_internal_id(sname):
                continue
            seen.add(sname)
            if register_settle:
                # Re-check briefly after bind so delayed Bluetooth AVRCP/WirePlumber volume restores stay at 100%.
                self._sink_unity_settle_until[sname] = now + 6.0
            known = sink_volumes.get(sname) if sink_volumes else None
            if self.backend.ensure_physical_sink_unity(sname, known_state=known):
                logger.info("Normalized physical output sink %s volume to 100%% (0 dB)", sname)

    def set_channel_target_device(self, role: str, device_id: str) -> dict[str, Any]:
        """Set or clear physical output/input device for an individual virtual channel."""
        mapping = self.get_channel_physical_devices()
        clean_id = str(device_id or "").strip()
        if clean_id and not self._is_virtual_or_internal_id(clean_id):
            mapping[role] = clean_id
        else:
            mapping.pop(role, None)
        self.store.set_kv("CHANNEL_PHYSICAL_DEVICES", mapping)
        if self.read_only:
            return self.get_virtual_status()
        eff = self.get_effective_channel_target(role)
        if eff:
            if role != VirtualAudioDevice.CHAT_CAPTURE.value:
                self._ensure_physical_sinks_unity({eff}, register_settle=True)
            if self._bridge_active and self._dsp_bridge.is_supported():
                live_sinks, live_sources = self.backend.list_live_sink_and_source_names()
                avail = live_sources if role == VirtualAudioDevice.CHAT_CAPTURE.value else live_sinks
                pre = role in self._pre_fader_roles
                if self._dsp_bridge.set_channel_target(role, eff, live_names=avail, pre_fader=pre):
                    self._dsp_managed_roles.add(role)
                    self.backend.clear_direct_bypass_links({role})
                    return self.get_virtual_status()
            self.backend.route_virtual_channel_to_device(role, eff)
        return self.get_virtual_status()

    def get_virtual_status(self) -> dict[str, Any]:
        bindings = self.store.get_json("VIRTUAL_BINDINGS", {})
        info = self.backend.discover_virtual_channels(bindings)
        custom_map = self.get_channel_physical_devices()
        phys_devs = self.backend.list_devices(include_virtual=False)
        default_out = self._default_physical_device("render", devs=phys_devs) or ""
        default_in = self._default_physical_device("capture", devs=phys_devs) or ""
        for rk, ch in info.get("channels", {}).items():
            custom = custom_map.get(rk, "")
            fallback = default_in if rk == VirtualAudioDevice.CHAT_CAPTURE.value else default_out
            ch["customTarget"] = custom
            ch["targetDevice"] = custom or fallback
        info["bridgeActive"] = self._bridge_active
        info["bridgeError"] = self._bridge_error
        info["bindings"] = bindings
        info["channelTargets"] = custom_map
        info["dspActiveChannels"] = sorted(self._dsp_bridge.get_active_targets().keys())
        return info

    def start_virtual_bridge(self) -> dict[str, Any]:
        """Create Linux PipeWire / PulseAudio virtual sinks & mic, start live DSP bridge, and sync volumes."""
        if self.read_only:
            return self.get_virtual_status()
        with self._sync_lock:
            self.stop_virtual_bridge(restore_passthrough=False)
            self._bridge_requested = True
            self._bridge_error = ""
            self._scrub_invalid_saved_devices()
            target_out = self._default_physical_device("render")
            target_in = self._default_physical_device("capture")
            channel_targets = self.get_channel_physical_devices()
            dsp_supported = self._dsp_bridge.is_supported()

            res = self.backend.setup_virtual_routing(
                target_out,
                target_source=target_in,
                channel_targets=channel_targets,
                link_physical=not dsp_supported,
            )
            self._bridge_active = bool(res.get("supported"))
            if not self._bridge_active:
                self._bridge_error = str(res.get("reason") or "PipeWire/PulseAudio virtual sinks unavailable")
            elif dsp_supported:
                resolved = {
                    r.value: (self.get_effective_channel_target(r.value) or "")
                    for r in ALL_ROLES
                }
                live_sinks, live_sources = self.backend.list_live_sink_and_source_names()
                self._pre_fader_roles = self.backend.set_virtual_sink_monitor_volumes(False)
                dsp_res = self._dsp_bridge.start_channels(
                    resolved,
                    live_sink_names=live_sinks,
                    live_source_names=live_sources,
                    pre_fader_roles=self._pre_fader_roles,
                )
                active_roles = {rk for rk, ok in dsp_res.items() if ok}
                self._dsp_managed_roles = active_roles
                for rk, tgt in resolved.items():
                    if tgt and rk not in active_roles:
                        self.backend.route_virtual_channel_to_device(rk, tgt)
                if active_roles:
                    self.backend.clear_direct_bypass_links(active_roles)
                    logger.info("Live DSP engine active for channels: %s", sorted(active_roles))
                self._ensure_physical_sinks_unity(
                    {tgt for rk, tgt in resolved.items() if rk != VirtualAudioDevice.CHAT_CAPTURE.value and tgt},
                    register_settle=True,
                )
            elif self._bridge_active:
                self._ensure_physical_sinks_unity(
                    {tgt for rk, tgt in channel_targets.items() if rk != VirtualAudioDevice.CHAT_CAPTURE.value and tgt}
                    | ({target_out} if target_out else set()),
                    register_settle=True,
                )
            self.apply_os_volumes()
            self._refresh_device_baseline()
            self._emit_meters()
            return self.get_virtual_status()

    def stop_virtual_bridge(self, restore_passthrough: bool = False, *, _query_status: bool = True) -> dict[str, Any]:
        with self._sync_lock:
            if restore_passthrough:
                self._bridge_requested = False
            was_active = self._bridge_active
            managed = set(self._dsp_managed_roles)
            self._bridge_active = False
            self._dsp_managed_roles.clear()
            self._dsp_bridge.stop()
            if restore_passthrough and not self.read_only and was_active and managed:
                try:
                    self.backend.set_virtual_sink_monitor_volumes(True)
                    for role in managed:
                        eff = self.get_effective_channel_target(role)
                        if eff:
                            self.backend.route_virtual_channel_to_device(role, eff)
                except Exception as exc:
                    logger.debug("Restore passthrough links error: %s", exc)
            with self._lock:
                for r in ALL_ROLES:
                    self._meters[r.value] = 0.0
                self._meters["master"] = 0.0
            self._emit_meters()
            return self.get_virtual_status() if _query_status else {"bridgeActive": False, "channels": {}}

    def _build_ui_sig(
        self,
        all_devices: list[Any],
        phys_renders: list[Any],
        phys_caps: list[Any],
        render_ids: set[str],
        cap_ids: set[str],
        pw_state: dict[str, Any],
    ) -> tuple[Any, ...]:
        dev_sig = tuple(
            (d.id, d.name, d.data_flow, d.channels, d.sample_rate, d.is_default, d.is_virtual)
            for d in all_devices
        )
        eff_sig = tuple(
            (
                r.value,
                self.get_effective_channel_target(
                    r.value,
                    available_ids=(cap_ids if r == VirtualAudioDevice.CHAT_CAPTURE else render_ids),
                    devs=(phys_caps if r == VirtualAudioDevice.CHAT_CAPTURE else phys_renders),
                ),
            )
            for r in ALL_ROLES
        )
        dsp_sig = tuple(sorted(self._dsp_bridge.get_active_targets().items()))
        virt_sig = (
            self._bridge_active,
            tuple(sorted(pw_state["virtualSinks"])) if pw_state.get("supported") else (),
            bool(pw_state.get("virtualMic")) if pw_state.get("supported") else False,
        )
        return (dev_sig, eff_sig, dsp_sig, virt_sig)

    def _refresh_device_baseline(self) -> None:
        with self._sync_lock:
            try:
                all_devices = self.backend.list_devices(include_virtual=True)
                excluded = set(self.store.get_json("EXCLUDED_DEVICES", []))
                phys_renders = [
                    d for d in all_devices
                    if d.data_flow == "render"
                    and not d.is_virtual
                    and not self._is_virtual_or_internal_id(d.id)
                    and d.id not in excluded
                ]
                phys_caps = [
                    d for d in all_devices
                    if d.data_flow == "capture"
                    and not d.is_virtual
                    and not self._is_virtual_or_internal_id(d.id)
                    and d.id not in excluded
                ]
                render_ids = {d.id for d in phys_renders}
                cap_ids = {d.id for d in phys_caps}
                self._known_render_ids = render_ids
                self._known_cap_ids = cap_ids
                self._last_os_default = {
                    "render": next((d.id for d in phys_renders if d.is_default), None),
                    "capture": next((d.id for d in phys_caps if d.is_default), None),
                }
                self._last_effective_default = {
                    "render": self._default_physical_device("render", devs=phys_renders),
                    "capture": self._default_physical_device("capture", devs=phys_caps),
                }
                pw_state: dict[str, Any] = {"supported": False}
                if self._bridge_active or self._bridge_requested:
                    pw_state = self.backend.inspect_dsp_pipewire_state()
                    if pw_state.get("supported"):
                        self._last_render_node_ids = {
                            k: tuple(sorted(v)) for k, v in pw_state["sinkNodeIds"].items() if k in render_ids
                        }
                        self._last_cap_node_ids = {
                            k: tuple(sorted(v)) for k, v in pw_state["sourceNodeIds"].items() if k in cap_ids
                        }
                self._last_ui_sig = self._build_ui_sig(
                    all_devices, phys_renders, phys_caps, render_ids, cap_ids, pw_state
                )
                self._device_baseline_ready = True
            except Exception as exc:
                logger.debug("Baseline refresh error: %s", exc)

    def _report_audition_meters(self, updates: dict[str, float]) -> None:
        now = time.monotonic()
        with self._lock:
            for k, v in updates.items():
                self._meters[k] = round(clamp(v, 0.0, 1.0), 4)
            if now - self._meter_emit_ts < 0.04:
                return
            self._meter_emit_ts = now
        self._emit_meters()

    def _render_sample_block(self, frames: int) -> np.ndarray:
        with self._lock:
            buf = self._sample_buf
            pos = self._sample_pos
            s_role = self._sample_role
            byp = self._sample_bypass
        if buf is None or len(buf) == 0:
            return np.zeros((frames, 2), dtype=np.float32)
        end = pos + frames
        if end <= len(buf):
            chunk = buf[pos:end]
            new_pos = end % len(buf)
        else:
            part1 = buf[pos:]
            part2 = buf[: frames - len(part1)]
            chunk = np.vstack([part1, part2])
            new_pos = len(part2)
        with self._lock:
            self._sample_pos = new_pos

        gain = self._effective_channel_gain(s_role)
        if byp:
            proc = (chunk * gain).astype(np.float32)
        elif s_role == VirtualAudioDevice.CHAT_CAPTURE.value:
            mono = self._audition_capture_dsp.process(chunk, gain_scale=gain)
            proc = np.column_stack([mono, mono])
        else:
            aud_dsp = self._audition_render_dsps.get(s_role, self._audition_render_dsps["game"])
            proc = aud_dsp.process(chunk, gain_scale=gain)

        rms = float(np.sqrt(np.mean(proc * proc))) if proc.size else 0.0
        scaled = clamp(rms * 2.2, 0.0, 1.0)
        self._report_audition_meters({s_role: scaled, "master": scaled})
        return proc[:, :2]

    def play_sample(self, role: str, sample_id: str, bypass: bool = False) -> dict[str, Any]:
        if sample_id not in SAMPLE_IDS:
            sample_id = "gaming"
        self.stop_sample()
        loop = generate_sample_loop(sample_id, fs=self.sample_rate, duration_s=4.0)
        with self._lock:
            self._sample_id = sample_id
            self._sample_role = role if role in {r.value for r in ALL_ROLES} else VirtualAudioDevice.GAME.value
            self._sample_buf = loop
            self._sample_pos = 0
            self._sample_bypass = bool(bypass)

        if _HAS_SD:
            out_idx = self._resolve_sd_output_index()
            try:
                def _cb(outdata: np.ndarray, frames: int, _time_info: Any, _status: Any) -> None:
                    outdata[:, :2] = self._render_sample_block(frames)

                self._sample_stream = sd.OutputStream(
                    device=out_idx,
                    samplerate=self.sample_rate,
                    channels=2,
                    blocksize=1024,
                    dtype="float32",
                    callback=_cb,
                )
                self._sample_stream.start()
            except Exception as exc:
                logger.warning("Sample playback stream failed: %s", exc)
        else:
            out_dev = self._default_physical_device("render")
            if out_dev:
                self._ensure_physical_sinks_unity({out_dev}, register_settle=False)
            self._pulse_audition.open_output("sample", out_dev, 2, self.sample_rate, self._render_sample_block)
        return {"playing": sample_id, "role": self._sample_role, "bypass": self._sample_bypass}

    def set_sample_bypass(self, bypass: bool) -> None:
        with self._lock:
            self._sample_bypass = bool(bypass)

    def stop_sample(self) -> None:
        self._pulse_audition.close_stream("sample")
        with self._lock:
            stream = self._sample_stream
            self._sample_stream = None
            self._sample_id = None
            self._sample_buf = None
            for r in ALL_ROLES:
                self._meters[r.value] = 0.0
            self._meters["master"] = 0.0
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
        self._emit_meters()

    def set_mic_monitoring(self, enabled: bool) -> dict[str, Any]:
        self.stop_mic_test()
        if not enabled:
            return {"monitoring": False}

        if _HAS_SD:
            in_idx = self._resolve_sd_input_index()
            out_idx = self._resolve_sd_output_index()
            try:
                def _duplex(indata: np.ndarray, outdata: np.ndarray, _frames: int, _ti: Any, _st: Any) -> None:
                    gain = self._effective_channel_gain(VirtualAudioDevice.CHAT_CAPTURE.value)
                    raw_rms = float(np.sqrt(np.mean(indata * indata)))
                    proc = self._audition_capture_dsp.process(indata, gain_scale=gain)
                    proc_rms = float(np.sqrt(np.mean(proc * proc)))
                    outdata[:, 0] = proc
                    outdata[:, 1] = proc
                    self._report_audition_meters({
                        VirtualAudioDevice.CHAT_CAPTURE.value: raw_rms * 3.0,
                        "micProcessed": proc_rms * 3.0,
                    })

                self._mic_monitoring = True
                self._mic_stream = sd.Stream(
                    device=(in_idx, out_idx),
                    samplerate=self.sample_rate,
                    channels=(1, 2),
                    blocksize=1024,
                    dtype="float32",
                    callback=_duplex,
                )
                self._mic_stream.start()
                return {"monitoring": True}
            except Exception as exc:
                self._mic_monitoring = False
                logger.warning("Mic monitoring failed: %s", exc)
                return {"monitoring": False, "error": str(exc)}

        in_dev = self._default_physical_device("capture")
        out_dev = self._default_physical_device("render")
        if not in_dev or not out_dev:
            return {"monitoring": False, "error": "Audio device unavailable"}
        self._ensure_physical_sinks_unity({out_dev}, register_settle=False)
        while not self._mic_mon_q.empty():
            try:
                self._mic_mon_q.get_nowait()
            except queue.Empty:
                break

        def _in_cb(arr: np.ndarray) -> None:
            mono = arr[:, 0] if arr.ndim > 1 else arr
            try:
                self._mic_mon_q.put_nowait(mono.copy())
            except queue.Full:
                try:
                    self._mic_mon_q.get_nowait()
                    self._mic_mon_q.put_nowait(mono.copy())
                except Exception:
                    pass

        def _out_cb(frames: int) -> np.ndarray:
            try:
                seg = self._mic_mon_q.get_nowait()
            except queue.Empty:
                return np.zeros((frames, 2), dtype=np.float32)
            if len(seg) < frames:
                seg = np.pad(seg, (0, frames - len(seg)))
            elif len(seg) > frames:
                seg = seg[:frames]
            gain = self._effective_channel_gain(VirtualAudioDevice.CHAT_CAPTURE.value)
            raw_rms = float(np.sqrt(np.mean(seg * seg)))
            proc = self._audition_capture_dsp.process(seg, gain_scale=gain)
            proc_rms = float(np.sqrt(np.mean(proc * proc)))
            self._report_audition_meters({
                VirtualAudioDevice.CHAT_CAPTURE.value: raw_rms * 3.0,
                "micProcessed": proc_rms * 3.0,
            })
            return np.column_stack([proc, proc])

        ok_in = self._pulse_audition.open_input("mic_mon_in", in_dev, 1, self.sample_rate, _in_cb)
        ok_out = self._pulse_audition.open_output("mic_mon_out", out_dev, 2, self.sample_rate, _out_cb) if ok_in else False
        if ok_in and ok_out:
            self._mic_monitoring = True
            return {"monitoring": True}
        self._pulse_audition.close_stream("mic_mon_in")
        self._pulse_audition.close_stream("mic_mon_out")
        return {"monitoring": False, "error": "PulseAudio mic monitor unavailable"}

    def _close_mic_record_input(self) -> None:
        self._pulse_audition.close_stream("mic_rec")
        with self._lock:
            self._mic_recording = False
            stream = self._mic_stream if not self._mic_playback_active and not self._mic_monitoring else None
            if stream is not None:
                self._mic_stream = None
            self._meters[VirtualAudioDevice.CHAT_CAPTURE.value] = 0.0
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
        self._emit_meters()

    def stop_mic_record_only(self) -> dict[str, Any]:
        self._close_mic_record_input()
        with self._lock:
            total = sum(len(c) for c in self._mic_recorded_chunks)
        return {
            "recording": False,
            "hasRecording": total > 0,
            "durationSec": round(total / max(1, self.sample_rate), 2),
        }

    def start_mic_record(self, max_seconds: float = 6.0) -> dict[str, Any]:
        self.stop_mic_test()
        max_samples = int(max_seconds * self.sample_rate)
        with self._lock:
            self._mic_recording = True
            self._mic_recorded_chunks = []

        def _push_chunk(mono: np.ndarray) -> None:
            finished = False
            with self._lock:
                if not self._mic_recording:
                    return
                self._mic_recorded_chunks.append(mono.copy())
                total = sum(len(c) for c in self._mic_recorded_chunks)
                raw_rms = float(np.sqrt(np.mean(mono * mono)))
                if total >= max_samples:
                    self._mic_recording = False
                    finished = True
            self._report_audition_meters({VirtualAudioDevice.CHAT_CAPTURE.value: raw_rms * 3.0})
            if finished:
                threading.Thread(target=self._close_mic_record_input, daemon=True).start()

        if _HAS_SD:
            in_idx = self._resolve_sd_input_index()
            try:
                self._mic_stream = sd.InputStream(
                    device=in_idx,
                    samplerate=self.sample_rate,
                    channels=1,
                    blocksize=1024,
                    dtype="float32",
                    callback=lambda indata, _f, _ti, _st: _push_chunk(indata[:, 0]),
                )
                self._mic_stream.start()
                return {"recording": True}
            except Exception as exc:
                self._mic_recording = False
                return {"recording": False, "error": str(exc)}

        in_dev = self._default_physical_device("capture")
        if not in_dev:
            self._mic_recording = False
            return {"recording": False, "error": "Microphone unavailable"}
        ok = self._pulse_audition.open_input(
            "mic_rec", in_dev, 1, self.sample_rate, lambda arr: _push_chunk(arr[:, 0])
        )
        if not ok:
            self._mic_recording = False
            return {"recording": False, "error": "PulseAudio mic record unavailable"}
        return {"recording": True}

    def stop_mic_record_and_play(self, bypass: bool = False) -> dict[str, Any]:
        self._pulse_audition.close_stream("mic_rec")
        with self._lock:
            self._mic_recording = False
            chunks = list(self._mic_recorded_chunks)
        if self._mic_stream is not None:
            try:
                self._mic_stream.stop()
                self._mic_stream.close()
            except Exception:
                pass
            self._mic_stream = None

        if not chunks:
            return {"playing": False, "hasRecording": False}
        buf = np.concatenate(chunks)
        with self._lock:
            self._mic_playback_buf = buf
            self._mic_playback_pos = 0
            self._mic_playback_active = True
            self._mic_playback_bypass = bool(bypass)

        def _render_mic_loop(frames: int) -> np.ndarray:
            with self._lock:
                pbuf = self._mic_playback_buf
                pos = self._mic_playback_pos
                byp = self._mic_playback_bypass
            if pbuf is None or len(pbuf) == 0:
                return np.zeros((frames, 2), dtype=np.float32)
            end = pos + frames
            if end <= len(pbuf):
                seg = pbuf[pos:end]
                new_pos = end % len(pbuf)
            else:
                p1 = pbuf[pos:]
                p2 = pbuf[: frames - len(p1)]
                seg = np.concatenate([p1, p2])
                new_pos = len(p2)
            with self._lock:
                self._mic_playback_pos = new_pos
            gain = self._effective_channel_gain(VirtualAudioDevice.CHAT_CAPTURE.value)
            proc = (seg * gain).astype(np.float32) if byp else self._audition_capture_dsp.process(seg, gain_scale=gain)
            proc_rms = float(np.sqrt(np.mean(proc * proc))) if proc.size else 0.0
            self._report_audition_meters({"micProcessed": proc_rms * 3.0})
            return np.column_stack([proc, proc])

        if _HAS_SD:
            out_idx = self._resolve_sd_output_index()
            try:
                self._mic_stream = sd.OutputStream(
                    device=out_idx,
                    samplerate=self.sample_rate,
                    channels=2,
                    blocksize=1024,
                    dtype="float32",
                    callback=lambda outdata, frames, _ti, _st: outdata.__setitem__(slice(None), _render_mic_loop(frames)),
                )
                self._mic_stream.start()
            except Exception as exc:
                with self._lock:
                    self._mic_playback_active = False
                logger.warning("Mic recording playback failed: %s", exc)
                return {"playing": False, "hasRecording": True, "error": str(exc)}
        else:
            out_dev = self._default_physical_device("render")
            if out_dev:
                self._ensure_physical_sinks_unity({out_dev}, register_settle=False)
            if not self._pulse_audition.open_output("mic_play", out_dev, 2, self.sample_rate, _render_mic_loop):
                with self._lock:
                    self._mic_playback_active = False
                return {"playing": False, "hasRecording": True, "error": "Audio output unavailable"}
        return {"playing": True, "hasRecording": True, "durationSec": round(len(buf) / self.sample_rate, 2)}

    def set_mic_playback_bypass(self, bypass: bool) -> None:
        with self._lock:
            self._mic_playback_bypass = bool(bypass)

    def stop_mic_test(self) -> None:
        for k in ("mic_mon_in", "mic_mon_out", "mic_rec", "mic_play"):
            self._pulse_audition.close_stream(k)
        with self._lock:
            self._mic_monitoring = False
            self._mic_recording = False
            self._mic_playback_active = False
            stream = self._mic_stream
            self._mic_stream = None
            self._meters[VirtualAudioDevice.CHAT_CAPTURE.value] = 0.0
            self._meters["micProcessed"] = 0.0
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
        self._emit_meters()

    def _fallback_loop(self) -> None:
        while not self._stop_event.is_set():
            poll_interval = 2.5 if self._bridge_active else 1.5
            woke = self._device_sync_event.wait(timeout=poll_interval)
            if self._stop_event.is_set():
                break
            if woke:
                self._device_sync_event.clear()
                debounce_end = time.monotonic() + 0.60
                while not self._stop_event.is_set():
                    rem = debounce_end - time.monotonic()
                    if rem <= 0.0:
                        break
                    if self._device_sync_event.wait(timeout=min(0.18, rem)):
                        self._device_sync_event.clear()
                    else:
                        break
                if self._stop_event.is_set():
                    break
            try:
                with self._sync_lock:
                    if not self._stop_event.is_set():
                        self._sync_devices_and_routing()
            except Exception as exc:
                logger.debug("Fallback poll error: %s", exc)

    def _sync_devices_and_routing(self) -> None:
        self._scrub_invalid_saved_devices()
        all_devices = self.backend.list_devices(include_virtual=True)
        excluded = set(self.store.get_json("EXCLUDED_DEVICES", []))

        phys_renders = [
            d for d in all_devices
            if d.data_flow == "render"
            and not d.is_virtual
            and not self._is_virtual_or_internal_id(d.id)
            and d.id not in excluded
        ]
        phys_caps = [
            d for d in all_devices
            if d.data_flow == "capture"
            and not d.is_virtual
            and not self._is_virtual_or_internal_id(d.id)
            and d.id not in excluded
        ]
        render_ids = {d.id for d in phys_renders}
        cap_ids = {d.id for d in phys_caps}

        os_def_render = next((d.id for d in phys_renders if d.is_default), None)
        os_def_cap = next((d.id for d in phys_caps if d.is_default), None)
        manage_routing = self._bridge_active or self._bridge_requested

        if not self._device_baseline_ready:
            self._known_render_ids = set(render_ids)
            self._known_cap_ids = set(cap_ids)
            self._last_os_default = {"render": os_def_render, "capture": os_def_cap}
            self._last_effective_default = {
                "render": self._default_physical_device("render", devs=phys_renders),
                "capture": self._default_physical_device("capture", devs=phys_caps),
            }
            self._device_baseline_ready = True
        elif manage_routing:
            for flow, cur_os_def, avail_ids, kv_key in (
                ("render", os_def_render, render_ids, "SELECTED_OUTPUT_DEVICE"),
                ("capture", os_def_cap, cap_ids, "SELECTED_CAPTURE_DEVICE"),
            ):
                prev_os_def = self._last_os_default.get(flow)
                prev_eff = self._last_effective_default.get(flow)
                if cur_os_def and cur_os_def != prev_os_def:
                    if prev_eff is not None and prev_eff in avail_ids and cur_os_def != prev_eff:
                        if self.store.get_kv(kv_key, "") != cur_os_def:
                            logger.info("OS default %s device changed -> %s", flow, cur_os_def)
                            self.store.set_kv(kv_key, cur_os_def)
                self._last_os_default[flow] = cur_os_def

        pw_state: dict[str, Any] = {"supported": False}
        virt_recreated = False

        if manage_routing:
            dsp_supported = self._dsp_bridge.is_supported()
            pw_state = self.backend.inspect_dsp_pipewire_state()
            if pw_state.get("supported"):
                missing_virt = (
                    not set(VIRTUAL_SINK_NAMES.values()).issubset(pw_state["virtualSinks"])
                    or not pw_state["virtualMic"]
                )
                if not self._bridge_active or missing_virt:
                    eff_out = self._default_physical_device("render", devs=phys_renders)
                    eff_in = self._default_physical_device("capture", devs=phys_caps)
                    res = self.backend.setup_virtual_routing(
                        eff_out,
                        target_source=eff_in,
                        channel_targets=self.get_channel_physical_devices(),
                        link_physical=not dsp_supported,
                    )
                    self._bridge_active = bool(res.get("supported"))
                    if self._bridge_active:
                        self._bridge_error = ""
                        self._pre_fader_roles = self.backend.set_virtual_sink_monitor_volumes(False)
                        self._dsp_bridge.refresh_sink_watches()
                        self.apply_os_volumes()
                        virt_recreated = True
                        pw_state = self.backend.inspect_dsp_pipewire_state()
                elif dsp_supported and pw_state["preFaderRoles"] != set(VIRTUAL_SINK_NAMES.keys()):
                    self._pre_fader_roles = self.backend.set_virtual_sink_monitor_volumes(False)
            elif self._bridge_requested and not self._bridge_active:
                st = self.start_virtual_bridge()
                virt_recreated = bool(st.get("bridgeActive"))

        if self._bridge_active:
            fallback_enabled = self.store.get_bool("IS_FALLBACK_ENABLED", True)
            dsp_supported = self._dsp_bridge.is_supported()
            dsp_targets = self._dsp_bridge.get_active_targets()
            live_links = (
                pw_state["directBypassLinks"]
                if pw_state.get("supported")
                else self.backend.get_virtual_channel_link_targets()
            )
            if pw_state.get("supported"):
                live_sinks = set(pw_state["sinkNodeIds"].keys())
                live_sources = set(pw_state["sourceNodeIds"].keys())
            else:
                live_sinks = render_ids | set(VIRTUAL_SINK_NAMES.values())
                live_sources = cap_ids | {VIRTUAL_MIC_SOURCE}

            custom_map = self.get_channel_physical_devices()
            newly_bound_sinks: set[str] = set()
            settle_sinks: set[str] = set()
            now_mono = time.monotonic()
            for role in ALL_ROLES:
                rk = role.value
                is_cap = role == VirtualAudioDevice.CHAT_CAPTURE
                avail = cap_ids if is_cap else render_ids
                role_devs = phys_caps if is_cap else phys_renders
                if not avail:
                    if rk in dsp_targets or self._dsp_bridge.has_channel_pipe(rk):
                        self._dsp_bridge.stop_channel(rk)
                        self._dsp_managed_roles.discard(rk)
                    continue

                if fallback_enabled:
                    eff = self.get_effective_channel_target(rk, available_ids=avail, devs=role_devs)
                else:
                    sel_key = "SELECTED_CAPTURE_DEVICE" if is_cap else "SELECTED_OUTPUT_DEVICE"
                    explicit = custom_map.get(rk) or self.store.get_kv(sel_key, "")
                    if explicit and explicit in avail:
                        eff = explicit
                    elif dsp_targets.get(rk) in avail:
                        eff = dsp_targets.get(rk)
                    else:
                        eff = None

                if not eff or eff not in avail:
                    if rk in dsp_targets or self._dsp_bridge.has_channel_pipe(rk):
                        self._dsp_bridge.stop_channel(rk)
                        self._dsp_managed_roles.discard(rk)
                    continue

                cur_tgt = dsp_targets.get(rk)
                if dsp_supported:
                    needs_rebind = (cur_tgt != eff) or virt_recreated
                    if not needs_rebind and self._dsp_bridge.has_channel_pipe(rk) and rk not in dsp_targets:
                        needs_rebind = True
                    if not needs_rebind and pw_state.get("supported"):
                        prev_nodes = (self._last_cap_node_ids if is_cap else self._last_render_node_ids).get(eff)
                        cur_nodes = tuple(sorted((pw_state["sourceNodeIds"] if is_cap else pw_state["sinkNodeIds"]).get(eff, ())))
                        if prev_nodes and cur_nodes and cur_nodes != prev_nodes:
                            needs_rebind = True
                        elif self._dsp_bridge.channel_uptime(rk) >= 0.55:
                            if is_cap:
                                if eff not in pw_state["captureInLinked"] or not pw_state["captureOutLinked"]:
                                    needs_rebind = True
                            else:
                                if rk not in pw_state["playbackInLinked"] or eff not in pw_state["playbackLinked"].get(rk, set()):
                                    needs_rebind = True
                else:
                    needs_rebind = virt_recreated or (live_links.get(rk) != {eff})

                if not is_cap:
                    if needs_rebind:
                        newly_bound_sinks.add(eff)
                    elif now_mono <= self._sink_unity_settle_until.get(eff, 0.0):
                        settle_sinks.add(eff)

                if dsp_supported:
                    if rk in dsp_targets and not needs_rebind:
                        if live_links.get(rk):
                            self.backend.clear_direct_bypass_links({rk})
                    else:
                        avail_live = live_sources if is_cap else live_sinks
                        if self._dsp_bridge.set_channel_target(
                            rk,
                            eff,
                            live_names=avail_live,
                            pre_fader=(rk in self._pre_fader_roles),
                            force_restart=needs_rebind,
                        ):
                            self._dsp_managed_roles.add(rk)
                            self.backend.clear_direct_bypass_links({rk})
                            if cur_tgt != eff:
                                logger.info("Routed channel %s -> %s", rk, eff)
                        elif live_links.get(rk) != {eff}:
                            self.backend.route_virtual_channel_to_device(rk, eff)
                elif live_links.get(rk) != {eff}:
                    self.backend.route_virtual_channel_to_device(rk, eff)

            sink_vols = pw_state.get("sinkVolumes") if pw_state.get("supported") else None
            if newly_bound_sinks:
                self._ensure_physical_sinks_unity(newly_bound_sinks, register_settle=True, sink_volumes=sink_vols)
            if settle_sinks - newly_bound_sinks:
                self._ensure_physical_sinks_unity(
                    settle_sinks - newly_bound_sinks, register_settle=False, sink_volumes=sink_vols
                )
            for sname in list(self._sink_unity_settle_until.keys()):
                if sname not in render_ids or now_mono > self._sink_unity_settle_until[sname]:
                    self._sink_unity_settle_until.pop(sname, None)

        self._known_render_ids = set(render_ids)
        self._known_cap_ids = set(cap_ids)
        self._last_effective_default = {
            "render": self._default_physical_device("render", devs=phys_renders),
            "capture": self._default_physical_device("capture", devs=phys_caps),
        }
        if pw_state.get("supported"):
            self._last_render_node_ids = {
                k: tuple(sorted(v)) for k, v in pw_state["sinkNodeIds"].items() if k in render_ids
            }
            self._last_cap_node_ids = {
                k: tuple(sorted(v)) for k, v in pw_state["sourceNodeIds"].items() if k in cap_ids
            }

        cur_ui_sig = self._build_ui_sig(
            all_devices, phys_renders, phys_caps, render_ids, cap_ids, pw_state
        )
        if cur_ui_sig != self._last_ui_sig:
            prev_sig = self._last_ui_sig
            self._last_ui_sig = cur_ui_sig
            if prev_sig is not None:
                self._emit_device_change(
                    {
                        "type": "devicesChanged",
                        "virtualRecreated": bool(virt_recreated),
                        "defaultRender": self._last_effective_default.get("render") or "",
                        "defaultCapture": self._last_effective_default.get("capture") or "",
                    }
                )

    def get_eq_curve(self, vad: str) -> dict[str, Any]:
        selected = self.store.get_selected_configs()
        row = selected.get(vad)
        if not row:
            return {"freqs": [], "compositeDb": [], "bandsDb": []}
        is_cap = vad == VirtualAudioDevice.CHAT_CAPTURE.value
        return compute_eq_curve(row["data"], fs=float(self.sample_rate), is_capture=is_cap)
