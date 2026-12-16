"""Real-time Linux PipeWire/PulseAudio DSP bridge & audition engine via libpulse.so.0.

Routes live audio from OpenSonar virtual channels (OpenSonar_Game/Chat/Media/Aux)
through RenderDSPProcessor (10-band EQ, Tone Enhancers, Smart Volume, 7.1 Spatial Audio)
to the assigned physical output devices, and routes physical microphone audio through
CaptureDSPProcessor (ClearCast spectral denoise, de-clicker, gate, stabilizer, EQ) into
OpenSonar_Mic. Also provides libpulse-backed sample auditioning & mic A/B test when
python3-sounddevice is unavailable.
"""

from __future__ import annotations

import ctypes
import logging
import queue
import shutil
import subprocess
import threading
import time
from typing import Any, Callable

import numpy as np

from .models import PLAYBACK_ROLES, VirtualAudioDevice, clamp

logger = logging.getLogger("opensonar.pulse_dsp")

_PA_SAMPLE_FLOAT32LE = 5
_PA_CONTEXT_READY = 4
_PA_CONTEXT_FAILED = 5
_PA_CONTEXT_TERMINATED = 6

_PA_STREAM_READY = 2
_PA_STREAM_FAILED = 3
_PA_STREAM_TERMINATED = 4

_PA_STREAM_DONT_MOVE = 0x0200
_PA_STREAM_ADJUST_LATENCY = 0x2000

_PA_SUBSCRIPTION_MASK_SINK = 0x0001
_PA_SUBSCRIPTION_MASK_SOURCE = 0x0002
_PA_SUBSCRIPTION_MASK_SERVER = 0x0080
_PA_SUBSCRIPTION_MASK_CARD = 0x0200
_PA_SUBSCRIPTION_EVENT_FACILITY_MASK = 0x000F
_PA_SUBSCRIPTION_EVENT_TYPE_MASK = 0x0030
_PA_SUBSCRIPTION_EVENT_SINK = 0x0000
_PA_SUBSCRIPTION_EVENT_SOURCE = 0x0001
_PA_SUBSCRIPTION_EVENT_SERVER = 0x0007
_PA_SUBSCRIPTION_EVENT_CARD = 0x0009
_PA_SUBSCRIPTION_EVENT_NEW = 0x0000
_PA_SUBSCRIPTION_EVENT_CHANGE = 0x0010
_PA_SUBSCRIPTION_EVENT_REMOVE = 0x0020

_SAMPLE_RATE = 48000
_CHANNELS = 2
_FRAME_BYTES = _CHANNELS * 4  # float32 stereo = 8 bytes/frame
_BLOCK_FRAMES = 1024
_BLOCK_BYTES = _BLOCK_FRAMES * _FRAME_BYTES
_CAP_BLOCK_FRAMES = 480  # 10 ms at 48 kHz; aligns cleanly with PipeWire 10/20ms quantums
_CAP_BLOCK_BYTES = _CAP_BLOCK_FRAMES * _FRAME_BYTES


class _PaSampleSpec(ctypes.Structure):
    _fields_ = [
        ("format", ctypes.c_int),
        ("rate", ctypes.c_uint32),
        ("channels", ctypes.c_uint8),
    ]


class _PaChannelMap(ctypes.Structure):
    _fields_ = [
        ("channels", ctypes.c_uint8),
        ("map", ctypes.c_int * 32),
    ]


class _PaCVolume(ctypes.Structure):
    _fields_ = [
        ("channels", ctypes.c_uint8),
        ("values", ctypes.c_uint32 * 32),
    ]


class _PaBufferAttr(ctypes.Structure):
    _fields_ = [
        ("maxlength", ctypes.c_uint32),
        ("tlength", ctypes.c_uint32),
        ("prebuf", ctypes.c_uint32),
        ("minreq", ctypes.c_uint32),
        ("fragsize", ctypes.c_uint32),
    ]


class _PaSinkInfo(ctypes.Structure):
    _fields_ = [
        ("name", ctypes.c_char_p),
        ("index", ctypes.c_uint32),
        ("description", ctypes.c_char_p),
        ("sample_spec", _PaSampleSpec),
        ("channel_map", _PaChannelMap),
        ("owner_module", ctypes.c_uint32),
        ("volume", _PaCVolume),
        ("mute", ctypes.c_int),
    ]


class _PaSourceInfo(ctypes.Structure):
    _fields_ = [
        ("name", ctypes.c_char_p),
        ("index", ctypes.c_uint32),
        ("description", ctypes.c_char_p),
    ]


_STREAM_NOTIFY_CB = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)
_STREAM_RW_CB = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p)
_CTX_STATE_CB = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)
_CTX_SUB_CB = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_int, ctypes.c_uint32, ctypes.c_void_p)
_SINK_INFO_CB = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.POINTER(_PaSinkInfo), ctypes.c_int, ctypes.c_void_p)
_SOURCE_INFO_CB = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.POINTER(_PaSourceInfo), ctypes.c_int, ctypes.c_void_p)
_NULL_NOTIFY_CB = _STREAM_NOTIFY_CB()
_NULL_RW_CB = _STREAM_RW_CB()
_NULL_CTX_STATE_CB = _CTX_STATE_CB()

_ROLE_SINK_NAMES = {
    VirtualAudioDevice.GAME.value: "OpenSonar_Game",
    VirtualAudioDevice.CHAT_RENDER.value: "OpenSonar_Chat",
    VirtualAudioDevice.MEDIA.value: "OpenSonar_Media",
    VirtualAudioDevice.AUX.value: "OpenSonar_Aux",
}
_SINK_TO_ROLE = {v: k for k, v in _ROLE_SINK_NAMES.items()}
_VIRTUAL_MIC_SOURCE = "OpenSonar_Mic"


