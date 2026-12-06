"""Unit tests for OpenSonar DSP engine: RBJ biquads, pure-NumPy fallback, ChatMix, Render & Capture DSP."""

import unittest
from unittest.mock import patch

import numpy as np

from opensonar import dsp
from opensonar.models import FilterType, default_capture_config, default_render_config


class TestDSP(unittest.TestCase):
    def test_all_10_filter_types_and_curve(self):
        cfg = default_render_config()
        freqs = [60, 125, 250, 500, 1000, 2000, 4000, 8000, 12000, 16000]
        types = [f.value for f in FilterType]
        for idx, (f, ft) in enumerate(zip(freqs, types), start=1):
            cfg["parametricEQ"][f"filter{idx}"] = {
                "enabled": True,
                "frequency": float(f),
                "gain": 4.0 if idx % 2 else -3.0,
                "qFactor": 1.2,
                "type": ft,
            }
        sos = dsp.build_channel_sos(cfg, 48000.0)
        self.assertGreater(sos.shape[0], 0)
        curve = dsp.compute_eq_curve(cfg, fs=48000.0, points=128)
        self.assertEqual(len(curve["freqs"]), 128)
        self.assertEqual(len(curve["compositeDb"]), 128)
        self.assertEqual(len(curve["bandsDb"]), 10)
        self.assertTrue(all(np.isfinite(curve["compositeDb"])))

    def test_scipy_and_numpy_fallback_match(self):
        cfg = default_render_config()
        cfg["parametricEQ"]["filter2"]["gain"] = 6.0
        cfg["parametricEQ"]["filter7"]["gain"] = -4.5
        sos = dsp.build_channel_sos(cfg, 48000.0)
        x = np.random.default_rng(7).normal(0, 0.2, (512, 2))
        zi0 = np.zeros((sos.shape[0], 2, 2), dtype=np.float64)

        y_scipy, z_scipy = dsp._apply_sos_df2t(sos, x, zi0)
        with patch.object(dsp, "_HAS_SCIPY", False):
            y_np, z_np = dsp._apply_sos_df2t(sos, x, zi0)

        np.testing.assert_allclose(y_scipy, y_np, atol=1e-7)
        np.testing.assert_allclose(z_scipy, z_np, atol=1e-7)

    def test_chatmix_curve(self):
        g0, c0 = dsp.chatmix_gains(0.0)
        self.assertAlmostEqual(g0, 1.0)
        self.assertAlmostEqual(c0, 1.0)

        g_game, c_game = dsp.chatmix_gains(-1.0)
        self.assertAlmostEqual(g_game, 1.0)
        self.assertAlmostEqual(c_game, 0.0)

        g_chat, c_chat = dsp.chatmix_gains(1.0)
        self.assertAlmostEqual(g_chat, 0.0)
        self.assertAlmostEqual(c_chat, 1.0)

        g_mid, c_mid = dsp.chatmix_gains(-0.5)
        self.assertAlmostEqual(g_mid, 1.0)
        self.assertTrue(0.01 < c_mid < 0.5)

    def test_render_dsp_spatial_and_smart_volume(self):
        cfg = default_render_config()
        cfg["parametricEQ"]["filter2"]["gain"] = 5.0
        cfg["bassBoostState"] = {"enabled": True, "value": 3.0}
        cfg["smartVolume"] = {"enabled": True, "volumeLevel": 0.0, "loudness": "balanced"}
        cfg["virtualSurroundState"] = True
        cfg["reverbGainDB"] = -7.0

        proc = dsp.RenderDSPProcessor(48000.0)
        proc.update_config(cfg)
        t = np.arange(2048) / 48000.0
        stereo = np.column_stack([0.2 * np.sin(2 * np.pi * 440 * t), 0.2 * np.sin(2 * np.pi * 880 * t)]).astype(np.float32)
        out = proc.process(stereo)
        self.assertEqual(out.shape, (2048, 2))
        self.assertEqual(out.dtype, np.float32)
        self.assertTrue(np.all(np.isfinite(out)))
        self.assertGreater(np.sqrt(np.mean(out * out)), 0.01)

    def test_render_dsp_71_surround_8ch_downmix(self):
        cfg = default_render_config()
        cfg["virtualSurroundState"] = True
        proc = dsp.RenderDSPProcessor(48000.0)
        proc.update_config(cfg)
        ch8 = np.random.default_rng(11).normal(0, 0.1, (512, 8)).astype(np.float32)
        out = proc.process(ch8)
        self.assertEqual(out.shape, (512, 2))
        self.assertEqual(out.dtype, np.float32)
        self.assertTrue(np.all(np.isfinite(out)))
        self.assertGreater(np.sqrt(np.mean(out * out)), 0.01)

    def test_capture_dsp_denoise_reduces_stationary_noise(self):
        cfg = default_capture_config()
        cfg["noiseCancelingState"] = {"enabled": True, "value": 1.0}
        cfg["noiseGateState"] = {"enabled": True, "value": -40.0}
        cfg["impactNoiseReductionState"] = {"enabled": True, "value": 0.8}
        cfg["volumeStabilizerState"] = {"enabled": False, "value": 0.0}

        proc = dsp.CaptureDSPProcessor(48000.0)
        proc.update_config(cfg)
        rng = np.random.default_rng(99)
        noise = rng.normal(0, 0.005, 1024).astype(np.float32)
        for _ in range(15):
            out = proc.process(noise)
        self.assertTrue(np.all(np.isfinite(out)))
        self.assertLess(float(np.sqrt(np.mean(out * out))), float(np.sqrt(np.mean(noise * noise))))


if __name__ == "__main__":
    unittest.main()
