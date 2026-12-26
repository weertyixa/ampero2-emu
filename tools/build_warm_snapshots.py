#!/usr/bin/env python3
"""Build instant warm-boot snapshots (warm_boot.snap) on the live A01-1 Main Patch UI
for both Hotone Ampero II (MP-350 V1.4.0) and Ampero II Stage (MP-380 V1.7.0).
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from emu.mcu.rt1052_emu import RT1052Emulator


def build_one(model: str) -> None:
    print(f"\n=== Building warm_boot.snap for {model.upper()} ===")
    t0 = time.perf_counter()
    emu = RT1052Emulator(model=model, systick_interval=30_000, use_snapshot=False)
    emu.periph.min_capture_interval = 10.0

    for step in range(1, 601):
        emu.step(5_000_000)
        if emu.faults:
            raise RuntimeError(f"{model} fault during snapshot boot: {emu.faults}")
        if step % 30 == 0:
            dt = time.perf_counter() - t0
            st = emu.get_stats()
            print(
                f"  step {step:3d} ({st['instructions']/1e6:6.0f}M, {dt:5.1f}s): "
                f"pc=0x{st['pc']:08X} in_app={st['in_app_loop']} dsp={st['dsp_cmds']} "
                f"gt911={emu.periph.gt911_read_count}"
            )
        if emu.in_app_loop and emu.periph.gt911_read_count >= 120:
            break

    if not emu.in_app_loop or emu.periph.gt911_read_count < 10:
        raise RuntimeError(
            f"{model} did not reach interactive main UI (in_app={emu.in_app_loop}, gt911={emu.periph.gt911_read_count})"
        )

    snap_path = emu.fw_dir / "warm_boot.snap"
    emu.save_snapshot(snap_path)
    fb = emu.periph.refresh_framebuffer_from_mem()
    png_path = ROOT / "emu" / f"boot_{model}.png"
    Image.fromarray(fb, "RGB").save(png_path)
    nz = int(np.count_nonzero(np.any(fb != 0, axis=-1)))
    dt = time.perf_counter() - t0
    print(
        f"  SAVED {snap_path} ({snap_path.stat().st_size / 1e6:.2f} MB) in {dt:.1f}s | "
        f"boot_{model}.png nz={nz:,} | dsp={len(emu.dsp.cmd_log)} | gt911={emu.periph.gt911_read_count}"
    )


def main() -> int:
    models = sys.argv[1:] if len(sys.argv) > 1 else ["mp380", "mp350"]
    for m in models:
        build_one(m)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
