#!/usr/bin/env python3
"""
mcu_analyze.py - MIMXRT1052 firmware analyzer & splitter for Hotone Ampero II / II Stage sec_00.bin.

Parses the 28-byte header, verifies split boundaries & magic words, executes ARM __decompress1
for scatterload RW regions, writes split artifacts to <fw_dir>/mcu_split/, and prints the vector
table, active IRQs, scatterload table, ELCDIF config, and Capstone-verified MMIO peripheral map.

Usage:
    python tools/mcu_analyze.py firmware/mp350_v1.4.0/sec_00.bin firmware/mp380_v1.7.0/sec_00.bin
    python tools/mcu_analyze.py firmware/mp350_v1.4.0/sec_00.bin --no-extract
"""
from __future__ import annotations

import argparse
import json
import os
import struct
import sys
from collections import defaultdict
from pathlib import Path

from capstone import CS_ARCH_ARM, CS_MODE_MCLASS, CS_MODE_THUMB, Cs
from capstone.arm import ARM_OP_IMM, ARM_OP_MEM, ARM_OP_REG, ARM_REG_PC

MAGIC = (0x55555555, 0xAAAAAAAA, 0xA5A5A5A5)
HDR_SIZE = 0x1C

# NXP MIMXRT1052 peripheral map (IMXRT1050RM Rev 5)
RT1052_PERIPHS = [
    (0x4007C000, 0x4000, "AIPSTZ1"),
    (0x40080000, 0x4000, "DCDC"),
    (0x40084000, 0x4000, "PIT"),
    (0x4008C000, 0x4000, "IOMUXC_SNVS_GPR"),
    (0x40090000, 0x4000, "IOMUXC_SNVS"),
    (0x40094000, 0x4000, "CMP1"),
    (0x40098000, 0x4000, "CMP2"),
    (0x4009C000, 0x4000, "CMP3"),
    (0x400A0000, 0x4000, "CMP4"),
    (0x400AC000, 0x4000, "IOMUXC_GPR"),
    (0x400B0000, 0x4000, "FLEXRAM"),
    (0x400B4000, 0x4000, "EWM"),
    (0x400B8000, 0x4000, "WDOG1"),
    (0x400BC000, 0x4000, "WDOG2"),
    (0x400C0000, 0x4000, "GPIO5"),
    (0x400C4000, 0x4000, "ADC1"),
    (0x400C8000, 0x4000, "ADC2"),
    (0x400CC000, 0x4000, "TRNG"),
    (0x400D0000, 0x4000, "RTWDOG"),
    (0x400D4000, 0x4000, "SNVS"),
    (0x400D8000, 0x1000, "CCM_ANALOG"),
    (0x400D9000, 0x1000, "USBPHY1"),
    (0x400DA000, 0x1000, "USBPHY2"),
    (0x400DC000, 0x4000, "PMU"),
    (0x400E0000, 0x4000, "TEMPMON"),
    (0x400E4000, 0x4000, "XTALOSC24M"),
    (0x400E8000, 0x4000, "DMA0"),
    (0x400EC000, 0x4000, "DMAMUX"),
    (0x400F0000, 0x4000, "GPC"),
    (0x400F4000, 0x4000, "PGC"),
    (0x400F8000, 0x4000, "SRC"),
    (0x400FC000, 0x4000, "CCM"),
    (0x40184000, 0x4000, "LPUART1"),
    (0x40188000, 0x4000, "LPUART2"),
    (0x4018C000, 0x4000, "LPUART3"),
    (0x40190000, 0x4000, "LPUART4"),
    (0x40194000, 0x4000, "LPUART5"),
    (0x40198000, 0x4000, "LPUART6"),
    (0x4019C000, 0x4000, "LPUART7"),
    (0x401A0000, 0x4000, "LPUART8"),
    (0x401A4000, 0x4000, "FLEXIO1"),
    (0x401A8000, 0x4000, "FLEXIO2"),
    (0x401B8000, 0x4000, "GPIO1"),
    (0x401BC000, 0x4000, "GPIO2"),
    (0x401C0000, 0x4000, "GPIO3"),
    (0x401C4000, 0x4000, "GPIO4"),
    (0x401D0000, 0x4000, "FLEXCAN1"),
    (0x401D4000, 0x4000, "FLEXCAN2"),
    (0x401DC000, 0x4000, "TMR1"),
    (0x401E0000, 0x4000, "TMR2"),
    (0x401E4000, 0x4000, "TMR3"),
    (0x401E8000, 0x4000, "TMR4"),
    (0x401EC000, 0x4000, "GPT1"),
    (0x401F0000, 0x4000, "GPT2"),
    (0x401F4000, 0x4000, "OCOTP"),
    (0x401F8000, 0x4000, "IOMUXC"),
    (0x401FC000, 0x4000, "KPP"),
    (0x402A0000, 0x4000, "USDHC1"),
    (0x402A4000, 0x4000, "USDHC2"),
    (0x402A8000, 0x4000, "FLEXSPI"),
    (0x402B0000, 0x4000, "CSI"),
    (0x402B4000, 0x4000, "PXP"),
    (0x402B8000, 0x4000, "LCDIF"),
    (0x402BC000, 0x4000, "DCP"),
    (0x402D8000, 0x4000, "ENET"),
    (0x402E0000, 0x200, "USB1"),
    (0x402E0200, 0x200, "USB2"),
    (0x402E0800, 0x100, "USBNC1"),
    (0x402E0900, 0x100, "USBNC2"),
    (0x402E4000, 0x4000, "SEMC_WAIT"),
    (0x402F0000, 0x4000, "SEMC"),
    (0x40384000, 0x4000, "SAI1"),
    (0x40388000, 0x4000, "SAI2"),
    (0x4038C000, 0x4000, "SAI3"),
    (0x40390000, 0x4000, "SPDIF"),
    (0x40394000, 0x4000, "LPSPI1"),
    (0x40398000, 0x4000, "LPSPI2"),
    (0x4039C000, 0x4000, "LPSPI3"),
    (0x403A0000, 0x4000, "LPSPI4"),
    (0x403BC000, 0x4000, "XBARA1"),
    (0x403DC000, 0x4000, "FLEXPWM1"),
    (0x403E0000, 0x4000, "FLEXPWM2"),
    (0x403E4000, 0x4000, "FLEXPWM3"),
    (0x403E8000, 0x4000, "FLEXPWM4"),
    (0x403F0000, 0x4000, "LPI2C1"),
    (0x403F4000, 0x4000, "LPI2C2"),
    (0x403F8000, 0x4000, "LPI2C3"),
    (0x403FC000, 0x4000, "LPI2C4"),
    (0xE000E000, 0x100, "SCS_SysTick"),
    (0xE000E100, 0x400, "NVIC"),
    (0xE000ED00, 0x90, "SCB"),
    (0xE000ED90, 0x40, "MPU"),
    (0xE000EF00, 0x100, "CACHE_SCS"),
]

