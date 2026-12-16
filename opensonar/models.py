"""Standalone OpenSonar DSP and mixer configuration schemas (v4-v6 compatible)."""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from enum import Enum
import math
from typing import Any


class VirtualAudioDevice(str, Enum):
    GAME = "game"
    CHAT_RENDER = "chatRender"
    CHAT_CAPTURE = "chatCapture"
    MEDIA = "media"
    AUX = "aux"


VAD_INT_TO_ENUM = {
    1: VirtualAudioDevice.GAME,
    2: VirtualAudioDevice.CHAT_RENDER,
    3: VirtualAudioDevice.CHAT_CAPTURE,
    4: VirtualAudioDevice.MEDIA,
    5: VirtualAudioDevice.AUX,
}

VAD_ENUM_TO_INT = {v: k for k, v in VAD_INT_TO_ENUM.items()}

PLAYBACK_ROLES = (
    VirtualAudioDevice.GAME,
    VirtualAudioDevice.CHAT_RENDER,
    VirtualAudioDevice.MEDIA,
    VirtualAudioDevice.AUX,
)

ALL_ROLES = PLAYBACK_ROLES + (VirtualAudioDevice.CHAT_CAPTURE,)


class ModeId(str, Enum):
    CLASSIC = "classic"
    STREAM = "stream"


class FilterType(str, Enum):
    BYPASS = "byPass"
    LOW_PASS = "lowPass"
    HIGH_PASS = "highPass"
    BAND_PASS_PEAK_Q = "bandPassPeakQ"
    BAND_PASS_PEAK_0DB = "bandPassPeak0dB"
    NOTCH = "notchFilter"
    ALL_PASS = "allPass"
    PEAKING_EQ = "peakingEQ"
    LOW_SHELVING = "lowShelving"
    HIGH_SHELVING = "highShelving"


class LoudnessType(str, Enum):
    EXTREME = "extreme"
    BALANCED = "balanced"
    SOFT = "soft"


LOUDNESS_TARGET_DB = {
    LoudnessType.EXTREME.value: -9.0,
    LoudnessType.BALANCED.value: -18.0,
    LoudnessType.SOFT.value: -27.0,
}


class FormFactor(str, Enum):
    HEADPHONES = "headphones"
    SPEAKERS = "speakers"


DEFAULT_EQ_FREQS = [31.25, 62.5, 125.0, 250.0, 500.0, 1000.0, 2000.0, 4000.0, 8000.0, 16000.0]

DEFAULT_SURROUND_CHANNELS = {
    "frontLeft": {"position": 30.0, "gain": 0.0},
    "frontRight": {"position": -30.0, "gain": 0.0},
    "center": {"position": 0.0, "gain": 0.0},
    "subWoofer": {"position": 0.0, "gain": 0.0},
    "sideLeft": {"position": 90.0, "gain": 0.0},
    "sideRight": {"position": -90.0, "gain": 0.0},
    "rearLeft": {"position": 150.0, "gain": 0.0},
    "rearRight": {"position": -150.0, "gain": 0.0},
}


def safe_float(val: Any, default: float = 0.0) -> float:
    """Convert value to a finite float, returning default on None, NaN, Inf, or parse errors."""
    if val is None or isinstance(val, bool):
        return float(default)
    try:
        f = float(val)
    except (TypeError, ValueError):
        return float(default)
    return f if math.isfinite(f) else float(default)


def clamp(val: Any, lo: float, hi: float, default: float | None = None) -> float:
    fallback = lo if default is None else float(default)
    f = safe_float(val, fallback)
    return max(lo, min(hi, f))


def fader_dot_rgb(t: float) -> tuple[int, int, int]:
    """Interpolate vertical magenta -> coral -> orange -> amber gradient for unified fader dots."""
    stops = (
        (0.00, (255, 18, 140)),
        (0.35, (255, 68, 92)),
        (0.70, (255, 126, 36)),
        (1.00, (255, 182, 0)),
    )
    t = clamp(t, 0.0, 1.0)
    for idx in range(len(stops) - 1):
        t0, c0 = stops[idx]
        t1, c1 = stops[idx + 1]
        if t <= t1:
            u = (t - t0) / max(1e-6, t1 - t0)
            return (
                int(round(c0[0] + (c1[0] - c0[0]) * u)),
                int(round(c0[1] + (c1[1] - c0[1]) * u)),
                int(round(c0[2] + (c1[2] - c0[2]) * u)),
            )
    return 255, 182, 0


def default_eq_dict() -> dict[str, Any]:
    eq: dict[str, Any] = {"enabled": True}
    for idx, freq in enumerate(DEFAULT_EQ_FREQS, start=1):
        eq[f"filter{idx}"] = {
            "enabled": True,
            "qFactor": 0.707,
            "frequency": float(freq),
            "gain": 0.0,
            "type": FilterType.PEAKING_EQ.value,
        }
    return eq


def default_render_config() -> dict[str, Any]:
    return {
        "schemaVersion": 4,
        "globalEnableState": True,
        "generalGain": 0.0,
        "bassBoostState": {"enabled": False, "value": 0.0},
        "trebleBoostState": {"enabled": False, "value": 0.0},
        "voiceClarityState": {"enabled": False, "value": 0.0},
        "smartVolume": {
            "enabled": False,
            "volumeLevel": 0.0,
            "loudness": LoudnessType.BALANCED.value,
        },
        "parametricEQ": default_eq_dict(),
        "virtualSurroundState": False,
        "virtualSurroundChannels": {
            k: dict(v) for k, v in DEFAULT_SURROUND_CHANNELS.items()
        },
        "reverbGainDB": -6.0,
        "formFactor": FormFactor.HEADPHONES.value,
    }


