"""Comprehensive verification suite for ampero2_dsp.dll."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import numpy as np

from dsp_wrapper import (
    AMPERO_NUM_SLOTS,
    LOOPER_CLEAR,
    LOOPER_PLAY,
    LOOPER_RECORD,
    LOOPER_STOP,
    ROUTE_PARALLEL_AB,
    ROUTE_SERIES,
    AmperoDSPEngine,
)

ROOT = Path(__file__).resolve().parents[2]
MP350_PRESETS = ROOT / "firmware" / "extracted_presets_mp350.json"
MP380_PRESETS = ROOT / "firmware" / "extracted_presets_mp380.json"
EXTRACTED_IRS = ROOT / "firmware" / "extracted_irs"


def make_guitar_like_signal(sr: float, duration_s: float = 0.5, freq: float = 220.0) -> np.ndarray:
    n = int(sr * duration_s)
    t = np.arange(n, dtype=np.float32) / np.float32(sr)
    sig = (
        0.35 * np.sin(2.0 * np.pi * freq * t)
        + 0.18 * np.sin(2.0 * np.pi * 2.0 * freq * t)
        + 0.10 * np.sin(2.0 * np.pi * 3.0 * freq * t)
        + 0.05 * np.sin(2.0 * np.pi * 4.0 * freq * t)
    ).astype(np.float32)
    env = np.minimum(1.0, t / 0.01) * np.exp(-t * 1.5)
    mono = (sig * env).astype(np.float32)
    return np.column_stack([mono, mono])


def assert_valid_audio(out: np.ndarray, label: str, require_nonzero: bool = True) -> float:
    assert out.ndim == 2 and out.shape[1] == 2, f"{label}: bad shape {out.shape}"
    assert np.all(np.isfinite(out)), f"{label}: NaN/Inf detected!"
    rms = float(np.sqrt(np.mean(out * out)))
    peak = float(np.max(np.abs(out)))
    if require_nonzero:
        assert rms > 1e-4, f"{label}: output near silent (rms={rms:.6f}, peak={peak:.6f})"
    return rms


def run_tests() -> None:
    print("=== Ampero II / II Stage Native DSP Engine Verification ===")
    mp350 = json.loads(MP350_PRESETS.read_text(encoding="utf-8"))
    mp380 = json.loads(MP380_PRESETS.read_text(encoding="utf-8"))
    ir_wavs = sorted(EXTRACTED_IRS.glob("*.wav"))
    assert len(ir_wavs) == 30, f"Expected 30 extracted IR WAVs, found {len(ir_wavs)}"

    with AmperoDSPEngine(sample_rate=48000.0) as dsp:
        # 1. Assets & dubshift module registration
        sharc_irs = dsp.get_sharc_ir_count()
        drum_samples = dsp.get_drum_sample_count()
        mods = dsp.get_dubshift_modules()
        print(f"[ASSETS] SHARC+ cab IRs: {sharc_irs}, Drum samples: {drum_samples}, Dubshift modules: {len(mods)}")
        assert sharc_irs == 3728, f"Expected 3728 SHARC+ cab IRs, got {sharc_irs}"
        assert drum_samples == 13, f"Expected 13 drum samples, got {drum_samples}"
        assert len(mods) == 26, f"Expected 26 dubshift modules, got {len(mods)}"

        # 2. MP-350 & MP-380 real factory presets @ 48 kHz and 44.1 kHz
        for sr in (48000.0, 44100.0):
            dsp.set_sample_rate(sr)
            sig = make_guitar_like_signal(sr, duration_s=0.25, freq=196.0)
            for tag, db in (("MP-350", mp350), ("MP-380", mp380)):
                for pidx in (0, 1, 2):
                    preset = db["presets"][pidx]
                    dsp.reset()
                    dsp.load_preset_dict(preset, scene_index=0)
                    out = dsp.process(sig)
                    rms = assert_valid_audio(out, f"{tag}[{pidx}:{preset['name']}]@{int(sr)}")
                    if sr == 48000.0 and pidx == 0:
                        slots_summary = [dsp.get_slot_info(i)["backend"] for i in range(AMPERO_NUM_SLOTS)
                                         if dsp.get_slot_info(i)["backend"] != "empty"]
                        print(f"[PRESET] {tag} '{preset['name']}' rms={rms:.4f} backends={slots_summary}")
            print(f"[SR] {int(sr)} Hz factory preset checks PASSED (MP-350 & MP-380)")

        # 3. Back to 48 kHz for targeted subsystem tests
        dsp.set_sample_rate(48000.0)
        sig48 = make_guitar_like_signal(48000.0, duration_s=0.25, freq=220.0)

        # 3a. SHARC+ cab IR loading
        dsp.reset()
        for i in range(AMPERO_NUM_SLOTS):
            dsp.set_slot_effect(i, 0xFFFFFFFF)
        dsp.set_slot_effect(0, (0x07 << 24) | 66)  # Teatime 800 amp
        dsp.set_slot_bypass(0, False)
        ok = dsp.load_sharc_cab_ir(42, slot_idx=1)
        assert ok, "Failed to load SHARC+ cab IR #42"
        out_cab = dsp.process(sig48)
        cab_rms = assert_valid_audio(out_cab, "SHARC cab IR #42")
        info1 = dsp.get_slot_info(1)
        print(f"[CAB IR] {info1['backend']} rms={cab_rms:.4f}")

        # 3b. Factory WAV IR loading
        ok_wav, err = dsp.load_ir_wav(ir_wavs[29], slot_idx=1)
        assert ok_wav, f"Failed to load WAV IR: {err}"
        out_wav = dsp.process(sig48)
        wav_rms = assert_valid_audio(out_wav, f"WAV IR {ir_wavs[29].name}")
        print(f"[WAV IR] {dsp.get_slot_info(1)['backend']} rms={wav_rms:.4f}")

        # 3c. Exercise ALL 26 dubshift module mappings across categories
        dsp.set_routing(ROUTE_SERIES)
        for i in range(AMPERO_NUM_SLOTS):
            dsp.set_slot_effect(i, 0xFFFFFFFF)
        test_eff_ids = [
            (0x03 << 24) | 0, (0x03 << 24) | 1, (0x03 << 24) | 2, (0x03 << 24) | 3, (0x03 << 24) | 4,
            (0x04 << 24) | 0, (0x04 << 24) | 1, (0x04 << 24) | 2, (0x04 << 24) | 3, (0x04 << 24) | 4,
            (0x04 << 24) | 5, (0x04 << 24) | 6,
            (0x05 << 24) | 0,
            (0x07 << 24) | 5, (0x07 << 24) | 30, (0x07 << 24) | 60, (0x07 << 24) | 90,
            (0x0B << 24) | 0, (0x0B << 24) | 1, (0x0B << 24) | 2, (0x0B << 24) | 3,
            (0x0C << 24) | 0, (0x0C << 24) | 1, (0x0C << 24) | 2, (0x0C << 24) | 3, (0x0C << 24) | 4,
        ]
        seen_backends = set()
        short_sig = make_guitar_like_signal(48000.0, duration_s=0.05, freq=330.0)
        for eid in test_eff_ids:
            dsp.set_slot_effect(0, eid)
            dsp.set_slot_bypass(0, False)
            out_m = dsp.process(short_sig)
            assert_valid_audio(out_m, f"eff 0x{eid:08x}")
            seen_backends.add(dsp.get_slot_info(0)["backend"])
        print(f"[MODULES] Verified {len(seen_backends)} distinct active FX backends cleanly")

        # 3d. Drum kit playback (zero guitar input -> non-zero output)
        dsp.reset()
        for i in range(AMPERO_NUM_SLOTS):
            dsp.set_slot_effect(i, 0xFFFFFFFF)
        dsp.set_drum(True, pattern=0, bpm=120.0, level=0.8)
        zero_in = np.zeros((24000, 2), dtype=np.float32)  # 0.5 s silence
        out_drum = dsp.process(zero_in)
        drum_rms = assert_valid_audio(out_drum, "DrumMachine playback")
        dsp.set_drum(False)
        print(f"[DRUM] 13-sample kit playback with zero input PASSED (rms={drum_rms:.4f})")

        # 3e. Looper record -> play round-trip
        dsp.reset()
        dsp.set_master_volume(1.0)
        t_lp = np.arange(12000, dtype=np.float32) / 48000.0
        loop_tone = (0.4 * np.sin(2.0 * np.pi * 440.0 * t_lp)).astype(np.float32)
        loop_in = np.column_stack([loop_tone, loop_tone])
        dsp.set_looper(LOOPER_RECORD, level=0.9)
        dsp.process(loop_in)
        dsp.set_looper(LOOPER_PLAY, level=0.9)
        st = dsp.get_looper_state()
        assert st["loop_len_sec"] > 0.24, f"Looper recorded too short: {st}"
        out_lp = dsp.process(np.zeros((12000, 2), dtype=np.float32))
        lp_rms = assert_valid_audio(out_lp, "Looper playback")
        dsp.set_looper(LOOPER_STOP)
        dsp.set_looper(LOOPER_CLEAR)
        print(f"[LOOPER] Record->Play round-trip PASSED (len={st['loop_len_sec']:.3f}s, rms={lp_rms:.4f})")

        # 3f. YIN Chromatic Tuner (440.0 Hz -> A4 ±2 cents)
        dsp.reset()
        t_tn = np.arange(12000, dtype=np.float32) / 48000.0
        sine_440 = (0.5 * np.sin(2.0 * np.pi * 440.0 * t_tn)).astype(np.float32)
        dsp.process(np.column_stack([sine_440, sine_440]))
        tuner = dsp.get_tuner()
        print(f"[TUNER] 440.0 Hz -> note={tuner['note']} freq={tuner['freq_hz']:.3f} Hz cents={tuner['cents']:+.2f} conf={tuner['confidence']:.3f}")
        assert tuner["note"] == "A4", f"Expected A4, got {tuner['note']}"
        assert abs(tuner["cents"]) <= 2.0, f"Tuner cents out of tolerance: {tuner['cents']}"

        # 3g. Parallel routing check + IPC check
        dsp.load_preset_dict(mp350["presets"][0], scene_index=0)
        dsp.set_routing(ROUTE_PARALLEL_AB, split_point=5, mix_a=0.8, mix_b=0.8, pan_a=-0.5, pan_b=0.5)
        out_par = dsp.process(sig48)
        assert_valid_audio(out_par, "Parallel AB routing")
        assert dsp.apply_dsp_ipc(0x3003000F) is True
        meters = dsp.get_meters()
        assert meters["out_rms"] > 1e-4, f"Meters reported silent output: {meters}"
        print(f"[ROUTING/IPC/METERS] Parallel A/B + IPC + Meters PASSED (out_rms={meters['out_rms']:.4f}, out_pk={meters['out_peak']:.4f})")

        # 3h. CPU benchmark: full factory preset @ 48 kHz in 32-sample blocks
        dsp.reset()
        dsp.load_preset_dict(mp350["presets"][0], scene_index=0)
        block = np.column_stack([
            (0.25 * np.sin(2.0 * np.pi * 220.0 * np.arange(32, dtype=np.float32) / 48000.0)).astype(np.float32),
            (0.25 * np.sin(2.0 * np.pi * 220.0 * np.arange(32, dtype=np.float32) / 48000.0)).astype(np.float32),
        ])
        num_blocks = 3000  # 2.0 seconds of audio in 32-sample blocks
        t0 = time.perf_counter()
        for _ in range(num_blocks):
            dsp.process(block)
        wall_s = time.perf_counter() - t0
        audio_s = (num_blocks * 32) / 48000.0
        wall_cpu_pct = (wall_s / audio_s) * 100.0
        internal_cpu_pct = dsp.get_cpu_load() * 100.0
        print(f"[BENCH] 48 kHz / 32-sample blocks ({audio_s:.1f}s audio): internal={internal_cpu_pct:.2f}% | wall(incl Python)={wall_cpu_pct:.2f}%")
        assert internal_cpu_pct < 20.0, f"Internal DSP CPU too high: {internal_cpu_pct:.2f}%"

    print("=== ALL DSP ENGINE TESTS PASSED ===")


if __name__ == "__main__":
    try:
        run_tests()
    except Exception as exc:
        print(f"TEST FAILED: {exc}", file=sys.stderr)
        raise