def _load_libpulse() -> ctypes.CDLL | None:
    try:
        lp = ctypes.CDLL("libpulse.so.0")
        lp.pa_threaded_mainloop_new.restype = ctypes.c_void_p
        lp.pa_threaded_mainloop_get_api.argtypes = [ctypes.c_void_p]
        lp.pa_threaded_mainloop_get_api.restype = ctypes.c_void_p
        lp.pa_threaded_mainloop_start.argtypes = [ctypes.c_void_p]
        lp.pa_threaded_mainloop_stop.argtypes = [ctypes.c_void_p]
        lp.pa_threaded_mainloop_free.argtypes = [ctypes.c_void_p]
        lp.pa_threaded_mainloop_lock.argtypes = [ctypes.c_void_p]
        lp.pa_threaded_mainloop_unlock.argtypes = [ctypes.c_void_p]

        lp.pa_proplist_new.restype = ctypes.c_void_p
        lp.pa_proplist_sets.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
        lp.pa_proplist_free.argtypes = [ctypes.c_void_p]

        lp.pa_context_new_with_proplist.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_void_p]
        lp.pa_context_new_with_proplist.restype = ctypes.c_void_p
        lp.pa_context_connect.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p]
        lp.pa_context_disconnect.argtypes = [ctypes.c_void_p]
        lp.pa_context_unref.argtypes = [ctypes.c_void_p]
        lp.pa_context_get_state.argtypes = [ctypes.c_void_p]
        lp.pa_context_get_state.restype = ctypes.c_int
        lp.pa_context_set_state_callback.argtypes = [ctypes.c_void_p, _CTX_STATE_CB, ctypes.c_void_p]
        lp.pa_context_set_subscribe_callback.argtypes = [ctypes.c_void_p, _CTX_SUB_CB, ctypes.c_void_p]
        lp.pa_context_subscribe.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p]
        lp.pa_context_subscribe.restype = ctypes.c_void_p
        lp.pa_context_get_sink_info_by_name.argtypes = [ctypes.c_void_p, ctypes.c_char_p, _SINK_INFO_CB, ctypes.c_void_p]
        lp.pa_context_get_sink_info_by_name.restype = ctypes.c_void_p
        lp.pa_context_get_sink_info_by_index.argtypes = [ctypes.c_void_p, ctypes.c_uint32, _SINK_INFO_CB, ctypes.c_void_p]
        lp.pa_context_get_sink_info_by_index.restype = ctypes.c_void_p
        lp.pa_context_get_source_info_by_name.argtypes = [ctypes.c_void_p, ctypes.c_char_p, _SOURCE_INFO_CB, ctypes.c_void_p]
        lp.pa_context_get_source_info_by_name.restype = ctypes.c_void_p

        lp.pa_operation_unref.argtypes = [ctypes.c_void_p]

        lp.pa_cvolume_avg.argtypes = [ctypes.POINTER(_PaCVolume)]
        lp.pa_cvolume_avg.restype = ctypes.c_uint32
        lp.pa_sw_volume_to_linear.argtypes = [ctypes.c_uint32]
        lp.pa_sw_volume_to_linear.restype = ctypes.c_double

        lp.pa_stream_new_with_proplist.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.POINTER(_PaSampleSpec),
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        lp.pa_stream_new_with_proplist.restype = ctypes.c_void_p
        lp.pa_stream_set_state_callback.argtypes = [ctypes.c_void_p, _STREAM_NOTIFY_CB, ctypes.c_void_p]
        lp.pa_stream_set_moved_callback.argtypes = [ctypes.c_void_p, _STREAM_NOTIFY_CB, ctypes.c_void_p]
        lp.pa_stream_set_read_callback.argtypes = [ctypes.c_void_p, _STREAM_RW_CB, ctypes.c_void_p]
        lp.pa_stream_set_write_callback.argtypes = [ctypes.c_void_p, _STREAM_RW_CB, ctypes.c_void_p]
        lp.pa_stream_connect_record.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.POINTER(_PaBufferAttr),
            ctypes.c_int,
        ]
        lp.pa_stream_connect_playback.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.POINTER(_PaBufferAttr),
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        lp.pa_stream_disconnect.argtypes = [ctypes.c_void_p]
        lp.pa_stream_unref.argtypes = [ctypes.c_void_p]
        lp.pa_stream_get_state.argtypes = [ctypes.c_void_p]
        lp.pa_stream_get_state.restype = ctypes.c_int
        lp.pa_stream_get_device_name.argtypes = [ctypes.c_void_p]
        lp.pa_stream_get_device_name.restype = ctypes.c_char_p
        lp.pa_stream_peek.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_size_t),
        ]
        lp.pa_stream_drop.argtypes = [ctypes.c_void_p]
        lp.pa_stream_writable_size.argtypes = [ctypes.c_void_p]
        lp.pa_stream_writable_size.restype = ctypes.c_size_t
        lp.pa_stream_write.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.c_int64,
            ctypes.c_int,
        ]
        return lp
    except Exception as exc:
        logger.debug("libpulse.so.0 unavailable: %s", exc)
        return None


def _is_forbidden_target(name: str) -> bool:
    return not name or name.startswith(("OpenSonar_", "lordos_voice_"))


