"""Real-time low-overhead PulseAudio/PipeWire peak meter engine via libpulse PA_STREAM_PEAK_DETECT."""

from __future__ import annotations

import ctypes
import math
import struct
import threading
import time
from typing import Any

from .backend_linux import VIRTUAL_MIC_SOURCE, VIRTUAL_SINK_NAMES

_PA_SAMPLE_FLOAT32LE = 5
_PA_STREAM_READY = 2
_PA_CONTEXT_READY = 4
_PA_STREAM_DONT_MOVE = 0x0200
_PA_STREAM_PEAK_DETECT = 0x0800
_PA_STREAM_ADJUST_LATENCY = 0x2000


class _PaSampleSpec(ctypes.Structure):
    _fields_ = [
        ("format", ctypes.c_int),
        ("rate", ctypes.c_uint32),
        ("channels", ctypes.c_uint8),
    ]


class _PaBufferAttr(ctypes.Structure):
    _fields_ = [
        ("maxlength", ctypes.c_uint32),
        ("tlength", ctypes.c_uint32),
        ("prebuf", ctypes.c_uint32),
        ("minreq", ctypes.c_uint32),
        ("fragsize", ctypes.c_uint32),
    ]


_READ_CB_TYPE = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p)


def _scale_peak(raw_peak: float) -> float:
    """Map linear peak amplitude to responsive 0..1 visual meter scale with noise-floor cutoff."""
    if raw_peak < 0.0035:
        return 0.0
    return min(1.0, (min(1.5, raw_peak) ** 0.72) * 1.45)


