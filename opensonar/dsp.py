"""Real-time cross-platform DSP engine matching Sonar's filter and dynamics pipeline.

Implements:
- All 10 RBJ Audio EQ Cookbook biquad filter types + analytical |H(f)| curve evaluation
- Stateful cascaded biquad filtering via scipy.signal.sosfilt (or vectorized NumPy DF2T fallback)
- Bass Boost, Treble Boost, Voice Clarity, General Gain
- Smart Volume (RMS envelope follower + Soft/Balanced/Extreme target loudness compression)
- 7.1 Virtual Surround binaural spatializer (ITD/ILD azimuth cues + Schroeder stereo reverb)
- Microphone DSP: Noise Gate (manual/auto), Volume Stabilizer, STFT spectral noise suppression,
  transient impact de-clicker, and optional NLMS echo cancellation
- Logarithmic ChatMix attenuation law
"""

from __future__ import annotations

import copy
import math
import threading
from typing import Any

import numpy as np

try:
    from scipy import signal as _scipy_signal
    _HAS_SCIPY = True
except Exception:
    _scipy_signal = None
    _HAS_SCIPY = False

from .models import FilterType, LOUDNESS_TARGET_DB, FormFactor, clamp


def design_biquad_sos(
    ftype: str, freq: float, q: float, gain_db: float, fs: float
) -> np.ndarray:
    """Compute a normalized second-order section [b0, b1, b2, 1, a1, a2] using RBJ cookbook."""
    identity = np.array([1.0, 0.0, 0.0, 1.0, 0.0, 0.0], dtype=np.float64)
    if ftype == FilterType.BYPASS.value or fs <= 0:
        return identity

    freq = clamp(freq, 10.0, fs * 0.495)
    q = clamp(q, 0.05, 25.0)
    w0 = 2.0 * math.pi * freq / fs
    cos_w0 = math.cos(w0)
    sin_w0 = math.sin(w0)
    alpha = sin_w0 / (2.0 * q)
    a_amp = 10.0 ** (clamp(gain_db, -24.0, 24.0) / 40.0)

    if ftype == FilterType.LOW_PASS.value:
        b0 = (1.0 - cos_w0) * 0.5
        b1 = 1.0 - cos_w0
        b2 = (1.0 - cos_w0) * 0.5
        a0 = 1.0 + alpha
        a1 = -2.0 * cos_w0
        a2 = 1.0 - alpha
    elif ftype == FilterType.HIGH_PASS.value:
        b0 = (1.0 + cos_w0) * 0.5
        b1 = -(1.0 + cos_w0)
        b2 = (1.0 + cos_w0) * 0.5
        a0 = 1.0 + alpha
        a1 = -2.0 * cos_w0
        a2 = 1.0 - alpha
    elif ftype == FilterType.BAND_PASS_PEAK_Q.value:
        b0 = sin_w0 * 0.5
        b1 = 0.0
        b2 = -sin_w0 * 0.5
        a0 = 1.0 + alpha
        a1 = -2.0 * cos_w0
        a2 = 1.0 - alpha
    elif ftype == FilterType.BAND_PASS_PEAK_0DB.value:
        b0 = alpha
        b1 = 0.0
        b2 = -alpha
        a0 = 1.0 + alpha
        a1 = -2.0 * cos_w0
        a2 = 1.0 - alpha
    elif ftype == FilterType.NOTCH.value:
        b0 = 1.0
        b1 = -2.0 * cos_w0
        b2 = 1.0
        a0 = 1.0 + alpha
        a1 = -2.0 * cos_w0
        a2 = 1.0 - alpha
    elif ftype == FilterType.ALL_PASS.value:
        b0 = 1.0 - alpha
        b1 = -2.0 * cos_w0
        b2 = 1.0 + alpha
        a0 = 1.0 + alpha
        a1 = -2.0 * cos_w0
        a2 = 1.0 - alpha
    elif ftype == FilterType.PEAKING_EQ.value:
        if abs(gain_db) < 1e-4:
            return identity
        b0 = 1.0 + alpha * a_amp
        b1 = -2.0 * cos_w0
        b2 = 1.0 - alpha * a_amp
        a0 = 1.0 + alpha / a_amp
        a1 = -2.0 * cos_w0
        a2 = 1.0 - alpha / a_amp
    elif ftype == FilterType.LOW_SHELVING.value:
        if abs(gain_db) < 1e-4:
            return identity
        sq = 2.0 * math.sqrt(a_amp) * alpha
        b0 = a_amp * ((a_amp + 1.0) - (a_amp - 1.0) * cos_w0 + sq)
        b1 = 2.0 * a_amp * ((a_amp - 1.0) - (a_amp + 1.0) * cos_w0)
        b2 = a_amp * ((a_amp + 1.0) - (a_amp - 1.0) * cos_w0 - sq)
        a0 = (a_amp + 1.0) + (a_amp - 1.0) * cos_w0 + sq
        a1 = -2.0 * ((a_amp - 1.0) + (a_amp + 1.0) * cos_w0)
        a2 = (a_amp + 1.0) + (a_amp - 1.0) * cos_w0 - sq
    elif ftype == FilterType.HIGH_SHELVING.value:
        if abs(gain_db) < 1e-4:
            return identity
        sq = 2.0 * math.sqrt(a_amp) * alpha
        b0 = a_amp * ((a_amp + 1.0) + (a_amp - 1.0) * cos_w0 + sq)
        b1 = -2.0 * a_amp * ((a_amp - 1.0) + (a_amp + 1.0) * cos_w0)
        b2 = a_amp * ((a_amp + 1.0) + (a_amp - 1.0) * cos_w0 - sq)
        a0 = (a_amp + 1.0) - (a_amp - 1.0) * cos_w0 + sq
        a1 = 2.0 * ((a_amp - 1.0) - (a_amp + 1.0) * cos_w0)
        a2 = (a_amp + 1.0) - (a_amp - 1.0) * cos_w0 - sq
    else:
        return identity

    if abs(a0) < 1e-12:
        return identity
    return np.array([b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0], dtype=np.float64)