def default_capture_config() -> dict[str, Any]:
    eq = default_eq_dict()
    eq["filter1"] = {
        "enabled": True,
        "qFactor": 0.707,
        "frequency": 80.0,
        "gain": 0.0,
        "type": FilterType.HIGH_PASS.value,
    }
    return {
        "schemaVersion": 6,
        "globalEnableState": True,
        "noiseReductionState": {"enabled": False, "value": 0.4},
        "noiseCancelingState": {"enabled": True, "value": 0.85},
        "impactNoiseReductionState": {"enabled": False, "value": 0.5},
        "volumeStabilizerState": {"enabled": True, "value": 0.35},
        "noiseGateState": {"enabled": True, "value": -55.0},
        "automaticNoiseGateState": {"enabled": False, "value": 0.0},
        "acousticEchoCancelingState": False,
        "parametricEQ": eq,
    }


def sanitize_filter(raw: dict[str, Any], fallback_freq: float = 1000.0) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raw = {}
    valid_types = {f.value for f in FilterType}
    ftype = raw.get("type", FilterType.PEAKING_EQ.value)
    if ftype not in valid_types:
        ftype = FilterType.PEAKING_EQ.value
    return {
        "enabled": bool(raw.get("enabled", True)),
        "frequency": clamp(raw.get("frequency", fallback_freq), 20.0, 20000.0, default=fallback_freq),
        "gain": clamp(raw.get("gain", 0.0), -12.0, 12.0, default=0.0),
        "qFactor": clamp(raw.get("qFactor", 0.707), 0.1, 10.0, default=0.707),
        "type": ftype,
    }


def sanitize_config_data(role: str, raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize and clamp incoming config JSON for render or capture role."""
    if not isinstance(raw, dict):
        raw = {}
    is_capture = role == VirtualAudioDevice.CHAT_CAPTURE.value
    base = default_capture_config() if is_capture else default_render_config()

    if isinstance(raw.get("globalEnableState"), bool):
        base["globalEnableState"] = raw["globalEnableState"]

    eq_in = raw.get("parametricEQ")
    if isinstance(eq_in, dict):
        base["parametricEQ"]["enabled"] = bool(eq_in.get("enabled", True))
        for idx, freq in enumerate(DEFAULT_EQ_FREQS, start=1):
            key = f"filter{idx}"
            if isinstance(eq_in.get(key), dict):
                base["parametricEQ"][key] = sanitize_filter(eq_in[key], freq)

    if is_capture:
        for k, lo, hi in (
            ("noiseReductionState", 0.0, 1.0),
            ("noiseCancelingState", 0.0, 1.0),
            ("impactNoiseReductionState", 0.0, 1.0),
            ("volumeStabilizerState", 0.0, 1.0),
            ("noiseGateState", -85.0, -5.0),
            ("automaticNoiseGateState", -12.0, 12.0),
        ):
            v = raw.get(k)
            if isinstance(v, dict):
                def_val = float(base[k]["value"])
                base[k] = {
                    "enabled": bool(v.get("enabled", base[k]["enabled"])),
                    "value": clamp(v.get("value", def_val), lo, hi, default=def_val),
                }
        if "acousticEchoCancelingState" in raw:
            base["acousticEchoCancelingState"] = bool(raw["acousticEchoCancelingState"])
        return base

    base["generalGain"] = clamp(raw.get("generalGain", 0.0), -12.0, 12.0, default=0.0)
    for k, lo, hi in (
        ("bassBoostState", -12.0, 12.0),
        ("trebleBoostState", -12.0, 12.0),
        ("voiceClarityState", -12.0, 12.0),
    ):
        v = raw.get(k)
        if isinstance(v, dict):
            base[k] = {
                "enabled": bool(v.get("enabled", False)),
                "value": clamp(v.get("value", 0.0), lo, hi, default=0.0),
            }
    sv = raw.get("smartVolume")
    if isinstance(sv, dict):
        loud = sv.get("loudness", LoudnessType.BALANCED.value)
        if loud not in LOUDNESS_TARGET_DB:
            loud = LoudnessType.BALANCED.value
        base["smartVolume"] = {
            "enabled": bool(sv.get("enabled", False)),
            "volumeLevel": clamp(sv.get("volumeLevel", 0.0), -12.0, 12.0, default=0.0),
            "loudness": loud,
        }
    if "virtualSurroundState" in raw:
        base["virtualSurroundState"] = bool(raw["virtualSurroundState"])
    if "reverbGainDB" in raw:
        base["reverbGainDB"] = clamp(raw["reverbGainDB"], -24.0, 0.0, default=-6.0)
    ff = raw.get("formFactor")
    if ff in (FormFactor.HEADPHONES.value, FormFactor.SPEAKERS.value):
        base["formFactor"] = ff
    vsc = raw.get("virtualSurroundChannels")
    if isinstance(vsc, dict):
        for ch_name, ch_def in DEFAULT_SURROUND_CHANNELS.items():
            if isinstance(vsc.get(ch_name), dict):
                base["virtualSurroundChannels"][ch_name] = {
                    "position": clamp(
                        vsc[ch_name].get("position", ch_def["position"]),
                        -180.0,
                        180.0,
                        default=float(ch_def["position"]),
                    ),
                    "gain": clamp(vsc[ch_name].get("gain", 0.0), -12.0, 12.0, default=0.0),
                }
    return base


@dataclass
class VolumeState:
    volume: float = 1.0
    muted: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {"volume": round(clamp(self.volume, 0.0, 1.0), 4), "muted": bool(self.muted)}


@dataclass
class AudioDeviceInfo:
    id: str
    name: str
    data_flow: str  # "render" or "capture"
    channels: int = 2
    sample_rate: int = 48000
    is_default: bool = False
    is_virtual: bool = False
    backend_index: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