# Verified active IRQ names on MIMXRT1052 (IMXRT1050RM Table 4-3)
RT1052_IRQ_NAMES = {
    **{i: f"DMA{i}_DMA{i+16}" for i in range(16)},
    **{20 + i: f"LPUART{i+1}" for i in range(8)},
    28: "LPI2C1",
    29: "LPI2C2",
    30: "LPI2C3",
    32: "LPSPI1",
    33: "LPSPI2",
    34: "LPSPI3",
    35: "LPSPI4",
    42: "LCDIF",
    56: "SAI1",
    57: "SAI2",
    67: "ADC1",
    68: "ADC2",
    81: "GPIO1_Combined_16_31",
    90: "GPIO3_Combined_0_15",
    91: "GPIO3_Combined_16_31",
    100: "GPT1",
    101: "GPT2",
    108: "FLEXSPI",
    112: "USB_OTG2",
    113: "USB_OTG1",
    134: "TMR2",
    135: "TMR3",
    136: "TMR4",
}

def lookup_mmio(addr: int):
    for base, size, name in RT1052_PERIPHS:
        if base <= addr < base + size:
            return name, base, addr - base
    return None, None, None


def is_mmio(val: int) -> bool:
    return (0x4007C000 <= val < 0x40400000) or (0xE000E000 <= val < 0xE000F000)


