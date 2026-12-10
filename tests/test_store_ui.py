"""Integration tests for SonarStore, AudioManager, SteelSeries-style PyQt6 UI, and Tkinter fallback UI."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PyQt6.QtCore import QPoint
from PyQt6.QtGui import QCloseEvent

from opensonar.audio_manager import AudioManager
from opensonar.ipc import SingleInstanceServer, send_ipc_command
from opensonar.models import AudioDeviceInfo
from opensonar.presets import export_sonar_payload, parse_sonar_import_payload
from opensonar.store import SonarStore
from opensonar.ui_qt import OpenSonarQtApp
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
                app.root.update()
                fader = app.classic_faders["game"]
                top, bot = fader._y_bounds()
                fader._on_pointer(_FakeEv(x=20, y=bot - 0.22 * (bot - top)))
                self.assertAlmostEqual(self.store.get_float("CLASSIC_game_VOLUME"), 0.22, places=2)
                for tab in ("game", "chatRender", "media", "aux", "chatCapture", "settings", "mixer"):
                    app.switch_tab(tab)
                    app.root.update()
            finally:
                app.close()


if __name__ == "__main__":
    unittest.main()