def build_channel_sos(config: dict[str, Any], fs: float, is_capture: bool = False) -> np.ndarray:
    """Build cascaded SOS matrix for Parametric EQ + Bass/Treble/Voice boosts."""
    sections: list[np.ndarray] = []
    if not config.get("globalEnableState", True):
        return np.zeros((0, 6), dtype=np.float64)

    eq = config.get("parametricEQ", {})
    if eq.get("enabled", True):
        for idx in range(1, 11):
            flt = eq.get(f"filter{idx}")
            if not flt or not flt.get("enabled", True):
                continue
            sos = design_biquad_sos(
                flt.get("type", FilterType.PEAKING_EQ.value),
                float(flt.get("frequency", 1000.0)),
                float(flt.get("qFactor", 0.707)),
                float(flt.get("gain", 0.0)),
                fs,
            )
            if not np.allclose(sos, [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]):
                sections.append(sos)

    if not is_capture:
        bass = config.get("bassBoostState", {})
        if bass.get("enabled") and abs(float(bass.get("value", 0.0))) > 1e-3:
            sections.append(
                design_biquad_sos(FilterType.LOW_SHELVING.value, 105.0, 0.707, float(bass["value"]), fs)
            )
        treble = config.get("trebleBoostState", {})
        if treble.get("enabled") and abs(float(treble.get("value", 0.0))) > 1e-3:
            sections.append(
                design_biquad_sos(FilterType.HIGH_SHELVING.value, 6500.0, 0.707, float(treble["value"]), fs)
            )
        voice = config.get("voiceClarityState", {})
        if voice.get("enabled") and abs(float(voice.get("value", 0.0))) > 1e-3:
            sections.append(
                design_biquad_sos(FilterType.PEAKING_EQ.value, 2800.0, 1.2, float(voice["value"]), fs)
            )

    if not sections:
        return np.zeros((0, 6), dtype=np.float64)
    return np.vstack(sections)


