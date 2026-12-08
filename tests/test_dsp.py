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

    def test_eq_tone_smart_volume_and_spatial_have_measurable_effects(self):
        fs = 48000.0
        t = np.arange(4096) / fs
        # Multi-tone stereo test signal: 80 Hz + 2800 Hz + 8000 Hz, panned slightly left
        sig_l = 0.08 * np.sin(2 * np.pi * 80 * t) + 0.08 * np.sin(2 * np.pi * 2800 * t) + 0.08 * np.sin(2 * np.pi * 8000 * t)
        sig_r = 0.08 * np.sin(2 * np.pi * 80 * t) + 0.03 * np.sin(2 * np.pi * 2800 * t) + 0.03 * np.sin(2 * np.pi * 8000 * t)
        stereo = np.column_stack([sig_l, sig_r]).astype(np.float32)

        def _band_mag(arr, hz):
            tail = arr[1024:, 0]
            spec = np.abs(np.fft.rfft(tail))
            freqs = np.fft.rfftfreq(len(tail), 1.0 / fs)
            idx = int(np.argmin(np.abs(freqs - hz)))
            return float(spec[idx])

        # Flat baseline
        proc_flat = dsp.RenderDSPProcessor(fs)
        proc_flat.update_config(default_render_config())
        out_flat = proc_flat.process(stereo)

        # 1. Parametric EQ boosts 2800 Hz when filter6 is boosted +10 dB
        cfg_eq = default_render_config()
        cfg_eq["parametricEQ"]["filter6"]["frequency"] = 2800.0
        cfg_eq["parametricEQ"]["filter6"]["gain"] = 10.0
        proc_eq = dsp.RenderDSPProcessor(fs)
        proc_eq.update_config(cfg_eq)
        out_eq = proc_eq.process(stereo)
        self.assertGreater(_band_mag(out_eq, 2800.0), _band_mag(out_flat, 2800.0) * 2.0)

        # 2. Tone Enhancers: Bass (80 Hz), Voice Clarity (2800 Hz), Treble (8000 Hz)
        cfg_tone = default_render_config()
        cfg_tone["bassBoostState"] = {"enabled": True, "value": 9.0}
        cfg_tone["voiceClarityState"] = {"enabled": True, "value": 9.0}
        cfg_tone["trebleBoostState"] = {"enabled": True, "value": 9.0}
        proc_tone = dsp.RenderDSPProcessor(fs)
        proc_tone.update_config(cfg_tone)
        out_tone = proc_tone.process(stereo)
        self.assertGreater(_band_mag(out_tone, 80.0), _band_mag(out_flat, 80.0) * 1.8)
        self.assertGreater(_band_mag(out_tone, 2800.0), _band_mag(out_flat, 2800.0) * 1.8)
        self.assertGreater(_band_mag(out_tone, 8000.0), _band_mag(out_flat, 8000.0) * 1.8)

        # 3. Smart Volume Soft (-27 dB) vs Extreme (-9 dB), plus Output Gain stays active
        cfg_sv_soft = default_render_config()
        cfg_sv_soft["smartVolume"] = {"enabled": True, "volumeLevel": 0.0, "loudness": "soft"}
        proc_soft = dsp.RenderDSPProcessor(fs)
        proc_soft.update_config(cfg_sv_soft)
        for _ in range(8):
            out_soft = proc_soft.process(stereo)

        cfg_sv_ext = default_render_config()
        cfg_sv_ext["smartVolume"] = {"enabled": True, "volumeLevel": 0.0, "loudness": "extreme"}
        proc_ext = dsp.RenderDSPProcessor(fs)
        proc_ext.update_config(cfg_sv_ext)
        for _ in range(8):
            out_ext = proc_ext.process(stereo)
        self.assertGreater(float(np.sqrt(np.mean(out_ext * out_ext))), float(np.sqrt(np.mean(out_soft * out_soft))) * 2.0)

        cfg_sv_gain = default_render_config()
        cfg_sv_gain["smartVolume"] = {"enabled": True, "volumeLevel": 0.0, "loudness": "soft"}
        cfg_sv_gain["generalGain"] = 6.0
        proc_gain = dsp.RenderDSPProcessor(fs)
        proc_gain.update_config(cfg_sv_gain)
        for _ in range(8):
            out_gain = proc_gain.process(stereo)
        self.assertGreater(float(np.sqrt(np.mean(out_gain * out_gain))), float(np.sqrt(np.mean(out_soft * out_soft))) * 1.5)

        # 4. Spatial Audio: reverb tail after impulse & LFE subWoofer boost & sideLeft/sideRight balance
        impulse = np.zeros((2048, 2), dtype=np.float32)
        impulse[0, 0] = 0.8
        proc_sp_off = dsp.RenderDSPProcessor(fs)
        proc_sp_off.update_config(default_render_config())
        out_sp_off = proc_sp_off.process(impulse)

        cfg_sp = default_render_config()
        cfg_sp["virtualSurroundState"] = True
        cfg_sp["reverbGainDB"] = -3.0
        cfg_sp["virtualSurroundChannels"]["subWoofer"]["gain"] = 9.0
        cfg_sp["virtualSurroundChannels"]["sideLeft"]["gain"] = 9.0
        cfg_sp["virtualSurroundChannels"]["sideRight"]["gain"] = -9.0
        proc_sp = dsp.RenderDSPProcessor(fs)
        proc_sp.update_config(cfg_sp)
        out_sp = proc_sp.process(impulse)
        self.assertAlmostEqual(float(np.sqrt(np.mean(out_sp_off[1400:] ** 2))), 0.0, places=5)
        self.assertGreater(float(np.sqrt(np.mean(out_sp[1400:] ** 2))), 0.0005)
        out_sp_stereo = proc_sp.process(stereo)
        self.assertGreater(_band_mag(out_sp_stereo, 80.0), _band_mag(out_flat, 80.0) * 1.2)


if __name__ == "__main__":
    unittest.main()
