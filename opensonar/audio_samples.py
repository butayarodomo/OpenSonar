"""Procedural test audio sample generator for real-time EQ, Spatial, and Mic DSP auditioning."""

from __future__ import annotations

import math
import numpy as np


SAMPLE_IDS = (
    "gaming",
    "music",
    "movie",
    "chat",
    "chatNoisy",
    "virtualSurround",
)


def generate_sample_loop(sample_id: str, fs: int = 48000, duration_s: float = 4.0) -> np.ndarray:
    """Synthesize a clean stereo 48kHz audio loop tailored to audition each Sonar feature."""
    n = int(fs * duration_s)
    t = np.arange(n, dtype=np.float64) / fs
    rng = np.random.default_rng(42)

    if sample_id == "gaming":
        # Rhythmic tactical footsteps (1.5-4.5 kHz bursts + low thud) + distant sub-bass ambience
        out = 0.04 * np.sin(2 * np.pi * 65.0 * t)
        for step_t in np.arange(0.25, duration_s, 0.45):
            idx0 = int(step_t * fs)
            ln = min(int(0.08 * fs), n - idx0)
            if ln <= 0:
                continue
            lt = np.arange(ln) / fs
            env = np.exp(-lt * 45.0)
            thump = 0.35 * np.sin(2 * np.pi * 110.0 * lt) * env
            gravel = 0.25 * rng.normal(0, 1, ln) * env * np.sin(2 * np.pi * 2600.0 * lt)
            out[idx0 : idx0 + ln] += thump + gravel
        # Alternate L/R panning steps
        pan = 0.5 + 0.38 * np.sin(2 * np.pi * 0.45 * t)
        return np.column_stack([out * (1.0 - pan * 0.6), out * (0.4 + pan * 0.6)]).astype(np.float32)

    if sample_id == "music":
        # Rich bassline + chord progression + crisp hi-hat ticks
        beat = (t * 2.0) % 1.0
        kick_env = np.exp(-beat * 18.0)
        kick = 0.42 * np.sin(2 * np.pi * (55.0 + 90.0 * np.exp(-beat * 35.0)) * t) * kick_env
        chord = (
            0.12 * np.sin(2 * np.pi * 220.0 * t)
            + 0.10 * np.sin(2 * np.pi * 277.18 * t)
            + 0.10 * np.sin(2 * np.pi * 329.63 * t)
            + 0.06 * np.sin(2 * np.pi * 659.25 * t)
        )
        hihat_env = np.exp(-((t * 4.0) % 1.0) * 55.0)
        hihat = 0.09 * rng.normal(0, 1, n) * hihat_env
        left = kick + chord * (1.0 + 0.15 * np.sin(2 * np.pi * 0.5 * t)) + hihat * 0.8
        right = kick + chord * (1.0 - 0.15 * np.sin(2 * np.pi * 0.5 * t)) + hihat * 1.1
        return np.column_stack([left, right]).astype(np.float32)

    if sample_id == "movie":
        # Deep cinematic sub swell + simulated midrange voice dialogue
        swell = 0.22 * np.sin(2 * np.pi * 52.0 * t) * (0.5 + 0.5 * np.sin(2 * np.pi * 0.25 * t))
        voice_f0 = 135.0 + 18.0 * np.sin(2 * np.pi * 2.4 * t)
        syllable = np.maximum(0.0, np.sin(2 * np.pi * 3.2 * t))
        dlg = (
            0.18 * np.sin(2 * np.pi * voice_f0 * t)
            + 0.12 * np.sin(2 * np.pi * 1200.0 * t)
            + 0.08 * np.sin(2 * np.pi * 2600.0 * t)
        ) * syllable
        return np.column_stack([swell + dlg * 0.95, swell * 0.9 + dlg * 1.0]).astype(np.float32)

    if sample_id in ("chat", "chatNoisy"):
        # Formant-like speech bursts + optional broadband fan/keyboard noise
        f0 = 150.0 + 25.0 * np.sin(2 * np.pi * 3.0 * t)
        cadence = (np.sin(2 * np.pi * 1.6 * t) > -0.2).astype(np.float64) * (0.55 + 0.45 * np.sin(2 * np.pi * 4.5 * t))
        speech = (
            0.22 * np.sin(2 * np.pi * f0 * t)
            + 0.14 * np.sin(2 * np.pi * 700.0 * t)
            + 0.10 * np.sin(2 * np.pi * 2200.0 * t)
        ) * cadence
        if sample_id == "chatNoisy":
            fan = 0.09 * rng.normal(0, 1, n) + 0.04 * np.sin(2 * np.pi * 120.0 * t)
            speech += fan
        return np.column_stack([speech, speech]).astype(np.float32)

    # virtualSurround: 360-degree rotating acoustic beacon
    angle = 2.0 * np.pi * 0.25 * t
    beacon = (
        0.25 * np.sin(2 * np.pi * 440.0 * t) + 0.12 * np.sin(2 * np.pi * 1320.0 * t)
    ) * (0.5 + 0.5 * np.sin(2 * np.pi * 2.0 * t))
    pan_l = 0.5 * (1.0 - np.sin(angle))
    pan_r = 0.5 * (1.0 + np.sin(angle))
    return np.column_stack([beacon * (0.25 + 0.75 * pan_l), beacon * (0.25 + 0.75 * pan_r)]).astype(np.float32)
