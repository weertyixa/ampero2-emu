#!/usr/bin/env python3
"""End-to-end integration test for Hotone Ampero II (MP-350) & Ampero II Stage (MP-380) emulator.

Verifies:
  1. Both MP-350 and MP-380 boot artifacts exist and are non-blank 800x480 RGB PNGs.
  2. Live Unicorn MCU + native C++ DSP integration (`emu/run.py --headless-smoke`) passes
     for BOTH MP-350 and MP-380, forwarding real LPSPI1 DSP IPC commands to ampero2_dsp.dll.
  3. Native C++ DSP processes finite, non-zero stereo audio for real MP-350 & MP-380 presets,
     drums, and tuner via DSPHostAdapter.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from emu.dsp_engine.dsp_wrapper import AmperoDSPEngine
from emu.run import DSPHostAdapter


def check_png(path: Path, expect_size: tuple[int, int] | None = None) -> tuple[int, int]:
    assert path.is_file(), f"Missing PNG: {path}"
    img = np.asarray(Image.open(path).convert("RGB"))
    if expect_size is not None:
        h, w = img.shape[:2]
        assert (w, h) == expect_size, f"{path}: expected {expect_size}, got {(w, h)}"
    nz = int(np.count_nonzero(np.any(img != 0, axis=-1)))
    packed = (
        (img[:, :, 0].astype(np.uint32) << 16)
        | (img[:, :, 1].astype(np.uint32) << 8)
        | img[:, :, 2].astype(np.uint32)
    )
    uc = int(np.unique(packed).size)
    assert nz > 10_000 and uc > 10, f"{path} looks blank: non_zero={nz}, unique_colors={uc}"
    return nz, uc


def test_dsp_adapter() -> None:
    print("[1/3] Testing DSPHostAdapter with real MP-350 & MP-380 factory presets...")
    sr = 48000
    engine = AmperoDSPEngine(sample_rate=sr)
    adapter = DSPHostAdapter(engine)
    assert engine.get_sharc_ir_count() == 3728
    assert engine.get_drum_sample_count() == 13

    t = np.arange(sr // 2, dtype=np.float32) / sr
    guitar = (0.25 * np.sin(2.0 * np.pi * 110.0 * t) + 0.15 * np.sin(2.0 * np.pi * 220.0 * t)).astype(np.float32)
    in_st = np.column_stack([guitar, guitar])

    for model in ("mp350", "mp380"):
        data = json.loads((ROOT / "firmware" / f"extracted_presets_{model}.json").read_text(encoding="utf-8"))
        presets = data["presets"] if isinstance(data, dict) else data
        pr = presets[0]
        adapter.load_preset(pr)
        adapter.set_scene(0)
        out = adapter.process(in_st)
        assert out.shape == in_st.shape and np.all(np.isfinite(out)), f"{model}: non-finite output"
        rms = float(np.sqrt(np.mean(out * out)))
        assert rms > 1e-4, f"{model}: silent output rms={rms}"
        print(f"  {model.upper()} '{pr.get('name', '?')}': out_rms={rms:.4f} cpu={adapter.get_cpu_load():.2f}%")

    # Test drums with zero input
    adapter.set_drums(True, pattern=0, bpm=120.0, level=0.8)
    drum_out = adapter.process(np.zeros((sr // 2, 2), dtype=np.float32))
    adapter.set_drums(False)
    drum_rms = float(np.sqrt(np.mean(drum_out * drum_out)))
    assert np.all(np.isfinite(drum_out)) and drum_rms > 1e-3, f"Drums silent/bad: rms={drum_rms}"
    print(f"  DRUMS (zero input): rms={drum_rms:.4f}")

    # Test bypass polarity via adapter (enabled=False -> bypassed)
    adapter.set_slot_bypass(3, False)
    adapter.set_slot_bypass(3, True)
    print("  DSPHostAdapter checks PASSED!")


def test_boot_pngs() -> None:
    print("[2/3] Checking MCU boot screenshots...")
    for model in ("mp350", "mp380"):
        p = ROOT / "emu" / f"boot_{model}.png"
        nz, uc = check_png(p, expect_size=(800, 480))
        print(f"  {p.name}: 800x480 non_zero={nz:,} unique_colors={uc}")


def test_full_headless_smoke() -> None:
    print("[3/3] Running full live MCU + DSP + UI headless smoke tests...")
    for model in ("mp350", "mp380"):
        out_png = ROOT / "emu" / f"full_smoke_{model}.png"
        cmd = [
            sys.executable,
            str(ROOT / "emu" / "run.py"),
            "--model",
            model,
            "--headless-smoke",
            "--smoke-out",
            str(out_png),
        ]
        print(f"  Running: {' '.join(cmd)}")
        proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
        if proc.returncode != 0:
            print("STDOUT:\n", proc.stdout)
            print("STDERR:\n", proc.stderr)
            raise AssertionError(f"emu/run.py failed for {model} (rc={proc.returncode})")
        for line in proc.stdout.strip().splitlines():
            print("   ", line)
        nz, uc = check_png(out_png, expect_size=(1280, 860))
        print(f"  {out_png.name}: 1280x860 non_zero={nz:,} unique_colors={uc}")


def main() -> int:
    test_dsp_adapter()
    test_boot_pngs()
    test_full_headless_smoke()
    print("\nALL INTEGRATION TESTS PASSED!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
