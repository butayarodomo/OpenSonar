"""Linux audio engine controller: real-time DSP, PipeWire/PulseAudio virtual routing, meters, fallback."""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable

import numpy as np

from .audio_samples import SAMPLE_IDS, generate_sample_loop
from .backend_linux import LinuxAudioBackend
from .dsp import (
    CaptureDSPProcessor,
    RenderDSPProcessor,
    chatmix_gains,
    compute_eq_curve,
)
from .models import ALL_ROLES, PLAYBACK_ROLES, VirtualAudioDevice, clamp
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

    def __init__(self, store: SonarStore, sample_rate: int = 48000) -> None:
        self.store = store
        self.sample_rate = sample_rate
        self.backend = LinuxAudioBackend()

        self.render_dsps: dict[str, RenderDSPProcessor] = {
            r.value: RenderDSPProcessor(sample_rate) for r in PLAYBACK_ROLES
        }
        self.capture_dsp = CaptureDSPProcessor(sample_rate)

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

        self._meters: dict[str, float] = {r.value: 0.0 for r in ALL_ROLES}
        self._meters["master"] = 0.0
        self._meters["micProcessed"] = 0.0
        self._meter_listeners: list[Callable[[dict[str, Any]], None]] = []

        self._stop_event = threading.Event()
        self._vol_event = threading.Event()
        self._vol_lock = threading.Lock()
        self._vol_pending_kv: dict[str, str] = {}
        self._vol_pending_sessions: dict[str, float] = {}
        self._vol_apply_needed = False
        self._fallback_thread = threading.Thread(target=self._fallback_loop, daemon=True)
        self._vol_thread = threading.Thread(target=self._volume_worker_loop, daemon=True)

        self.sync_dsps_from_store()
        self._fallback_thread.start()
        self._vol_thread.start()

    def shutdown(self) -> None:
        self._stop_event.set()
        self._vol_event.set()
        self.stop_virtual_bridge()
        self.stop_sample()
        self.stop_mic_test()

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
            elif vad in self.render_dsps:
                self.render_dsps[vad].update_config(data)

    def _effective_channel_gain(self, role: str) -> float:
        vols = self.store.get_volume_snapshot()
        mode = vols["mode"]
        balance = float(vols["chatMix"])
        g_cm, c_cm = chatmix_gains(balance)
        cm_scale = g_cm if role == VirtualAudioDevice.GAME.value else (c_cm if role == VirtualAudioDevice.CHAT_RENDER.value else 1.0)

        if mode == "stream":
            bus = vols["stream"]["monitoring"]
            if bus["master"]["muted"]:
                return 0.0
            ch = bus["channels"][role]
            if ch["muted"] or not ch["enabled"]:
                return 0.0
            return float(bus["master"]["volume"]) * float(ch["volume"]) * cm_scale

        classic = vols["classic"]
        if classic["master"]["muted"]:
            return 0.0
        ch = classic["channels"][role]
        if ch["muted"]:
            return 0.0
        return float(classic["master"]["volume"]) * float(ch["volume"]) * cm_scale

    def apply_os_volumes(self) -> None:
        for role in ALL_ROLES:
            g = self._effective_channel_gain(role.value)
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
                for k, v in kvs.items():
                    self.store.set_kv(k, v)
                if do_apply:
                    self.apply_os_volumes()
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

    def _default_physical_device(self, flow: str) -> str | None:
        excluded = set(self.store.get_json("EXCLUDED_DEVICES", []))
        devs = [
            d for d in self.backend.list_devices(include_virtual=False)
            if d.data_flow == flow and not self._is_virtual_or_internal_id(d.id) and d.id not in excluded
        ]
        avail_ids = {d.id for d in devs}
        key = "SELECTED_CAPTURE_DEVICE" if flow == "capture" else "SELECTED_OUTPUT_DEVICE"
        saved = self.store.get_kv(key, "")
        if saved and not self._is_virtual_or_internal_id(saved) and (not avail_ids or saved in avail_ids):
            return saved

        fb_key = "FALLBACK_DEVICES_CAPTURE" if flow == "capture" else "FALLBACK_DEVICES_RENDER"
        for fid in self.store.get_json(fb_key, []):
            if fid in avail_ids:
                return fid

        for d in devs:
            if d.is_default:
                return d.id
        if flow == "render":
            for d in devs:
                low = d.id.lower()
                if "bluez_output" in low or ("analog" in low and "iec958" not in low and "hdmi" not in low):
                    return d.id
            for d in devs:
                low = d.id.lower()
                if "iec958" not in low and "hdmi" not in low:
                    return d.id
        return devs[0].id if devs else None

    def get_channel_physical_devices(self) -> dict[str, str]:
        raw = self.store.get_json("CHANNEL_PHYSICAL_DEVICES", {})
        if not isinstance(raw, dict):
            return {}
        return {k: v for k, v in raw.items() if v and not self._is_virtual_or_internal_id(v)}

    def get_effective_channel_target(self, role: str, available_ids: set[str] | None = None) -> str | None:
        custom = self.get_channel_physical_devices().get(role, "")
        if custom and not self._is_virtual_or_internal_id(custom):
            if available_ids is None:
                flow = "capture" if role == VirtualAudioDevice.CHAT_CAPTURE.value else "render"
                live_ids = {
                    d.id for d in self.backend.list_devices(include_virtual=False)
                    if d.data_flow == flow and not self._is_virtual_or_internal_id(d.id)
                }
                if not live_ids or custom in live_ids:
                    return custom
            elif custom in available_ids:
                return custom
        flow = "capture" if role == VirtualAudioDevice.CHAT_CAPTURE.value else "render"
        return self._default_physical_device(flow)

    def set_channel_target_device(self, role: str, device_id: str) -> dict[str, Any]:
        """Set or clear physical output/input device for an individual virtual channel."""
        mapping = self.get_channel_physical_devices()
        clean_id = str(device_id or "").strip()
        if clean_id and not self._is_virtual_or_internal_id(clean_id):
            mapping[role] = clean_id
        else:
            mapping.pop(role, None)
        self.store.set_kv("CHANNEL_PHYSICAL_DEVICES", mapping)
        eff = self.get_effective_channel_target(role)
        if eff:
            self.backend.route_virtual_channel_to_device(role, eff)
        return self.get_virtual_status()

    def get_virtual_status(self) -> dict[str, Any]:
        bindings = self.store.get_json("VIRTUAL_BINDINGS", {})
        info = self.backend.discover_virtual_channels(bindings)
        custom_map = self.get_channel_physical_devices()
        default_out = self._default_physical_device("render") or ""
        default_in = self._default_physical_device("capture") or ""
        for rk, ch in info.get("channels", {}).items():
            custom = custom_map.get(rk, "")
            fallback = default_in if rk == VirtualAudioDevice.CHAT_CAPTURE.value else default_out
            ch["customTarget"] = custom
            ch["targetDevice"] = custom or fallback
        info["bridgeActive"] = self._bridge_active
        info["bridgeError"] = self._bridge_error
        info["bindings"] = bindings
        info["channelTargets"] = custom_map
        return info

    def start_virtual_bridge(self) -> dict[str, Any]:
        """Create Linux PipeWire / PulseAudio virtual sinks & mic and activate OS volume sync."""
        self.stop_virtual_bridge()
        self._bridge_error = ""
        self._scrub_invalid_saved_devices()
        target_out = self._default_physical_device("render")
        target_in = self._default_physical_device("capture")
        channel_targets = self.get_channel_physical_devices()

        res = self.backend.setup_virtual_routing(
            target_out, target_source=target_in, channel_targets=channel_targets
        )
        self._bridge_active = bool(res.get("supported"))
        if not self._bridge_active:
            self._bridge_error = str(res.get("reason") or "PipeWire/PulseAudio virtual sinks unavailable")
        self.apply_os_volumes()
        self._emit_meters()
        return self.get_virtual_status()

    def stop_virtual_bridge(self) -> dict[str, Any]:
        self._bridge_active = False
        for r in ALL_ROLES:
            self._meters[r.value] = 0.0
        self._meters["master"] = 0.0
        self._emit_meters()
        return self.get_virtual_status()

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
                    with self._lock:
                        buf = self._sample_buf
                        pos = self._sample_pos
                        s_role = self._sample_role
                        byp = self._sample_bypass
                    if buf is None:
                        outdata.fill(0)
                        return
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
                        mono = self.capture_dsp.process(chunk, gain_scale=gain)
                        proc = np.column_stack([mono, mono])
                    else:
                        proc = self.render_dsps.get(s_role, self.render_dsps["game"]).process(chunk, gain_scale=gain)

                    outdata[:, :2] = proc[:, :2]
                    rms = float(np.sqrt(np.mean(proc * proc)))
                    self._meters[s_role] = round(clamp(rms * 2.2, 0.0, 1.0), 4)
                    self._meters["master"] = self._meters[s_role]
                    self._emit_meters()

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
        return {"playing": sample_id, "role": self._sample_role, "bypass": self._sample_bypass}

    def set_sample_bypass(self, bypass: bool) -> None:
        with self._lock:
            self._sample_bypass = bool(bypass)

    def stop_sample(self) -> None:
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
        if not enabled or not _HAS_SD:
            return {"monitoring": False}

        in_idx = self._resolve_sd_input_index()
        out_idx = self._resolve_sd_output_index()
        try:
            def _duplex(indata: np.ndarray, outdata: np.ndarray, _frames: int, _ti: Any, _st: Any) -> None:
                gain = self._effective_channel_gain(VirtualAudioDevice.CHAT_CAPTURE.value)
                raw_rms = float(np.sqrt(np.mean(indata * indata)))
                proc = self.capture_dsp.process(indata, gain_scale=gain)
                proc_rms = float(np.sqrt(np.mean(proc * proc)))
                outdata[:, 0] = proc
                outdata[:, 1] = proc
                self._meters[VirtualAudioDevice.CHAT_CAPTURE.value] = round(clamp(raw_rms * 3.0, 0.0, 1.0), 4)
                self._meters["micProcessed"] = round(clamp(proc_rms * 3.0, 0.0, 1.0), 4)
                self._emit_meters()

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

    def start_mic_record(self, max_seconds: float = 6.0) -> dict[str, Any]:
        self.stop_mic_test()
        if not _HAS_SD:
            return {"recording": False, "error": "PortAudio unavailable"}
        in_idx = self._resolve_sd_input_index()
        max_samples = int(max_seconds * self.sample_rate)
        with self._lock:
            self._mic_recording = True
            self._mic_recorded_chunks = []

        def _rec(indata: np.ndarray, _frames: int, _ti: Any, _st: Any) -> None:
            with self._lock:
                if not self._mic_recording:
                    return
                self._mic_recorded_chunks.append(indata[:, 0].copy())
                total = sum(len(c) for c in self._mic_recorded_chunks)
                raw_rms = float(np.sqrt(np.mean(indata * indata)))
                self._meters[VirtualAudioDevice.CHAT_CAPTURE.value] = round(clamp(raw_rms * 3.0, 0.0, 1.0), 4)
                if total >= max_samples:
                    self._mic_recording = False
            self._emit_meters()

        try:
            self._mic_stream = sd.InputStream(
                device=in_idx,
                samplerate=self.sample_rate,
                channels=1,
                blocksize=1024,
                dtype="float32",
                callback=_rec,
            )
            self._mic_stream.start()
            return {"recording": True}
        except Exception as exc:
            self._mic_recording = False
            return {"recording": False, "error": str(exc)}

    def stop_mic_record_and_play(self, bypass: bool = False) -> dict[str, Any]:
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

        if _HAS_SD:
            out_idx = self._resolve_sd_output_index()
            def _play(outdata: np.ndarray, frames: int, _ti: Any, _st: Any) -> None:
                with self._lock:
                    pbuf = self._mic_playback_buf
                    pos = self._mic_playback_pos
                    byp = self._mic_playback_bypass
                if pbuf is None or len(pbuf) == 0:
                    outdata.fill(0)
                    return
                end = pos + frames
                if end <= len(pbuf):
                    seg = pbuf[pos:end]
                    self._mic_playback_pos = end % len(pbuf)
                else:
                    p1 = pbuf[pos:]
                    p2 = pbuf[: frames - len(p1)]
                    seg = np.concatenate([p1, p2])
                    self._mic_playback_pos = len(p2)
                gain = self._effective_channel_gain(VirtualAudioDevice.CHAT_CAPTURE.value)
                proc = (seg * gain).astype(np.float32) if byp else self.capture_dsp.process(seg, gain_scale=gain)
                outdata[:, 0] = proc
                outdata[:, 1] = proc
                self._meters["micProcessed"] = round(clamp(float(np.sqrt(np.mean(proc * proc))) * 3.0, 0.0, 1.0), 4)
                self._emit_meters()

            self._mic_stream = sd.OutputStream(
                device=out_idx,
                samplerate=self.sample_rate,
                channels=2,
                blocksize=1024,
                dtype="float32",
                callback=_play,
            )
            self._mic_stream.start()
        return {"playing": True, "hasRecording": True, "durationSec": round(len(buf) / self.sample_rate, 2)}

    def set_mic_playback_bypass(self, bypass: bool) -> None:
        with self._lock:
            self._mic_playback_bypass = bool(bypass)

    def stop_mic_test(self) -> None:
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
        while not self._stop_event.wait(3.0):
            if not self.store.get_bool("IS_FALLBACK_ENABLED", True):
                continue
            try:
                self._scrub_invalid_saved_devices()
                devices = self.backend.list_devices(include_virtual=False)
                excluded = set(self.store.get_json("EXCLUDED_DEVICES", []))

                render_ids = {
                    d.id for d in devices
                    if d.data_flow == "render" and d.id not in excluded and not self._is_virtual_or_internal_id(d.id)
                }
                cap_ids = {
                    d.id for d in devices
                    if d.data_flow == "capture" and d.id not in excluded and not self._is_virtual_or_internal_id(d.id)
                }

                if self._bridge_active:
                    live_links = self.backend.get_virtual_channel_link_targets()
                    for role in ALL_ROLES:
                        avail = cap_ids if role == VirtualAudioDevice.CHAT_CAPTURE else render_ids
                        if not avail:
                            continue
                        eff = self.get_effective_channel_target(role.value, available_ids=avail)
                        if eff and eff in avail and live_links.get(role.value) != {eff}:
                            self.backend.route_virtual_channel_to_device(role.value, eff)
            except Exception as exc:
                logger.debug("Fallback poll error: %s", exc)

    def get_eq_curve(self, vad: str) -> dict[str, Any]:
        selected = self.store.get_selected_configs()
        row = selected.get(vad)
        if not row:
            return {"freqs": [], "compositeDb": [], "bandsDb": []}
        is_cap = vad == VirtualAudioDevice.CHAT_CAPTURE.value
        return compute_eq_curve(row["data"], fs=float(self.sample_rate), is_capture=is_cap)