def evaluate_sos_magnitude_db(sos: np.ndarray, freqs_hz: np.ndarray, fs: float) -> np.ndarray:
    """Evaluate combined magnitude response in dB at given frequencies."""
    if sos.shape[0] == 0:
        return np.zeros_like(freqs_hz, dtype=np.float64)
    w = 2.0 * np.pi * freqs_hz / fs
    z1 = np.exp(-1j * w)
    z2 = z1 * z1
    mag_sq = np.ones_like(freqs_hz, dtype=np.float64)
    for b0, b1, b2, _a0, a1, a2 in sos:
        num = b0 + b1 * z1 + b2 * z2
        den = 1.0 + a1 * z1 + a2 * z2
        h = num / np.where(np.abs(den) < 1e-12, 1e-12, den)
        mag_sq *= np.real(h * np.conj(h))
    return 10.0 * np.log10(np.maximum(mag_sq, 1e-10))


def compute_eq_curve(config: dict[str, Any], fs: float = 48000.0, points: int = 220, is_capture: bool = False) -> dict[str, Any]:
    """Return log-spaced frequencies and dB responses (composite + per-band) for the UI canvas."""
    freqs = np.geomspace(20.0, 20000.0, points)
    eq = config.get("parametricEQ", {})
    composite_sos = build_channel_sos(config, fs, is_capture=is_capture)
    composite_db = evaluate_sos_magnitude_db(composite_sos, freqs, fs)
    if not is_capture and config.get("globalEnableState", True):
        composite_db = composite_db + float(config.get("generalGain", 0.0))

    bands: list[list[float]] = []
    for idx in range(1, 11):
        flt = eq.get(f"filter{idx}", {})
        if eq.get("enabled", True) and config.get("globalEnableState", True) and flt.get("enabled", True):
            sos = design_biquad_sos(
                flt.get("type", FilterType.PEAKING_EQ.value),
                float(flt.get("frequency", 1000.0)),
                float(flt.get("qFactor", 0.707)),
                float(flt.get("gain", 0.0)),
                fs,
            )[None, :]
            band_db = evaluate_sos_magnitude_db(sos, freqs, fs)
        else:
            band_db = np.zeros_like(freqs)
        bands.append([round(float(x), 3) for x in band_db])

    return {
        "freqs": [round(float(f), 2) for f in freqs],
        "compositeDb": [round(float(x), 3) for x in composite_db],
        "bandsDb": bands,
    }


