"""Integration tests for SonarStore, AudioManager, and redesigned Linux Pure Native Tkinter UI."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from opensonar.audio_manager import AudioManager
from opensonar.presets import export_sonar_payload, parse_sonar_import_payload
from opensonar.store import SonarStore
from opensonar.ui_tk import OpenSonarApp


class _FakeEv:
    def __init__(self, x=0, y=0, delta=0, state=0, x_root=0, y_root=0, widget=None):
        self.x = x
        self.y = y
        self.delta = delta
        self.state = state
        self.x_root = x_root
        self.y_root = y_root
        self.widget = widget


class TestStoreAndPureNativeUI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.store = SonarStore(self.db_path)
        self.audio = AudioManager(self.store)

    def tearDown(self):
        self.audio.shutdown()
        self.store.close()
        self.tmp.cleanup()

    def test_bundled_presets_crud_and_export_import(self):
        cfgs = self.store.list_configs()
        self.assertGreaterEqual(len(cfgs), 413)

        sel = self.store.get_selected_configs()["game"]
        created = self.store.create_config("Test Competitive", "game", sel["data"], select=True)
        cid = created["id"]

        created["data"]["parametricEQ"]["filter2"]["gain"] = 7.5
        updated = self.store.update_config(cid, created["data"])
        self.assertIsNotNone(updated)
        self.assertEqual(updated["data"]["parametricEQ"]["filter2"]["gain"], 7.5)

        self.audio.sync_dsps_from_store()
        curve = self.audio.get_eq_curve("game")
        self.assertEqual(len(curve["freqs"]), 220)

        exported = export_sonar_payload(updated)
        self.assertEqual(exported["metadata"]["name"], "Test Competitive")
        name, vad, data = parse_sonar_import_payload(exported)
        self.assertEqual(vad, "game")
        self.assertEqual(name, "Test Competitive")
        imported = self.store.create_config(name, vad, data, select=False)
        self.assertTrue(self.store.delete_config(cid))
        self.assertTrue(self.store.delete_config(imported["id"]))

    def test_mode_volumes_and_chatmix_roundtrip(self):
        self.store.set_kv("MODE", "stream")
        self.store.set_kv("CLASSIC_game_VOLUME", "0.650")
        self.store.set_kv("CLASSIC_game_MUTE", "true")
        self.store.set_kv("CHATMIX_BALANCE", "-0.500")

        vols = self.store.get_volume_snapshot()
        self.assertEqual(vols["mode"], "stream")
        self.assertAlmostEqual(vols["classic"]["channels"]["game"]["volume"], 0.65, places=3)
        self.assertTrue(vols["classic"]["channels"]["game"]["muted"])

        self.store.set_kv("MODE", "classic")
        self.store.set_kv("CLASSIC_game_VOLUME", "1.0")
        self.store.set_kv("CLASSIC_game_MUTE", "false")
        self.assertAlmostEqual(self.audio._effective_channel_gain("game"), 1.0, places=3)
        self.assertLess(self.audio._effective_channel_gain("chatRender"), 0.5)

    def test_redesigned_sidebar_ui_interactions(self):
        fake_sessions = [
            {
                "id": "42",
                "pid": 1234,
                "name": "Discord",
                "displayName": "Discord",
                "volume": 0.9,
                "muted": False,
                "deviceId": "0",
                "deviceName": "Speakers",
                "channel": "unassigned",
                "canMoveStream": True,
            }
        ]
        with patch.object(self.audio.backend, "list_sessions", return_value=fake_sessions), patch.object(
            self.audio.backend, "list_devices", return_value=[]
        ):
            app = OpenSonarApp(self.store, self.audio)
            try:
                app.root.update()
                # Fader drag updates store
                fader = app.classic_faders["game"]
                top, bot = fader._y_bounds()
                fader._on_pointer(_FakeEv(x=20, y=bot - 0.22 * (bot - top)))
                self.assertAlmostEqual(self.store.get_float("CLASSIC_game_VOLUME"), 0.22, places=2)
                fader._on_pointer(_FakeEv(x=20, y=bot - 0.88 * (bot - top)))
                self.assertAlmostEqual(self.store.get_float("CLASSIC_game_VOLUME"), 0.88, places=2)

                # Switch across all sidebar sections and verify quick preset chips populate
                for tab in ("game", "chatRender", "media", "aux", "chatCapture", "settings", "mixer"):
                    app.switch_tab(tab)
                    app.root.update()

                # Check EQ scroll non-hijack + Ctrl+Scroll Q-factor tuning + quick tone boost auto-enable
                app.switch_tab("game")
                app.root.update()
                self.assertEqual(len(app.quick_preset_chips_wrap.winfo_children()), 5)
                q0 = float(app.chan_eq._current_filter()["qFactor"])
                app.chan_eq._on_ctrl_wheel(_FakeEv(delta=120, state=0))
                self.assertEqual(float(app.chan_eq._current_filter()["qFactor"]), q0)
                app.chan_eq._on_ctrl_wheel(_FakeEv(delta=120, state=0x0004))
                self.assertGreater(float(app.chan_eq._current_filter()["qFactor"]), q0)

                # Spatial panel has zero overlap at 1280x860 & 960x700
                for geom in ("1280x860", "960x700"):
                    app.root.geometry(geom)
                    app.root.update()
                    radar = app.spatial_panel.radar
                    first_slider = app.spatial_panel.speaker_sliders["frontLeft"]
                    self.assertLessEqual(radar.winfo_rootx() + radar.winfo_width(), first_slider.winfo_rootx() + 2)

                # Drag & drop app routing board calls Linux pactl move_session_to_channel
                app.switch_tab("mixer")
                app.root.update()
                with patch.object(self.audio.backend, "move_session_to_channel", return_value=True) as mock_move:
                    lane_media = app.routing_board._lane_frames["media"]
                    drop_x = lane_media.winfo_rootx() + max(5, lane_media.winfo_width() // 2)
                    drop_y = lane_media.winfo_rooty() + max(5, lane_media.winfo_height() // 2)
                    app.routing_board._start_drag(_FakeEv(x_root=100, y_root=100), "42", 1234, "Discord", "Discord")
                    app.routing_board._drop_drag(_FakeEv(x_root=drop_x, y_root=drop_y))
                    app.root.update()
                    mock_move.assert_called_once_with("42", "media")
                    self.assertEqual(app.sessions[0]["channel"], "media")
            finally:
                app.close()


if __name__ == "__main__":
    unittest.main()
