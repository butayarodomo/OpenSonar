"""Built-in & bundled 418 OpenSonar presets plus JSON import/export helpers."""

from __future__ import annotations

import json
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any

from .models import (
    DEFAULT_EQ_FREQS,
    FilterType,
    FormFactor,
    LoudnessType,
    VirtualAudioDevice,
    default_capture_config,
    default_render_config,
    sanitize_config_data,
)


def _resolve_presets_json() -> Path | None:
    p = Path(__file__).resolve().parent / "sonar_presets.json"
    return p if p.is_file() else None


def _build_eq(bands: list[tuple[float, float, float, str, bool]]) -> dict[str, Any]:
    eq: dict[str, Any] = {"enabled": True}
    for idx in range(1, 11):
        if idx - 1 < len(bands):
            freq, gain, q, ftype, en = bands[idx - 1]
        else:
            freq, gain, q, ftype, en = DEFAULT_EQ_FREQS[idx - 1], 0.0, 0.707, FilterType.PEAKING_EQ.value, False
        eq[f"filter{idx}"] = {
            "enabled": en,
            "frequency": float(freq),
            "gain": float(gain),
            "qFactor": float(q),
            "type": ftype,
        }
    return eq


def _render_preset(
    bands: list[tuple[float, float, float, str, bool]],
    *,
    bass: tuple[bool, float] = (False, 0.0),
    treble: tuple[bool, float] = (False, 0.0),
    voice: tuple[bool, float] = (False, 0.0),
    smart: tuple[bool, float, str] = (False, 0.0, LoudnessType.BALANCED.value),
    surround: bool = False,
    reverb_db: float = -6.0,
    form_factor: str = FormFactor.HEADPHONES.value,
) -> dict[str, Any]:
    cfg = default_render_config()
    cfg["parametricEQ"] = _build_eq(bands)
    cfg["bassBoostState"] = {"enabled": bass[0], "value": bass[1]}
    cfg["trebleBoostState"] = {"enabled": treble[0], "value": treble[1]}
    cfg["voiceClarityState"] = {"enabled": voice[0], "value": voice[1]}
    cfg["smartVolume"] = {"enabled": smart[0], "volumeLevel": smart[1], "loudness": smart[2]}
    cfg["virtualSurroundState"] = surround
    cfg["reverbGainDB"] = reverb_db
    cfg["formFactor"] = form_factor
    return cfg


def _capture_preset(
    bands: list[tuple[float, float, float, str, bool]],
    *,
    noise_cancel: tuple[bool, float] = (True, 0.85),
    noise_reduction: tuple[bool, float] = (False, 0.35),
    impact: tuple[bool, float] = (False, 0.5),
    gate: tuple[bool, float] = (True, -55.0),
    auto_gate: tuple[bool, float] = (False, 0.0),
    stabilizer: tuple[bool, float] = (True, 0.35),
    aec: bool = False,
) -> dict[str, Any]:
    cfg = default_capture_config()
    cfg["parametricEQ"] = _build_eq(bands)
    cfg["noiseCancelingState"] = {"enabled": noise_cancel[0], "value": noise_cancel[1]}
    cfg["noiseReductionState"] = {"enabled": noise_reduction[0], "value": noise_reduction[1]}
    cfg["impactNoiseReductionState"] = {"enabled": impact[0], "value": impact[1]}
    cfg["noiseGateState"] = {"enabled": gate[0], "value": gate[1]}
    cfg["automaticNoiseGateState"] = {"enabled": auto_gate[0], "value": auto_gate[1]}
    cfg["volumeStabilizerState"] = {"enabled": stabilizer[0], "value": stabilizer[1]}
    cfg["acousticEchoCancelingState"] = aec
    return cfg


_FLAT_RENDER_BANDS = [(f, 0.0, 0.707, FilterType.PEAKING_EQ.value, True) for f in DEFAULT_EQ_FREQS]