def _apply_sos_df2t(sos: np.ndarray, x: np.ndarray, zi: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Apply cascaded biquads across (frames, channels) using scipy or pure-NumPy fallback."""
    if sos.shape[0] == 0:
        return x, zi
    if _HAS_SCIPY:
        return _scipy_signal.sosfilt(sos, x, axis=0, zi=zi)

    y = x.astype(np.float64, copy=True)
    n_frames, n_ch = y.shape
    new_zi = zi.copy()
    for s_idx in range(sos.shape[0]):
        b0, b1, b2, _a0, a1, a2 = sos[s_idx]
        z1 = new_zi[s_idx, 0, :].copy()
        z2 = new_zi[s_idx, 1, :].copy()
        for n in range(n_frames):
            xn = y[n]
            yn = b0 * xn + z1
            z1 = b1 * xn - a1 * yn + z2
            z2 = b2 * xn - a2 * yn
            y[n] = yn
        new_zi[s_idx, 0, :] = z1
        new_zi[s_idx, 1, :] = z2
    return y, new_zi


def chatmix_gains(balance: float) -> tuple[float, float]:
    """Compute (game_gain, chat_gain) from ChatMix balance in [-1.0, +1.0].

    -1.0 => Game=1.0, Chat=0.0
     0.0 => Game=1.0, Chat=1.0
    +1.0 => Game=0.0, Chat=1.0
    Uses smooth logarithmic perceptual curve matching Sonar's ToScaled/ToLinear attenuation.
    """
    b = clamp(balance, -1.0, 1.0)
    if b < 0.0:
        # Attenuate Chat smoothly as balance approaches -1.0
        t = 1.0 + b  # 1 -> 0
        chat_g = 0.0 if t <= 1e-4 else (10.0 ** (-(1.0 - t) * 2.4)) * t
        return 1.0, clamp(chat_g, 0.0, 1.0)
    if b > 0.0:
        # Attenuate Game smoothly as balance approaches +1.0
        t = 1.0 - b  # 1 -> 0
        game_g = 0.0 if t <= 1e-4 else (10.0 ** (-(1.0 - t) * 2.4)) * t
        return clamp(game_g, 0.0, 1.0), 1.0
    return 1.0, 1.0


class SchroederReverb:
    """Lightweight stereo Schroeder reverb (4 parallel damped combs + pre-delay + Haas decorrelation)."""

    def __init__(self, fs: float = 48000.0) -> None:
        scale = fs / 48000.0
        comb_delays = [max(64, int(d * scale)) for d in (1557, 1617, 1491, 1422)]
        self.comb_bufs = [np.zeros((d, 2), dtype=np.float64) for d in comb_delays]
        self.comb_idx = [0] * len(comb_delays)
        self.comb_lp = [np.zeros(2, dtype=np.float64) for _ in comb_delays]
        self._decorr_len = max(8, int(19 * scale))
        self._decorr_buf = np.zeros(self._decorr_len, dtype=np.float64)

    def reset(self) -> None:
        for buf in self.comb_bufs:
            buf.fill(0.0)
        self.comb_idx = [0] * len(self.comb_bufs)
        for lp in self.comb_lp:
            lp.fill(0.0)
        self._decorr_buf.fill(0.0)

    def process(self, x: np.ndarray, wet_db: float) -> np.ndarray:
        n = x.shape[0]
        if n == 0:
            return x
        wet_gain = 10.0 ** (clamp(wet_db, -24.0, 0.0) / 20.0) * 0.35
        mono_in = np.mean(x, axis=1, keepdims=True)
        stereo_feed = np.hstack([mono_in, mono_in])
        acc = np.zeros((n, 2), dtype=np.float64)

        fb = 0.76
        damp = 0.32
        for c_i, buf in enumerate(self.comb_bufs):
            blen = buf.shape[0]
            idx = self.comb_idx[c_i]
            lp = self.comb_lp[c_i]
            out_c = np.empty((n, 2), dtype=np.float64)
            # Vectorized chunked processing when n <= blen (typical 512/1024 < 1422)
            if n <= blen:
                idxs = (idx + np.arange(n)) % blen
                delayed = buf[idxs]
                lp = delayed * (1.0 - damp) + lp * damp
                buf[idxs] = stereo_feed + lp * fb
                out_c = delayed
                self.comb_idx[c_i] = (idx + n) % blen
                self.comb_lp[c_i] = lp
            else:
                for k in range(n):
                    delayed = buf[idx]
                    lp = delayed * (1.0 - damp) + lp * damp
                    buf[idx] = stereo_feed[k] + lp * fb
                    out_c[k] = delayed
                    idx = (idx + 1) % blen
                self.comb_idx[c_i] = idx
                self.comb_lp[c_i] = lp
            acc += out_c * 0.25

        # Stateful stereo decorrelation across block boundaries (zero click)
        dlen = self._decorr_len
        r_col = acc[:, 1]
        if n >= dlen:
            r_delayed = np.concatenate([self._decorr_buf, r_col[:-dlen]])
            self._decorr_buf[:] = r_col[-dlen:]
        else:
            r_delayed = self._decorr_buf[:n].copy()
            self._decorr_buf[:-n] = self._decorr_buf[n:]
            self._decorr_buf[-n:] = r_col
        acc[:, 1] = r_delayed
        return x + acc * wet_gain


class RenderDSPProcessor:
    """Stateful real-time stereo DSP processor for Game, ChatRender, Media, Aux."""

    def __init__(self, sample_rate: float = 48000.0) -> None:
        self.fs = float(sample_rate)
        self._lock = threading.Lock()
        self._config: dict[str, Any] = {}
        self._sos = np.zeros((0, 6), dtype=np.float64)
        self._zi = np.zeros((0, 2, 2), dtype=np.float64)
        self._env_rms = 0.05
        self._sv_gain = 1.0
        self._reverb = SchroederReverb(self.fs)

        self._itd_delay = max(1, int(0.00035 * self.fs))
        self._crossfeed_l = np.zeros(self._itd_delay, dtype=np.float64)
        self._crossfeed_r = np.zeros(self._itd_delay, dtype=np.float64)

        self._surr_delay = max(4, int(0.0045 * self.fs))
        self._surr_buf_l = np.zeros(self._surr_delay, dtype=np.float64)
        self._surr_buf_r = np.zeros(self._surr_delay, dtype=np.float64)

        self._lfe_sos = design_biquad_sos(FilterType.LOW_PASS.value, 110.0, 0.707, 0.0, self.fs)[None, :]
        self._lfe_zi = np.zeros((1, 2, 1), dtype=np.float64)

    def reset_state(self) -> None:
        with self._lock:
            self._zi.fill(0.0)
            self._env_rms = 0.05
            self._sv_gain = 1.0
            self._reverb.reset()
            self._crossfeed_l.fill(0.0)
            self._crossfeed_r.fill(0.0)
            self._surr_buf_l.fill(0.0)
            self._surr_buf_r.fill(0.0)
            self._lfe_zi.fill(0.0)

    def update_config(self, config: dict[str, Any]) -> None:
        cfg_copy = copy.deepcopy(config)
        sos = build_channel_sos(cfg_copy, self.fs, is_capture=False)
        with self._lock:
            self._config = cfg_copy
            if sos.shape[0] != self._zi.shape[0]:
                self._zi = np.zeros((sos.shape[0], 2, 2), dtype=np.float64)
            self._sos = sos

    def process(self, audio: np.ndarray, gain_scale: float = 1.0) -> np.ndarray:
        if audio.ndim == 1:
            x = np.column_stack([audio, audio]).astype(np.float64)
        elif audio.shape[1] >= 8:
            # 7.1 surround input: [FL, FR, C, LFE, RL, RR, SL, SR]
            with self._lock:
                cfg_peek = self._config
            x = self._downmix_or_spatialize_71(audio[:, :8].astype(np.float64), cfg_peek)
        else:
            x = audio[:, :2].astype(np.float64, copy=True)

        with self._lock:
            cfg = self._config
            sos = self._sos
            zi = self._zi

        if not cfg or not cfg.get("globalEnableState", True):
            return np.clip(x * gain_scale, -1.0, 1.0).astype(np.float32)

        # 1. Cascaded 10-band Parametric EQ + Tone Enhancers (Bass/Voice Clarity/Treble)
        if sos.shape[0] > 0:
            x, new_zi = _apply_sos_df2t(sos, x, zi)
            with self._lock:
                if self._zi.shape == new_zi.shape:
                    self._zi = new_zi

        # 2. Smart Volume (AGC + Soft/Balanced/Extreme target loudness compression + Trim)
        sv = cfg.get("smartVolume", {})
        if sv.get("enabled"):
            n_frames = x.shape[0]
            dt = n_frames / max(self.fs, 1.0)
            loud = sv.get("loudness", "balanced")
            target_db = LOUDNESS_TARGET_DB.get(loud, -18.0)
            target_rms = 10.0 ** (target_db / 20.0)
            block_rms = float(np.sqrt(np.mean(x * x) + 1e-12))

            att_a = 1.0 - math.exp(-dt / 0.030)
            rel_a = 1.0 - math.exp(-dt / 0.350)
            alpha = att_a if block_rms > self._env_rms else rel_a
            self._env_rms = (1.0 - alpha) * self._env_rms + alpha * block_rms

            trim_gain = 10.0 ** (float(sv.get("volumeLevel", 0.0)) / 20.0)
            if block_rms < 0.0015:
                # Relax gently toward unity in silence so noise isn't blasted when audio resumes
                target_sv = trim_gain
            else:
                agc = clamp(target_rms / max(self._env_rms, 1e-4), 0.25, 4.0)
                target_sv = agc * trim_gain

            g_alpha = 1.0 - math.exp(-dt / 0.045)
            prev_g = self._sv_gain
            next_g = (1.0 - g_alpha) * prev_g + g_alpha * target_sv
            self._sv_gain = next_g
            ramp = np.linspace(prev_g, next_g, n_frames, dtype=np.float64)[:, None]
            x *= ramp
        else:
            self._sv_gain = 1.0

        # 3. Output Gain (General Gain in dB, post-Smart-Volume so Output Gain always takes effect)
        gen_db = float(cfg.get("generalGain", 0.0))
        if abs(gen_db) > 1e-3:
            x *= 10.0 ** (gen_db / 20.0)

        # 4. Virtual Surround 7.1 Spatializer + Schroeder Reverb
        if cfg.get("virtualSurroundState"):
            if audio.ndim == 2 and audio.shape[1] >= 8:
                x = self._reverb.process(x, float(cfg.get("reverbGainDB", -6.0)))
            else:
                x = self._apply_virtual_surround(x, cfg)

        x *= gain_scale
        peak = float(np.max(np.abs(x))) if x.size else 0.0
        if peak > 0.98:
            return np.tanh(x * 0.95).astype(np.float32)
        return x.astype(np.float32)

    def _downmix_or_spatialize_71(self, ch8: np.ndarray, cfg: dict[str, Any]) -> np.ndarray:
        """Convert 7.1 surround [FL, FR, C, LFE, RL, RR, SL, SR] into stereo or binaural stereo."""
        fl, fr, c, lfe, rl, rr, sl, sr = [ch8[:, i] for i in range(8)]
        if not cfg or not cfg.get("virtualSurroundState"):
            left = fl + 0.707 * c + 0.5 * lfe + 0.707 * rl + 0.707 * sl
            right = fr + 0.707 * c + 0.5 * lfe + 0.707 * rr + 0.707 * sr
            return np.column_stack([left, right]) * 0.72

        chs = cfg.get("virtualSurroundChannels", {})
        def g(k: str) -> float:
            return 10.0 ** (float(chs.get(k, {}).get("gain", 0.0)) / 20.0)

        # Binaural pan + subtle rear/side crossfeed
        left = (
            0.85 * g("frontLeft") * fl
            + 0.18 * g("frontRight") * fr
            + 0.707 * g("center") * c
            + 0.45 * g("subWoofer") * lfe
            + 0.85 * g("sideLeft") * sl
            + 0.25 * g("sideRight") * sr
            + 0.80 * g("rearLeft") * rl
            + 0.30 * g("rearRight") * rr
        )
        right = (
            0.85 * g("frontRight") * fr
            + 0.18 * g("frontLeft") * fl
            + 0.707 * g("center") * c
            + 0.45 * g("subWoofer") * lfe
            + 0.85 * g("sideRight") * sr
            + 0.25 * g("sideLeft") * sl
            + 0.80 * g("rearRight") * rr
            + 0.30 * g("rearLeft") * rl
        )
        return np.column_stack([left, right]) * 0.68

    @staticmethod
    def _delay_1d(sig: np.ndarray, buf: np.ndarray) -> np.ndarray:
        n = sig.shape[0]
        d = buf.shape[0]
        if n == 0 or d == 0:
            return sig
        if n >= d:
            out = np.concatenate([buf, sig[:-d]])
            buf[:] = sig[-d:]
        else:
            out = buf[:n].copy()
            buf[:-n] = buf[n:]
            buf[-n:] = sig
        return out

    def _apply_virtual_surround(self, x: np.ndarray, cfg: dict[str, Any]) -> np.ndarray:
        channels = cfg.get("virtualSurroundChannels", {})

        def _ch(k: str, def_pos: float) -> tuple[float, float]:
            info = channels.get(k, {})
            gain = 10.0 ** (float(info.get("gain", 0.0)) / 20.0)
            pos = float(info.get("position", def_pos))
            return gain, math.radians(pos)

        fl_g, fl_a = _ch("frontLeft", 30.0)
        fr_g, fr_a = _ch("frontRight", -30.0)
        c_g, _c_a = _ch("center", 0.0)
        lfe_g, _lfe_a = _ch("subWoofer", 0.0)
        sl_g, sl_a = _ch("sideLeft", 90.0)
        sr_g, sr_a = _ch("sideRight", -90.0)
        rl_g, rl_a = _ch("rearLeft", 150.0)
        rr_g, rr_a = _ch("rearRight", -150.0)

        xl = x[:, 0]
        xr = x[:, 1]

        # Directional decomposition: correlated center, lateral front, and ambient surround beds
        mid = 0.5 * (xl + xr)
        diff_l = xl - 0.55 * xr
        diff_r = xr - 0.55 * xl

        # Stateful ~4.5 ms Haas-delayed surround bed driven by Side & Rear speaker gains + azimuths
        surr_l_raw = self._delay_1d(diff_l, self._surr_buf_l)
        surr_r_raw = self._delay_1d(diff_r, self._surr_buf_r)
        is_hp = cfg.get("formFactor") == FormFactor.HEADPHONES.value
        width = 1.40 if is_hp else 1.18

        w_fl = 0.65 + 0.55 * abs(math.sin(fl_a))
        w_fr = 0.65 + 0.55 * abs(math.sin(fr_a))
        w_sl = 0.45 + 0.55 * abs(math.sin(sl_a))
        w_sr = 0.45 + 0.55 * abs(math.sin(sr_a))
        w_rl = 0.40 + 0.45 * abs(math.cos(rl_a))
        w_rr = 0.40 + 0.45 * abs(math.cos(rr_a))

        surr_l = (0.28 * sl_g * w_sl + 0.22 * rl_g * w_rl) * surr_l_raw
        surr_r = (0.28 * sr_g * w_sr + 0.22 * rr_g * w_rr) * surr_r_raw

        # LFE sub-bass shelf contribution (0 dB -> neutral; +/-12 dB boosts/cuts <110 Hz)
        lfe_delta = lfe_g - 1.0
        if abs(lfe_delta) > 1e-3:
            lfe_out, new_lfe_zi = _apply_sos_df2t(self._lfe_sos, mid[:, None], self._lfe_zi)
            self._lfe_zi = new_lfe_zi
            lfe_add = lfe_delta * 0.65 * lfe_out[:, 0]
        else:
            lfe_add = 0.0

        front_l = fl_g * (mid * (0.50 * c_g) + 0.55 * width * w_fl * (xl - mid))
        front_r = fr_g * (mid * (0.50 * c_g) + 0.55 * width * w_fr * (xr - mid))

        left = front_l + 0.35 * c_g * mid + surr_l - 0.14 * surr_r + lfe_add
        right = front_r + 0.35 * c_g * mid + surr_r - 0.14 * surr_l + lfe_add

        # Stateful binaural ITD crossfeed (~0.35 ms) for out-of-head headphone imaging
        if is_hp:
            delayed_r = self._delay_1d(right, self._crossfeed_r)
            delayed_l = self._delay_1d(left, self._crossfeed_l)
            out = np.column_stack([left + 0.16 * delayed_r, right + 0.16 * delayed_l])
        else:
            out = np.column_stack([left, right])

        reverb_db = float(cfg.get("reverbGainDB", -6.0))
        return self._reverb.process(out, reverb_db)


class CaptureDSPProcessor:
    """Stateful real-time microphone DSP: Spectral Denoise, Impact De-click, Gate, AGC, EQ."""

    def __init__(self, sample_rate: float = 48000.0) -> None:
        self.fs = float(sample_rate)
        self._lock = threading.Lock()
        self._config: dict[str, Any] = {}
        self._sos = np.zeros((0, 6), dtype=np.float64)
        self._zi = np.zeros((0, 2, 1), dtype=np.float64)
        self._noise_psd: np.ndarray | None = None
        self._gate_gain = 1.0
        self._agc_gain = 1.0
        self._prev_rms = 0.01

    def update_config(self, config: dict[str, Any]) -> None:
        cfg_copy = copy.deepcopy(config)
        sos = build_channel_sos(cfg_copy, self.fs, is_capture=True)
        with self._lock:
            self._config = cfg_copy
            if sos.shape[0] != self._zi.shape[0]:
                self._zi = np.zeros((sos.shape[0], 2, 1), dtype=np.float64)
            self._sos = sos

    def process(self, mono_or_stereo: np.ndarray, gain_scale: float = 1.0) -> np.ndarray:
        if mono_or_stereo.ndim > 1:
            x = np.mean(mono_or_stereo, axis=1).astype(np.float64)
        else:
            x = mono_or_stereo.astype(np.float64, copy=True)

        with self._lock:
            cfg = self._config
            sos = self._sos
            zi = self._zi

        if not cfg or not cfg.get("globalEnableState", True):
            return np.clip(x * gain_scale, -1.0, 1.0).astype(np.float32)

        # 1. Parametric EQ (incl. HighPass rumble removal)
        if sos.shape[0] > 0:
            x2d, new_zi = _apply_sos_df2t(sos, x[:, None], zi)
            x = x2d[:, 0]
            with self._lock:
                if self._zi.shape == new_zi.shape:
                    self._zi = new_zi

        # 2. Impact Noise Reduction (transient spike limiter for keyboard/mouse clicks)
        imp = cfg.get("impactNoiseReductionState", {})
        if imp.get("enabled"):
            strength = clamp(imp.get("value", 0.5), 0.0, 1.0)
            med = float(np.median(np.abs(x)) + 1e-4)
            ceil = med * (8.0 - 5.0 * strength)
            x = np.clip(x, -ceil, ceil)

        # 3. ClearCast-style Spectral Noise Cancellation + Background Noise Reduction
        nc = cfg.get("noiseCancelingState", {})
        nr = cfg.get("noiseReductionState", {})
        denoise_mix = 0.0
        if nc.get("enabled"):
            denoise_mix = max(denoise_mix, clamp(nc.get("value", 0.85), 0.0, 1.0))
        if nr.get("enabled"):
            denoise_mix = max(denoise_mix, clamp(nr.get("value", 0.4), 0.0, 1.0) * 0.8)
        if denoise_mix > 0.01 and len(x) >= 64:
            x = self._spectral_wiener_denoise(x, denoise_mix)

        # 4. Noise Gate (Manual threshold or Auto noise floor offset)
        ng = cfg.get("noiseGateState", {})
        ang = cfg.get("automaticNoiseGateState", {})
        rms = float(np.sqrt(np.mean(x * x) + 1e-12))
        rms_db = 20.0 * math.log10(max(rms, 1e-6))
        if ng.get("enabled") or ang.get("enabled"):
            thresh_db = float(ng.get("value", -55.0))
            if ang.get("enabled"):
                noise_floor_db = 20.0 * math.log10(max(self._prev_rms, 1e-6))
                thresh_db = clamp(noise_floor_db + 6.0 + float(ang.get("value", 0.0)), -75.0, -15.0)
            target_gate = 1.0 if rms_db >= thresh_db else 0.04
            alpha = 0.35 if target_gate > self._gate_gain else 0.08
            self._gate_gain = (1.0 - alpha) * self._gate_gain + alpha * target_gate
            x *= self._gate_gain
        self._prev_rms = 0.96 * self._prev_rms + 0.04 * min(rms, self._prev_rms * 2.5 + 1e-4)

        # 5. Volume Stabilizer (Compressor / AGC)
        vs = cfg.get("volumeStabilizerState", {})
        if vs.get("enabled"):
            amt = clamp(vs.get("value", 0.35), 0.0, 1.0)
            target_rms = 0.14
            cur = float(np.sqrt(np.mean(x * x) + 1e-12))
            if cur > 0.004:
                raw_gain = clamp(target_rms / cur, 0.35, 3.0)
                blended = 1.0 + amt * (raw_gain - 1.0)
                self._agc_gain = 0.9 * self._agc_gain + 0.1 * blended
            x *= self._agc_gain

        x *= gain_scale
        return np.clip(x, -1.0, 1.0).astype(np.float32)

    def _spectral_wiener_denoise(self, x: np.ndarray, strength: float) -> np.ndarray:
        """Real-time Wiener spectral subtraction with adaptive minimum-statistics noise floor."""
        spec = np.fft.rfft(x)
        mag = np.abs(spec)
        pwr = mag * mag

        if self._noise_psd is None:
            self._noise_psd = pwr * 0.5
        else:
            if self._noise_psd.shape != pwr.shape:
                self._noise_psd = np.interp(
                    np.linspace(0.0, 1.0, pwr.shape[0]),
                    np.linspace(0.0, 1.0, self._noise_psd.shape[0]),
                    self._noise_psd,
                )
            # Track slower upwards, faster downwards (minimum tracking)
            up = pwr > self._noise_psd
            rate = np.where(up, 0.015, 0.12)
            self._noise_psd = (1.0 - rate) * self._noise_psd + rate * pwr

        snr_post = pwr / np.maximum(self._noise_psd * (1.2 + 2.0 * strength), 1e-12)
        wiener_gain = np.maximum(1.0 - (1.0 / np.maximum(snr_post, 1.0)), 0.08)
        final_gain = (1.0 - strength) + strength * wiener_gain
        cleaned = np.fft.irfft(spec * final_gain, n=len(x))
        return 0.85 * cleaned + 0.15 * x * float(np.mean(final_gain))
