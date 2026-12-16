"""SQLite persistence layer mirroring Sonar's configs, selected_config, and key_value tables."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import (
    ALL_ROLES,
    PLAYBACK_ROLES,
    ModeId,
    VirtualAudioDevice,
    clamp,
    default_capture_config,
    default_render_config,
    sanitize_config_data,
)
from .presets import load_bundled_presets


def get_default_data_dir() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    d = base / "OpenSonar"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class SonarStore:
    """Thread-safe SQLite store for configs, mixer volumes, ChatMix, routing, and fallback lists."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = Path(db_path) if db_path else get_default_data_dir() / "opensonar.db"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._closed = False
        self._conn = sqlite3.connect(str(self.db_path), timeout=10.0, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()
        self._seed_defaults()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._conn.close()

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")
            cur.execute("PRAGMA busy_timeout=5000;")
            cur.executescript(
                """
                CREATE TABLE IF NOT EXISTS key_value (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS configs (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    vad TEXT NOT NULL,
                    data TEXT NOT NULL,
                    schema_version INTEGER NOT NULL DEFAULT 4,
                    is_preset INTEGER NOT NULL DEFAULT 0,
                    is_favorite INTEGER NOT NULL DEFAULT 0,
                    favorite_position INTEGER NOT NULL DEFAULT -1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS selected_config (
                    vad TEXT PRIMARY KEY,
                    config_id TEXT NOT NULL,
                    working_data TEXT
                );
                """
            )
            sel_cols = {
                r["name"] for r in cur.execute("PRAGMA table_info(selected_config)").fetchall()
            }
            if "working_data" not in sel_cols:
                cur.execute("ALTER TABLE selected_config ADD COLUMN working_data TEXT;")
            self._conn.commit()

    def _seed_defaults(self) -> None:
        presets, defaults = load_bundled_presets()
        with self._lock:
            now = _utc_now()
            existing_rows = {
                r["id"]: r
                for r in self._conn.execute("SELECT id, vad, data, is_preset FROM configs").fetchall()
            }
            for p in presets:
                canonical_data = sanitize_config_data(p["vad"], p["data"])
                canonical_json = json.dumps(canonical_data)
                canonical_sv = int(canonical_data.get("schemaVersion", 4))
                existing = existing_rows.get(p["id"])
                if existing is None:
                    self._conn.execute(
                        """
                        INSERT INTO configs (id, name, vad, data, schema_version, is_preset, is_favorite, favorite_position, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            p["id"],
                            p["name"],
                            p["vad"],
                            canonical_json,
                            canonical_sv,
                            1 if p.get("isPreset", True) else 0,
                            1 if p.get("isFavorite", False) else 0,
                            int(p.get("favoritePosition", -1)),
                            now,
                            now,
                        ),
                    )
                elif p.get("isPreset", True) and bool(existing["is_preset"]):
                    # Repair legacy/corrupted built-in factory preset rows without touching favorites or custom presets.
                    if existing["data"] != canonical_json:
                        needs_repair = True
                        try:
                            parsed_existing = json.loads(existing["data"])
                            if isinstance(parsed_existing, dict) and parsed_existing == canonical_data:
                                needs_repair = False
                        except Exception:
                            needs_repair = True
                        if needs_repair:
                            self._conn.execute(
                                "UPDATE configs SET data = ?, schema_version = ?, updated_at = ? WHERE id = ?",
                                (canonical_json, canonical_sv, now, p["id"]),
                            )
            for vad, cid in defaults.items():
                if self._conn.execute("SELECT 1 FROM selected_config WHERE vad = ?", (vad,)).fetchone() is None:
                    self._conn.execute(
                        "INSERT INTO selected_config (vad, config_id, working_data) VALUES (?, ?, NULL)",
                        (vad, cid),
                    )

            kv_defaults = {
                "MODE": ModeId.CLASSIC.value,
                "CHATMIX_BALANCE": "0.0",
                "CLASSIC_MASTER_VOLUME": "1.0",
                "CLASSIC_MASTER_MUTE": "false",
                "DEVICE_OUT_PATH": "headphoneOut",
                "IS_FALLBACK_ENABLED": "true",
                "IS_FALLBACK_ON_REBOOT_ENABLED": "true",
                "IS_RENDER_LINK_ALL_ENABLED": "false",
                "STREAM_MONITORING_ENABLED": "true",
                "SELECTED_OUTPUT_DEVICE": "",
                "SELECTED_CAPTURE_DEVICE": "",
                "SELECTED_STREAM_OUTPUT_DEVICE": "",
                "VIRTUAL_BRIDGE_AUTOSTART": "true",
                "VIRTUAL_BINDINGS": json.dumps({}),
                "CHANNEL_PHYSICAL_DEVICES": json.dumps({}),
                "FALLBACK_DEVICES_RENDER": "[]",
                "FALLBACK_DEVICES_CAPTURE": "[]",
                "EXCLUDED_DEVICES": "[]",
                "APP_ROUTES": "{}",
                "KEYBOARD_SHORTCUTS": json.dumps({
                    "masterVolumeUp": "Ctrl+Alt+Up",
                    "masterVolumeDown": "Ctrl+Alt+Down",
                    "masterMute": "Ctrl+Alt+M",
                    "micMute": "Ctrl+Alt+Shift+M",
                    "chatMixGame": "Ctrl+Alt+Left",
                    "chatMixChat": "Ctrl+Alt+Right",
                }),
            }
            for role in ALL_ROLES:
                kv_defaults[f"CLASSIC_{role.value}_VOLUME"] = "1.0"
                kv_defaults[f"CLASSIC_{role.value}_MUTE"] = "false"
            for bus in ("streaming", "monitoring"):
                kv_defaults[f"STREAM_{bus}_MASTER_VOLUME"] = "1.0"
                kv_defaults[f"STREAM_{bus}_MASTER_MUTE"] = "false"
                for role in ALL_ROLES:
                    kv_defaults[f"STREAM_{bus}_{role.value}_VOLUME"] = "1.0"
                    kv_defaults[f"STREAM_{bus}_{role.value}_MUTE"] = "false"
                    kv_defaults[f"STREAM_{bus}_{role.value}_ENABLED"] = "true" if (bus == "monitoring" and role != VirtualAudioDevice.CHAT_CAPTURE) or (bus == "streaming") else "false"

            for k, v in kv_defaults.items():
                if self._conn.execute("SELECT 1 FROM key_value WHERE key = ?", (k,)).fetchone() is None:
                    self._conn.execute(
                        "INSERT INTO key_value (key, value, created_at, updated_at) VALUES (?, ?, ?, ?)",
                        (k, v, now, now),
                    )
            self._conn.commit()

    def get_kv(self, key: str, default: str = "") -> str:
        with self._lock:
            if self._closed:
                return default
            row = self._conn.execute("SELECT value FROM key_value WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else default

    def set_kv(self, key: str, value: Any) -> None:
        self.set_kv_many({key: value})

    def set_kv_many(self, updates: dict[str, Any]) -> None:
        if not updates:
            return
        now = _utc_now()
        rows = [
            (k, v if isinstance(v, str) else json.dumps(v), now, now)
            for k, v in updates.items()
        ]
        with self._lock:
            if self._closed:
                return
            with self._conn:
                self._conn.executemany(
                    """
                    INSERT INTO key_value (key, value, created_at, updated_at) VALUES (?, ?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                    """,
                    rows,
                )

    def get_bool(self, key: str, default: bool = False) -> bool:
        val = self.get_kv(key, "true" if default else "false").strip().lower()
        return val in ("true", "1", "yes")

    def get_float(self, key: str, default: float = 0.0) -> float:
        try:
            return float(self.get_kv(key, str(default)))
        except ValueError:
            return default

    def get_json(self, key: str, default: Any) -> Any:
        try:
            return json.loads(self.get_kv(key, ""))
        except Exception:
            return deepcopy(default)

    def _row_to_config(
        self,
        row: sqlite3.Row,
        selected_ids: set[str],
        working_data_raw: str | None = None,
    ) -> dict[str, Any]:
        vad = str(row["vad"])
        try:
            preset_data = json.loads(row["data"])
            if not isinstance(preset_data, dict):
                raise ValueError("Config data must be a JSON object")
        except Exception:
            preset_data = (
                default_capture_config()
                if vad == VirtualAudioDevice.CHAT_CAPTURE.value
                else default_render_config()
            )
        effective_data = preset_data
        is_modified = False
        if isinstance(working_data_raw, str) and working_data_raw.strip():
            try:
                parsed_working = json.loads(working_data_raw)
                if isinstance(parsed_working, dict):
                    effective_data = sanitize_config_data(vad, parsed_working)
                    is_modified = effective_data != sanitize_config_data(vad, preset_data)
            except Exception:
                effective_data = preset_data
                is_modified = False
        return {
            "id": row["id"],
            "name": row["name"],
            "vad": vad,
            "data": effective_data,
            "schemaVersion": row["schema_version"],
            "isPreset": bool(row["is_preset"]),
            "isFavorite": bool(row["is_favorite"]),
            "favoritePosition": row["favorite_position"],
            "isSelected": row["id"] in selected_ids,
            "isModified": is_modified,
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
        }

    def list_configs(self, vad: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if self._closed:
                return []
            sel = {r["config_id"] for r in self._conn.execute("SELECT config_id FROM selected_config").fetchall()}
            if vad:
                rows = self._conn.execute(
                    "SELECT * FROM configs WHERE vad = ? ORDER BY is_preset DESC, favorite_position ASC, name ASC",
                    (vad,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM configs ORDER BY vad ASC, is_preset DESC, favorite_position ASC, name ASC"
                ).fetchall()
            return [self._row_to_config(r, sel) for r in rows]

    def get_selected_configs(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            if self._closed:
                return {}
            rows = self._conn.execute(
                """
                SELECT s.vad AS sel_vad, s.working_data AS working_data, c.* FROM selected_config s
                JOIN configs c ON c.id = s.config_id
                """
            ).fetchall()
            sel = {r["id"] for r in rows}
            return {
                r["sel_vad"]: self._row_to_config(r, sel, working_data_raw=r["working_data"])
                for r in rows
            }

    def select_config(self, config_id: str) -> dict[str, Any] | None:
        with self._lock:
            if self._closed:
                return None
            row = self._conn.execute("SELECT * FROM configs WHERE id = ?", (config_id,)).fetchone()
            if row is None:
                return None
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO selected_config (vad, config_id, working_data)
                    VALUES (?, ?, NULL)
                    ON CONFLICT(vad) DO UPDATE SET config_id = excluded.config_id, working_data = NULL
                    """,
                    (row["vad"], config_id),
                )
            sel = {r["config_id"] for r in self._conn.execute("SELECT config_id FROM selected_config").fetchall()}
            return self._row_to_config(row, sel, working_data_raw=None)

    def save_active_config_data(self, vad: str, data: dict[str, Any]) -> dict[str, Any] | None:
        """Persist live channel DSP/EQ edits without mutating the underlying saved preset template."""
        with self._lock:
            if self._closed:
                return None
            row = self._conn.execute(
                """
                SELECT s.vad AS sel_vad, s.working_data AS working_data, c.* FROM selected_config s
                JOIN configs c ON c.id = s.config_id
                WHERE s.vad = ?
                """,
                (vad,),
            ).fetchone()
            if row is None:
                return None
            clean_data = sanitize_config_data(vad, data)
            base_cfg = self._row_to_config(row, {row["id"]}, working_data_raw=None)
            canonical_base = sanitize_config_data(vad, base_cfg["data"])
            working_json: str | None = None if clean_data == canonical_base else json.dumps(clean_data)
            with self._conn:
                self._conn.execute(
                    "UPDATE selected_config SET working_data = ? WHERE vad = ?",
                    (working_json, vad),
                )
            sel = {r["config_id"] for r in self._conn.execute("SELECT config_id FROM selected_config").fetchall()}
            return self._row_to_config(row, sel, working_data_raw=working_json)

    def create_config(self, name: str, vad: str, data: dict[str, Any], select: bool = True) -> dict[str, Any]:
        valid_vads = {r.value for r in ALL_ROLES}
        clean_vad = vad if vad in valid_vads else VirtualAudioDevice.GAME.value
        cid = str(uuid.uuid4())
        clean_data = sanitize_config_data(clean_vad, data)
        now = _utc_now()
        with self._lock:
            if self._closed:
                raise RuntimeError("SonarStore is closed")
            with self._conn:
                self._conn.execute(
                    """
                    INSERT INTO configs (id, name, vad, data, schema_version, is_preset, is_favorite, favorite_position, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, 0, 0, -1, ?, ?)
                    """,
                    (cid, (name or "").strip() or "Custom Preset", clean_vad, json.dumps(clean_data), int(clean_data.get("schemaVersion", 4)), now, now),
                )
                if select:
                    self._conn.execute(
                        """
                        INSERT INTO selected_config (vad, config_id, working_data)
                        VALUES (?, ?, NULL)
                        ON CONFLICT(vad) DO UPDATE SET config_id = excluded.config_id, working_data = NULL
                        """,
                        (clean_vad, cid),
                    )
            row = self._conn.execute("SELECT * FROM configs WHERE id = ?", (cid,)).fetchone()
            sel = {r["config_id"] for r in self._conn.execute("SELECT config_id FROM selected_config").fetchall()}
            return self._row_to_config(row, sel)

    def update_config(self, config_id: str, data: dict[str, Any], name: str | None = None) -> dict[str, Any] | None:
        with self._lock:
            if self._closed:
                return None
            row = self._conn.execute("SELECT * FROM configs WHERE id = ?", (config_id,)).fetchone()
            if row is None or row["is_preset"]:
                return None
            clean_data = sanitize_config_data(row["vad"], data)
            new_name = name.strip() if isinstance(name, str) and name.strip() else row["name"]
            now = _utc_now()
            with self._conn:
                self._conn.execute(
                    "UPDATE configs SET name = ?, data = ?, updated_at = ? WHERE id = ?",
                    (new_name, json.dumps(clean_data), now, config_id),
                )
                self._conn.execute(
                    "UPDATE selected_config SET working_data = NULL WHERE vad = ? AND config_id = ?",
                    (row["vad"], config_id),
                )
            updated = self._conn.execute("SELECT * FROM configs WHERE id = ?", (config_id,)).fetchone()
            sel = {r["config_id"] for r in self._conn.execute("SELECT config_id FROM selected_config").fetchall()}
            return self._row_to_config(updated, sel)

    def delete_config(self, config_id: str) -> bool:
        with self._lock:
            if self._closed:
                return False
            row = self._conn.execute("SELECT * FROM configs WHERE id = ?", (config_id,)).fetchone()
            if row is None or row["is_preset"]:
                return False
            with self._conn:
                self._conn.execute("DELETE FROM configs WHERE id = ?", (config_id,))
                sel_row = self._conn.execute("SELECT config_id FROM selected_config WHERE vad = ?", (row["vad"],)).fetchone()
                if sel_row and sel_row["config_id"] == config_id:
                    fallback = self._conn.execute(
                        "SELECT id FROM configs WHERE vad = ? ORDER BY is_preset DESC LIMIT 1", (row["vad"],)
                    ).fetchone()
                    if fallback:
                        self._conn.execute(
                            "UPDATE selected_config SET config_id = ?, working_data = NULL WHERE vad = ?",
                            (fallback["id"], row["vad"]),
                        )
            return True

    def set_favorite(self, config_id: str, is_favorite: bool) -> dict[str, Any] | None:
        with self._lock:
            if self._closed:
                return None
            row = self._conn.execute("SELECT * FROM configs WHERE id = ?", (config_id,)).fetchone()
            if row is None:
                return None
            if is_favorite:
                if bool(row["is_favorite"]) and int(row["favorite_position"]) >= 0:
                    pos = int(row["favorite_position"])
                else:
                    max_pos = self._conn.execute(
                        "SELECT COALESCE(MAX(favorite_position), -1) AS m FROM configs WHERE vad = ? AND is_favorite = 1",
                        (row["vad"],),
                    ).fetchone()["m"]
                    pos = int(max_pos) + 1
            else:
                pos = -1
            with self._conn:
                self._conn.execute(
                    "UPDATE configs SET is_favorite = ?, favorite_position = ? WHERE id = ?",
                    (1 if is_favorite else 0, pos, config_id),
                )
            updated = self._conn.execute("SELECT * FROM configs WHERE id = ?", (config_id,)).fetchone()
            sel = {r["config_id"] for r in self._conn.execute("SELECT config_id FROM selected_config").fetchall()}
            return self._row_to_config(updated, sel)

    def get_volume_snapshot(self) -> dict[str, Any]:
        classic_devices = {
            r.value: {
                "volume": clamp(self.get_float(f"CLASSIC_{r.value}_VOLUME", 1.0), 0.0, 1.0),
                "muted": self.get_bool(f"CLASSIC_{r.value}_MUTE", False),
            }
            for r in ALL_ROLES
        }
        stream_buses = {}
        for bus in ("streaming", "monitoring"):
            stream_buses[bus] = {
                "master": {
                    "volume": clamp(self.get_float(f"STREAM_{bus}_MASTER_VOLUME", 1.0), 0.0, 1.0),
                    "muted": self.get_bool(f"STREAM_{bus}_MASTER_MUTE", False),
                },
                "channels": {
                    r.value: {
                        "volume": clamp(self.get_float(f"STREAM_{bus}_{r.value}_VOLUME", 1.0), 0.0, 1.0),
                        "muted": self.get_bool(f"STREAM_{bus}_{r.value}_MUTE", False),
                        "enabled": self.get_bool(f"STREAM_{bus}_{r.value}_ENABLED", True),
                    }
                    for r in ALL_ROLES
                },
            }
        return {
            "mode": self.get_kv("MODE", ModeId.CLASSIC.value),
            "chatMix": round(clamp(self.get_float("CHATMIX_BALANCE", 0.0), -1.0, 1.0), 3),
            "classic": {
                "master": {
                    "volume": clamp(self.get_float("CLASSIC_MASTER_VOLUME", 1.0), 0.0, 1.0),
                    "muted": self.get_bool("CLASSIC_MASTER_MUTE", False),
                },
                "channels": classic_devices,
            },
            "stream": stream_buses,
            "streamMonitoringEnabled": self.get_bool("STREAM_MONITORING_ENABLED", True),
            "linkAllRenderEnabled": self.get_bool("IS_RENDER_LINK_ALL_ENABLED", False),
            "deviceOutPath": self.get_kv("DEVICE_OUT_PATH", "headphoneOut"),
        }