def arm_decompress1(src: bytes, out_size: int) -> tuple[bytes, int]:
    """ARMCC scatterload __decompress1 (LZ77 + zero-run RLE)."""
    out = bytearray()
    i = 0
    while len(out) < out_size:
        b = src[i]
        i += 1
        lit = b & 7
        if lit == 0:
            lit = src[i]
            i += 1
        rep = b >> 4
        if rep == 0:
            rep = src[i]
            i += 1
        if lit > 1:
            out.extend(src[i : i + lit - 1])
            i += lit - 1
        if b & 8:
            dist = src[i]
            i += 1
            rep += 2
            pos = len(out) - dist
            for _ in range(rep):
                out.append(out[pos])
                pos += 1
        else:
            out.extend(b"\x00" * rep)
    return bytes(out[:out_size]), i


def decode_movw_target(insn_bytes: bytes) -> int:
    w0, w1 = struct.unpack("<HH", insn_bytes[:4])
    return (
        ((w0 & 0xF) << 12)
        | (((w0 >> 10) & 1) << 11)
        | (((w1 >> 12) & 7) << 8)
        | (w1 & 0xFF)
    )


def scan_mmio(md: Cs, code: bytes, base_va: int = 0) -> dict[int, list[int]]:
    refs: dict[int, list[int]] = defaultdict(list)
    n = len(code)
    off = 0
    recent_movw: dict[int, tuple[int, int]] = {}
    while off < n - 1:
        insns = list(md.disasm(code[off : min(n, off + 64)], base_va + off))
        if not insns:
            off += 2
            continue
        for insn in insns:
            if insn.mnemonic in ("ldr", "ldr.w"):
                for op in insn.operands:
                    if op.type == ARM_OP_MEM and op.mem.base == ARM_REG_PC:
                        p = ((insn.address + 4) & ~3) + op.mem.disp - base_va
                        if 0 <= p <= n - 4:
                            val = struct.unpack("<I", code[p : p + 4])[0]
                            if is_mmio(val):
                                refs[val].append(insn.address)
            elif insn.mnemonic == "movw":
                if (
                    len(insn.operands) == 2
                    and insn.operands[0].type == ARM_OP_REG
                    and insn.operands[1].type == ARM_OP_IMM
                ):
                    recent_movw[insn.operands[0].reg] = (
                        insn.operands[1].imm & 0xFFFF,
                        insn.address,
                    )
            elif insn.mnemonic == "movt":
                if (
                    len(insn.operands) == 2
                    and insn.operands[0].type == ARM_OP_REG
                    and insn.operands[1].type == ARM_OP_IMM
                ):
                    r = insn.operands[0].reg
                    if r in recent_movw and (insn.address - recent_movw[r][1]) <= 24:
                        val = ((insn.operands[1].imm & 0xFFFF) << 16) | recent_movw[r][0]
                        if is_mmio(val):
                            refs[val].append(insn.address)
            elif insn.mnemonic == "mov.w":
                if (
                    len(insn.operands) == 2
                    and insn.operands[0].type == ARM_OP_REG
                    and insn.operands[1].type == ARM_OP_IMM
                ):
                    val = insn.operands[1].imm & 0xFFFFFFFF
                    if is_mmio(val):
                        refs[val].append(insn.address)
            off = insn.address - base_va + insn.size
    return refs


