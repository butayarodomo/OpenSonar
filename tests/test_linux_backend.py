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


if __name__ == "__main__":
    unittest.main()
