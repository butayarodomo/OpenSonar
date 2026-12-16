"""Unit tests for Linux PipeWire / PulseAudio backend (mocked pactl)."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from opensonar import backend_linux, pulse_dsp, pulse_meter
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

    def test_loopback_denied_falls_back_to_pw_link_and_blocks_lordos_loop(self):
        pw_objs = [
            {
                "id": 92,
                "type": "PipeWire:Interface:Node",
                "info": {"props": {"media.class": "Audio/Sink", "node.name": "bluez_output.bt", "node.description": "Headset"}},
            },
            {
                "id": 38,
                "type": "PipeWire:Interface:Node",
                "info": {"props": {"media.class": "Audio/Source", "node.name": "lordos_voice_isolation", "node.description": "LordOS Noise Reduction"}},
            },
            {
                "id": 39,
                "type": "PipeWire:Interface:Node",
                "info": {"props": {"media.class": "Audio/Sink", "node.name": "lordos_voice_reference", "node.description": "LordOS Ref"}},
            },
            {
                "id": 64,
                "type": "PipeWire:Interface:Node",
                "info": {"props": {"media.class": "Audio/Source", "node.name": "alsa_input.mic", "node.description": "Analog Mic"}},
            },
        ]
        tool_calls = []

        def fake_pactl(args, timeout=3.0):
            if args == ["list", "short", "sinks"]:
                return 0, "1\tOpenSonar_Game\tPipeWire\n2\tOpenSonar_Chat\tPipeWire\n3\tOpenSonar_Media\tPipeWire\n4\tOpenSonar_Aux\tPipeWire\n92\tbluez_output.bt\tPipeWire\n39\tlordos_voice_reference\tPipeWire\n"
            if args == ["list", "short", "sources"]:
                return 0, "5\tOpenSonar_Mic\tPipeWire\n38\tlordos_voice_isolation\tPipeWire\n64\talsa_input.mic\tPipeWire\n"
            if args[:2] == ["load-module", "module-loopback"]:
                return 1, "Failure: Access denied\n"
            if args == ["info"]:
                return 0, "Default Sink: OpenSonar_Media\nDefault Source: OpenSonar_Mic\n"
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
            phys = be.list_devices(include_virtual=False)
            phys_ids = {d.id for d in phys}
            self.assertIn("bluez_output.bt", phys_ids)
            self.assertIn("alsa_input.mic", phys_ids)
            self.assertNotIn("lordos_voice_isolation", phys_ids)
            self.assertNotIn("lordos_voice_reference", phys_ids)

            self.assertFalse(be.route_virtual_channel_to_device("chatCapture", "lordos_voice_isolation"))

            res = be.setup_virtual_routing(target_sink="bluez_output.bt", target_source="alsa_input.mic")
            self.assertTrue(res["supported"])
            self.assertEqual(res["mode"], "pipewire-native")
            self.assertIn(("pw-link", ["OpenSonar_Game:monitor_FL", "bluez_output.bt:playback_FL"]), tool_calls)
            self.assertIn(("pw-link", ["alsa_input.mic:capture_FL", "OpenSonar_Mic:input_FL"]), tool_calls)

    def test_pw_relink_preserves_stream_monitor_links_and_inspects_targets(self):
        pw_objs = [
            {"id": 2064, "type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Audio/Sink", "node.name": "OpenSonar_Media"}}},
            {"id": 63, "type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Audio/Sink", "node.name": "alsa_output.iec958"}}},
            {"id": 92, "type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Audio/Sink", "node.name": "bluez_output.bt"}}},
            {"id": 140, "type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Stream/Input/Audio", "node.name": "OpenSonar"}}},
            {"id": 500, "type": "PipeWire:Interface:Link", "info": {"output-node-id": 2064, "input-node-id": 63}},
            {"id": 501, "type": "PipeWire:Interface:Link", "info": {"output-node-id": 2064, "input-node-id": 140}},
        ]
        tool_calls = []

        def fake_tool(cmd, args, timeout=3.0):
            tool_calls.append((cmd, args))
            if cmd == "pw-dump":
                return 0, json.dumps(pw_objs)
            return 0, ""

        be = backend_linux.LinuxAudioBackend()
        with patch("shutil.which", side_effect=lambda c: f"/usr/bin/{c}"), patch.object(
            backend_linux, "_run_tool", side_effect=fake_tool
        ):
            live_targets = be.get_virtual_channel_link_targets()
            self.assertEqual(live_targets["media"], {"alsa_output.iec958"})
            be._pw_relink_ports("OpenSonar_Media", "monitor", "bluez_output.bt", "playback", clear_outbound=True)
            self.assertIn(("pw-link", ["-d", "500"]), tool_calls)
            self.assertNotIn(("pw-link", ["-d", "501"]), tool_calls)
            self.assertIn(("pw-link", ["OpenSonar_Media:monitor_FL", "bluez_output.bt:playback_FL"]), tool_calls)

    def test_clear_direct_bypass_links_and_pre_fader_monitor(self):
        pw_objs = [
            {"id": 90, "type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Audio/Sink", "node.name": "OpenSonar_Media"}}},
            {"id": 104, "type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Audio/Source/Virtual", "node.name": "OpenSonar_Mic"}}},
            {"id": 119, "type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Audio/Sink", "node.name": "bluez_output.bt"}}},
            {"id": 64, "type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Audio/Source", "node.name": "alsa_input.mic"}}},
            {"id": 140, "type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Stream/Input/Audio", "node.name": "OpenSonar_DSP_In_media"}}},
            {"id": 141, "type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Stream/Output/Audio", "node.name": "OpenSonar_DSP_Out_chatCapture"}}},
            {"id": 500, "type": "PipeWire:Interface:Link", "info": {"output-node-id": 90, "input-node-id": 119}},
            {"id": 501, "type": "PipeWire:Interface:Link", "info": {"output-node-id": 90, "input-node-id": 140}},
            {"id": 502, "type": "PipeWire:Interface:Link", "info": {"output-node-id": 64, "input-node-id": 104}},
            {"id": 503, "type": "PipeWire:Interface:Link", "info": {"output-node-id": 141, "input-node-id": 104}},
        ]
        tool_calls = []

        def fake_tool(cmd, args, timeout=3.0):
            tool_calls.append((cmd, args))
            if cmd == "pw-dump":
                return 0, json.dumps(pw_objs)
            return 0, ""

        be = backend_linux.LinuxAudioBackend()
        with patch("shutil.which", side_effect=lambda c: f"/usr/bin/{c}"), patch.object(
            backend_linux, "_run_tool", side_effect=fake_tool
        ):
            updated = be.set_virtual_sink_monitor_volumes(False)
            self.assertEqual(updated, {"media"})
            self.assertTrue(any(c == "pw-cli" and "90" in a and "false" in " ".join(a) for c, a in tool_calls))

            tool_calls.clear()
            be.clear_direct_bypass_links({"media", "chatCapture"})
            self.assertIn(("pw-link", ["-d", "500"]), tool_calls)
            self.assertIn(("pw-link", ["-d", "502"]), tool_calls)
            self.assertNotIn(("pw-link", ["-d", "501"]), tool_calls)
            self.assertNotIn(("pw-link", ["-d", "503"]), tool_calls)

    def test_inspect_dsp_pipewire_state_detects_nodes_links_and_prefader(self):
        pw_objs = [
            {
                "id": 76,
                "type": "PipeWire:Interface:Node",
                "info": {
                    "props": {"media.class": "Audio/Sink", "node.name": "OpenSonar_Game"},
                    "params": {"Props": [{"params": ["monitor.channel-volumes", False]}]},
                },
            },
            {
                "id": 90,
                "type": "PipeWire:Interface:Node",
                "info": {
                    "props": {"media.class": "Audio/Sink", "node.name": "OpenSonar_Media"},
                    "params": {"Props": [{"params": ["monitor.channel-volumes", True]}]},
                },
            },
            {"id": 104, "type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Audio/Source/Virtual", "node.name": "OpenSonar_Mic"}}},
            {"id": 123, "type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Audio/Sink", "node.name": "bluez_output.bt"}}},
            {"id": 64, "type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Audio/Source", "node.name": "alsa_input.mic"}}},
            {"id": 136, "type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Stream/Input/Audio", "node.name": "OpenSonar_DSP_In_game"}}},
            {"id": 137, "type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Stream/Output/Audio", "node.name": "OpenSonar_DSP_Out_game"}}},
            {"id": 140, "type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Stream/Input/Audio", "node.name": "OpenSonar_DSP_In_chatCapture"}}},
            {"id": 141, "type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Stream/Output/Audio", "node.name": "OpenSonar_DSP_Out_chatCapture"}}},
            {"id": 500, "type": "PipeWire:Interface:Link", "info": {"output-node-id": 76, "input-node-id": 136}},
            {"id": 501, "type": "PipeWire:Interface:Link", "info": {"output-node-id": 137, "input-node-id": 123}},
            {"id": 502, "type": "PipeWire:Interface:Link", "info": {"output-node-id": 64, "input-node-id": 140}},
            {"id": 503, "type": "PipeWire:Interface:Link", "info": {"output-node-id": 141, "input-node-id": 104}},
        ]

        be = backend_linux.LinuxAudioBackend()
        with patch("shutil.which", return_value="/usr/bin/pw-dump"), patch.object(
            backend_linux, "_run_tool", return_value=(0, json.dumps(pw_objs))
        ):
            st = be.inspect_dsp_pipewire_state()
            self.assertTrue(st["supported"])
            self.assertEqual(st["virtualSinks"], {"OpenSonar_Game", "OpenSonar_Media"})
            self.assertTrue(st["virtualMic"])
            self.assertEqual(st["preFaderRoles"], {"game"})
            self.assertEqual(st["sinkNodeIds"]["bluez_output.bt"], {123})
            self.assertEqual(st["sourceNodeIds"]["alsa_input.mic"], {64})
            self.assertIn("game", st["playbackInLinked"])
            self.assertEqual(st["playbackLinked"]["game"], {"bluez_output.bt"})
            self.assertEqual(st["captureInLinked"], {"alsa_input.mic"})
            self.assertTrue(st["captureOutLinked"])

    def test_ensure_physical_sink_unity_and_sink_volumes_parsing(self):
        pw_objs = [
            {
                "id": 108,
                "type": "PipeWire:Interface:Node",
                "info": {
                    "props": {"media.class": "Audio/Sink", "node.name": "bluez_output.olike"},
                    "params": {"Props": [{"volume": 1.0, "mute": False, "channelVolumes": [0.064, 0.064]}]},
                },
            },
        ]
        be = backend_linux.LinuxAudioBackend()

        with patch("shutil.which", return_value="/usr/bin/pw-dump"), patch.object(
            backend_linux, "_run_tool", return_value=(0, json.dumps(pw_objs))
        ):
            st = be.inspect_dsp_pipewire_state()
            self.assertEqual(st["sinkVolumes"]["bluez_output.olike"], (0.064, False))

        # Skips virtual/internal sinks and already-unity sinks
        self.assertFalse(be.ensure_physical_sink_unity("OpenSonar_Media"))
        self.assertFalse(be.ensure_physical_sink_unity("lordos_voice_reference"))
        self.assertFalse(be.ensure_physical_sink_unity("bluez_output.olike", known_state=(1.0, False)))

        # pactl path: normalizes 40% (-23,88 dB locale format) & unmutes
        pactl_calls = []
        vol_state = {"pct": "40%", "mute": "yes"}

        def fake_pactl(args, timeout=3.0):
            pactl_calls.append(args)
            if args == ["get-sink-volume", "bluez_output.olike"]:
                return 0, f"Volume: front-left: 26214 /  {vol_state['pct']} / -23,88 dB,   front-right: 26214 /  {vol_state['pct']} / -23,88 dB\n"
            if args == ["get-sink-mute", "bluez_output.olike"]:
                return 0, f"Mute: {vol_state['mute']}\n"
            if args == ["set-sink-volume", "bluez_output.olike", "100%"]:
                vol_state["pct"] = "100%"
                return 0, ""
            if args == ["set-sink-mute", "bluez_output.olike", "0"]:
                vol_state["mute"] = "no"
                return 0, ""
            return 0, ""

        with patch("shutil.which", return_value="/usr/bin/pactl"), patch.object(
            backend_linux, "_run_pactl", side_effect=fake_pactl
        ):
            self.assertTrue(be.ensure_physical_sink_unity("bluez_output.olike", known_state=(0.064, False)))
            self.assertIn(["set-sink-volume", "bluez_output.olike", "100%"], pactl_calls)
            self.assertIn(["set-sink-mute", "bluez_output.olike", "0"], pactl_calls)
            pactl_calls.clear()
            self.assertFalse(be.ensure_physical_sink_unity("bluez_output.olike"))
            self.assertNotIn(["set-sink-volume", "bluez_output.olike", "100%"], pactl_calls)

        # wpctl fallback path when pactl is unavailable
        wp_calls = []

        def fake_which_no_pactl(cmd):
            return None if cmd == "pactl" else f"/usr/bin/{cmd}"

        def fake_tool(cmd, args, timeout=3.0):
            wp_calls.append((cmd, args))
            if cmd == "pw-dump":
                return 0, json.dumps(pw_objs)
            if cmd == "wpctl" and args == ["get-volume", "108"]:
                return 0, "Volume: 0.40 [MUTED]\n"
            return 0, ""

        with patch("shutil.which", side_effect=fake_which_no_pactl), patch.object(
            backend_linux, "_run_tool", side_effect=fake_tool
        ):
            self.assertTrue(be.ensure_physical_sink_unity("bluez_output.olike"))
            self.assertIn(("wpctl", ["set-volume", "108", "1.000"]), wp_calls)
            self.assertIn(("wpctl", ["set-mute", "108", "0"]), wp_calls)

    def test_special_char_device_names_escaped_and_loopback_module_cleanup(self):
        pactl_calls = []
        next_mid = {"id": 200}

        def fake_pactl(args, timeout=3.0):
            pactl_calls.append(args)
            if args[:2] == ["load-module", "module-loopback"]:
                next_mid["id"] += 1
                return 0, f"{next_mid['id']}\n"
            return 0, ""

        be = backend_linux.LinuxAudioBackend()
        with patch("shutil.which", side_effect=lambda c: "/usr/bin/pactl" if c == "pactl" else None), patch.object(
            backend_linux, "_run_pactl", side_effect=fake_pactl
        ):
            sink_with_spaces = 'alsa_output.usb-"Pro DAC" Stereo'
            self.assertTrue(be.route_virtual_channel_to_device("game", sink_with_spaces))
            self.assertEqual(len(be._module_ids), 1)
            lb_call = [c for c in pactl_calls if c[:2] == ["load-module", "module-loopback"]][-1]
            self.assertIn('sink="alsa_output.usb-\\"Pro DAC\\" Stereo"', lb_call)

            # Re-routing unloads previous module and removes its ID from _module_ids (no leak)
            self.assertTrue(be.route_virtual_channel_to_device("game", "alsa_output.speakers"))
            self.assertEqual(len(be._module_ids), 1)
            be.clear_direct_bypass_links({"game"})
            self.assertEqual(be._module_ids, [])

    def test_malformed_pipewire_pid_and_sounddevice_direction_matching(self):
        fake_sd_devs = [
            {"name": "Arctis Nova USB", "max_input_channels": 1, "max_output_channels": 0},
            {"name": "Arctis Nova USB", "max_input_channels": 0, "max_output_channels": 2},
        ]

        def fake_pactl(args, timeout=3.0):
            if args == ["info"]:
                return 0, "Default Sink: alsa_out.nova\nDefault Source: alsa_in.nova\n"
            if args == ["-f", "json", "list", "sinks"]:
                return 0, json.dumps([{"index": 1, "name": "alsa_out.nova", "description": "Arctis Nova USB"}])
            if args == ["-f", "json", "list", "sources"]:
                return 0, json.dumps([{"index": 2, "name": "alsa_in.nova", "description": "Arctis Nova USB"}])
            if args == ["-f", "json", "list", "sink-inputs"]:
                return 0, json.dumps([
                    {
                        "index": 55,
                        "sink": 1,
                        "mute": False,
                        "volume": {"front-left": {"value_percent": "100%"}},
                        "properties": {"application.name": "FlatpakGame", "application.process.id": "non_numeric_pid"},
                    }
                ])
            return 0, ""

        fake_sd = MagicMock()
        fake_sd.query_devices.return_value = fake_sd_devs

        be = backend_linux.LinuxAudioBackend()
        with patch("shutil.which", side_effect=lambda c: "/usr/bin/pactl" if c == "pactl" else None), patch.object(
            backend_linux, "_run_pactl", side_effect=fake_pactl
        ), patch.object(backend_linux, "_HAS_SD", True), patch.object(backend_linux, "sd", fake_sd, create=True):
            devs = be.list_devices()
            by_flow = {d.data_flow: d for d in devs}
            self.assertEqual(by_flow["capture"].backend_index, 0)
            self.assertEqual(by_flow["render"].backend_index, 1)

            sessions = be.list_sessions()
            self.assertEqual(len(sessions), 1)
            self.assertEqual(sessions[0]["pid"], 0)

    def test_filter_chain_respects_xdg_config_home_tone_stages_and_empty_eq_passthrough(self):
        be = backend_linux.LinuxAudioBackend()
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}):
                # 1) Disabled EQ still produces a valid loadable PipeWire copy node
                cfg_off = default_render_config()
                cfg_off["globalEnableState"] = False
                p_off = be.write_pipewire_filter_chain(cfg_off, role="../game")
                self.assertTrue(str(p_off).startswith(tmp))
                self.assertIn("label = copy", p_off.read_text(encoding="utf-8"))

                # 2) Bandpass + Tone Enhancers included cleanly
                cfg_on = default_render_config()
                cfg_on["parametricEQ"]["filter1"]["type"] = "bandPassPeakQ"
                cfg_on["bassBoostState"] = {"enabled": True, "value": 5.0}
                p_on = be.write_pipewire_filter_chain(cfg_on, role="game")
                txt_on = p_on.read_text(encoding="utf-8")
                self.assertIn("bq_bandpass", txt_on)
                self.assertIn("tone_bass", txt_on)

    def test_pulse_meter_restarts_cleanly_after_shutdown_and_capture_bridge_reaps_pw_cat(self):
        pm = pulse_meter.PulsePeakMeter()
        pm._started = True
        pm._ctx_failed = True
        pm._closed = False
        with patch.object(pm, "start", return_value=True) as mock_start:
            pm._restart_if_dead()
            self.assertFalse(pm._started)
            mock_start.assert_called_once()

        # _CaptureChannelBridge stops and reaps pw-cat if pw-link times out / fails
        fake_bridge = MagicMock()
        fake_bridge._lp = MagicMock()
        fake_bridge._ml = 1
        fake_bridge._ctx = 1
        fake_bridge._make_proplist.return_value = None
        fake_bridge._lp.pa_stream_new_with_proplist.return_value = 99
        fake_bridge._lp.pa_stream_connect_record.return_value = 0

        fake_proc = MagicMock()
        fake_proc.poll.return_value = None
        fake_proc.wait.side_effect = [subprocess.TimeoutExpired(cmd="pw-cat", timeout=1.0), 0]

        cpipe = pulse_dsp._CaptureChannelBridge(fake_bridge, "alsa_input.mic", MagicMock())
        with patch("shutil.which", return_value="/usr/bin/pw-cat"), patch(
            "subprocess.Popen", return_value=fake_proc
        ), patch("subprocess.run", side_effect=subprocess.TimeoutExpired(cmd="pw-link", timeout=1.5)), patch(
            "time.monotonic", side_effect=[0.0, 0.5, 2.5]
        ):
            self.assertFalse(cpipe.start())
            fake_proc.terminate.assert_called_once()
            fake_proc.kill.assert_called_once()
            self.assertEqual(fake_proc.wait.call_count, 2)


if __name__ == "__main__":
    unittest.main()