BUILTIN_PRESETS: list[dict[str, Any]] = [
    {
        "id": "builtin-game-flat",
        "name": "Flat (Reference)",
        "vad": VirtualAudioDevice.GAME.value,
        "isPreset": True,
        "isFavorite": False,
        "favoritePosition": -1,
        "data": _render_preset(_FLAT_RENDER_BANDS),
    },
    {
        "id": "builtin-chat-flat",
        "name": "Flat (Reference)",
        "vad": VirtualAudioDevice.CHAT_RENDER.value,
        "isPreset": True,
        "isFavorite": False,
        "favoritePosition": -1,
        "data": _render_preset(_FLAT_RENDER_BANDS),
    },
    {
        "id": "builtin-media-flat",
        "name": "Flat (Reference)",
        "vad": VirtualAudioDevice.MEDIA.value,
        "isPreset": True,
        "isFavorite": False,
        "favoritePosition": -1,
        "data": _render_preset(_FLAT_RENDER_BANDS),
    },
    {
        "id": "builtin-aux-flat",
        "name": "Flat (Reference)",
        "vad": VirtualAudioDevice.AUX.value,
        "isPreset": True,
        "isFavorite": False,
        "favoritePosition": -1,
        "data": _render_preset(_FLAT_RENDER_BANDS),
    },
    {
        "id": "builtin-mic-flat",
        "name": "Studio Flat",
        "vad": VirtualAudioDevice.CHAT_CAPTURE.value,
        "isPreset": True,
        "isFavorite": False,
        "favoritePosition": -1,
        "data": _capture_preset(
            [(35.0, 0.0, 0.707, FilterType.HIGH_PASS.value, True)],
            noise_cancel=(False, 0.0),
            noise_reduction=(False, 0.0),
            impact=(False, 0.0),
            gate=(False, -60.0),
            stabilizer=(False, 0.0),
        ),
    },
]


def load_bundled_presets() -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Load all 413 factory DSP profiles bundled in sonar_presets.json plus 5 flat defaults."""
    items = [deepcopy(x) for x in BUILTIN_PRESETS]
    selected: dict[str, str] = {
        VirtualAudioDevice.GAME.value: "builtin-game-flat",
        VirtualAudioDevice.CHAT_RENDER.value: "builtin-chat-flat",
        VirtualAudioDevice.MEDIA.value: "builtin-media-flat",
        VirtualAudioDevice.AUX.value: "builtin-aux-flat",
        VirtualAudioDevice.CHAT_CAPTURE.value: "builtin-mic-flat",
    }
    p = _resolve_presets_json()
    if p is not None:
        try:
            payload = json.loads(p.read_text(encoding="utf-8"))
            seen_ids = {x["id"] for x in items}
            for raw in payload.get("configs", []):
                cid = str(raw["id"])
                vad = str(raw["vad"])
                data = sanitize_config_data(vad, raw.get("data", {}))
                entry = {
                    "id": cid,
                    "name": str(raw.get("name") or "Custom"),
                    "vad": vad,
                    "isPreset": bool(raw.get("isPreset", True)),
                    "isFavorite": bool(raw.get("isFavorite", False)),
                    "favoritePosition": int(raw.get("favoritePosition", -1)),
                    "data": data,
                }
                if cid not in seen_ids:
                    items.append(entry)
                    seen_ids.add(cid)
            for k, v in (payload.get("selected") or {}).items():
                if v in seen_ids:
                    selected[k] = v
        except Exception:
            pass
    return items, selected


def export_sonar_payload(config_row: dict[str, Any]) -> dict[str, Any]:
    """Export config in Sonar-compatible shared schema format."""
    return {
        "metadata": {
            "name": config_row["name"],
            "author": "OpenSonar",
        },
        "data": {
            "virtualAudioDevice": config_row["vad"],
            "schemaVersion": config_row["data"].get("schemaVersion", 4),
            "data": deepcopy(config_row["data"]),
        },
    }


def parse_sonar_import_payload(payload: dict[str, Any], fallback_vad: str | None = None) -> tuple[str, str, dict[str, Any]]:
    """Accept either OpenSonar export wrapper or raw Sonar config JSON."""
    if "metadata" in payload and "data" in payload and isinstance(payload["data"], dict):
        inner = payload["data"]
        vad = inner.get("virtualAudioDevice") or fallback_vad or VirtualAudioDevice.GAME.value
        name = str(payload["metadata"].get("name") or "Imported Config")
        raw_cfg = inner.get("data") if isinstance(inner.get("data"), dict) else inner
    else:
        vad = str(payload.get("virtualAudioDevice") or fallback_vad or VirtualAudioDevice.GAME.value)
        name = str(payload.get("name") or "Imported Config")
        raw_cfg = payload.get("data") if isinstance(payload.get("data"), dict) else payload

    if vad not in {e.value for e in VirtualAudioDevice}:
        vad = VirtualAudioDevice.GAME.value
    return name, vad, sanitize_config_data(vad, raw_cfg)