class PulsePeakMeter:
    """Non-blocking 25 Hz audio peak detector bound to OpenSonar virtual devices and active app streams."""

    def __init__(self) -> None:
        self._lp: ctypes.CDLL | None = None
        self._ml: int | None = None
        self._ctx: int | None = None
        self._started = False
        self._closed = False

        self._lock = threading.Lock()
        self._channel_peaks: dict[str, float] = {}
        self._channel_ts: dict[str, float] = {}
        self._session_peaks: dict[str, float] = {}
        self._session_ts: dict[str, float] = {}

        self._streams: dict[str, tuple[int, Any]] = {}
        self._last_ensure_ts = 0.0

    def start(self) -> bool:
        """Load libpulse and start asynchronous threaded mainloop if PulseAudio/PipeWire is reachable."""
        if self._started or self._closed:
            return self._started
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
            lp.pa_context_new.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
            lp.pa_context_new.restype = ctypes.c_void_p
            lp.pa_context_new_with_proplist.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_void_p]
            lp.pa_context_new_with_proplist.restype = ctypes.c_void_p
            lp.pa_context_connect.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p]
            lp.pa_context_disconnect.argtypes = [ctypes.c_void_p]
            lp.pa_context_unref.argtypes = [ctypes.c_void_p]
            lp.pa_context_get_state.argtypes = [ctypes.c_void_p]
            lp.pa_context_get_state.restype = ctypes.c_int

            lp.pa_stream_new.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(_PaSampleSpec), ctypes.c_void_p]
            lp.pa_stream_new.restype = ctypes.c_void_p
            lp.pa_stream_set_read_callback.argtypes = [ctypes.c_void_p, _READ_CB_TYPE, ctypes.c_void_p]
            lp.pa_stream_set_monitor_stream.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            lp.pa_stream_connect_record.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.POINTER(_PaBufferAttr), ctypes.c_int]
            lp.pa_stream_disconnect.argtypes = [ctypes.c_void_p]
            lp.pa_stream_unref.argtypes = [ctypes.c_void_p]
            lp.pa_stream_get_state.argtypes = [ctypes.c_void_p]
            lp.pa_stream_get_state.restype = ctypes.c_int
            lp.pa_stream_peek.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_size_t)]
            lp.pa_stream_drop.argtypes = [ctypes.c_void_p]

            ml = lp.pa_threaded_mainloop_new()
            if not ml:
                return False
            api = lp.pa_threaded_mainloop_get_api(ml)
            pl = lp.pa_proplist_new()
            if pl:
                lp.pa_proplist_sets(pl, b"application.name", b"OpenSonar")
                lp.pa_proplist_sets(pl, b"application.id", b"open-sonar")
                lp.pa_proplist_sets(pl, b"application.icon_name", b"open-sonar-classic")
                lp.pa_proplist_sets(pl, b"application.process.binary", b"open-sonar")
                ctx = lp.pa_context_new_with_proplist(api, b"OpenSonar", pl)
                lp.pa_proplist_free(pl)
            else:
                ctx = lp.pa_context_new(api, b"OpenSonar")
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
            self._started = True
            return True
        except Exception:
            self._lp = None
            self._ml = None
            self._ctx = None
            return False

    def is_ready(self) -> bool:
        if not self._started or not self._lp or not self._ctx or self._closed:
            return False
        try:
            return int(self._lp.pa_context_get_state(self._ctx)) == _PA_CONTEXT_READY
        except Exception:
            return False

    def _open_stream_locked(self, key: str, dev_name: bytes | None = None, monitor_idx: int | None = None) -> None:
        if not self._lp or not self._ctx or not self.is_ready():
            return
        lp = self._lp
        ss = _PaSampleSpec(_PA_SAMPLE_FLOAT32LE, 25, 1)
        ba = _PaBufferAttr(0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 4)

        is_session = monitor_idx is not None
        store_key = key

        def _on_read(stream_ptr, _nbytes, _userdata) -> None:
            data = ctypes.c_void_p()
            sz = ctypes.c_size_t()
            if lp.pa_stream_peek(stream_ptr, ctypes.byref(data), ctypes.byref(sz)) == 0:
                if data.value and sz.value >= 4:
                    buf = ctypes.string_at(data.value, sz.value)
                    val = abs(struct.unpack("<f", buf[-4:])[0])
                    if not math.isfinite(val):
                        val = 0.0
                    scaled = _scale_peak(val)
                    now = time.monotonic()
                    with self._lock:
                        if is_session:
                            self._session_peaks[store_key] = scaled
                            self._session_ts[store_key] = now
                        else:
                            self._channel_peaks[store_key] = scaled
                            self._channel_ts[store_key] = now
                if sz.value > 0:
                    lp.pa_stream_drop(stream_ptr)

        cb = _READ_CB_TYPE(_on_read)
        st = lp.pa_stream_new(self._ctx, key.encode("utf-8"), ctypes.byref(ss), None)
        if not st:
            return
        lp.pa_stream_set_read_callback(st, cb, None)
        if monitor_idx is not None:
            lp.pa_stream_set_monitor_stream(st, int(monitor_idx))
        flags = _PA_STREAM_PEAK_DETECT | _PA_STREAM_ADJUST_LATENCY | _PA_STREAM_DONT_MOVE
        rc = lp.pa_stream_connect_record(st, dev_name, ctypes.byref(ba), flags)
        if rc != 0:
            lp.pa_stream_unref(st)
            return
        self._streams[key if not is_session else f"si:{key}"] = (int(st), cb)

    def _close_stream_locked(self, stream_key: str) -> None:
        item = self._streams.pop(stream_key, None)
        if item and self._lp:
            st, _cb = item
            try:
                self._lp.pa_stream_disconnect(st)
                self._lp.pa_stream_unref(st)
            except Exception:
                pass

    def sync_targets(
        self,
        sessions: list[dict[str, Any]],
        force_channels: bool = False,
        include_mic: bool = False,
    ) -> None:
        """Ensure virtual channel monitor streams and per-app sink-input monitor streams match current graph."""
        if self._closed or not self.is_ready() or not self._lp or not self._ml:
            return
        now = time.monotonic()
        need_channels = force_channels or (now - self._last_ensure_ts >= 1.5)

        channel_devs: dict[str, bytes] = {
            role: f"{sname}.monitor".encode("utf-8") for role, sname in VIRTUAL_SINK_NAMES.items()
        }
        if include_mic:
            channel_devs["chatCapture"] = VIRTUAL_MIC_SOURCE.encode("utf-8")

        wanted_sessions: dict[str, int] = {}
        for s in sessions:
            sid = str(s.get("id", ""))
            if sid.isdigit():
                wanted_sessions[sid] = int(sid)

        lp = self._lp
        lp.pa_threaded_mainloop_lock(self._ml)
        try:
            if not include_mic and "chatCapture" in self._streams:
                self._close_stream_locked("chatCapture")
                with self._lock:
                    self._channel_peaks.pop("chatCapture", None)
                    self._channel_ts.pop("chatCapture", None)
            elif include_mic and "chatCapture" not in self._streams:
                self._open_stream_locked("chatCapture", dev_name=VIRTUAL_MIC_SOURCE.encode("utf-8"))

            if need_channels:
                self._last_ensure_ts = now
                for role, dev_b in channel_devs.items():
                    cur = self._streams.get(role)
                    if cur is not None:
                        st_state = int(lp.pa_stream_get_state(cur[0]))
                        if st_state == _PA_STREAM_READY or st_state == 1:
                            continue
                        self._close_stream_locked(role)
                    self._open_stream_locked(role, dev_name=dev_b)

            existing_si = {k[3:]: k for k in list(self._streams.keys()) if k.startswith("si:")}
            for old_sid, skey in existing_si.items():
                cur = self._streams.get(skey)
                if old_sid not in wanted_sessions:
                    self._close_stream_locked(skey)
                    with self._lock:
                        self._session_peaks.pop(old_sid, None)
                        self._session_ts.pop(old_sid, None)
                elif cur is not None:
                    st_state = int(lp.pa_stream_get_state(cur[0]))
                    if st_state not in (1, _PA_STREAM_READY):
                        self._close_stream_locked(skey)

            for sid, idx in wanted_sessions.items():
                skey = f"si:{sid}"
                if skey not in self._streams:
                    self._open_stream_locked(sid, dev_name=None, monitor_idx=idx)
        finally:
            lp.pa_threaded_mainloop_unlock(self._ml)

    def pause(self) -> None:
        """Close all live monitor/capture streams when UI is hidden to background."""
        if self._closed or not self._lp or not self._ml:
            return
        lp = self._lp
        lp.pa_threaded_mainloop_lock(self._ml)
        try:
            for skey in list(self._streams.keys()):
                self._close_stream_locked(skey)
            self._last_ensure_ts = 0.0
        finally:
            lp.pa_threaded_mainloop_unlock(self._ml)
        with self._lock:
            self._channel_peaks.clear()
            self._channel_ts.clear()
            self._session_peaks.clear()
            self._session_ts.clear()

    def has_session_stream(self, sid: str) -> bool:
        skey = f"si:{sid}"
        cur = self._streams.get(skey)
        if not cur or not self._lp:
            return False
        try:
            return int(self._lp.pa_stream_get_state(cur[0])) == _PA_STREAM_READY
        except Exception:
            return False

    def has_channel_stream(self, role: str) -> bool:
        cur = self._streams.get(role)
        if not cur or not self._lp:
            return False
        try:
            return int(self._lp.pa_stream_get_state(cur[0])) == _PA_STREAM_READY
        except Exception:
            return False

    def snapshot(self) -> dict[str, Any]:
        """Return latest non-blocking 0..1 audio peaks per channel and session."""
        now = time.monotonic()
        channels: dict[str, float] = {}
        sessions: dict[str, float] = {}
        with self._lock:
            for rk in ("game", "chatRender", "media", "aux", "chatCapture"):
                ts = self._channel_ts.get(rk, 0.0)
                channels[rk] = self._channel_peaks.get(rk, 0.0) if (now - ts) < 0.25 else 0.0
            for sid, val in self._session_peaks.items():
                ts = self._session_ts.get(sid, 0.0)
                sessions[sid] = val if (now - ts) < 0.25 else 0.0

        playback_vals = [channels[r] for r in ("game", "chatRender", "media", "aux")]
        playback_vals.extend(sessions.values())
        channels["master"] = max(playback_vals) if playback_vals else 0.0

        return {
            "ready": self.is_ready(),
            "channels": channels,
            "sessions": sessions,
        }

    def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        lp = self._lp
        ml = self._ml
        ctx = self._ctx
        if lp and ml:
            try:
                lp.pa_threaded_mainloop_lock(ml)
                for skey in list(self._streams.keys()):
                    self._close_stream_locked(skey)
                if ctx:
                    lp.pa_context_disconnect(ctx)
                    lp.pa_context_unref(ctx)
                lp.pa_threaded_mainloop_unlock(ml)
                lp.pa_threaded_mainloop_stop(ml)
                lp.pa_threaded_mainloop_free(ml)
            except Exception:
                pass
        self._streams.clear()
        self._ctx = None
        self._ml = None
        self._lp = None
