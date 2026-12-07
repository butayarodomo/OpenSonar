"""Unit tests for Linux PipeWire / PulseAudio backend (mocked pactl)."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from opensonar import backend_linux
from opensonar.models import default_render_config


class TestLinuxBackend(unittest.TestCase):
    def test_setup_virtual_routing_and_session_move(self):
        calls = []

        def fake_run(args, timeout=3.0):
            calls.append(args)
            if args == ["list", "short", "sinks"]:
                return 0, "0\talsa_output.pci-0000.analog-stereo\tPipeWire\n"
            if args[:2] == ["load-module", "module-null-sink"]:
                return 0, "101\n"
            if args[:2] == ["load-module", "module-loopback"]:
                return 0, "102\n"
            if args == ["-f", "json", "list", "sink-inputs"]:
                return 0, json.dumps([
                    {
                        "index": 42,
                        "sink": 0,
                        "mute": False,
                        "volume": {"front-left": {"value_percent": "85%"}},
                        "properties": {"application.name": "Discord", "application.process.id": "1234"},
                    }
                ])
            if args == ["-f", "json", "list", "sinks"]:
                return 0, json.dumps([{"index": 0, "name": "alsa_output.pci-0000.analog-stereo"}])
            if args[:2] == ["move-sink-input", "42"]:
                return 0, ""
            return 0, ""

        be = backend_linux.LinuxAudioBackend()
        with patch("shutil.which", return_value="/usr/bin/pactl"), patch.object(backend_linux, "_run_pactl", side_effect=fake_run):
            res = be.setup_virtual_routing(target_sink="alsa_output.pci-0000.analog-stereo")
            self.assertTrue(res["supported"])
            self.assertIn("OpenSonar_Game", res["created"])
            self.assertIn("OpenSonar_Mic", res["created"])

            sessions = be.list_sessions()
            self.assertEqual(len(sessions), 1)
            self.assertEqual(sessions[0]["displayName"], "Discord")

            moved = be.move_session_to_channel("42", "chatRender")
            self.assertTrue(moved)
            self.assertIn(["move-sink-input", "42", "OpenSonar_Chat"], calls)

    def test_pipewire_native_fallback_without_pactl(self):
        pw_objs = [
            {
                "id": 45,
                "type": "PipeWire:Interface:Metadata",
                "props": {"metadata.name": "default"},
                "metadata": [{"key": "default.audio.sink", "value": {"name": "bluez_output.test"}}],
            },
            {
                "id": 92,
                "type": "PipeWire:Interface:Node",
                "info": {"props": {"media.class": "Audio/Sink", "node.name": "bluez_output.test", "node.description": "Headset"}},
            },
            {
                "id": 84,
                "type": "PipeWire:Interface:Node",
                "info": {"props": {"media.class": "Stream/Output/Audio", "application.name": "Brave", "application.process.id": 2804}, "params": {"Props": [{"mute": False, "channelVolumes": [1.0, 1.0]}]}},
            },
            {
                "id": 75,
                "type": "PipeWire:Interface:Link",
                "info": {"output-node-id": 84, "input-node-id": 92},
            },
        ]
        tool_calls = []

        def fake_which(cmd):
            if cmd == "pactl":
                return None
            return f"/usr/bin/{cmd}" if cmd in ("pw-dump", "pw-cli", "pw-link", "wpctl") else None

        def fake_tool(cmd, args, timeout=3.0):
            tool_calls.append((cmd, args))
            if cmd == "pw-dump":
                return 0, json.dumps(pw_objs)
            return 0, ""

        be = backend_linux.LinuxAudioBackend()
        with patch("shutil.which", side_effect=fake_which), patch.object(backend_linux, "_run_tool", side_effect=fake_tool):
            devs = be.list_devices()
            self.assertEqual(devs[0].id, "bluez_output.test")
            self.assertTrue(devs[0].is_default)

            sessions = be.list_sessions()
            self.assertEqual(sessions[0]["displayName"], "Brave")
            self.assertEqual(sessions[0]["channel"], "unassigned")

            res = be.setup_virtual_routing(target_sink="bluez_output.test")
            self.assertTrue(res["supported"])
            self.assertEqual(res["mode"], "pipewire-native")
            self.assertIn("OpenSonar_Game", res["created"])
            self.assertTrue(any(c == "pw-cli" for c, _ in tool_calls))

    def test_pactl_access_denied_falls_back_to_pipewire_native_and_filters_internal_streams(self):
        pw_objs = [
            {
                "id": 92,
                "type": "PipeWire:Interface:Node",
                "info": {"props": {"media.class": "Audio/Sink", "node.name": "bluez_output.test", "node.description": "Headset"}},
            },
        ]
        tool_calls = []

        def fake_pactl(args, timeout=3.0):
            if args[:2] == ["load-module", "module-null-sink"]:
                return 1, "Failure: Access denied\n"
            if args == ["list", "short", "sinks"]:
                return 0, "100\tOpenSonar_Game\tPipeWire\n"
            if args == ["list", "short", "sources"]:
                return 0, "100\tOpenSonar_Game.monitor\tPipeWire\n105\tOpenSonar_Mic\tPipeWire\n"
            if args == ["-f", "json", "list", "sink-inputs"]:
                return 0, json.dumps([
                    {"index": 40, "sink": 92, "mute": False, "volume": {}, "properties": {"node.name": "lordos_voice_playback", "node.virtual": "true"}},
                    {"index": 482, "sink": 92, "mute": False, "volume": {"front-left": {"value_percent": "100%"}}, "properties": {"application.name": "Brave", "application.process.id": "2804"}},
                ])
            if args == ["-f", "json", "list", "sinks"]:
                return 0, json.dumps([{"index": 92, "name": "bluez_output.test"}])
            return 0, ""

        def fake_tool(cmd, args, timeout=3.0):
            tool_calls.append((cmd, args))
            if cmd == "pw-dump":
                return 0, json.dumps(pw_objs)
            return 0, ""

        be = backend_linux.LinuxAudioBackend()
        with patch("shutil.which", side_effect=lambda c: f"/usr/bin/{c}"), patch.object(
            backend_linux, "_run_pactl", side_effect=fake_pactl
        ), patch.object(backend_linux, "_run_tool", side_effect=fake_tool):
            res = be.setup_virtual_routing(target_sink="bluez_output.test")
            self.assertTrue(res["supported"])
            self.assertEqual(res["mode"], "pipewire-native")
            self.assertTrue(any(c == "pw-cli" for c, _ in tool_calls))
            self.assertTrue(any(c == "pw-link" for c, _ in tool_calls))

            vstatus = be.discover_virtual_channels()
            self.assertTrue(vstatus["channels"]["chatCapture"]["bridgeReady"])

            sessions = be.list_sessions()
            self.assertEqual(len(sessions), 1)
            self.assertEqual(sessions[0]["displayName"], "Brave")
            self.assertEqual(sessions[0]["channel"], "unassigned")

            tool_calls.clear()
            routed = be.route_virtual_channel_to_device("media", "alsa_output.speakers")
            self.assertTrue(routed)
            self.assertIn(("pw-link", ["OpenSonar_Media:monitor_FL", "alsa_output.speakers:playback_FL"]), tool_calls)
            self.assertIn(("pw-link", ["OpenSonar_Media:monitor_FR", "alsa_output.speakers:playback_FR"]), tool_calls)

    def test_pipewire_filter_chain_generation(self):
        be = backend_linux.LinuxAudioBackend()
        cfg = default_render_config()
        cfg["parametricEQ"]["filter2"]["gain"] = 4.5
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(Path, "home", return_value=Path(tmp)):
                conf_path = be.write_pipewire_filter_chain(cfg, role="game")
                text = conf_path.read_text(encoding="utf-8")
                self.assertIn("libpipewire-module-filter-chain", text)
                self.assertIn("bq_peaking", text)
                self.assertIn("4.50", text)

    def test_active_audio_activity_and_mic_channel_volume(self):
        pactl_calls = []
        state = {"include_real": False}

        def fake_pactl(args, timeout=3.0):
            pactl_calls.append(args)
            if args == ["-f", "json", "list", "sinks"]:
                return 0, json.dumps([
                    {"index": 100, "name": "OpenSonar_Media", "state": "RUNNING", "mute": False},
                    {"index": 101, "name": "OpenSonar_Game", "state": "SUSPENDED", "mute": False},
                ])
            if args == ["-f", "json", "list", "sink-inputs"]:
                inputs = [
                    {
                        "index": 40,
                        "sink": 100,
                        "mute": False,
                        "corked": False,
                        "properties": {
                            "node.name": "lordos_voice_playback",
                            "node.passive": "true",
                            "node.virtual": "true",
                            "media.name": "Echo-Cancel Playback",
                        },
                    },
                ]
                if state["include_real"]:
                    inputs.extend([
                        {
                            "index": 77,
                            "sink": 100,
                            "mute": False,
                            "corked": False,
                            "volume": {"front-left": {"value_percent": "80%"}},
                            "properties": {"application.name": "Firefox", "application.process.id": "999"},
                        },
                        {
                            "index": 78,
                            "sink": 101,
                            "mute": False,
                            "corked": True,
                            "volume": {"front-left": {"value_percent": "100%"}},
                            "properties": {"application.name": "PausedApp", "application.process.id": "1000"},
                        },
                    ])
                return 0, json.dumps(inputs)
            if args == ["-f", "json", "list", "sources"]:
                return 0, json.dumps([
                    {"index": 105, "name": "OpenSonar_Mic", "state": "RUNNING", "mute": False},
                ])
            if args == ["-f", "json", "list", "source-outputs"]:
                souts = [
                    {
                        "index": 37,
                        "source": 105,
                        "mute": False,
                        "corked": False,
                        "properties": {"node.name": "lordos_voice_capture", "node.passive": "true", "node.virtual": "true"},
                    }
                ]
                if state["include_real"]:
                    souts.append({
                        "index": 91,
                        "source": 105,
                        "mute": False,
                        "corked": False,
                        "properties": {"application.name": "Discord"},
                    })
                return 0, json.dumps(souts)
            return 0, ""

        be = backend_linux.LinuxAudioBackend()
        with patch("shutil.which", side_effect=lambda c: "/usr/bin/pactl" if c == "pactl" else None), patch.object(
            backend_linux, "_run_pactl", side_effect=fake_pactl
        ):
            # When only internal/passive echo-cancel streams keep sinks/sources RUNNING, animation MUST stay idle
            idle_act = be.get_active_audio_activity()
            self.assertFalse(any(idle_act["channels"].values()))
            self.assertEqual(idle_act["sessions"], set())

            # Once real uncorked playback & mic recording streams are present, activity enables accurately
            state["include_real"] = True
            sessions = be.list_sessions()
            by_id = {s["id"]: s for s in sessions}
            self.assertTrue(by_id["77"]["playing"])
            self.assertFalse(by_id["78"]["playing"])

            act = be.get_active_audio_activity()
            self.assertTrue(act["channels"]["media"])
            self.assertTrue(act["channels"]["master"])
            self.assertTrue(act["channels"]["chatCapture"])
            self.assertFalse(act["channels"]["game"])
            self.assertEqual(act["sessions"], {"77"})

            pactl_calls.clear()
            be.apply_channel_volume("chatCapture", 0.5, False)
            self.assertIn(["set-source-volume", "OpenSonar_Mic", "50%"], pactl_calls)
            self.assertIn(["set-source-mute", "OpenSonar_Mic", "0"], pactl_calls)

            pactl_calls.clear()
            be.apply_channel_volume("media", 0.75, True)
            self.assertIn(["set-sink-volume", "OpenSonar_Media", "75%"], pactl_calls)
            self.assertIn(["set-sink-mute", "OpenSonar_Media", "1"], pactl_calls)


if __name__ == "__main__":
    unittest.main()
