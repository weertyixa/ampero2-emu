"""Boot verification harness for both Hotone Ampero II (MP-350) & Stage (MP-380)."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np
from capstone import CS_ARCH_ARM, CS_MODE_THUMB, Cs
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from emu.mcu import RT1052Emulator

EMU_DIR = ROOT / "emu"


def disasm_at(emu: RT1052Emulator, pc: int, count: int = 12) -> str:
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    addr = pc & ~1
    try:
        code = bytes(emu.uc.mem_read(addr, count * 4))
    except Exception:
        return f"  <unreadable @ 0x{addr:08X}>"
    lines = []
    for i, insn in enumerate(md.disasm(code, addr)):
        lines.append(f"  0x{insn.address:08X}: {insn.mnemonic:10s} {insn.op_str}")
        if i + 1 >= count:
            break
    return "\n".join(lines)


def frame_stats(img: np.ndarray) -> tuple[int, int]:
    non_zero = int(np.count_nonzero(np.any(img != 0, axis=-1)))
    # Fast unique RGB color count via packed 24-bit int
    packed = (
        (img[:, :, 0].astype(np.uint32) << 16)
        | (img[:, :, 1].astype(np.uint32) << 8)
        | img[:, :, 2].astype(np.uint32)
    )
    unique_colors = int(np.unique(packed).size)
    return non_zero, unique_colors


def run_model(
    model: str,
    max_steps: int = 4500,
    step_size: int = 200_000,
    systick_interval: int = 30_000,
) -> bool:
    print(f"\n{'=' * 68}")
    print(f"Booting {model.upper()}...")
    t0 = time.perf_counter()

    dsp_seen: list[tuple[int, int]] = []

    def on_dsp_cmd(cmd_id: int, payload: bytes) -> None:
        dsp_seen.append((cmd_id, len(payload)))
        print(f"  [DSP CMD] 0x{cmd_id:08X} ({len(payload)} bytes)")

    def on_frame(rgb: np.ndarray) -> None:
        if emu.periph.frame_count <= 3 or emu.periph.frame_count % 5000 == 0:
            nz, uc_cnt = frame_stats(rgb)
            print(
                f"  [FRAME #{emu.periph.frame_count}] fb=0x{emu.periph.last_fb_addr:08X} "
                f"non_zero={nz} unique_colors={uc_cnt} instr={emu.instructions:,}"
            )

    emu = RT1052Emulator(
        model=model,
        on_frame=on_frame,
        on_dsp_cmd=on_dsp_cmd,
        systick_interval=systick_interval,
    )

    first_app_at = None
    first_nonblank_at = None

    for i in range(max_steps):
        emu.step(step_size)

        if emu.faults:
            pc = emu.uc.reg_read(15)
            print(f"  [FAULT] {emu.faults[-1]}")
            print(disasm_at(emu, pc))
            break

        if emu.in_app_loop and first_app_at is None:
            first_app_at = i
            print(
                f"  [APP_PROCESS] reached at step {i+1} "
                f"(instr={emu.instructions:,}, frames={emu.periph.frame_count}, dsp={len(dsp_seen)})"
            )

        if (i + 1) % 500 == 0:
            nz, uc_cnt = frame_stats(emu.get_framebuffer_rgb())
            pc = emu.uc.reg_read(15)
            print(
                f"  step {i+1:4d}: pc=0x{pc:08X} in_app={emu.in_app_loop} "
                f"frames={emu.periph.frame_count} dsp={len(dsp_seen)} nz={nz} colors={uc_cnt} "
                f"flash_r={emu.flash.read_count} "
                f"systick_ticks={emu.instructions // emu.systick_interval}"
            )

        if emu.in_app_loop and emu.periph.frame_count >= 1:
            if first_nonblank_at is None:
                nz, uc_cnt = frame_stats(emu.get_framebuffer_rgb())
                if nz > 10_000 and uc_cnt > 10:
                    first_nonblank_at = i
            elif i >= first_nonblank_at + 50:
                break

    elapsed = time.perf_counter() - t0
    stats = emu.get_stats()
    fb = emu.get_framebuffer_rgb()
    nz, uc_cnt = frame_stats(fb)

    # Save screenshot
    out_path = EMU_DIR / f"boot_{model}.png"
    Image.fromarray(fb, mode="RGB").save(out_path)

    print(f"\n  [{model.upper()} PRE-TOUCH] elapsed={elapsed:.2f}s stats={stats}")
    print(f"  frame: non_zero={nz}, unique_colors={uc_cnt}, saved={out_path}")
    print(f"  flash: reads={emu.flash.read_count} writes={emu.flash.write_count} erases={emu.flash.erase_count}")
    if emu.esp32 is not None:
        print(f"  esp32: events={len(emu.esp32.events)} crc_errors={emu.esp32.crc_errors}")
        for ev in emu.esp32.events[:10]:
            print(f"    ESP32: {ev}")
    # Also report total DSP LPSPI1 TX/RX frame counts
    print(f"  dsp ipc: tx_frames={emu.dsp.total_tx_frames} rx_frames={emu.dsp.total_rx_frames}")
    if dsp_seen:
        print(f"  dsp commands ({len(dsp_seen)}):")
        for cid, plen in dsp_seen:
            print(f"    0x{cid:08X}: {plen} B")
    else:
        print("  dsp commands: NONE")

    if not stats["in_app_loop"] or nz <= 10_000 or uc_cnt <= 10:
        print(f"  [DIAG] Current PC disassembly @ 0x{stats['pc']:08X}:")
        print(disasm_at(emu, stats["pc"], 16))
        print(f"  [DIAG] LR = 0x{emu.uc.reg_read(14):08X}")
        print(disasm_at(emu, emu.uc.reg_read(14), 10))
        if emu.faults:
            print(f"  [DIAG] Faults: {emu.faults}")
        return False

    # Inject GT911 touch event (400, 240) press then release
    print(f"  [TOUCH] Injecting press (400, 240)...")
    emu.set_touch(400, 240, True)
    for _ in range(5):
        emu.step(step_size)
    print(f"  [TOUCH] Injecting release (400, 240)...")
    emu.set_touch(400, 240, False)
    for _ in range(5):
        emu.step(step_size)

    if emu.faults:
        print(f"  [TOUCH FAULT] {emu.faults}")
        return False

    print(f"  [{model.upper()} OK] zero crashes after touch press+release!")
    return True


def main() -> int:
    models = sys.argv[1:] if len(sys.argv) > 1 else ["mp350", "mp380"]
    ok = True
    for m in models:
        if not run_model(m):
            ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
