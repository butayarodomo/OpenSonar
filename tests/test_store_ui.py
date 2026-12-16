"""Integration tests for SonarStore, AudioManager, SteelSeries-style PyQt6 UI, and Tkinter fallback UI."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QPoint
from PyQt6.QtGui import QCloseEvent

from opensonar import __version__
import opensonar.app as app_mod
from opensonar import backend_linux, pulse_dsp
from opensonar.audio_manager import AudioManager
from opensonar.ipc import SingleInstanceServer, send_ipc_command
from opensonar.models import AudioDeviceInfo
from opensonar.presets import export_sonar_payload, parse_sonar_import_payload
from opensonar.store import SonarStore
from opensonar.ui_qt import OpenSonarQtApp
from opensonar.ui_qt.theme import best_text_on_gradient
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
        # Guarantee zero calls to the host's live PipeWire / PulseAudio session during tests
        self._p_pactl = patch.object(backend_linux, "_run_pactl", return_value=(127, ""))
        self._p_tool = patch.object(backend_linux, "_run_tool", return_value=(127, ""))
        self._p_lp = patch.object(pulse_dsp, "_load_libpulse", return_value=None)
        self._p_sd_am = patch("opensonar.audio_manager._HAS_SD", False)
        self._p_sd_be = patch("opensonar.backend_linux._HAS_SD", False)
        for p in (self._p_pactl, self._p_tool, self._p_lp, self._p_sd_am, self._p_sd_be):
            p.start()
            self.addCleanup(p.stop)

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

    def test_steelseries_sonar_qt_ui_interactions(self):
        fake_sessions = [
            {
                "id": "42",
                "pid": 1234,
                "name": "Discord",
                "displayName": "Discord",
                "volume": 0.9,
                "muted": False,
                "playing": True,
                "deviceId": "0",
                "deviceName": "Speakers",
                "channel": "unassigned",
                "canMoveStream": True,
            }
        ]
        fake_devices = [
            AudioDeviceInfo(id="alsa_out.headset", name="Arctis Nova Pro", data_flow="render", is_default=True),
            AudioDeviceInfo(id="alsa_out.hdmi", name="Monitor HDMI Audio", data_flow="render"),
            AudioDeviceInfo(id="alsa_in.mic", name="ClearCast Mic", data_flow="capture", channels=1, is_default=True),
        ]
        fake_activity = {
            "channels": {"master": True, "media": True, "game": False, "chatRender": False, "aux": False, "chatCapture": False},
            "sessions": {"42"},
        }
        pulse_state = {"ready": False, "channels": {}, "sessions": {}}
        with patch.object(self.audio.backend, "list_sessions", return_value=fake_sessions), patch.object(
            self.audio.backend, "list_devices", return_value=fake_devices
        ), patch.object(
            self.audio.backend, "get_active_audio_activity", return_value=fake_activity
        ), patch("opensonar.ui_qt.main_window.PulsePeakMeter") as MockPulse:
            pm = MockPulse.return_value
            pm.start.return_value = True
            pm.is_ready.side_effect = lambda: bool(pulse_state["ready"])
            pm.has_channel_stream.side_effect = lambda rk: bool(pulse_state["ready"])
            pm.has_session_stream.side_effect = lambda sid: bool(pulse_state["ready"]) and sid == "42"
            pm.snapshot.side_effect = lambda: dict(pulse_state)

            ui = OpenSonarQtApp(self.store, self.audio)
            try:
                ui.root.show()
                ui.app.processEvents()
                self.assertLessEqual(ui.root.width(), 1280)
                self.assertLessEqual(ui.root.height(), 800)

                # Verify no "Follow Master" / "Follow Default" remains anywhere
                for cmb in (
                    ui.classic_faders["game"].cmb_device,
                    ui.classic_faders["media"].cmb_device,
                    ui.classic_faders["chatCapture"].cmb_device,
                    ui.cmb_chan_device,
                    ui.cmb_mic_device,
                    ui.view_backup._vchips["media"][2],
                    ui.view_backup._vchips["chatCapture"][2],
                ):
                    texts = [cmb.itemText(i) for i in range(cmb.count())]
                    self.assertFalse(any("follow" in t.lower() for t in texts), f"Unexpected follow entry in {texts}")

                # Classic fader drag updates store asynchronously & responsively
                fader = ui.classic_faders["game"].fader
                top, bot = fader._y_bounds()
                fader._apply_y(bot - 0.25 * (bot - top))
                self.assertAlmostEqual(self.store.get_float("CLASSIC_game_VOLUME"), 0.25, places=2)
                fader._apply_y(bot - 0.85 * (bot - top))
                self.assertAlmostEqual(self.store.get_float("CLASSIC_game_VOLUME"), 0.85, places=2)

                # Live playing slider animation state on faders & app volume sliders (metadata fallback)
                with ui._activity_lock:
                    ui._live_channels = dict(fake_activity["channels"])
                    ui._live_sessions = set(fake_activity["sessions"])
                ui._tick_animations()
                self.assertTrue(ui.classic_faders["media"].fader._playing)
                self.assertFalse(ui.classic_faders["game"].fader._playing)
                self.assertIn("42", ui.routing_board._card_controls)
                self.assertTrue(ui.routing_board._card_controls["42"][0].track._playing)

                # Real-time PulsePeakMeter sync: loud audio pulses VU & glow, silence stops instantaneously
                pulse_state["ready"] = True
                pulse_state["channels"] = {"master": 0.62, "media": 0.62, "game": 0.0, "chatRender": 0.0, "aux": 0.0, "chatCapture": 0.0}
                pulse_state["sessions"] = {"42": 0.62}
                ui._tick_animations()
                self.assertTrue(ui.classic_faders["media"].fader._playing)
                self.assertGreater(ui.classic_faders["media"].fader._meter, 0.3)
                self.assertFalse(ui.classic_faders["game"].fader._playing)
                self.assertEqual(ui.classic_faders["game"].fader._meter, 0.0)
                self.assertTrue(ui.routing_board._card_controls["42"][0].track._playing)

                # When audio drops to zero (paused/silent), smoothed envelope decays cleanly off
                pulse_state["channels"] = {"master": 0.0, "media": 0.0, "game": 0.0, "chatRender": 0.0, "aux": 0.0, "chatCapture": 0.0}
                pulse_state["sessions"] = {"42": 0.0}
                for _ in range(18):
                    ui._tick_animations()
                self.assertFalse(ui.classic_faders["media"].fader._playing)
                self.assertLess(ui.classic_faders["media"].fader._meter, 0.01)
                self.assertFalse(ui.routing_board._card_controls["42"][0].track._playing)

                # Switch to Streamer mode and back
                ui.seg_mode.setValue("stream")
                ui._set_mode("stream")
                ui.app.processEvents()
                self.assertTrue(ui.stream_frame.isVisible())
                ui._set_mode("classic")
                ui.app.processEvents()
                self.assertTrue(ui.classic_frame.isVisible())

                # Switch across all top Sonar tabs
                for tab in ("game", "chatRender", "media", "aux", "chatCapture", "settings", "mixer"):
                    ui.switch_tab(tab)
                    ui.app.processEvents()

                # Game tab: quick preset chips, EQ Q scroll, and non-overlapping 7.1 Spatial radar
                ui.switch_tab("game")
                ui.app.processEvents()
                self.assertEqual(ui.quick_chips_lay.count(), 5)
                q0 = float(ui.chan_eq._current_filter()["qFactor"])
                ui.chan_eq._on_q_scrolled(ui.chan_eq._selected_band, 0.2)
                self.assertGreater(float(ui.chan_eq._current_filter()["qFactor"]), q0)

                radar = ui.spatial_panel.radar
                first_slider = ui.spatial_panel.speaker_sliders["frontLeft"]
                radar_right = radar.mapToGlobal(QPoint(radar.width(), 0)).x()
                slider_left = first_slider.mapToGlobal(QPoint(0, 0)).x()
                self.assertLessEqual(radar_right, slider_left + 2)

                # Compact 960x620 size keeps spatial radar & sliders non-overlapping too
                ui.root.resize(960, 620)
                ui.app.processEvents()
                radar_right_small = radar.mapToGlobal(QPoint(radar.width(), 0)).x()
                slider_left_small = first_slider.mapToGlobal(QPoint(0, 0)).x()
                self.assertLessEqual(radar_right_small, slider_left_small + 2)

                # Backup Device Switch: exclude HDMI output & verify store persistence
                ui.switch_tab("settings")
                ui.app.processEvents()
                ui.view_backup.render_panel["prio"].setCurrentRow(1)
                ui.view_backup._exclude_selected(True)
                self.assertIn("alsa_out.hdmi", self.store.get_json("EXCLUDED_DEVICES", []))

                # Individual per-channel physical routing: route Media to HDMI/Speakers while Game stays on headset
                with patch.object(self.audio.backend, "route_virtual_channel_to_device", return_value=True) as mock_route:
                    ui.switch_tab("mixer")
                    ui.app.processEvents()
                    media_cmb = ui.classic_faders["media"].cmb_device
                    idx_hdmi = media_cmb.findData("alsa_out.hdmi")
                    self.assertGreaterEqual(idx_hdmi, 0)
                    media_cmb.setCurrentIndex(idx_hdmi)
                    ui.app.processEvents()
                    mock_route.assert_called_with("media", "alsa_out.hdmi")
                    self.assertEqual(self.audio.get_channel_physical_devices().get("media"), "alsa_out.hdmi")
                    self.assertEqual(ui.view_backup._vchips["media"][2].currentData(), "alsa_out.hdmi")

                # Drag & drop app routing board calls Linux pactl move_session_to_channel
                ui.switch_tab("mixer")
                ui.app.processEvents()
                with patch.object(self.audio.backend, "move_session_to_channel", return_value=True) as mock_move:
                    lane_media = ui.routing_board._lane_frames["media"]
                    center = lane_media.mapToGlobal(QPoint(max(5, lane_media.width() // 2), max(5, lane_media.height() // 2)))
                    ui.routing_board._start_drag(100, 100, "42", 1234, "Discord", "Discord")
                    ui.routing_board._drop_drag(center.x(), center.y())
                    ui.app.processEvents()
                    mock_move.assert_called_once_with("42", "media")
                    self.assertEqual(ui.sessions[0]["channel"], "media")

                # Switching tabs controls include_mic cleanly (no background mic capture on Mixer)
                pm.sync_targets.reset_mock()
                ui.switch_tab("mixer")
                ui.app.processEvents()
                self.assertTrue(any(c.kwargs.get("include_mic") is False for c in pm.sync_targets.call_args_list))

                pm.sync_targets.reset_mock()
                ui.switch_tab("chatCapture")
                ui.app.processEvents()
                self.assertTrue(any(c.kwargs.get("include_mic") is True for c in pm.sync_targets.call_args_list))

                # Close event ([X] button) hides to background without stopping engine, pauses meter, and show_window restores it
                pm.pause.reset_mock()
                ev = QCloseEvent()
                ui.root.closeEvent(ev)
                self.assertFalse(ev.isAccepted())
                self.assertFalse(ui.root.isVisible())
                self.assertFalse(ui._closed)
                pm.pause.assert_called_once()
                ui.show_window()
                ui.app.processEvents()
                self.assertTrue(ui.root.isVisible())
                self.assertFalse(ui._closed)
            finally:
                ui.close()

    def test_fallback_self_heals_links_and_scrubs_internal_devices(self):
        self.store.set_kv("CHANNEL_PHYSICAL_DEVICES", {"chatCapture": "lordos_voice_isolation"})
        self.store.set_kv("SELECTED_CAPTURE_DEVICE", "lordos_voice_isolation")
        self.audio._scrub_invalid_saved_devices()
        self.assertEqual(self.store.get_json("CHANNEL_PHYSICAL_DEVICES", {}), {})
        self.assertEqual(self.audio.get_channel_physical_devices(), {})
        self.assertEqual(self.store.get_kv("SELECTED_CAPTURE_DEVICE"), "")

        devs = [
            AudioDeviceInfo(id="alsa_output.iec958", name="Digital S/PDIF", data_flow="render"),
            AudioDeviceInfo(id="bluez_output.headset", name="Baseus BA01", data_flow="render"),
            AudioDeviceInfo(id="alsa_input.mic", name="Built-in Analog Mic", data_flow="capture", channels=1),
        ]
        live_links = {
            "game": {"alsa_output.iec958"},
            "chatRender": {"alsa_output.iec958"},
            "media": {"alsa_output.iec958"},
            "aux": {"alsa_output.iec958"},
            "chatCapture": set(),
        }
        self.audio._bridge_active = True
        with patch.object(self.audio.backend, "list_devices", return_value=devs), patch.object(
            self.audio.backend, "get_virtual_channel_link_targets", return_value=live_links
        ), patch.object(self.audio.backend, "route_virtual_channel_to_device", return_value=True) as mock_route:
            self.assertEqual(self.audio._default_physical_device("render"), "bluez_output.headset")
            self.assertEqual(self.audio._default_physical_device("capture"), "alsa_input.mic")

            # Simulate one fallback check cycle directly
            devices = self.audio.backend.list_devices(include_virtual=False)
            render_ids = {d.id for d in devices if d.data_flow == "render"}
            cap_ids = {d.id for d in devices if d.data_flow == "capture"}
            for role in ("game", "chatRender", "media", "aux", "chatCapture"):
                avail = cap_ids if role == "chatCapture" else render_ids
                eff = self.audio.get_effective_channel_target(role, available_ids=avail)
                if eff and eff in avail and live_links.get(role) != {eff}:
                    self.audio.backend.route_virtual_channel_to_device(role, eff)

            mock_route.assert_any_call("media", "bluez_output.headset")
            mock_route.assert_any_call("game", "bluez_output.headset")
            mock_route.assert_any_call("chatCapture", "alsa_input.mic")

    def test_auto_device_change_rebinds_same_name_reconnect_and_os_default_switch(self):
        state = {
            "devs": [
                AudioDeviceInfo(id="alsa_output.pci.analog", name="Speakers", data_flow="render", is_default=False),
                AudioDeviceInfo(id="bluez_output.headset", name="Baseus BA01", data_flow="render", is_default=False),
                AudioDeviceInfo(id="alsa_input.mic", name="Analog Mic", data_flow="capture", channels=1, is_default=False),
            ],
            "pw": {
                "supported": True,
                "virtualSinks": {"OpenSonar_Game", "OpenSonar_Chat", "OpenSonar_Media", "OpenSonar_Aux"},
                "virtualMic": True,
                "preFaderRoles": {"game", "chatRender", "media", "aux"},
                "sinkNodeIds": {
                    "OpenSonar_Game": {10}, "OpenSonar_Chat": {11}, "OpenSonar_Media": {12}, "OpenSonar_Aux": {13},
                    "alsa_output.pci.analog": {20}, "bluez_output.headset": {30},
                },
                "sourceNodeIds": {"OpenSonar_Mic": {14}, "alsa_input.mic": {21}},
                "playbackLinked": {r: {"bluez_output.headset"} for r in ("game", "chatRender", "media", "aux")},
                "playbackInLinked": {"game", "chatRender", "media", "aux"},
                "captureInLinked": {"alsa_input.mic"},
                "captureOutLinked": True,
                "directBypassLinks": {r: set() for r in ("game", "chatRender", "media", "aux", "chatCapture")},
            },
            "targets": {r: "bluez_output.headset" for r in ("game", "chatRender", "media", "aux")} | {"chatCapture": "alsa_input.mic"},
        }
        rebind_calls = []
        ui_events = []
        self.audio.add_device_listener(lambda p: ui_events.append(p))
        self.audio._bridge_active = True
        self.audio._bridge_requested = True
        self.audio._pre_fader_roles = {"game", "chatRender", "media", "aux"}

        def fake_set_target(role, target_id, live_names=None, pre_fader=None, force_restart=False):
            rebind_calls.append((role, target_id, force_restart))
            state["targets"][role] = target_id
            return True

        with patch.object(self.audio.backend, "list_devices", side_effect=lambda include_virtual=True: list(state["devs"])), \
             patch.object(self.audio.backend, "inspect_dsp_pipewire_state", side_effect=lambda: dict(state["pw"])), \
             patch.object(self.audio.backend, "clear_direct_bypass_links"), \
             patch.object(self.audio._dsp_bridge, "is_supported", return_value=True), \
             patch.object(self.audio._dsp_bridge, "get_active_targets", side_effect=lambda: dict(state["targets"])), \
             patch.object(self.audio._dsp_bridge, "has_channel_pipe", return_value=True), \
             patch.object(self.audio._dsp_bridge, "channel_uptime", return_value=2.0), \
             patch.object(self.audio._dsp_bridge, "set_channel_target", side_effect=fake_set_target):
            # Initial baseline sync
            self.audio._sync_devices_and_routing()
            rebind_calls.clear()
            ui_events.clear()

            # 1) Same-name reconnect: bluez_output.headset gets new PipeWire node ID 31 and links dropped
            state["pw"]["sinkNodeIds"]["bluez_output.headset"] = {31}
            state["pw"]["playbackLinked"] = {r: set() for r in ("game", "chatRender", "media", "aux")}
            self.audio._sync_devices_and_routing()
            self.assertEqual(
                sorted((r, tgt, fr) for r, tgt, fr in rebind_calls),
                sorted((r, "bluez_output.headset", True) for r in ("aux", "chatRender", "game", "media")),
            )

            # Restore healthy links for node 31, then simulate user switching OS default physical sink to USB Headset
            rebind_calls.clear()
            state["pw"]["playbackLinked"] = {r: {"bluez_output.headset"} for r in ("game", "chatRender", "media", "aux")}
            state["devs"] = [
                AudioDeviceInfo(id="alsa_output.pci.analog", name="Speakers", data_flow="render", is_default=False),
                AudioDeviceInfo(id="bluez_output.headset", name="Baseus BA01", data_flow="render", is_default=False),
                AudioDeviceInfo(id="alsa_output.usb.headset", name="USB Gaming Headset", data_flow="render", is_default=True),
                AudioDeviceInfo(id="alsa_input.mic", name="Analog Mic", data_flow="capture", channels=1, is_default=False),
            ]
            state["pw"]["sinkNodeIds"]["alsa_output.usb.headset"] = {40}
            self.audio._sync_devices_and_routing()
            self.assertEqual(self.store.get_kv("SELECTED_OUTPUT_DEVICE"), "alsa_output.usb.headset")
            self.assertTrue(any(r == "game" and tgt == "alsa_output.usb.headset" for r, tgt, _ in rebind_calls))
            self.assertTrue(len(ui_events) >= 1)

    def test_qt_ui_auto_updates_device_combos_on_device_change_without_manual_refresh(self):
        dev_state = {
            "devs": [
                AudioDeviceInfo(id="alsa_output.speakers", name="Speakers", data_flow="render", is_default=True),
                AudioDeviceInfo(id="alsa_input.mic", name="Built-in Mic", data_flow="capture", channels=1, is_default=True),
            ]
        }
        with patch.object(self.audio.backend, "list_sessions", return_value=[]), \
             patch.object(self.audio.backend, "list_devices", side_effect=lambda include_virtual=True: list(dev_state["devs"])), \
             patch.object(self.audio.backend, "get_active_audio_activity", return_value={"channels": {}, "sessions": set()}), \
             patch("opensonar.ui_qt.main_window.PulsePeakMeter"):
            ui = OpenSonarQtApp(self.store, self.audio)
            try:
                ui.root.show()
                ui.app.processEvents()
                self.assertEqual(ui.classic_faders["master"].cmb_device.count(), 1)
                self.assertEqual(ui.classic_faders["master"].cmb_device.itemData(0), "alsa_output.speakers")

                # Physical audio device changes (USB headset + USB mic connected, speakers disconnected)
                dev_state["devs"] = [
                    AudioDeviceInfo(id="alsa_output.usb_headset", name="HyperX Cloud USB", data_flow="render", is_default=True),
                    AudioDeviceInfo(id="alsa_input.usb_mic", name="HyperX Cloud Mic", data_flow="capture", channels=1, is_default=True),
                ]
                self.audio._sync_devices_and_routing()
                ui.app.processEvents()

                # UI automatically reflects new physical output & mic without clicking Refresh Virtual Sinks
                self.assertEqual(ui.classic_faders["master"].cmb_device.itemData(0), "alsa_output.usb_headset")
                self.assertEqual(ui.classic_faders["game"].cmb_device.itemData(0), "alsa_output.usb_headset")
                self.assertEqual(ui.classic_faders["chatCapture"].cmb_device.itemData(0), "alsa_input.usb_mic")
                self.assertEqual(ui.cmb_chan_device.itemData(0), "alsa_output.usb_headset")
                self.assertEqual(ui.cmb_mic_device.itemData(0), "alsa_input.usb_mic")
            finally:
                ui.close()

    def test_auto_detect_normalizes_bluetooth_sink_and_catches_delayed_avrcp_drop(self):
        state = {
            "devs": [
                AudioDeviceInfo(id="alsa_input.mic", name="Analog Mic", data_flow="capture", channels=1, is_default=True),
            ],
            "pw": {
                "supported": True,
                "virtualSinks": {"OpenSonar_Game", "OpenSonar_Chat", "OpenSonar_Media", "OpenSonar_Aux"},
                "virtualMic": True,
                "preFaderRoles": {"game", "chatRender", "media", "aux"},
                "sinkNodeIds": {
                    "OpenSonar_Game": {10}, "OpenSonar_Chat": {11}, "OpenSonar_Media": {12}, "OpenSonar_Aux": {13},
                },
                "sourceNodeIds": {"OpenSonar_Mic": {14}, "alsa_input.mic": {21}},
                "sinkVolumes": {},
                "playbackLinked": {r: set() for r in ("game", "chatRender", "media", "aux")},
                "playbackInLinked": set(),
                "captureInLinked": {"alsa_input.mic"},
                "captureOutLinked": True,
                "directBypassLinks": {r: set() for r in ("game", "chatRender", "media", "aux", "chatCapture")},
            },
            "targets": {"chatCapture": "alsa_input.mic"},
        }
        norm_calls = []
        self.audio._bridge_active = True
        self.audio._bridge_requested = True
        self.audio._pre_fader_roles = {"game", "chatRender", "media", "aux"}

        def fake_set_target(role, target_id, live_names=None, pre_fader=None, force_restart=False):
            state["targets"][role] = target_id
            if role != "chatCapture":
                state["pw"]["playbackInLinked"].add(role)
                state["pw"]["playbackLinked"][role] = {target_id}
            return True

        def fake_ensure_unity(sink_name, *, min_ratio=0.99, known_state=None):
            norm_calls.append((sink_name, known_state))
            if known_state is not None and not known_state[1] and known_state[0] >= (min_ratio ** 3):
                return False
            state["pw"]["sinkVolumes"][sink_name] = (1.0, False)
            return True

        with patch.object(self.audio.backend, "list_devices", side_effect=lambda include_virtual=True: list(state["devs"])), \
             patch.object(self.audio.backend, "inspect_dsp_pipewire_state", side_effect=lambda: dict(state["pw"])), \
             patch.object(self.audio.backend, "clear_direct_bypass_links"), \
             patch.object(self.audio.backend, "ensure_physical_sink_unity", side_effect=fake_ensure_unity), \
             patch.object(self.audio._dsp_bridge, "is_supported", return_value=True), \
             patch.object(self.audio._dsp_bridge, "get_active_targets", side_effect=lambda: dict(state["targets"])), \
             patch.object(self.audio._dsp_bridge, "has_channel_pipe", side_effect=lambda rk: rk in state["targets"]), \
             patch.object(self.audio._dsp_bridge, "channel_uptime", return_value=2.0), \
             patch.object(self.audio._dsp_bridge, "set_channel_target", side_effect=fake_set_target):
            self.audio._sync_devices_and_routing()
            self.assertEqual(norm_calls, [])

            # Olike SF9 connects with WirePlumber/AVRCP initial volume 40% (0.064)
            state["devs"].append(
                AudioDeviceInfo(id="bluez_output.olike_sf9", name="Olike SF9", data_flow="render", is_default=False)
            )
            state["pw"]["sinkNodeIds"]["bluez_output.olike_sf9"] = {108}
            state["pw"]["sinkVolumes"]["bluez_output.olike_sf9"] = (0.064, False)

            self.audio._sync_devices_and_routing()
            self.assertEqual(state["targets"]["media"], "bluez_output.olike_sf9")
            self.assertEqual(norm_calls[-1], ("bluez_output.olike_sf9", (0.064, False)))
            self.assertEqual(state["pw"]["sinkVolumes"]["bluez_output.olike_sf9"], (1.0, False))

            # Delayed AVRCP volume sync drops Olike SF9 back to 40% within settle window -> healed to 100%
            norm_calls.clear()
            state["pw"]["sinkVolumes"]["bluez_output.olike_sf9"] = (0.064, False)
            self.audio._sync_devices_and_routing()
            self.assertEqual(norm_calls[-1], ("bluez_output.olike_sf9", (0.064, False)))
            self.assertEqual(state["pw"]["sinkVolumes"]["bluez_output.olike_sf9"], (1.0, False))

            # After settle window expires, manual speaker reduction is respected without fighting
            norm_calls.clear()
            self.audio._sink_unity_settle_until["bluez_output.olike_sf9"] = 0.0
            state["pw"]["sinkVolumes"]["bluez_output.olike_sf9"] = (0.216, False)
            self.audio._sync_devices_and_routing()
            self.assertEqual(norm_calls, [])
            self.assertEqual(state["pw"]["sinkVolumes"]["bluez_output.olike_sf9"], (0.216, False))

    def test_single_instance_ipc_server_commands(self):
        sock_path = Path(self.tmp.name) / "test-open-sonar.sock"
        events = []
        srv = SingleInstanceServer(
            on_show=lambda: events.append("SHOW"),
            on_quit=lambda: events.append("QUIT"),
            sock_path=sock_path,
            on_status=lambda: "HEADLESS",
            on_upgrade_bg=lambda: events.append("UPGRADE_BG"),
        )
        self.assertTrue(srv.start())
        try:
            self.assertEqual(send_ipc_command("PING", sock_path=sock_path), "PONG")
            self.assertEqual(send_ipc_command("STATUS", sock_path=sock_path), "HEADLESS")
            self.assertEqual(send_ipc_command("UPGRADE_BG", sock_path=sock_path), "OK")
            self.assertEqual(send_ipc_command("SHOW", sock_path=sock_path), "OK")
            self.assertEqual(send_ipc_command("QUIT", sock_path=sock_path), "OK")
            import time
            time.sleep(0.05)
            self.assertEqual(events, ["UPGRADE_BG", "SHOW", "QUIT"])
        finally:
            srv.stop()
            self.assertIsNone(send_ipc_command("PING", sock_path=sock_path, timeout=0.15))

    def test_autostart_display_env_detection(self):
        import os
        import socket
        from opensonar.app import _ensure_display_env

        rt = Path(self.tmp.name) / "rt"
        rt.mkdir()
        ws = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        ws_path = rt / "wayland-0"
        ws.bind(str(ws_path))
        xauth = rt / "lord-xauth.0"
        xauth.write_text("dummy", encoding="utf-8")
        try:
            clean_env = {"HOME": self.tmp.name, "XDG_RUNTIME_DIR": str(rt)}
            with patch.dict(os.environ, clean_env, clear=True):
                self.assertTrue(_ensure_display_env(wait_seconds=0.0))
                self.assertEqual(os.environ.get("WAYLAND_DISPLAY"), "wayland-0")
                self.assertEqual(os.environ.get("QT_QPA_PLATFORM"), "wayland;xcb")
                self.assertEqual(os.environ.get("XAUTHORITY"), str(xauth))
        finally:
            ws.close()

    def test_background_headless_upgrades_to_gui_on_display_or_show(self):
        import opensonar.app as app_mod

        sock_path = Path(self.tmp.name) / "upgrade-open-sonar.sock"
        db_path = Path(self.tmp.name) / "upgrade.db"
        display_state = {"ready": False}
        run_calls = []

        class FakeApp:
            def run(self, start_hidden=False):
                run_calls.append(bool(start_hidden))
                return 0

        def fake_ensure_display(wait_seconds=0.0):
            return display_state["ready"]

        def flip_display():
            import time
            time.sleep(0.1)
            display_state["ready"] = True
            send_ipc_command("UPGRADE_BG", sock_path=sock_path, timeout=0.4)

        import threading
        t = threading.Thread(target=flip_display, daemon=True)
        t.start()
        with patch.object(app_mod, "_ensure_display_env", side_effect=fake_ensure_display), patch.object(
            app_mod, "send_ipc_command", return_value=None
        ), patch.object(
            app_mod, "_create_ui_app", return_value=(FakeApp(), "qt")
        ), patch(
            "opensonar.ipc.default_socket_path", return_value=sock_path
        ), patch.object(
            app_mod.AudioManager, "start_virtual_bridge", return_value={"bridgeActive": True, "channels": {}}
        ):
            rc = app_mod.main(["--background", "--db", str(db_path)])
        t.join(timeout=2.0)
        self.assertEqual(rc, 0)
        self.assertEqual(run_calls, [True])

    def test_qt_layout_no_horizontal_overflow_or_text_clipping(self):
        from PyQt6.QtWidgets import QLabel, QPushButton
        from opensonar.ui_qt.main_window import OpenSonarQtApp
        from opensonar.ui_qt.widgets import ElidedButton, ElidedLabel

        fake_sessions = [
            {
                "id": "101",
                "pid": 1234,
                "name": "Counter-Strike 2 Global Offensive Client",
                "displayName": "Counter-Strike 2 Global Offensive Client",
                "volume": 0.85,
                "muted": False,
                "deviceId": "OpenSonar_Game",
                "deviceName": "OpenSonar_Game",
                "channel": "game",
                "canMoveStream": True,
            },
            {
                "id": "102",
                "pid": 2345,
                "name": "Discord Voice Engine Stereo",
                "displayName": "Discord Voice Engine Stereo",
                "volume": 0.9,
                "muted": False,
                "deviceId": "OpenSonar_Chat",
                "deviceName": "OpenSonar_Chat",
                "channel": "chatRender",
                "canMoveStream": True,
            },
            {
                "id": "103",
                "pid": 3456,
                "name": "Brave Browser Media Playback",
                "displayName": "Brave Browser Media Playback",
                "volume": 1.0,
                "muted": False,
                "deviceId": "OpenSonar_Media",
                "deviceName": "OpenSonar_Media",
                "channel": "media",
                "canMoveStream": True,
            },
        ]
        fake_devices = [
            AudioDeviceInfo(id="alsa_out.headset", name="Baseus BA01 Wireless Stereo Headset", data_flow="render", is_default=True),
            AudioDeviceInfo(id="alsa_out.hdmi", name="Built-in Digital Stereo HDMI Monitor", data_flow="render"),
            AudioDeviceInfo(id="alsa_in.mic", name="Built-in Audio Analog Stereo Microphone", data_flow="capture", channels=1, is_default=True),
        ]
        with patch.object(self.audio.backend, "list_sessions", return_value=fake_sessions), patch.object(
            self.audio.backend, "list_devices", return_value=fake_devices
        ), patch.object(
            self.audio.backend, "get_active_audio_activity", return_value={"channels": {}, "sessions": set()}
        ), patch("opensonar.ui_qt.main_window.PulsePeakMeter"):
            ui = OpenSonarQtApp(self.store, self.audio, allow_background=True)
            try:
                ui.root.show()
                ui.app.processEvents()
                for w_sz, h_sz in ((1220, 740), (960, 620)):
                    ui.root.resize(w_sz, h_sz)
                    for tab in ("mixer", "game", "chatCapture", "settings"):
                        ui.switch_tab(tab)
                        if tab == "mixer":
                            ui._set_mode("classic")
                        ui.app.processEvents()
                        self.assertEqual(
                            ui.scroll.horizontalScrollBar().maximum(),
                            0,
                            f"Horizontal overflow at {w_sz}x{h_sz} on tab={tab}",
                        )
                        for lbl in ui.root.findChildren(QLabel):
                            if not lbl.isVisible() or isinstance(lbl, ElidedLabel) or lbl.wordWrap():
                                continue
                            txt = lbl.text().strip()
                            if txt:
                                self.assertLessEqual(
                                    lbl.fontMetrics().horizontalAdvance(txt),
                                    lbl.contentsRect().width() + 2,
                                    f"Label clipped at {w_sz}x{h_sz} ({tab}): {txt!r}",
                                )
                        for btn in ui.root.findChildren(QPushButton):
                            if not btn.isVisible() or isinstance(btn, ElidedButton):
                                continue
                            if btn.text().strip():
                                self.assertGreaterEqual(
                                    btn.width(),
                                    btn.sizeHint().width() - 2,
                                    f"Button clipped at {w_sz}x{h_sz} ({tab}): {btn.text()!r}",
                                )
                    ui.switch_tab("mixer")
                    ui._set_mode("stream")
                    ui.app.processEvents()
                    self.assertEqual(
                        ui.scroll.horizontalScrollBar().maximum(),
                        0,
                        f"Horizontal overflow at {w_sz}x{h_sz} on Streamer mixer",
                    )
            finally:
                ui.close()

    def test_tkinter_fallback_ui_smoke(self):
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
                app.root.withdraw()
                app.root.update()
                fader = app.classic_faders["game"]
                top, bot = fader._y_bounds()
                fader._on_pointer(_FakeEv(x=20, y=bot - 0.22 * (bot - top)))
                self.assertAlmostEqual(self.store.get_float("CLASSIC_game_VOLUME"), 0.22, places=2)
                fader._toggle_mute()
                self.assertEqual(fader.lbl_pct.cget("text"), "MUTED")
                app.request_refresh()
                app._drain_cmd_queue()
                for tab in ("game", "chatRender", "media", "aux", "chatCapture", "settings", "mixer"):
                    app.switch_tab(tab)
                    app.root.update()
            finally:
                app.close()

    def test_mic_gain_independent_of_headphone_master_and_active_in_streamer_mode(self):
        # Muting or lowering Classic Master (headphones) must NOT mute or attenuate outgoing microphone
        self.store.set_kv_many({
            "MODE": "classic",
            "CLASSIC_MASTER_VOLUME": "0.25",
            "CLASSIC_MASTER_MUTE": "true",
            "CLASSIC_chatCapture_VOLUME": "0.90",
            "CLASSIC_chatCapture_MUTE": "false",
            "CLASSIC_game_VOLUME": "1.0",
            "CLASSIC_game_MUTE": "false",
        })
        self.assertEqual(self.audio._effective_channel_gain("game"), 0.0)
        self.assertAlmostEqual(self.audio._effective_channel_gain("chatCapture"), 0.90, places=3)

        # Switching to Streamer mode must keep chatCapture active via the streaming bus (not muted by monitoring sidetone off)
        self.store.set_kv("MODE", "stream")
        self.assertAlmostEqual(self.audio._effective_channel_gain("chatCapture"), 1.0, places=3)

    def test_linked_render_channel_volume_ratios_and_fallback_reboot_reset(self):
        self.store.set_kv_many({
            "IS_RENDER_LINK_ALL_ENABLED": "true",
            "CLASSIC_game_VOLUME": "0.800",
            "CLASSIC_media_VOLUME": "0.400",
            "CLASSIC_chatCapture_VOLUME": "1.000",
        })
        linked = self.audio.adjust_linked_render_volumes("classic", "game", 0.400, False)
        self.assertAlmostEqual(linked["game"], 0.40, places=2)
        self.assertAlmostEqual(linked["media"], 0.20, places=2)
        self.assertAlmostEqual(self.store.get_float("CLASSIC_media_VOLUME"), 0.20, places=2)
        self.assertAlmostEqual(self.store.get_float("CLASSIC_chatCapture_VOLUME"), 1.00, places=2)

        # Remember priority across restarts = false clears saved priority lists on AudioManager init
        db2 = Path(self.tmp.name) / "reboot_reset.db"
        st2 = SonarStore(db2)
        st2.set_kv_many({
            "IS_FALLBACK_ON_REBOOT_ENABLED": "false",
            "FALLBACK_DEVICES_RENDER": ["alsa_out.old"],
            "FALLBACK_DEVICES_CAPTURE": ["alsa_in.old"],
        })
        am2 = AudioManager(st2)
        try:
            self.assertEqual(st2.get_json("FALLBACK_DEVICES_RENDER", []), [])
            self.assertEqual(st2.get_json("FALLBACK_DEVICES_CAPTURE", []), [])
        finally:
            am2.shutdown()
            st2.close()

    def test_store_wal_corrupt_json_recovery_monotonic_favorites_and_import_validation(self):
        c1 = self.store.create_config("Fav A", "game", {}, select=False)
        c2 = self.store.create_config("Fav B", "game", {}, select=False)
        c3 = self.store.create_config("Fav C", "game", {}, select=False)
        r1 = self.store.set_favorite(c1["id"], True)
        r2 = self.store.set_favorite(c2["id"], True)
        self.store.set_favorite(c1["id"], False)
        r3 = self.store.set_favorite(c3["id"], True)
        self.assertNotEqual(r2["favoritePosition"], r3["favoritePosition"])
        # Re-favoriting an already-favorited item preserves its position
        r3_again = self.store.set_favorite(c3["id"], True)
        self.assertEqual(r3["favoritePosition"], r3_again["favoritePosition"])

        # Corrupt JSON in DB row falls back gracefully instead of crashing list_configs
        with self.store._lock:
            self.store._conn.execute("UPDATE configs SET data = '{corrupt' WHERE id = ?", (c1["id"],))
            self.store._conn.commit()
        loaded = next(x for x in self.store.list_configs("game") if x["id"] == c1["id"])
        self.assertIn("parametricEQ", loaded["data"])

        # Import validation handles lists, null metadata, and rejects primitives
        name, vad, _cfg = parse_sonar_import_payload([{"name": "Array Preset", "vad": "media", "data": {}}])
        self.assertEqual((name, vad), ("Array Preset", "media"))
        name2, vad2, _cfg2 = parse_sonar_import_payload({"metadata": None, "data": {"generalGain": 3.0}}, fallback_vad="aux")
        self.assertEqual(vad2, "aux")
        with self.assertRaises(ValueError):
            parse_sonar_import_payload("not-a-json-object")

    def test_ipc_non_owner_stop_never_deletes_live_socket_and_cli_version(self):
        sock_path = Path(self.tmp.name) / "owner-guard.sock"
        srv_a = SingleInstanceServer(on_show=lambda: None, on_quit=lambda: None, sock_path=sock_path)
        self.assertTrue(srv_a.start())
        try:
            srv_b = SingleInstanceServer(on_show=lambda: None, on_quit=lambda: None, sock_path=sock_path)
            self.assertFalse(srv_b.start())
            srv_b.stop()
            # Primary server A's socket must still exist and answer PING
            self.assertTrue(sock_path.exists())
            self.assertEqual(send_ipc_command("PING", sock_path=sock_path), "PONG")
        finally:
            srv_a.stop()
            self.assertFalse(sock_path.exists())

        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            with self.assertRaises(SystemExit) as cm:
                app_mod.main(["--version"])
        self.assertEqual(cm.exception.code, 0)
        self.assertIn(__version__, buf.getvalue())

    def test_contrast_helper_and_mic_studio_play_stop_toggle(self):
        # Dark purple (#9333EA -> #EC4899) gets crisp white text; bright cyan (#00C6FF -> #3B82F6) or emerald gets legible contrast
        self.assertEqual(best_text_on_gradient("#9333EA", "#EC4899"), "#FFFFFF")
        self.assertEqual(best_text_on_gradient("#FF2E63", "#FF6B35"), "#FFFFFF")

        with patch.object(self.audio.backend, "list_sessions", return_value=[]), patch.object(
            self.audio.backend, "list_devices", return_value=[]
        ), patch.object(
            self.audio.backend, "get_active_audio_activity", return_value={"channels": {}, "sessions": set()}
        ), patch("opensonar.ui_qt.main_window.PulsePeakMeter"):
            ui = OpenSonarQtApp(self.store, self.audio)
            try:
                ui.switch_tab("chatCapture")
                ui.app.processEvents()
                # Simulate active playback loop -> clicking Play button stops loop cleanly
                self.audio._mic_playback_active = True
                ui._sync_mic_studio_buttons()
                self.assertIn("Stop", ui.btn_mic_play.text())
                ui._play_mic_recording()
                self.assertFalse(self.audio._mic_playback_active)
                self.assertIn("Play", ui.btn_mic_play.text())
            finally:
                ui.close()

    def test_media_deep_bass_reapply_restores_eq_dsp_and_qt_widgets(self):
        from copy import deepcopy
        from opensonar.ui_qt.preset_dialog import PresetBrowserDialog

        media_cfgs = self.store.list_configs("media")
        deep_bass = next(c for c in media_cfgs if c["name"] == "Music: Deep Bass")
        deep_bass_id = deep_bass["id"]
        orig_data = deepcopy(deep_bass["data"])
        self.assertEqual(orig_data["parametricEQ"]["filter2"]["gain"], 6.0)
        self.assertEqual(orig_data["parametricEQ"]["filter3"]["gain"], 3.0)
        self.assertEqual(orig_data["parametricEQ"]["filter4"]["gain"], -2.5)
        self.assertEqual(orig_data["parametricEQ"]["filter9"]["gain"], 3.0)

        with patch.object(self.audio.backend, "list_sessions", return_value=[]), patch.object(
            self.audio.backend, "list_devices", return_value=[]
        ), patch.object(
            self.audio.backend, "get_active_audio_activity", return_value={"channels": {}, "sessions": set()}
        ), patch("opensonar.ui_qt.main_window.PulsePeakMeter"):
            ui = OpenSonarQtApp(self.store, self.audio)
            try:
                ui.root.show()
                ui.switch_tab("media")
                ui._activate_preset_id(deep_bass_id)
                ui.chan_eq.select_band(2)
                ui.app.processEvents()

                self.assertAlmostEqual(ui.chan_eq.sl_gain.value(), 6.0, places=2)
                self.assertAlmostEqual(ui.chan_eq.sl_freq.value(), 60.0, places=1)
                self.assertFalse(ui.selected_configs["media"]["isModified"])

                # 1) Modify EQ (Reset Flat + drag band 2 + tone + smart volume + spatial reverb) and flush
                ui.chan_eq.reset_flat()
                ui.chan_eq.sl_gain.setValue(-4.5, notify=True)
                ui.chan_eq.sl_freq.setValue(120.0, notify=True)
                ui._on_tone_knob("bassBoostState", True, 3.5)
                ui.sw_sv.setChecked(True, emit=True)
                ui.spatial_panel.sl_reverb.setValue(-12.0, notify=True)
                ui._flush_config_save()

                # Second edit AFTER flush verifies chan_eq._config stays bound (no detached dict aliasing)
                ui.chan_eq.select_band(3)
                ui.chan_eq.sl_gain.setValue(-5.0, notify=True)
                ui._flush_config_save()
                ui.chan_eq.select_band(2)
                ui.app.processEvents()

                self.assertTrue(ui.selected_configs["media"]["isModified"])
                self.assertIn("*", ui.btn_chan_preset.fullText())
                self.assertEqual(ui.selected_configs["media"]["data"]["parametricEQ"]["filter2"]["gain"], -4.5)
                self.assertEqual(ui.selected_configs["media"]["data"]["parametricEQ"]["filter3"]["gain"], -5.0)
                self.assertEqual(self.audio.render_dsps["media"]._config["parametricEQ"]["filter2"]["gain"], -4.5)
                self.assertEqual(self.audio.render_dsps["media"]._config["parametricEQ"]["filter3"]["gain"], -5.0)

                # Underlying factory preset row in SQLite configs table must NEVER be mutated
                db_deep_bass = next(c for c in self.store.list_configs("media") if c["id"] == deep_bass_id)
                self.assertEqual(db_deep_bass["data"], orig_data)

                # 2) Re-apply the ALREADY active preset directly via Quick Preset chip click
                chip_clicked = False
                for idx in range(ui.quick_chips_lay.count()):
                    w = ui.quick_chips_lay.itemAt(idx).widget()
                    if w is not None and w.fullText() == "Music: Deep Bass":
                        w.click()
                        chip_clicked = True
                        break
                self.assertTrue(chip_clicked, "Active preset chip should be available in Quick Presets")
                ui.app.processEvents()

                self.assertFalse(ui.selected_configs["media"]["isModified"])
                self.assertNotIn("*", ui.btn_chan_preset.fullText())
                self.assertEqual(ui.selected_configs["media"]["data"], orig_data)
                self.assertEqual(ui.chan_eq._config, orig_data)
                self.assertEqual(self.audio.render_dsps["media"]._config, orig_data)
                self.assertAlmostEqual(ui.chan_eq.sl_gain.value(), 6.0, places=2)
                self.assertAlmostEqual(ui.chan_eq.sl_freq.value(), 60.0, places=1)
                self.assertAlmostEqual(ui._tone_knobs["bassBoostState"].dial._value, 0.0, places=2)
                self.assertFalse(ui.sw_sv.isChecked())
                self.assertAlmostEqual(ui.spatial_panel.sl_reverb.value(), -6.0, places=2)

                # 3) Modify EQ again WITHOUT flushing (pending save timer active), then re-apply via PresetBrowserDialog
                ui.chan_eq.sl_gain.setValue(-7.0, notify=True)
                self.assertTrue(ui._save_timer.isActive())
                dlg = PresetBrowserDialog(
                    ui.root,
                    "media",
                    "Media",
                    self.store.list_configs("media"),
                    deep_bass_id,
                    on_select=ui._activate_preset_id,
                    on_toggle_fav=lambda _cid: None,
                    on_delete=lambda _cid: None,
                    selected_modified=True,
                )
                try:
                    self.assertEqual(dlg.btn_apply.text(), "Restore Preset")
                    dlg._apply_current()
                finally:
                    dlg.close()
                ui.app.processEvents()

                self.assertFalse(ui._save_timer.isActive())
                self.assertEqual(ui.selected_configs["media"]["data"], orig_data)
                self.assertAlmostEqual(ui.chan_eq.sl_gain.value(), 6.0, places=2)
                self.assertEqual(self.audio.render_dsps["media"]._config["parametricEQ"]["filter2"]["gain"], 6.0)
            finally:
                ui.close()

    def test_deep_bass_switch_away_and_back_restart_persistence_and_custom_snapshot(self):
        from copy import deepcopy

        media_cfgs = self.store.list_configs("media")
        deep_bass = next(c for c in media_cfgs if c["name"] == "Music: Deep Bass")
        punchy = next(c for c in media_cfgs if c["name"] == "Music: Punchy")
        orig_deep_bass = deepcopy(deep_bass["data"])

        self.store.select_config(deep_bass["id"])
        tweaked = deepcopy(orig_deep_bass)
        tweaked["parametricEQ"]["filter2"]["gain"] = -8.0
        tweaked["parametricEQ"]["filter9"]["gain"] = 0.0
        saved = self.store.save_active_config_data("media", tweaked)
        self.assertIsNotNone(saved)
        self.assertTrue(saved["isModified"])

        # Built-in factory presets cannot be overwritten via update_config either
        self.assertIsNone(self.store.update_config(deep_bass["id"], tweaked))

        # Simulate app restart without re-applying preset: live channel tweaks MUST persist
        self.audio.shutdown()
        self.store.close()
        self.store = SonarStore(self.db_path)
        self.audio = AudioManager(self.store)

        reloaded_media = self.store.get_selected_configs()["media"]
        self.assertEqual(reloaded_media["id"], deep_bass["id"])
        self.assertTrue(reloaded_media["isModified"])
        self.assertEqual(reloaded_media["data"]["parametricEQ"]["filter2"]["gain"], -8.0)
        self.assertEqual(self.audio.render_dsps["media"]._config["parametricEQ"]["filter2"]["gain"], -8.0)

        # Switch away to another preset and switch back -> Deep Bass MUST be 100% original factory EQ
        self.store.select_config(punchy["id"])
        self.assertEqual(self.store.get_selected_configs()["media"]["id"], punchy["id"])
        restored = self.store.select_config(deep_bass["id"])
        self.assertIsNotNone(restored)
        self.assertFalse(restored["isModified"])
        self.assertEqual(restored["data"], orig_deep_bass)
        self.audio.sync_dsps_from_store()
        self.assertEqual(self.audio.render_dsps["media"]._config, orig_deep_bass)

        # Saved custom presets also restore cleanly to their saved snapshot after live tweaks
        custom_data = deepcopy(orig_deep_bass)
        custom_data["parametricEQ"]["filter2"]["gain"] = 4.5
        custom = self.store.create_config("My Media Mix", "media", custom_data, select=True)
        custom_tweaked = deepcopy(custom["data"])
        custom_tweaked["parametricEQ"]["filter2"]["gain"] = -3.0
        self.store.save_active_config_data("media", custom_tweaked)
        self.assertEqual(self.store.get_selected_configs()["media"]["data"]["parametricEQ"]["filter2"]["gain"], -3.0)
        reapplied_custom = self.store.select_config(custom["id"])
        self.assertEqual(reapplied_custom["data"]["parametricEQ"]["filter2"]["gain"], 4.5)
        self.assertFalse(reapplied_custom["isModified"])

    def test_legacy_corrupted_builtin_presets_repaired_preserving_user_data(self):
        import json
        import sqlite3
        from copy import deepcopy

        legacy_db = Path(self.tmp.name) / "legacy_schema.db"
        st0 = SonarStore(legacy_db)
        media_cfgs = st0.list_configs("media")
        deep_bass = next(c for c in media_cfgs if c["name"] == "Music: Deep Bass")
        orig_deep_bass = deepcopy(deep_bass["data"])
        st0.select_config(deep_bass["id"])
        st0.set_favorite(deep_bass["id"], True)
        custom_data = deepcopy(orig_deep_bass)
        custom_data["parametricEQ"]["filter5"]["gain"] = 5.5
        custom = st0.create_config("User Favorite Custom", "media", custom_data, select=False)
        st0.set_kv("CLASSIC_media_VOLUME", "0.730")
        st0.set_kv("SELECTED_OUTPUT_DEVICE", "alsa_out.custom_dac")
        st0.close()

        # Simulate a legacy pre-migration SQLite DB without working_data column and with corrupted Deep Bass row
        corrupted = deepcopy(orig_deep_bass)
        for idx in (2, 3, 4, 9):
            corrupted["parametricEQ"][f"filter{idx}"]["gain"] = 0.0
        corrupted["reverbGainDB"] = -11.0
        conn = sqlite3.connect(str(legacy_db))
        try:
            conn.execute("UPDATE configs SET data = ? WHERE id = ?", (json.dumps(corrupted), deep_bass["id"]))
            conn.execute("ALTER TABLE selected_config RENAME TO selected_config_new")
            conn.execute("CREATE TABLE selected_config (vad TEXT PRIMARY KEY, config_id TEXT NOT NULL)")
            conn.execute("INSERT INTO selected_config (vad, config_id) SELECT vad, config_id FROM selected_config_new")
            conn.execute("DROP TABLE selected_config_new")
            conn.commit()
        finally:
            conn.close()

        # Re-open with current SonarStore -> migrates schema and repairs corrupted built-in rows safely
        st1 = SonarStore(legacy_db)
        try:
            repaired_row = next(c for c in st1.list_configs("media") if c["id"] == deep_bass["id"])
            self.assertEqual(repaired_row["data"], orig_deep_bass)
            self.assertTrue(repaired_row["isFavorite"])

            sel_media = st1.get_selected_configs()["media"]
            self.assertEqual(sel_media["id"], deep_bass["id"])
            self.assertEqual(sel_media["data"], orig_deep_bass)
            self.assertFalse(sel_media["isModified"])

            # Custom user preset and user settings are completely untouched
            reloaded_custom = next(c for c in st1.list_configs("media") if c["id"] == custom["id"])
            self.assertEqual(reloaded_custom["data"]["parametricEQ"]["filter5"]["gain"], 5.5)
            self.assertAlmostEqual(st1.get_float("CLASSIC_media_VOLUME"), 0.73, places=3)
            self.assertEqual(st1.get_kv("SELECTED_OUTPUT_DEVICE"), "alsa_out.custom_dac")
        finally:
            st1.close()

    def test_tkinter_preset_reapply_restores_eq_and_cancels_pending_save(self):
        from copy import deepcopy

        deep_bass = next(c for c in self.store.list_configs("media") if c["name"] == "Music: Deep Bass")
        orig_data = deepcopy(deep_bass["data"])

        with patch.object(self.audio.backend, "list_sessions", return_value=[]), patch.object(
            self.audio.backend, "list_devices", return_value=[]
        ):
            app = OpenSonarApp(self.store, self.audio)
            try:
                app.root.withdraw()
                app.switch_tab("media")
                app._activate_preset_id(deep_bass["id"])
                app.chan_eq.select_band(2)
                app.root.update()
                self.assertAlmostEqual(app.chan_eq.sl_gain.get_value(), 6.0, places=2)

                # Reset flat leaves a pending save timer; re-applying immediately cancels it and restores EQ
                app.chan_eq.reset_flat()
                self.assertIsNotNone(app._save_timer)
                self.assertAlmostEqual(app.chan_eq.sl_gain.get_value(), 0.0, places=2)

                app._activate_preset_id(deep_bass["id"])
                app.root.update()
                self.assertIsNone(app._save_timer)
                self.assertEqual(app.selected_configs["media"]["data"], orig_data)
                self.assertAlmostEqual(app.chan_eq.sl_gain.get_value(), 6.0, places=2)
                self.assertEqual(self.audio.render_dsps["media"]._config, orig_data)
            finally:
                app.close()


if __name__ == "__main__":
    unittest.main()