class _PlaybackChannelBridge:
    """Real-time stereo RenderDSPProcessor stream: OpenSonar_<Role>.monitor -> physical sink."""

    def __init__(
        self,
        bridge: PulseDSPBridge,
        role: str,
        source_monitor: str,
        target_sink: str,
        dsp_processor: Any,
        pre_fader_monitor: bool = True,
    ) -> None:
        self.bridge = bridge
        self.role = role
        self.source_monitor = source_monitor
        self.target_sink = target_sink
        self.dsp = dsp_processor
        self.pre_fader_monitor = bool(pre_fader_monitor)

        self.in_stream: int | None = None
        self.out_stream: int | None = None
        self.out_buf = bytearray(_BLOCK_BYTES)  # 21ms pre-cushion prevents DAC underruns
        self.silent_blocks = 0
        self.failed = False
        self.closed = False
        self.started_at = time.monotonic()
        self._callbacks: list[Any] = []
        self._meter_tick = 0

    def is_healthy(self) -> bool:
        return not self.failed and not self.closed

    def _safe_dev_name(self, st: int) -> str:
        try:
            raw = self.bridge._lp.pa_stream_get_device_name(st)
            return raw.decode("utf-8", "ignore") if raw else ""
        except Exception:
            return ""

    def start_locked(self) -> bool:
        lp = self.bridge._lp
        ctx = self.bridge._ctx
        if not lp or not ctx:
            return False

        ss = _PaSampleSpec(_PA_SAMPLE_FLOAT32LE, _SAMPLE_RATE, _CHANNELS)
        ba_rec = _PaBufferAttr(0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, _BLOCK_BYTES)
        ba_play = _PaBufferAttr(_BLOCK_BYTES * 6, _BLOCK_BYTES * 3, _BLOCK_BYTES, _BLOCK_BYTES, 0xFFFFFFFF)
        flags = _PA_STREAM_DONT_MOVE | _PA_STREAM_ADJUST_LATENCY

        def _on_out_state(st: int, _ud: Any) -> None:
            if self.closed:
                return
            state = int(lp.pa_stream_get_state(st))
            if state == _PA_STREAM_READY:
                dev = self._safe_dev_name(st)
                if _is_forbidden_target(dev) or dev != self.target_sink:
                    logger.warning(
                        "Anti-loop guard tripped on %s output stream (dev=%r, expected=%r)",
                        self.role,
                        dev,
                        self.target_sink,
                    )
                    self.failed = True
                    lp.pa_stream_disconnect(st)
                    self.bridge.notify_topology_event(f"{self.role}_out_antiloop")
            elif state in (_PA_STREAM_FAILED, _PA_STREAM_TERMINATED):
                self.failed = True
                self.bridge.notify_topology_event(f"{self.role}_out_ended")

        def _on_in_state(st: int, _ud: Any) -> None:
            if self.closed:
                return
            state = int(lp.pa_stream_get_state(st))
            if state == _PA_STREAM_READY:
                dev = self._safe_dev_name(st)
                if dev != self.source_monitor:
                    logger.warning(
                        "Unexpected source on %s input stream (dev=%r, expected=%r)",
                        self.role,
                        dev,
                        self.source_monitor,
                    )
                    self.failed = True
                    lp.pa_stream_disconnect(st)
                    self.bridge.notify_topology_event(f"{self.role}_in_moved")
            elif state in (_PA_STREAM_FAILED, _PA_STREAM_TERMINATED):
                self.failed = True
                self.bridge.notify_topology_event(f"{self.role}_in_ended")

        def _flush_out_locked() -> None:
            ost = self.out_stream
            if not ost or self.closed or self.failed:
                return
            if int(lp.pa_stream_get_state(ost)) != _PA_STREAM_READY:
                return
            ws = int(lp.pa_stream_writable_size(ost))
            take = min(len(self.out_buf), ws)
            take -= take % _FRAME_BYTES
            if take > 0:
                chunk = bytes(self.out_buf[:take])
                del self.out_buf[:take]
                lp.pa_stream_write(ost, chunk, take, None, 0, 0)

        def _on_read(st: int, _nbytes: int, _ud: Any) -> None:
            if self.closed or self.failed:
                return
            data = ctypes.c_void_p()
            sz = ctypes.c_size_t()
            while lp.pa_stream_peek(st, ctypes.byref(data), ctypes.byref(sz)) == 0:
                nbytes = int(sz.value)
                if nbytes == 0:
                    break
                if data.value and nbytes >= _FRAME_BYTES:
                    usable = nbytes - (nbytes % _FRAME_BYTES)
                    raw = ctypes.string_at(data.value, usable)
                    arr = np.frombuffer(raw, dtype=np.float32).reshape(-1, _CHANNELS)
                    peak = float(np.max(np.abs(arr))) if arr.size else 0.0
                    gain = self.bridge.get_effective_gain(self.role) if self.pre_fader_monitor else 1.0

                    if peak < 1e-6:
                        self.silent_blocks += 1
                    else:
                        self.silent_blocks = 0

                    if self.silent_blocks > 45:
                        if self.silent_blocks == 46:
                            self.dsp.reset_state()
                        proc_bytes = bytes(usable)
                        rms = 0.0
                    else:
                        proc = self.dsp.process(arr, gain_scale=gain)
                        proc_bytes = proc.tobytes()
                        rms = float(np.sqrt(np.mean(proc * proc))) if proc.size else 0.0

                    self.out_buf.extend(proc_bytes)
                    # Cap queued latency to ~85 ms (4096 frames)
                    max_q = _BLOCK_BYTES * 4
                    if len(self.out_buf) > max_q:
                        drop = len(self.out_buf) - (_BLOCK_BYTES * 2)
                        drop -= drop % _FRAME_BYTES
                        if drop > 0:
                            del self.out_buf[:drop]

                    self._meter_tick += 1
                    if self._meter_tick >= 2:
                        self._meter_tick = 0
                        self.bridge.report_meter(self.role, clamp(rms * 2.2, 0.0, 1.0))

                    _flush_out_locked()
                lp.pa_stream_drop(st)

        def _on_write(st: int, nbytes: int, _ud: Any) -> None:
            if self.closed or self.failed:
                return
            take = min(len(self.out_buf), int(nbytes))
            take -= take % _FRAME_BYTES
            if take > 0:
                chunk = bytes(self.out_buf[:take])
                del self.out_buf[:take]
                lp.pa_stream_write(st, chunk, take, None, 0, 0)

        cb_in_st = _STREAM_NOTIFY_CB(_on_in_state)
        cb_out_st = _STREAM_NOTIFY_CB(_on_out_state)
        cb_read = _STREAM_RW_CB(_on_read)
        cb_write = _STREAM_RW_CB(_on_write)
        self._callbacks.extend([cb_in_st, cb_out_st, cb_read, cb_write])

        pl_in = self.bridge._make_proplist(f"OpenSonar_DSP_In_{self.role}")
        in_st = lp.pa_stream_new_with_proplist(ctx, f"OpenSonar_DSP_In_{self.role}".encode("utf-8"), ctypes.byref(ss), None, pl_in)
        if pl_in:
            lp.pa_proplist_free(pl_in)
        if not in_st:
            return False

        pl_out = self.bridge._make_proplist(f"OpenSonar_DSP_Out_{self.role}")
        out_st = lp.pa_stream_new_with_proplist(ctx, f"OpenSonar_DSP_Out_{self.role}".encode("utf-8"), ctypes.byref(ss), None, pl_out)
        if pl_out:
            lp.pa_proplist_free(pl_out)
        if not out_st:
            lp.pa_stream_unref(in_st)
            return False

        self.in_stream = int(in_st)
        self.out_stream = int(out_st)

        lp.pa_stream_set_state_callback(in_st, cb_in_st, None)
        lp.pa_stream_set_moved_callback(in_st, cb_in_st, None)
        lp.pa_stream_set_read_callback(in_st, cb_read, None)

        lp.pa_stream_set_state_callback(out_st, cb_out_st, None)
        lp.pa_stream_set_moved_callback(out_st, cb_out_st, None)
        lp.pa_stream_set_write_callback(out_st, cb_write, None)

        rc1 = lp.pa_stream_connect_record(in_st, self.source_monitor.encode("utf-8"), ctypes.byref(ba_rec), flags)
        rc2 = lp.pa_stream_connect_playback(out_st, self.target_sink.encode("utf-8"), ctypes.byref(ba_play), flags, None, None)
        if rc1 != 0 or rc2 != 0:
            self.stop_locked()
            return False
        return True

    def stop_locked(self) -> None:
        self.closed = True
        lp = self.bridge._lp
        if lp:
            for st in (self.in_stream, self.out_stream):
                if st:
                    try:
                        lp.pa_stream_set_state_callback(st, _NULL_NOTIFY_CB, None)
                        lp.pa_stream_set_moved_callback(st, _NULL_NOTIFY_CB, None)
                        lp.pa_stream_set_read_callback(st, _NULL_RW_CB, None)
                        lp.pa_stream_set_write_callback(st, _NULL_RW_CB, None)
                        lp.pa_stream_disconnect(st)
                        lp.pa_stream_unref(st)
                    except Exception:
                        pass
        self.in_stream = None
        self.out_stream = None
        self.out_buf.clear()