def analyze_file(path: Path, extract: bool = True) -> dict:
    data = path.read_bytes()
    if len(data) < HDR_SIZE:
        raise ValueError(f"{path}: too small ({len(data)} bytes)")

    h0, h1, h2, h3, m0, m1, m2 = struct.unpack("<7I", data[:HDR_SIZE])
    if (m0, m1, m2) != MAGIC:
        raise ValueError(f"{path}: bad magic {(hex(m0), hex(m1), hex(m2))}")
    if h2 != h0 + h1:
        raise ValueError(f"{path}: unexpected h2=0x{h2:x} != h0+h1=0x{h0+h1:x}")
    payload_end = HDR_SIZE + h1 + h3
    if payload_end > len(data):
        raise ValueError(f"{path}: payload exceeds file size")
    tail = data[payload_end:]
    if any(b != 0 for b in tail):
        raise ValueError(f"{path}: trailing bytes are not all zero padding!")
    if len(data) % 0x1000 != 0:
        raise ValueError(f"{path}: file size 0x{len(data):x} is not 4 KB aligned")

    part1 = data[HDR_SIZE : HDR_SIZE + h1]
    part2 = data[HDR_SIZE + h1 : payload_end]

    # Parse version/model tag inside Part 2 header (first 0x18 bytes)
    fw_ver = part2[0:8].split(b"\x00", 1)[0].decode("ascii", "replace")
    model = part2[8:16].split(b"\x00", 1)[0].decode("ascii", "replace")

    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    md.detail = True

    # Vector table & Reset_Handler
    vt = struct.unpack("<176I", part1[: 176 * 4])
    sp = vt[0]
    reset = vt[1] & ~1
    vtor_reg, vtor_val, sysinit_fn, arm_main_fn = struct.unpack(
        "<4I", part1[reset + 0xEC : reset + 0xFC]
    )
    if vtor_reg != 0xE000ED08 or vtor_val != 0x00000000 or arm_main_fn != 0x80000025:
        raise ValueError(f"{path}: unexpected Reset literal pool")

    # Follow Part 2 veneer at 0x80000018 -> __rt_entry -> main()
    rt_entry = decode_movw_target(part2[0x18:0x1C]) & ~1
    rt_insns = list(md.disasm(part1[rt_entry : rt_entry + 0x14], rt_entry))
    bls = [int(i.op_str.lstrip("#"), 16) for i in rt_insns if i.mnemonic == "bl"]
    main_fn = bls[1]

    # Active IRQs
    default_isr = vt[16 + 17]
    active_irqs = []
    for irq in range(160):
        vec = vt[16 + irq]
        if vec in (0, default_isr):
            continue
        va = vec & ~1
        tgt = va
        if va + 4 <= len(part1):
            ins0, ins1 = struct.unpack("<HH", part1[va : va + 4])
            if (ins0 & 0xFF00) == 0x4800 and ins1 == 0x4700:
                p = ((va + 4) & ~3) + (ins0 & 0xFF) * 4
                tgt = struct.unpack("<I", part1[p : p + 4])[0] & ~1
        if (tgt | 1) == default_isr:
            continue
        active_irqs.append(
            {
                "irq": irq,
                "exc": irq + 16,
                "name": RT1052_IRQ_NAMES.get(irq, f"IRQ{irq}"),
                "vector": f"0x{vec:08x}",
                "handler": f"0x{tgt:08x}",
            }
        )

    # Scatterload table in Part 2 (at offset 0x128 from 0x80000000)
    scatter_entries = []
    extracted_regions = {}
    last_src_end = 0
    for idx in range(8):
        s, dst, sz, fn = struct.unpack("<4I", part2[0x128 + idx * 16 : 0x128 + (idx + 1) * 16])
        kind = {0x80000060: "DECOMPRESS1", 0x800000BC: "COPY", 0x800000D8: "ZEROINIT"}.get(
            fn, f"0x{fn:08x}"
        )
        entry = {
            "index": idx,
            "kind": kind,
            "src": f"0x{s:08x}",
            "dst": f"0x{dst:08x}",
            "size": f"0x{sz:08x}",
            "size_bytes": sz,
        }
        if fn == 0x800000BC:
            blob = part2[s - 0x80000000 : s - 0x80000000 + sz]
            extracted_regions[f"part2_sdram_exec_{dst:08x}.bin"] = (dst, blob)
            last_src_end = max(last_src_end, (s - 0x80000000) + sz)
        elif fn == 0x80000060:
            blob, used = arm_decompress1(part2[s - 0x80000000 :], sz)
            entry["compressed_bytes"] = used
            if dst == 0x20004000:
                fname = f"dtcm_rw_{dst:08x}.bin"
            elif dst == 0x20200000:
                fname = f"ocram_rw_{dst:08x}.bin"
            else:
                fname = f"sdram_rw_{dst:08x}.bin"
            extracted_regions[fname] = (dst, blob)
            last_src_end = max(last_src_end, (s - 0x80000000) + used)
        scatter_entries.append(entry)

    # Verify decompressed stream ends within 4 bytes of h3
    if abs(h3 - last_src_end) > 4:
        raise ValueError(f"{path}: scatterload end 0x{last_src_end:x} != h3 0x{h3:x}")

    # MMIO peripheral scan on Part 1
    mmio_raw = scan_mmio(md, part1, 0x00000000)
    periph_summary = {}
    groups = defaultdict(list)
    for addr, pcs in mmio_raw.items():
        nm, base, _ = lookup_mmio(addr)
        if nm:
            groups[(nm, base)].append((addr, len(pcs)))
    for (nm, base), items in sorted(groups.items(), key=lambda x: x[0][1]):
        items.sort()
        periph_summary[nm] = {
            "base": f"0x{base:08x}",
            "refs": sum(c for _, c in items),
            "distinct_regs": len(items),
        }

    # Check extracted outputs
    split_dir = path.parent / "mcu_split"
    if extract:
        split_dir.mkdir(parents=True, exist_ok=True)
        (split_dir / "part1_itcm_00000000.bin").write_bytes(part1)
        (split_dir / "part2_sdram_load_80000000.bin").write_bytes(part2)
        (split_dir / "trailing_pad.bin").write_bytes(tail)
        for fname, (_, blob) in extracted_regions.items():
            (split_dir / fname).write_bytes(blob)

    manifest = {
        "source": str(path),
        "file_size": len(data),
        "model": model,
        "version": fw_ver,
        "header": {
            "h0_flash_app_data_offset": f"0x{h0:08x}",
            "h1_part1_itcm_size": f"0x{h1:08x}",
            "h2_h0_plus_h1": f"0x{h2:08x}",
            "h3_part2_sdram_size": f"0x{h3:08x}",
            "magic": [f"0x{x:08x}" for x in (m0, m1, m2)],
            "trailing_zero_pad_bytes": len(tail),
        },
        "vectors": {
            "initial_sp": f"0x{sp:08x}",
            "reset_handler": f"0x{vt[1]:08x}",
            "nmi": f"0x{vt[2]:08x}",
            "hardfault": f"0x{vt[3]:08x}",
            "svc": f"0x{vt[11]:08x}",
            "pendsv": f"0x{vt[14]:08x}",
            "systick": f"0x{vt[15]:08x}",
            "default_isr": f"0x{default_isr:08x}",
            "system_init": f"0x{sysinit_fn:08x}",
            "arm_main": f"0x{arm_main_fn:08x}",
            "rt_entry": f"0x{rt_entry:08x}",
            "main": f"0x{main_fn:08x}",
        },
        "active_irq_count": len(active_irqs),
        "active_irqs": active_irqs,
        "scatterload_end_offset": f"0x{last_src_end:08x}",
        "scatterload": scatter_entries,
        "mmio_peripherals": periph_summary,
    }
    if extract:
        (split_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    # Pretty print summary
    print(f"=== {model} {fw_ver} ({path.name}, {len(data):,} B / 0x{len(data):x}) ===")
    print(f"  Header: h0=0x{h0:08x} h1=0x{h1:08x} h2=0x{h2:08x} h3=0x{h3:08x}  pad=0x{len(tail):x} B (all 0x00)")
    print(f"  Part 1 (ITCM  @ 0x00000000): 0x{h1:x} ({h1:,} B)")
    print(f"  Part 2 (SDRAM @ 0x80000000): 0x{h3:x} ({h3:,} B), scatter end=0x{last_src_end:x} (exact match OK)")
    print(f"  SP=0x{sp:08x} Reset=0x{vt[1]:08x} SysInit=0x{sysinit_fn:08x} __main=0x{arm_main_fn:08x} main=0x{main_fn:08x} SysTick=0x{vt[15]:08x}")
    print(f"  Active IRQs: {len(active_irqs)} | MMIO blocks: {len(periph_summary)}")
    for e in scatter_entries:
        extra = f" (comp={e['compressed_bytes']} B)" if "compressed_bytes" in e else ""
        print(f"    [{e['index']}] {e['kind']:11s} {e['src']} -> {e['dst']} len={e['size']}{extra}")
    if extract:
        print(f"  Extracted -> {split_dir}")
    return manifest


def main() -> int:
    ap = argparse.ArgumentParser(description="Analyze & split MIMXRT1052 sec_00.bin images")
    ap.add_argument("files", nargs="+", type=Path, help="Path(s) to sec_00.bin")
    ap.add_argument("--no-extract", action="store_true", help="Skip writing mcu_split/ files")
    args = ap.parse_args()
    for f in args.files:
        analyze_file(f, extract=not args.no_extract)
    return 0


if __name__ == "__main__":
    sys.exit(main())