class _CaptureChannelBridge:
    """Real-time CaptureDSPProcessor stream: physical mic -> OpenSonar_Mic (via pw-cat + pw-link)."""

    def __init__(
        self,
        bridge: PulseDSPBridge,
        target_source: str,
        dsp_processor: Any,
    ) -> None:
        self.bridge = bridge
        self.target_source = target_source
        self.dsp = dsp_processor

        self.in_stream: int | None = None
        self._in_buf = np.zeros((0, _CHANNELS), dtype=np.float32)
        self._out_q: queue.Queue[bytes | None] = queue.Queue(maxsize=12)
        self._pw_proc: subprocess.Popen[bytes] | None = None
        self._writer_thread: threading.Thread | None = None
        self.failed = False
        self.closed = False
        self.started_at = time.monotonic()
        self._callbacks: list[Any] = []
        self._node_name = "OpenSonar_DSP_Out_chatCapture"
        self._meter_tick = 0

    def is_healthy(self) -> bool:
        if self.failed or self.closed:
            return False
        if self._pw_proc is not None and self._pw_proc.poll() is not None:
            self.failed = True
            return False
        return True

    def _writer_loop(self) -> None:
        proc = self._pw_proc
        if not proc or not proc.stdin:
            return
        while not self.closed:
            try:
                blk = self._out_q.get(timeout=0.1)
            except queue.Empty:
                if proc.poll() is not None and not self.closed:
                    self.failed = True
                    self.bridge.notify_topology_event("capture_pw_cat_exited")
                    break
                continue
            if blk is None:
                break
            try:
                proc.stdin.write(blk)
                proc.stdin.flush()
            except Exception:
                self.failed = True
                self.bridge.notify_topology_event("capture_pw_cat_broken")
                break

    def _link_to_virtual_mic(self) -> bool:
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not self.closed:
            try:
                r1 = subprocess.run(
                    ["pw-link", f"{self._node_name}:output_FL", f"{_VIRTUAL_MIC_SOURCE}:input_FL"],
                    capture_output=True,
                    text=True,
                    timeout=1.5,
                    check=False,
                )
                r2 = subprocess.run(
                    ["pw-link", f"{self._node_name}:output_FR", f"{_VIRTUAL_MIC_SOURCE}:input_FR"],
                    capture_output=True,
                    text=True,
                    timeout=1.5,
                    check=False,
                )
                if r1.returncode == 0 or r2.returncode == 0:
                    return True
            except (subprocess.SubprocessError, OSError) as exc:
                logger.debug("pw-link capture retry error: %s", exc)
            time.sleep(0.05)
        if not self.closed:
            logger.warning("Could not pw-link %s -> %s", self._node_name, _VIRTUAL_MIC_SOURCE)
            self.failed = True
            self.bridge.notify_topology_event("capture_link_failed")
        return False

    def start(self) -> bool:
        if not shutil.which("pw-cat") or not shutil.which("pw-link"):
            return False
        if _is_forbidden_target(self.target_source) or self.target_source.endswith(".monitor"):
            return False

        lp = self.bridge._lp
        ml = self.bridge._ml
        ctx = self.bridge._ctx
        if not lp or not ml or not ctx:
            return False

        ss = _PaSampleSpec(_PA_SAMPLE_FLOAT32LE, _SAMPLE_RATE, _CHANNELS)
        ba_rec = _PaBufferAttr(0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, _CAP_BLOCK_BYTES)
        flags = _PA_STREAM_DONT_MOVE | _PA_STREAM_ADJUST_LATENCY

        def _on_in_state(st: int, _ud: Any) -> None:
            if self.closed:
                return
            state = int(lp.pa_stream_get_state(st))
            if state == _PA_STREAM_READY:
                try:
                    raw = lp.pa_stream_get_device_name(st)
                    dev = raw.decode("utf-8", "ignore") if raw else ""
                except Exception:
                    dev = ""
                if dev != self.target_source or _is_forbidden_target(dev):
                    self.failed = True
                    lp.pa_stream_disconnect(st)
                    self.bridge.notify_topology_event("capture_in_moved")
            elif state in (_PA_STREAM_FAILED, _PA_STREAM_TERMINATED):
                self.failed = True
                self.bridge.notify_topology_event("capture_in_ended")

        def _on_read(st: int, _nbytes: int, _ud: Any) -> None:
            if self.closed or self.failed:
                return
            data = ctypes.c_void_p()
            sz = ctypes.c_size_t()
            while lp.pa_stream_peek(st, ctypes.byref(data), ctypes.byref(sz)) == 0:
                nbytes = int(sz.value)
                if nbytes == 0:
                    break
                if data.value and nbytes >= _FRAME_BYTES:
                    usable = nbytes - (nbytes % _FRAME_BYTES)
                    raw = ctypes.string_at(data.value, usable)
                    arr = np.frombuffer(raw, dtype=np.float32).reshape(-1, _CHANNELS)
                    self._in_buf = np.vstack([self._in_buf, arr]) if self._in_buf.shape[0] else arr.copy()
                    while self._in_buf.shape[0] >= _CAP_BLOCK_FRAMES:
                        blk = self._in_buf[:_CAP_BLOCK_FRAMES]
                        self._in_buf = self._in_buf[_CAP_BLOCK_FRAMES:]
                        raw_rms = float(np.sqrt(np.mean(blk * blk)))
                        proc_mono = self.dsp.process(blk, gain_scale=1.0)
                        proc_rms = float(np.sqrt(np.mean(proc_mono * proc_mono)))
                        stereo = np.column_stack([proc_mono, proc_mono]).astype(np.float32)
                        try:
                            self._out_q.put_nowait(stereo.tobytes())
                        except queue.Full:
                            try:
                                self._out_q.get_nowait()
                                self._out_q.put_nowait(stereo.tobytes())
                            except Exception:
                                pass
                        self._meter_tick += 1
                        if self._meter_tick >= 3:
                            self._meter_tick = 0
                            self.bridge.report_meter(VirtualAudioDevice.CHAT_CAPTURE.value, clamp(raw_rms * 3.0, 0.0, 1.0))
                            self.bridge.report_meter("micProcessed", clamp(proc_rms * 3.0, 0.0, 1.0))
                lp.pa_stream_drop(st)

        cb_in_st = _STREAM_NOTIFY_CB(_on_in_state)
        cb_read = _STREAM_RW_CB(_on_read)
        self._callbacks.extend([cb_in_st, cb_read])

        # Connect capture input first so live mic frames are flowing before pw-cat registers outputs
        lp.pa_threaded_mainloop_lock(ml)
        try:
            pl_in = self.bridge._make_proplist("OpenSonar_DSP_In_chatCapture")
            in_st = lp.pa_stream_new_with_proplist(
                ctx, b"OpenSonar_DSP_In_chatCapture", ctypes.byref(ss), None, pl_in
            )
            if pl_in:
                lp.pa_proplist_free(pl_in)
            if not in_st:
                return False
            self.in_stream = int(in_st)
            lp.pa_stream_set_state_callback(in_st, cb_in_st, None)
            lp.pa_stream_set_moved_callback(in_st, cb_in_st, None)
            lp.pa_stream_set_read_callback(in_st, cb_read, None)
            rc = lp.pa_stream_connect_record(in_st, self.target_source.encode("utf-8"), ctypes.byref(ba_rec), flags)
            if rc != 0:
                lp.pa_stream_disconnect(in_st)
                lp.pa_stream_unref(in_st)
                self.in_stream = None
                return False
        finally:
            lp.pa_threaded_mainloop_unlock(ml)

        for _ in range(4):
            try:
                self._out_q.put_nowait(bytes(_CAP_BLOCK_BYTES))
            except queue.Full:
                break

        try:
            self._pw_proc = subprocess.Popen(
                [
                    "pw-cat",
                    "-p",
                    "--raw",
                    f"--rate={_SAMPLE_RATE}",
                    f"--channels={_CHANNELS}",
                    "--format=f32",
                    "--latency=40ms",
                    f"--properties=node.name={self._node_name} node.autoconnect=false node.virtual=true media.role=filter",
                    "-",
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception as exc:
            logger.warning("pw-cat launch for mic DSP failed: %s", exc)
            self.stop()
            return False

        self._writer_thread = threading.Thread(target=self._writer_loop, daemon=True)
        self._writer_thread.start()
        if not self._link_to_virtual_mic():
            self.stop()
            return False
        return True

    def stop(self) -> None:
        self.closed = True
        lp = self.bridge._lp
        ml = self.bridge._ml
        if lp and ml and self.in_stream:
            lp.pa_threaded_mainloop_lock(ml)
            try:
                lp.pa_stream_set_state_callback(self.in_stream, _NULL_NOTIFY_CB, None)
                lp.pa_stream_set_moved_callback(self.in_stream, _NULL_NOTIFY_CB, None)
                lp.pa_stream_set_read_callback(self.in_stream, _NULL_RW_CB, None)
                lp.pa_stream_disconnect(self.in_stream)
                lp.pa_stream_unref(self.in_stream)
            except Exception:
                pass
            finally:
                lp.pa_threaded_mainloop_unlock(ml)
        self.in_stream = None
        try:
            self._out_q.put_nowait(None)
        except Exception:
            pass
        proc = self._pw_proc
        self._pw_proc = None
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception:
                pass
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except Exception:
                    pass
        wt = self._writer_thread
        self._writer_thread = None
        if wt is not None and wt.is_alive() and wt is not threading.current_thread():
            wt.join(timeout=0.5)


class PulseDSPBridge:
    """Manages real-time PipeWire/PulseAudio DSP pipes for all OpenSonar virtual channels."""

    def __init__(
        self,
        render_dsps: dict[str, Any],
        capture_dsp: Any,
        on_meter: Callable[[str, float], None] | None = None,
        on_topology_event: Callable[[str], None] | None = None,
    ) -> None:
        self.render_dsps = render_dsps
        self.capture_dsp = capture_dsp
        self.on_meter = on_meter
        self.on_topology_event = on_topology_event

        self._lp: ctypes.CDLL | None = None
        self._ml: int | None = None
        self._ctx: int | None = None
        self._started = False
        self._lock = threading.RLock()

        self._playback_pipes: dict[str, _PlaybackChannelBridge] = {}
        self._capture_pipe: _CaptureChannelBridge | None = None
        self._channel_gains: dict[str, float] = {r.value: 1.0 for r in PLAYBACK_ROLES}
        self._pre_fader_roles: set[str] = set()
        self._callbacks: list[Any] = []
        self._sink_idx_to_role: dict[int, str] = {}
        self._mic_source_idx: int | None = None
        self._cb_sink_info: Any = None
        self._cb_src_info: Any = None

    def notify_topology_event(self, reason: str = "") -> None:
        if self.on_topology_event:
            try:
                self.on_topology_event(reason)
            except Exception:
                pass

    def is_supported(self) -> bool:
        return _load_libpulse() is not None

    def _make_proplist(self, node_name: str) -> int | None:
        if not self._lp:
            return None
        pl = self._lp.pa_proplist_new()
        if pl:
            self._lp.pa_proplist_sets(pl, b"application.name", b"OpenSonar DSP")
            self._lp.pa_proplist_sets(pl, b"application.id", b"open-sonar-dsp")
            self._lp.pa_proplist_sets(pl, b"node.name", node_name.encode("utf-8"))
            self._lp.pa_proplist_sets(pl, b"node.virtual", b"true")
            self._lp.pa_proplist_sets(pl, b"media.role", b"filter")
        return int(pl) if pl else None

    def report_meter(self, key: str, value: float) -> None:
        if self.on_meter:
            try:
                self.on_meter(key, value)
            except Exception:
                pass

    def get_effective_gain(self, role: str) -> float:
        return self._channel_gains.get(role, 1.0)

    def set_channel_gain(self, role: str, linear_gain: float) -> None:
        self._channel_gains[role] = clamp(linear_gain, 0.0, 1.5)

    def active_playback_roles(self) -> set[str]:
        with self._lock:
            return {r for r, p in self._playback_pipes.items() if p.is_healthy()}

    def is_capture_active(self) -> bool:
        with self._lock:
            return bool(self._capture_pipe and self._capture_pipe.is_healthy())

    def has_channel_pipe(self, role: str) -> bool:
        with self._lock:
            if role == VirtualAudioDevice.CHAT_CAPTURE.value:
                return self._capture_pipe is not None
            return role in self._playback_pipes

    def channel_uptime(self, role: str) -> float:
        with self._lock:
            if role == VirtualAudioDevice.CHAT_CAPTURE.value:
                pipe = self._capture_pipe
            else:
                pipe = self._playback_pipes.get(role)
            if not pipe or pipe.closed:
                return 0.0
            return max(0.0, time.monotonic() - pipe.started_at)

    def get_active_targets(self) -> dict[str, str]:
        with self._lock:
            out = {r: p.target_sink for r, p in self._playback_pipes.items() if p.is_healthy()}
            if self._capture_pipe and self._capture_pipe.is_healthy():
                out[VirtualAudioDevice.CHAT_CAPTURE.value] = self._capture_pipe.target_source
            return out

    def _ensure_started(self) -> bool:
        with self._lock:
            if self._started:
                if self._is_ctx_ready():
                    return True
                self.stop()
            lp = _load_libpulse()
            if not lp:
                return False
            ml = lp.pa_threaded_mainloop_new()
            if not ml:
                return False
            api = lp.pa_threaded_mainloop_get_api(ml)
            pl = lp.pa_proplist_new()
            if pl:
                lp.pa_proplist_sets(pl, b"application.name", b"OpenSonar DSP")
                lp.pa_proplist_sets(pl, b"application.id", b"open-sonar-dsp")
                ctx = lp.pa_context_new_with_proplist(api, b"OpenSonar DSP", pl)
                lp.pa_proplist_free(pl)
            else:
                ctx = lp.pa_context_new_with_proplist(api, b"OpenSonar DSP", None)
            if not ctx:
                lp.pa_threaded_mainloop_free(ml)
                return False

            def _on_ctx_state(c_ptr: int, _ud: Any) -> None:
                try:
                    st_val = int(lp.pa_context_get_state(c_ptr))
                except Exception:
                    st_val = _PA_CONTEXT_FAILED
                if st_val in (_PA_CONTEXT_FAILED, _PA_CONTEXT_TERMINATED):
                    self.notify_topology_event("context_lost")

            cb_ctx = _CTX_STATE_CB(_on_ctx_state)
            self._callbacks.append(cb_ctx)
            lp.pa_context_set_state_callback(ctx, cb_ctx, None)
            lp.pa_context_connect(ctx, None, 0, None)
            if lp.pa_threaded_mainloop_start(ml) != 0:
                lp.pa_context_set_state_callback(ctx, _NULL_CTX_STATE_CB, None)
                lp.pa_context_unref(ctx)
                lp.pa_threaded_mainloop_free(ml)
                return False

            self._lp = lp
            self._ml = int(ml)
            self._ctx = int(ctx)

            deadline = time.monotonic() + 2.5
            while time.monotonic() < deadline:
                st = int(lp.pa_context_get_state(ctx))
                if st == _PA_CONTEXT_READY:
                    self._started = True
                    self._install_sink_volume_watch()
                    return True
                if st in (_PA_CONTEXT_FAILED, _PA_CONTEXT_TERMINATED):
                    break
                time.sleep(0.02)

            self.stop()
            return False

    def _is_ctx_ready(self) -> bool:
        if not self._lp or not self._ctx:
            return False
        try:
            return int(self._lp.pa_context_get_state(self._ctx)) == _PA_CONTEXT_READY
        except Exception:
            return False

    def _install_sink_volume_watch(self) -> None:
        if not self._lp or not self._ml or not self._ctx:
            return
        lp = self._lp

        def _on_sink_info(_ctx, info_ptr, eol, _ud) -> None:
            if eol != 0 or not info_ptr:
                return
            info = info_ptr.contents
            name = info.name.decode("utf-8", "ignore") if info.name else ""
            role = _SINK_TO_ROLE.get(name)
            if not role:
                return
            self._sink_idx_to_role[int(info.index)] = role
            if info.mute:
                self._channel_gains[role] = 0.0
            else:
                avg = int(lp.pa_cvolume_avg(ctypes.byref(info.volume)))
                self._channel_gains[role] = clamp(float(lp.pa_sw_volume_to_linear(avg)), 0.0, 1.5)

        def _on_source_info(_ctx, info_ptr, eol, _ud) -> None:
            if eol != 0 or not info_ptr:
                return
            info = info_ptr.contents
            name = info.name.decode("utf-8", "ignore") if info.name else ""
            if name == _VIRTUAL_MIC_SOURCE:
                self._mic_source_idx = int(info.index)

        def _on_sub(_ctx, ev_type: int, idx: int, _ud) -> None:
            fac = ev_type & _PA_SUBSCRIPTION_EVENT_FACILITY_MASK
            op_t = ev_type & _PA_SUBSCRIPTION_EVENT_TYPE_MASK
            if fac == _PA_SUBSCRIPTION_EVENT_SINK:
                is_virt_sink = int(idx) in self._sink_idx_to_role
                if is_virt_sink and op_t != _PA_SUBSCRIPTION_EVENT_REMOVE:
                    op = lp.pa_context_get_sink_info_by_index(self._ctx, int(idx), cb_info, None)
                    if op:
                        lp.pa_operation_unref(op)
                if is_virt_sink and op_t == _PA_SUBSCRIPTION_EVENT_CHANGE:
                    return
                self.notify_topology_event("sink_event")
            elif fac == _PA_SUBSCRIPTION_EVENT_SOURCE:
                if self._mic_source_idx is not None and int(idx) == self._mic_source_idx and op_t == _PA_SUBSCRIPTION_EVENT_CHANGE:
                    return
                self.notify_topology_event("source_event")
            elif fac in (_PA_SUBSCRIPTION_EVENT_SERVER, _PA_SUBSCRIPTION_EVENT_CARD):
                self.notify_topology_event("server_or_card_event")

        cb_info = _SINK_INFO_CB(_on_sink_info)
        cb_src_info = _SOURCE_INFO_CB(_on_source_info)
        cb_sub = _CTX_SUB_CB(_on_sub)
        self._cb_sink_info = cb_info
        self._cb_src_info = cb_src_info
        self._callbacks.extend([cb_info, cb_src_info, cb_sub])

        sub_mask = (
            _PA_SUBSCRIPTION_MASK_SINK
            | _PA_SUBSCRIPTION_MASK_SOURCE
            | _PA_SUBSCRIPTION_MASK_SERVER
            | _PA_SUBSCRIPTION_MASK_CARD
        )
        lp.pa_threaded_mainloop_lock(self._ml)
        try:
            lp.pa_context_set_subscribe_callback(self._ctx, cb_sub, None)
            op_sub = lp.pa_context_subscribe(self._ctx, sub_mask, None, None)
            if op_sub:
                lp.pa_operation_unref(op_sub)
            self._query_virtual_watch_locked()
        finally:
            lp.pa_threaded_mainloop_unlock(self._ml)

    def _query_virtual_watch_locked(self) -> None:
        if not self._lp or not self._ctx:
            return
        if self._cb_sink_info:
            for sname in _ROLE_SINK_NAMES.values():
                op = self._lp.pa_context_get_sink_info_by_name(
                    self._ctx, sname.encode("utf-8"), self._cb_sink_info, None
                )
                if op:
                    self._lp.pa_operation_unref(op)
        if self._cb_src_info:
            op_mic = self._lp.pa_context_get_source_info_by_name(
                self._ctx, _VIRTUAL_MIC_SOURCE.encode("utf-8"), self._cb_src_info, None
            )
            if op_mic:
                self._lp.pa_operation_unref(op_mic)

    def refresh_sink_watches(self) -> None:
        """Re-resolve virtual sink/mic indices after PipeWire virtual devices are recreated."""
        with self._lock:
            if not self._started or not self._lp or not self._ml or not self._is_ctx_ready():
                return
            self._sink_idx_to_role.clear()
            self._mic_source_idx = None
            self._lp.pa_threaded_mainloop_lock(self._ml)
            try:
                self._query_virtual_watch_locked()
            finally:
                self._lp.pa_threaded_mainloop_unlock(self._ml)

    def start_channels(
        self,
        channel_targets: dict[str, str],
        live_sink_names: set[str],
        live_source_names: set[str],
        pre_fader_roles: set[str],
    ) -> dict[str, bool]:
        """Start real-time DSP streams for playback channels and microphone."""
        results: dict[str, bool] = {}
        if not self._ensure_started():
            return results

        with self._lock:
            self._pre_fader_roles = set(pre_fader_roles)
            for role in PLAYBACK_ROLES:
                rk = role.value
                sname = _ROLE_SINK_NAMES[rk]
                tgt = str(channel_targets.get(rk) or "")
                if (
                    not tgt
                    or _is_forbidden_target(tgt)
                    or sname not in live_sink_names
                    or tgt not in live_sink_names
                ):
                    results[rk] = False
                    continue
                results[rk] = self._start_playback_role(rk, f"{sname}.monitor", tgt)

            mic_tgt = str(channel_targets.get(VirtualAudioDevice.CHAT_CAPTURE.value) or "")
            if (
                mic_tgt
                and not _is_forbidden_target(mic_tgt)
                and _VIRTUAL_MIC_SOURCE in live_source_names
                and mic_tgt in live_source_names
            ):
                results[VirtualAudioDevice.CHAT_CAPTURE.value] = self._start_capture_role(mic_tgt)
            else:
                results[VirtualAudioDevice.CHAT_CAPTURE.value] = False

        # Brief settle check so any immediate anti-loop / device error surfaces immediately
        time.sleep(0.08)
        with self._lock:
            for rk, pipe in list(self._playback_pipes.items()):
                if pipe.failed:
                    self._stop_playback_role(rk)
                    results[rk] = False
            if self._capture_pipe and self._capture_pipe.failed:
                self._capture_pipe.stop()
                self._capture_pipe = None
                results[VirtualAudioDevice.CHAT_CAPTURE.value] = False
        return results

    def _start_playback_role(
        self, role: str, source_monitor: str, target_sink: str, force_restart: bool = False
    ) -> bool:
        if not self._lp or not self._ml or not self._ctx:
            return False
        cur = self._playback_pipes.get(role)
        if cur and not force_restart and cur.is_healthy() and cur.target_sink == target_sink:
            cur.pre_fader_monitor = role in self._pre_fader_roles
            return True
        if cur:
            self._stop_playback_role(role)

        pipe = _PlaybackChannelBridge(
            self,
            role=role,
            source_monitor=source_monitor,
            target_sink=target_sink,
            dsp_processor=self.render_dsps[role],
            pre_fader_monitor=(role in self._pre_fader_roles),
        )
        self._lp.pa_threaded_mainloop_lock(self._ml)
        try:
            ok = pipe.start_locked()
        finally:
            self._lp.pa_threaded_mainloop_unlock(self._ml)
        if ok:
            self._playback_pipes[role] = pipe
        return ok

    def _stop_playback_role(self, role: str) -> None:
        pipe = self._playback_pipes.pop(role, None)
        if pipe and self._lp and self._ml:
            self._lp.pa_threaded_mainloop_lock(self._ml)
            try:
                pipe.stop_locked()
            finally:
                self._lp.pa_threaded_mainloop_unlock(self._ml)

    def _start_capture_role(self, target_source: str, force_restart: bool = False) -> bool:
        if self._capture_pipe and not force_restart and self._capture_pipe.is_healthy():
            if self._capture_pipe.target_source == target_source:
                return True
        if self._capture_pipe:
            self._capture_pipe.stop()
            self._capture_pipe = None

        cpipe = _CaptureChannelBridge(self, target_source=target_source, dsp_processor=self.capture_dsp)
        if cpipe.start():
            self._capture_pipe = cpipe
            return True
        return False

    def stop_channel(self, role: str) -> None:
        with self._lock:
            if role == VirtualAudioDevice.CHAT_CAPTURE.value:
                if self._capture_pipe:
                    self._capture_pipe.stop()
                    self._capture_pipe = None
            elif role in self._playback_pipes:
                self._stop_playback_role(role)

    def set_channel_target(
        self,
        role: str,
        target_device_id: str,
        live_names: set[str] | None = None,
        pre_fader: bool | None = None,
        force_restart: bool = False,
    ) -> bool:
        if not target_device_id or _is_forbidden_target(target_device_id):
            return False
        if live_names is not None and target_device_id not in live_names:
            return False
        if not self._ensure_started():
            return False

        with self._lock:
            if role == VirtualAudioDevice.CHAT_CAPTURE.value:
                return self._start_capture_role(target_device_id, force_restart=force_restart)
            sname = _ROLE_SINK_NAMES.get(role)
            if not sname:
                return False
            if pre_fader is True:
                self._pre_fader_roles.add(role)
            elif pre_fader is False:
                self._pre_fader_roles.discard(role)
            ok = self._start_playback_role(role, f"{sname}.monitor", target_device_id, force_restart=force_restart)
            return ok

    def stop(self) -> None:
        with self._lock:
            self._started = False
            self._sink_idx_to_role.clear()
            self._mic_source_idx = None
            self._cb_sink_info = None
            self._cb_src_info = None
            pipes = list(self._playback_pipes.values())
            self._playback_pipes.clear()
            cap = self._capture_pipe
            self._capture_pipe = None

            lp = self._lp
            ml = self._ml
            ctx = self._ctx
            self._lp = None
            self._ml = None
            self._ctx = None

        if cap:
            cap.stop()
        if lp and ml:
            try:
                lp.pa_threaded_mainloop_lock(ml)
                for p in pipes:
                    p.stop_locked()
                if ctx:
                    lp.pa_context_set_state_callback(ctx, _NULL_CTX_STATE_CB, None)
                    lp.pa_context_disconnect(ctx)
                    lp.pa_context_unref(ctx)
                lp.pa_threaded_mainloop_unlock(ml)
                lp.pa_threaded_mainloop_stop(ml)
                lp.pa_threaded_mainloop_free(ml)
            except Exception:
                pass
        self._callbacks.clear()


class PulseStreamHelper:
    """Lightweight libpulse async stream helper for sample audition & mic A/B test when sounddevice is missing."""

    def __init__(self) -> None:
        self._lp: ctypes.CDLL | None = None
        self._ml: int | None = None
        self._ctx: int | None = None
        self._streams: dict[str, tuple[int, list[Any]]] = {}
        self._lock = threading.RLock()

    def _ensure_ctx(self) -> bool:
        with self._lock:
            if self._lp and self._ctx and int(self._lp.pa_context_get_state(self._ctx)) == _PA_CONTEXT_READY:
                return True
            self.shutdown()
            lp = _load_libpulse()
            if not lp:
                return False
            ml = lp.pa_threaded_mainloop_new()
            if not ml:
                return False
            api = lp.pa_threaded_mainloop_get_api(ml)
            pl = lp.pa_proplist_new()
            if pl:
                lp.pa_proplist_sets(pl, b"application.name", b"OpenSonar Preview")
                lp.pa_proplist_sets(pl, b"node.virtual", b"true")
                ctx = lp.pa_context_new_with_proplist(api, b"OpenSonar Preview", pl)
                lp.pa_proplist_free(pl)
            else:
                ctx = lp.pa_context_new_with_proplist(api, b"OpenSonar Preview", None)
            if not ctx:
                lp.pa_threaded_mainloop_free(ml)
                return False
            lp.pa_context_connect(ctx, None, 0, None)
            if lp.pa_threaded_mainloop_start(ml) != 0:
                lp.pa_context_unref(ctx)
                lp.pa_threaded_mainloop_free(ml)
                return False
            self._lp = lp
            self._ml = int(ml)
            self._ctx = int(ctx)
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                st = int(lp.pa_context_get_state(ctx))
                if st == _PA_CONTEXT_READY:
                    return True
                if st in (_PA_CONTEXT_FAILED, _PA_CONTEXT_TERMINATED):
                    break
                time.sleep(0.02)
            self.shutdown()
            return False

    def open_output(
        self,
        key: str,
        device_name: str | None,
        channels: int,
        sample_rate: int,
        fill_cb: Callable[[int], np.ndarray],
    ) -> bool:
        if not self._ensure_ctx() or not self._lp or not self._ml or not self._ctx:
            return False
        self.close_stream(key)
        lp = self._lp
        ss = _PaSampleSpec(_PA_SAMPLE_FLOAT32LE, int(sample_rate), int(channels))
        frame_bytes = int(channels) * 4
        tlen = _BLOCK_FRAMES * frame_bytes * 2
        ba = _PaBufferAttr(tlen * 3, tlen, _BLOCK_FRAMES * frame_bytes, _BLOCK_FRAMES * frame_bytes, 0xFFFFFFFF)

        def _on_write(st: int, nbytes: int, _ud: Any) -> None:
            frames = max(64, int(nbytes) // frame_bytes)
            try:
                arr = fill_cb(frames)
                raw = np.ascontiguousarray(arr, dtype=np.float32).tobytes()
                lp.pa_stream_write(st, raw, len(raw), None, 0, 0)
            except Exception:
                pass

        cb = _STREAM_RW_CB(_on_write)
        lp.pa_threaded_mainloop_lock(self._ml)
        try:
            pl = lp.pa_proplist_new()
            if pl:
                lp.pa_proplist_sets(pl, b"node.name", f"OpenSonar_Preview_{key}".encode("utf-8"))
                lp.pa_proplist_sets(pl, b"node.virtual", b"true")
            st = lp.pa_stream_new_with_proplist(self._ctx, key.encode("utf-8"), ctypes.byref(ss), None, pl)
            if pl:
                lp.pa_proplist_free(pl)
            if not st:
                return False
            lp.pa_stream_set_write_callback(st, cb, None)
            dev_b = device_name.encode("utf-8") if device_name else None
            rc = lp.pa_stream_connect_playback(st, dev_b, ctypes.byref(ba), _PA_STREAM_ADJUST_LATENCY, None, None)
            if rc != 0:
                lp.pa_stream_unref(st)
                return False
            self._streams[key] = (int(st), [cb])
            return True
        finally:
            lp.pa_threaded_mainloop_unlock(self._ml)

    def open_input(
        self,
        key: str,
        device_name: str | None,
        channels: int,
        sample_rate: int,
        read_cb: Callable[[np.ndarray], None],
    ) -> bool:
        if not self._ensure_ctx() or not self._lp or not self._ml or not self._ctx:
            return False
        self.close_stream(key)
        lp = self._lp
        ss = _PaSampleSpec(_PA_SAMPLE_FLOAT32LE, int(sample_rate), int(channels))
        frame_bytes = int(channels) * 4
        ba = _PaBufferAttr(0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, _BLOCK_FRAMES * frame_bytes)

        def _on_read(st: int, _nbytes: int, _ud: Any) -> None:
            data = ctypes.c_void_p()
            sz = ctypes.c_size_t()
            while lp.pa_stream_peek(st, ctypes.byref(data), ctypes.byref(sz)) == 0:
                nb = int(sz.value)
                if nb == 0:
                    break
                if data.value and nb >= frame_bytes:
                    usable = nb - (nb % frame_bytes)
                    raw = ctypes.string_at(data.value, usable)
                    arr = np.frombuffer(raw, dtype=np.float32).reshape(-1, int(channels))
                    try:
                        read_cb(arr)
                    except Exception:
                        pass
                lp.pa_stream_drop(st)

        cb = _STREAM_RW_CB(_on_read)
        lp.pa_threaded_mainloop_lock(self._ml)
        try:
            pl = lp.pa_proplist_new()
            if pl:
                lp.pa_proplist_sets(pl, b"node.name", f"OpenSonar_Preview_{key}".encode("utf-8"))
                lp.pa_proplist_sets(pl, b"node.virtual", b"true")
            st = lp.pa_stream_new_with_proplist(self._ctx, key.encode("utf-8"), ctypes.byref(ss), None, pl)
            if pl:
                lp.pa_proplist_free(pl)
            if not st:
                return False
            lp.pa_stream_set_read_callback(st, cb, None)
            dev_b = device_name.encode("utf-8") if device_name else None
            rc = lp.pa_stream_connect_record(st, dev_b, ctypes.byref(ba), _PA_STREAM_ADJUST_LATENCY)
            if rc != 0:
                lp.pa_stream_unref(st)
                return False
            self._streams[key] = (int(st), [cb])
            return True
        finally:
            lp.pa_threaded_mainloop_unlock(self._ml)

    def close_stream(self, key: str) -> None:
        with self._lock:
            item = self._streams.pop(key, None)
            lp, ml = self._lp, self._ml
        if item and lp and ml:
            st, _cbs = item
            lp.pa_threaded_mainloop_lock(ml)
            try:
                lp.pa_stream_set_read_callback(st, _NULL_RW_CB, None)
                lp.pa_stream_set_write_callback(st, _NULL_RW_CB, None)
                lp.pa_stream_disconnect(st)
                lp.pa_stream_unref(st)
            except Exception:
                pass
            finally:
                lp.pa_threaded_mainloop_unlock(ml)

    def shutdown(self) -> None:
        with self._lock:
            items = list(self._streams.values())
            self._streams.clear()
            lp, ml, ctx = self._lp, self._ml, self._ctx
            self._lp = None
            self._ml = None
            self._ctx = None
        if lp and ml:
            try:
                lp.pa_threaded_mainloop_lock(ml)
                for st, _cbs in items:
                    try:
                        lp.pa_stream_set_read_callback(st, _NULL_RW_CB, None)
                        lp.pa_stream_set_write_callback(st, _NULL_RW_CB, None)
                        lp.pa_stream_disconnect(st)
                        lp.pa_stream_unref(st)
                    except Exception:
                        pass
                if ctx:
                    lp.pa_context_disconnect(ctx)
                    lp.pa_context_unref(ctx)
                lp.pa_threaded_mainloop_unlock(ml)
                lp.pa_threaded_mainloop_stop(ml)
                lp.pa_threaded_mainloop_free(ml)
            except Exception:
                pass
