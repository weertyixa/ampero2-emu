#!/usr/bin/env python3
"""
extract_effects_ipc.py - Reproducible extractor for Ampero II (MP-350 v1.4.0)
and Ampero II Stage (MP-380 v1.7.0) effect catalogs & SHARC+ DSP LPSPI1 IPC tables.

Uses pre-split mcu_split/ binaries if present (with built-in fallback to sec_00.bin +
armcc __decompress1 so the script runs cleanly standalone).

Outputs:
  - docs/effects_catalog_mp350.json
  - docs/effects_catalog_mp380.json

Exits 0 on success.
"""

import json
import os
import re
import struct
import sys

from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCS_DIR = os.path.join(ROOT, "docs")

FIRMWARES = [
    {
        "name": "mp350_v1.4.0",
        "model": "Ampero II Stomp (MP-350)",
        "version": "1.4.0",
        "dir": os.path.join(ROOT, "firmware", "mp350_v1.4.0"),
        "out_json": os.path.join(DOCS_DIR, "effects_catalog_mp350.json"),
    },
    {
        "name": "mp380_v1.7.0",
        "model": "Ampero II Stage (MP-380)",
        "version": "1.7.0",
        "dir": os.path.join(ROOT, "firmware", "mp380_v1.7.0"),
        "out_json": os.path.join(DOCS_DIR, "effects_catalog_mp380.json"),
    },
]

# All 18 AlgorithmParaNameConstData*.c categories (matching preset category IDs)
CATEGORY_FILES = [
    ("AMP", "AMP", 7),
    ("CAB", "CAB", 9),
    ("CATCH", "CATCH", 15),
    ("DLY", "DLY", 11),
    ("DRV", "DRV", 3),
    ("DYN", "DYN", 0),
    ("EQ", "EQ", 1),
    ("FREQ", "FREQ", 1),
    ("FXLOOP", "FXLOOP", 6),
    ("FXRTN", "FXRTN", 6),
    ("FXSND", "FXSND", 6),
    ("IR", "IR", 10),
    ("MOD", "MOD", 4),
    ("NAM", "NAM", 16),
    ("PREAMP", "PREAMP", 8),
    ("RVB", "RVB", 12),
    ("VOL", "VOL", 6),
    ("WAH", "WAH", 5),
]

CATEGORY_ID_NAMES = {
    0x00: "DYN",
    0x01: "FREQ/EQ",
    0x02: "SYNTH",
    0x03: "DRV",
    0x04: "MOD",
    0x05: "WAH",
    0x06: "ROUTING/VOL/FXLOOP",
    0x07: "AMP",
    0x08: "PREAMP",
    0x09: "CAB",
    0x0A: "IR",
    0x0B: "DLY",
    0x0C: "RVB",
    0x0D: "SPECIAL",
    0x0E: "VOCAL",
    0x0F: "CATCH",
    0x10: "NAM",
}


def decode_movwt(hw1, hw2):
    if (hw1 & 0xFBF0) == 0xF240 and (hw2 & 0x8000) == 0:
        is_t = 0
    elif (hw1 & 0xFBF0) == 0xF2C0 and (hw2 & 0x8000) == 0:
        is_t = 1
    else:
        return None
    i = (hw1 >> 10) & 1
    imm4 = hw1 & 0xF
    imm3 = (hw2 >> 12) & 7
    rd = (hw2 >> 8) & 0xF
    imm8 = hw2 & 0xFF
    return is_t, rd, (imm4 << 12) | (i << 11) | (imm3 << 8) | imm8


def armcc_decompress1(src, dst_len):
    """Exact ARM Compiler __decompress1 (LZ77 + zero-RLE) decoder."""
    i = 0
    out = bytearray()
    while len(out) < dst_len and i < len(src):
        c = src[i]
        i += 1
        lit = c & 7
        if lit == 0:
            lit = src[i]
            i += 1
        n = c >> 4
        if n == 0:
            n = src[i]
            i += 1
        lit -= 1
        if lit:
            out.extend(src[i : i + lit])
            i += lit
        if len(out) >= dst_len:
            break
        if (c & 8) == 0:
            out.extend(b"\x00" * n)
        else:
            off = src[i]
            i += 1
            for _ in range(n + 2):
                out.append(out[-off])
    return bytes(out), i


def find_sdram_base_fo(sec0):
    last = {}
    veneers = []
    for off in range(0x1C, 0x4001C, 2):
        hw1, hw2 = struct.unpack_from("<HH", sec0, off)
        r = decode_movwt(hw1, hw2)
        if r:
            is_t, rd, imm = r
            if is_t == 0:
                last[rd] = (off, imm)
            elif rd in last and off - last[rd][0] <= 8:
                val = (imm << 16) | last[rd][1]
                if 0x80E00000 <= val < 0x81200000 and (val & 1):
                    veneers.append(val & ~1)
                del last[rd]
    rel = [v - 0x80E00000 for v in veneers]
    best_hits, best_fo = -1, 0
    for base_fo in range(0x40000, 0x60000, 2):
        pro = 0
        for r in rel:
            fo = base_fo + r
            if fo + 2 <= len(sec0):
                hw = struct.unpack_from("<H", sec0, fo)[0]
                if (hw & 0xFF00) == 0xB500 or hw == 0xE92D:
                    pro += 1
        if pro > best_hits:
            best_hits, best_fo = pro, base_fo
    return best_fo, best_hits, len(veneers)


class MemView:
    def __init__(self, itcm, sdram, sdram_rw, sdram_rw_va, header, source_mode):
        self.itcm = itcm
        self.sdram = sdram
        self.sdram_base = 0x80E00000
        self.sdram_end = 0x80E00000 + len(sdram)
        self.rw = sdram_rw
        self.rw_va = sdram_rw_va
        self.rw_end = sdram_rw_va + len(sdram_rw)
        self.header = header
        self.source_mode = source_mode

    def read_bytes(self, va, n):
        if self.rw_va <= va and va + n <= self.rw_end:
            o = va - self.rw_va
            return self.rw[o : o + n]
        if self.sdram_base <= va and va + n <= self.sdram_end:
            o = va - self.sdram_base
            return self.sdram[o : o + n]
        if 0 <= va and va + n <= len(self.itcm):
            return self.itcm[va : va + n]
        return None

    def u32(self, va):
        b = self.read_bytes(va, 4)
        return struct.unpack("<I", b)[0] if b is not None else None

    def i16(self, va):
        b = self.read_bytes(va, 2)
        return struct.unpack("<h", b)[0] if b is not None else None

    def u8(self, va):
        b = self.read_bytes(va, 1)
        return b[0] if b is not None else None

    def f32(self, va):
        b = self.read_bytes(va, 4)
        return struct.unpack("<f", b)[0] if b is not None else None

    def cstr(self, va):
        if not va:
            return None
        if self.rw_va <= va < self.rw_end:
            o = va - self.rw_va
            end = self.rw.find(b"\x00", o)
            if end >= o:
                return self.rw[o:end].decode("utf-8", errors="replace")
        if self.sdram_base <= va < self.sdram_end:
            o = va - self.sdram_base
            end = self.sdram.find(b"\x00", o)
            if 0 <= end - o < 200:
                return self.sdram[o:end].decode("utf-8", errors="replace")
        return None


def load_firmware(fw_dir):
    """Load from mcu_split/ if available, else split sec_00.bin directly."""
    split_dir = os.path.join(fw_dir, "mcu_split")
    sec0 = open(os.path.join(fw_dir, "sec_00.bin"), "rb").read()
    h = struct.unpack("<7I", sec0[:28])
    seg1_off, seg1_len, seg2_off, total_sdram = h[:4]
    base_fo, pro_hits, pro_tot = find_sdram_base_fo(sec0)
    sdram_text_len = seg2_off - base_fo

    if os.path.isdir(split_dir):
        itcm = open(os.path.join(split_dir, "part1_itcm_00000000.bin"), "rb").read()
        sdram = open(os.path.join(split_dir, "part2_sdram_exec_80e00000.bin"), "rb").read()
        rw_files = [f for f in os.listdir(split_dir) if f.startswith("sdram_rw_") and f.endswith(".bin")]
        rw_name = rw_files[0]
        rw_va = int(rw_name[len("sdram_rw_") : -4], 16)
        sdram_rw = open(os.path.join(split_dir, rw_name), "rb").read()
        header = {
            "source_mode": "mcu_split",
            "seg1_file_off": f"0x{seg1_off:06x}",
            "seg1_len": f"0x{seg1_len:06x}",
            "seg2_file_off": f"0x{seg2_off:06x}",
            "total_sdram_size": f"0x{total_sdram:06x}",
            "sdram_text_file_off": f"0x{base_fo:06x}",
            "sdram_text_len": f"0x{sdram_text_len:06x}",
            "sdram_exec_len": f"0x{len(sdram):06x}",
            "sdram_va_base": "0x80e00000",
            "veneer_prologue_hits": f"{pro_hits}/{pro_tot}",
            "rw_data_va": f"0x{rw_va:08x}",
            "rw_data_size": len(sdram_rw),
        }
        return MemView(itcm, sdram, sdram_rw, rw_va, header, "mcu_split"), sec0

    # Standalone fallback
    rt_off = sec0.rfind(struct.pack("<I", 0x80E00000), base_fo - 0x200, base_fo)
    src0_va = struct.unpack_from("<I", sec0, rt_off - 4)[0]
    dst0_va, sz0 = struct.unpack_from("<2I", sec0, rt_off)
    src_va, rw_va, rw_len, _fn = struct.unpack_from("<4I", sec0, rt_off + 12)
    nxt_src_va = struct.unpack_from("<I", sec0, rt_off + 28)[0]
    rw_src_fo = base_fo + (src_va - src0_va)
    rw_src_len = nxt_src_va - src_va
    sdram_rw, consumed = armcc_decompress1(sec0[rw_src_fo : rw_src_fo + rw_src_len], rw_len)
    sdram = sec0[base_fo : base_fo + sz0]
    itcm = sec0[0x1C : 0x1C + seg1_len]
    header = {
        "source_mode": "sec_00.bin",
        "seg1_file_off": f"0x{seg1_off:06x}",
        "seg1_len": f"0x{seg1_len:06x}",
        "seg2_file_off": f"0x{seg2_off:06x}",
        "total_sdram_size": f"0x{total_sdram:06x}",
        "sdram_text_file_off": f"0x{base_fo:06x}",
        "sdram_text_len": f"0x{sdram_text_len:06x}",
        "sdram_exec_len": f"0x{len(sdram):06x}",
        "sdram_va_base": "0x80e00000",
        "veneer_prologue_hits": f"{pro_hits}/{pro_tot}",
        "rw_data_va": f"0x{rw_va:08x}",
        "rw_data_size": len(sdram_rw),
        "rw_consumed": consumed,
    }
    return MemView(itcm, sdram, sdram_rw, rw_va, header, "sec_00.bin"), sec0


def compute_row_bytes(insns, g_reg):
    """Compute row byte stride for 2D [group][MAX_PER_GROUP] array accesses."""
    coeff = {g_reg: 1}
    for x in insns:
        mn = x.mnemonic
        ops = x.op_str.replace(" ", "")
        if mn == "bl":
            for r in ("r0", "r1", "r2", "r3"):
                coeff.pop(r, None)
        elif mn in ("rsb", "rsb.w"):
            m = re.match(r"(r\d+),(r\d+),(r\d+),lsl#(\d+)", ops)
            if m and m.group(2) in coeff and m.group(3) in coeff:
                coeff[m.group(1)] = (coeff[m.group(3)] << int(m.group(4))) - coeff[m.group(2)]
        elif mn in ("add", "add.w"):
            m = re.match(r"(r\d+),(r\d+),(r\d+),lsl#(\d+)", ops)
            if m and m.group(3) in coeff:
                sh = int(m.group(4))
                if m.group(2) == m.group(3) and m.group(2) in coeff:
                    coeff[m.group(1)] = coeff[m.group(2)] + (coeff[m.group(3)] << sh)
                elif m.group(2) != m.group(3) and sh in (0, 1, 2, 3) and coeff[m.group(3)] < 1000:
                    return coeff[m.group(3)] << sh
        elif mn in ("lsls", "lsl", "lsl.w"):
            m = re.match(r"(r\d+),(r\d+),#(\d+)", ops)
            if m and m.group(2) in coeff:
                coeff[m.group(1)] = coeff[m.group(2)] << int(m.group(3))
        elif mn in ("mov", "movs"):
            m = re.match(r"(r\d+),(r\d+)$", ops)
            if m and m.group(2) in coeff and m.group(1) != g_reg:
                coeff[m.group(1)] = coeff[m.group(2)]
    return None


def find_category_tables(mem, md, cat_suffix, text_end_off):
    sdram = mem.sdram
    base = 0x80E00000
    needle = f"..\\..\\Drivers\\audio\\AlgorithmParaNameConstData\\algorithmParaNameConstData{cat_suffix}.c".encode()
    str_off = sdram.find(needle)
    if str_off < 0:
        return None
    str_va = base + str_off

    refs = [o for o in range(0, text_end_off, 4) if struct.unpack_from("<I", sdram, o)[0] == str_va]

    def fn_start_and_insns(lit_off, back=0x90):
        start = max(0, lit_off - back)
        for o in range(lit_off - 4, start - 2, -2):
            hw = struct.unpack_from("<H", sdram, o)[0]
            if (hw & 0xFF00) == 0xB500 or hw == 0xE92D:
                ins = list(md.disasm(sdram[o:lit_off], base + o))
                if ins and ins[0].mnemonic in ("push", "push.w"):
                    return o, ins
        return start, list(md.disasm(sdram[start:lit_off], base + start))

    def collect_nearby_lits(lit_off):
        # Include literal pool words immediately AFTER str_va (used by DLY/FREQ/MOD step getters!)
        out = []
        for o in range(lit_off - 8, lit_off + 16, 4):
            if 0 <= o and o + 4 <= len(sdram):
                w = struct.unpack_from("<I", sdram, o)[0]
                if w != str_va and 0x80E40000 <= w <= 0x812A0000:
                    out.append(w)
        return out

    parsed = []
    for lit_off in refs:
        start_off, insns = fn_start_and_insns(lit_off)
        if not insns:
            continue
        tbl_vas = []
        for ins in insns:
            if ins.mnemonic == "ldr" and "[pc," in ins.op_str:
                imm = int(ins.op_str.split("#")[1].rstrip("]"), 16)
                t_va = ((ins.address + 4) & ~3) + imm
                t_off = t_va - base
                if 0 <= t_off + 4 <= len(sdram):
                    w = struct.unpack_from("<I", sdram, t_off)[0]
                    if w != str_va and 0x80E40000 <= w <= 0x812A0000:
                        tbl_vas.append(w)
        lines = []
        for ins in insns:
            if ins.mnemonic in ("movw", "mov.w", "movs") and ins.op_str.startswith("r2, #"):
                lines.append(int(ins.op_str.split("#")[1], 0))
        # Detect multi-group (`cmp rX, #N; bhs`) OR single-group (`cmp rX, #0; beq`)!
        ng = None
        is_single_group = False
        for idx, ins in enumerate(insns):
            if ins.mnemonic == "cmp" and idx + 1 < len(insns):
                nxt_mn = insns[idx + 1].mnemonic
                m = re.match(r"r\d+, #(0x[0-9a-f]+|\d+)$", ins.op_str.strip())
                if m:
                    val = int(m.group(1), 0)
                    if nxt_mn in ("bhs", "bhs.w"):
                        ng = val
                        break
                    if val == 0 and nxt_mn in ("beq", "beq.w"):
                        ng = 1
                        is_single_group = True
                        break
        ops = [x.mnemonic for x in insns]
        parsed.append({
            "lit_off": lit_off,
            "tbl_vas": tbl_vas,
            "pool_vas": collect_nearby_lits(lit_off),
            "lines": lines,
            "ng": ng,
            "is_single": is_single_group,
            "has_vldr": "vldr" in ops,
            "has_vmax": "vmaxnm.f32" in ops,
            "has_vmin": "vminnm.f32" in ops,
            "has_ldrb": any(m in ("ldrb", "ldrb.w") for m in ops),
            "has_ldrsh": any(m in ("ldrsh", "ldrsh.w") for m in ops),
            "has_bl": sum(1 for m in ops if m == "bl"),
            "insns": insns,
        })

    group_counts_fn = None
    group_name_fn = None
    effect_id_fn = None
    effect_name_fn = None
    param_name_fn = None
    param_count_fn = None     # int16_t[ng][MAX] (or [N]) -> exact param count per effect!
    param_flag_fn = None      # uint8_t[ng][MAX] -> toggle/flag per effect
    param_float_fns = []      # vldr (step / def)
    param_i16_ptr_fns = []    # int16_t* [ng][MAX] -> per-param type/id/unit index

    for fn in parsed:
        if not fn["tbl_vas"] or fn["has_vmax"] or fn["has_vmin"]:
            continue
        if fn["ng"] is not None and fn["has_bl"] == 1:
            if fn["has_ldrsh"]:
                group_counts_fn = fn
            elif not fn["has_vldr"] and not fn["has_ldrb"]:
                group_name_fn = fn
        elif fn["ng"] is not None and fn["has_bl"] >= 2:
            if fn["has_ldrb"] and not fn["has_vldr"]:
                param_flag_fn = fn
            elif fn["has_vldr"]:
                param_float_fns.append(fn)
            elif fn["has_ldrsh"]:
                has_ptr_ldr = any(x.mnemonic in ("ldr", "ldr.w") and "lsl #2" in x.op_str for x in fn["insns"])
                if has_ptr_ldr:
                    param_i16_ptr_fns.append(fn)
                else:
                    param_count_fn = fn
        elif fn["has_vldr"]:
            # DLY/FREQ/MOD step getters are >0x90 bytes long (due to 1.0f tempo-sync branch)
            param_float_fns.append(fn)

    ptr_fns = [
        fn for fn in parsed
        if fn["tbl_vas"] and fn["ng"] is not None and fn["has_bl"] >= 2
        and not fn["has_vldr"] and not fn["has_ldrb"] and not fn["has_ldrsh"]
        and not fn["has_vmax"] and not fn["has_vmin"]
    ]
    for fn in ptr_fns:
        idx_ldrs = [x for x in fn["insns"] if x.mnemonic in ("ldr", "ldr.w") and "lsl #2" in x.op_str]
        has_row_mul = any(x.mnemonic in ("rsb", "rsb.w", "mul", "muls") for x in fn["insns"]) or \
                      any(x.mnemonic in ("add", "add.w") and "lsl #" in x.op_str for x in fn["insns"])
        # For 1-group categories:
        #   Effect_ID(0, i):     1 tbl load, 1 indexed ldr [r0, r4, lsl #2]
        #   Effect_Name(0, i):   `ldr r0, [pc]; ldr r0, [r0]; ldr.w r0, [r0, r4, lsl #2]` (double deref, line ~0x2e0..0x6e8)
        #   Param_Name(0, i, p): 2 indexed ldrs [r0, r4, lsl #2] then [r0, r5, lsl #2]
        if fn["is_single"]:
            if len(idx_ldrs) >= 2:
                param_name_fn = fn
            elif len(idx_ldrs) == 1:
                # Effect_Name dereferences `[r0]` once (const char** group_ptr) OR checks cbz r2
                # Effect_ID checks `bl GroupCount` then loads `[r0, r4, lsl #2]`
                has_deref = any(re.match(r"r\d+, \[r\d+\]$", x.op_str.strip()) for x in fn["insns"] if x.mnemonic == "ldr")
                if has_deref:
                    effect_name_fn = fn
                else:
                    effect_id_fn = fn
        else:
            if len(idx_ldrs) == 1:
                effect_id_fn = fn
            elif len(idx_ldrs) >= 2 and not has_row_mul:
                effect_name_fn = fn
            elif len(idx_ldrs) >= 2 and has_row_mul:
                param_name_fn = fn

    # Keep ALL float getters (including DLY/FREQ/MOD which have a 1.0f tempo-sync fast path!)
    # Later line = step/min/max/default block pointer table; earlier = scalar per-effect float table.
    param_float_fns.sort(key=lambda f: min(f["lines"]) if f["lines"] else 0)
    step_fn = param_float_fns[-1] if len(param_float_fns) >= 1 else None
    def_fn = param_float_fns[0] if len(param_float_fns) >= 2 else None

    if not group_counts_fn:
        return {"category": cat_suffix, "error": "group_counts_fn not found", "refs": len(refs)}

    def pick_tbl(fn):
        if fn is None or not fn["tbl_vas"]:
            return None
        return fn["tbl_vas"][-1] if fn["is_single"] else fn["tbl_vas"][0]

    ng = group_counts_fn["ng"]
    gc_va = pick_tbl(group_counts_fn)
    group_counts = [mem.i16(gc_va + g * 2) for g in range(ng)]

    # Group names
    group_names = []
    if ng == 1:
        group_names = [cat_suffix]
    elif group_name_fn:
        gn_va = group_name_fn["tbl_vas"][0]
        for g in range(ng):
            pstr = mem.u32(gn_va + g * 4)
            group_names.append(mem.cstr(pstr) if pstr else "")
    else:
        group_names = [f"Group{g}" for g in range(ng)]

    def rb_of(fn, elem_size):
        if fn is None or ng == 1:
            return 0
        g_reg = "r4" if any(x.mnemonic == "mov" and x.op_str == "r4, r0" for x in fn["insns"]) else "r0"
        rb = compute_row_bytes(fn["insns"], g_reg)
        return rb if rb else (max(group_counts) * elem_size)

    id_va = pick_tbl(effect_id_fn)
    ename_va = pick_tbl(effect_name_fn)
    pc_va = pick_tbl(param_count_fn)
    pf_va = pick_tbl(param_flag_fn)
    pn_va = pick_tbl(param_name_fn)
    # Cross-match (ps_va, pn_va) across all float and ptr candidates so MOD matches 30/30!
    ps_va = None
    if param_float_fns and ptr_fns:
        all_pn_cands = [pn_va] if pn_va else []
        for fn in ptr_fns:
            for w in list(fn["tbl_vas"]) + list(fn["pool_vas"]):
                if w not in all_pn_cands:
                    all_pn_cands.append(w)
        # Prefer pairs that match BOTH idx=0 and idx=1 (when group_counts[0] >= 2)
        def score_pair(p_cand, n_cand):
            hits = 0
            for idx_t in range(min(3, group_counts[0])):
                p0 = mem.u32(p_cand + idx_t * 4)
                n0 = mem.u32(n_cand + idx_t * 4)
                if p0 and n0 and 0 < (n0 - p0) <= 512 and (n0 - p0) % 16 == 0:
                    hits += 1
            return hits
        best = (0, None, None)
        for cand_fn in reversed(param_float_fns):
            p_cands = list(cand_fn["tbl_vas"]) + [w for w in cand_fn["pool_vas"] if w not in cand_fn["tbl_vas"]]
            for pc_va_cand in p_cands:
                for nc_va_cand in all_pn_cands:
                    sc = score_pair(pc_va_cand, nc_va_cand)
                    if sc > best[0]:
                        best = (sc, pc_va_cand, nc_va_cand)
                        if sc == min(3, group_counts[0]):
                            step_fn = cand_fn
                            break
                if best[0] == min(3, group_counts[0]):
                    break
            if best[0] == min(3, group_counts[0]):
                break
        if best[0] > 0:
            ps_va, pn_va = best[1], best[2]
    if ps_va is None:
        ps_va = pick_tbl(step_fn)
    pd_va = pick_tbl(def_fn)
    pi16_va = pick_tbl(param_i16_ptr_fns[0]) if param_i16_ptr_fns else None

    id_rb = rb_of(effect_id_fn, 4)
    pc_rb = rb_of(param_count_fn, 2)
    pf_rb = rb_of(param_flag_fn, 1)
    pn_rb = rb_of(param_name_fn, 4)
    ps_rb = rb_of(step_fn, 4)
    if ng > 1 and pn_rb and ps_rb != pn_rb:
        ps_rb = pn_rb
    # For MOD (and any multi-group category), verify ps_va[g=1][0] - ps_va[g=0][0] matches 70*4=280
    if ng > 1 and ps_va and pn_va:
        g1_p0 = mem.u32(ps_va + 280)
        g1_n0 = mem.u32(pn_va + 280)
        if g1_p0 and g1_n0 and 0 < (g1_n0 - g1_p0) <= 512 and (g1_n0 - g1_p0) % 16 == 0:
            ps_rb = 280
            pn_rb = 280
    pd_rb = rb_of(def_fn, 4)
    pi16_rb = rb_of(param_i16_ptr_fns[0] if param_i16_ptr_fns else None, 4)

    # For 1-group Effect_Name, ename_va holds a pointer to `const char *names[N]` (in RW or rodata)
    def read_effect_name_ptr(g, idx):
        if ename_va is None:
            return None
        if ng == 1:
            tbl = mem.u32(ename_va)
            if tbl and (mem.rw_va <= tbl < mem.rw_end or mem.sdram_base <= tbl < mem.sdram_end):
                # Check if tbl points to a valid string or an array of string pointers
                maybe_str = mem.u32(tbl)
                if maybe_str and mem.cstr(maybe_str) is not None:
                    return mem.u32(tbl + idx * 4)
            return mem.u32(ename_va + idx * 4)
        grp_tbl = mem.u32(ename_va + g * 4)
        return mem.u32(grp_tbl + idx * 4) if grp_tbl else None

    effects = []
    for g in range(ng):
        cnt = group_counts[g]
        gname = group_names[g] if g < len(group_names) else f"Group{g}"
        for idx in range(cnt):
            eid = mem.u32(id_va + g * id_rb + idx * 4) if id_va else None
            ename = mem.cstr(read_effect_name_ptr(g, idx))
            pc = mem.i16(pc_va + g * pc_rb + idx * 2) if pc_va else 0
            pflag = mem.u8(pf_va + g * pf_rb + idx) if pf_va else None
            pnames_ptr = mem.u32(pn_va + g * pn_rb + idx * 4) if pn_va else None
            pstep_ptr = mem.u32(ps_va + g * ps_rb + idx * 4) if ps_va else None
            pdef_ptr = mem.u32(pd_va + g * pd_rb + idx * 4) if pd_va else None
            pi16_ptr = mem.u32(pi16_va + g * pi16_rb + idx * 4) if pi16_va else None

            # Cross-check param_count from contiguous block layout:
            #   float step[N], float min[N], float max[N], float default[N], const char *name[N]
            contiguous = False
            if pstep_ptr and pnames_ptr and pnames_ptr > pstep_ptr and (pnames_ptr - pstep_ptr) % 16 == 0:
                inferred_pc = (pnames_ptr - pstep_ptr) // 16
                if 0 < inferred_pc <= 32:
                    contiguous = True
                    if not pc or pc <= 0 or pc > 32:
                        pc = inferred_pc
            # Fallback for MOD (where pstep_ptr points to the exact contiguous block even if pnames_ptr mismatches)
            if not contiguous and pstep_ptr and pc and 0 < pc <= 32:
                cand_pn = pstep_ptr + 16 * pc
                first_s = mem.cstr(mem.u32(cand_pn)) if mem.u32(cand_pn) else None
                if first_s and len(first_s) > 0 and all(32 <= ord(ch) < 127 for ch in first_s):
                    pnames_ptr = cand_pn
                    contiguous = True
            if pc is None or pc < 0 or pc > 32:
                pc = 0

            params = []
            for p_idx in range(pc):
                pname = mem.cstr(mem.u32(pnames_ptr + p_idx * 4)) if pnames_ptr else None
                step_val = mem.f32(pstep_ptr + p_idx * 4) if pstep_ptr else None
                if contiguous:
                    min_val = mem.f32(pstep_ptr + (pc + p_idx) * 4)
                    max_val = mem.f32(pstep_ptr + (2 * pc + p_idx) * 4)
                    def_val = mem.f32(pstep_ptr + (3 * pc + p_idx) * 4)
                else:
                    min_val = None
                    max_val = None
                    def_val = mem.f32(pdef_ptr + p_idx * 4) if pdef_ptr else None
                pid_or_type = mem.i16(pi16_ptr + p_idx * 2) if pi16_ptr else None
                params.append({
                    "index": p_idx,
                    "name": pname,
                    "min": round(min_val, 4) if min_val is not None else None,
                    "max": round(max_val, 4) if max_val is not None else None,
                    "default": round(def_val, 4) if def_val is not None else None,
                    "step": round(step_val, 4) if step_val is not None else None,
                    "param_id_or_type": pid_or_type,
                })

            effects.append({
                "category": cat_suffix,
                "group_index": g,
                "group_name": gname,
                "index_in_group": idx,
                "effect_id": f"0x{eid:08x}" if eid is not None else None,
                "effect_id_int": eid,
                "name": ename,
                "flag": pflag,
                "param_count": pc,
                "contiguous_param_block": contiguous,
                "params": params,
            })

    return {
        "category": cat_suffix,
        "group_count": ng,
        "group_names": group_names,
        "group_effect_counts": group_counts,
        "effect_count": len(effects),
        "effects": effects,
    }


def extract_hotone_dsp_tables(mem):
    """Extract all 17 Hotone_*.c DSP algorithm ID tables."""
    sdram = mem.sdram
    base = 0x80E00000
    out = {}
    pos = 0
    while True:
        i = sdram.find(b"AlgorNum < Get_Hotone_", pos)
        if i < 0:
            break
        e = sdram.find(b"\x00", i)
        fn_str = sdram[i + 15 : e].decode()
        cat_name = fn_str.split("_")[1]
        k = sdram.rfind(b"\x50\xf8\x21\x00", max(0, i - 0x100), i)
        if k >= 0:
            ldr_off = k - 2
            hw = struct.unpack_from("<H", sdram, ldr_off)[0]
            if (hw & 0xF800) == 0x4800:
                imm = (hw & 0xFF) << 2
                pool_off = ((ldr_off + 4) & ~3) + imm
                tbl_va = struct.unpack_from("<I", sdram, pool_off)[0]
                bx = sdram.find(b"\x70\x47", e, e + 0x120)
                num = struct.unpack_from("<H", sdram, bx - 2)[0] & 0xFF if bx >= 2 else 0
                if cat_name != "InputSource":
                    ids = [mem.u32(tbl_va + j * 4) for j in range(num)]
                    out[cat_name] = {
                        "count": num,
                        "tbl_va": f"0x{tbl_va:08x}",
                        "ids_range": [f"0x{ids[0]:08x}", f"0x{ids[-1]:08x}"] if ids else [],
                        "ids": [f"0x{x:08x}" for x in ids if x is not None],
                    }
        pos = e + 1
    return out


def extract_dsp_ipc_commands(sec0):
    seg2_off = struct.unpack_from("<I", sec0, 8)[0]
    cmds = {}
    for off in range(0x1C, seg2_off, 4):
        w = struct.unpack_from("<I", sec0, off)[0]
        if 0x30010000 <= w <= 0x300900FF and (w & 0xFFFF) < 0x100:
            cmds.setdefault(f"0x{w:08x}", []).append(f"0x{off - 0x1C:06x}")
    return dict(sorted(cmds.items()))


def check_crc8_table(blob, poly):
    tbl = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = ((c << 1) ^ poly) & 0xFF if c & 0x80 else (c << 1) & 0xFF
        tbl.append(c)
    at = blob.find(bytes(tbl))
    return f"0x{at:06x}" if at >= 0 else None


def main():
    os.makedirs(DOCS_DIR, exist_ok=True)
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    summaries = {}

    for fw in FIRMWARES:
        print(f"=== Extracting {fw['name']} ({fw['model']}) ===")
        mem, sec0 = load_firmware(fw["dir"])
        text_end_off = int(mem.header["sdram_text_len"], 16)
        # Note: SDRAM .text ends around seg2_off - base_fo (0x3fe58)
        print(f"  Source: {mem.source_mode}, SDRAM_exec=0x{len(mem.sdram):x}, "
              f"RW={mem.header['rw_data_va']} ({mem.header['rw_data_size']} B), "
              f"veneers={mem.header['veneer_prologue_hits']}")

        categories = {}
        total_effects = 0
        total_params = 0
        total_contig = 0
        for cat, suffix, cat_id in CATEGORY_FILES:
            res = find_category_tables(mem, md, suffix, text_end_off)
            if res is None or "error" in res:
                print(f"  [WARN] {cat}: {res}")
                continue
            ec = res["effect_count"]
            pc = sum(e["param_count"] for e in res["effects"])
            cg = sum(1 for e in res["effects"] if e["contiguous_param_block"])
            named = sum(1 for e in res["effects"] if e["name"])
            total_effects += ec
            total_params += pc
            total_contig += cg
            print(f"  {cat:7s}: {res['group_count']:2d} grp, {ec:3d} eff ({named:3d} named), "
                  f"{pc:4d} params (contig={cg:3d}/{ec:3d})  groups={res['group_names']}")
            categories[cat] = res

        dsp_tables = extract_hotone_dsp_tables(mem)
        ipc_cmds = extract_dsp_ipc_commands(sec0)
        crc_info = {
            "crc8_poly_0x07_ht_packet": check_crc8_table(sec0, 0x07),
            "crc8_poly_0x31_ht_sysex": check_crc8_table(sec0, 0x31),
        }

        catalog = {
            "firmware": fw["name"],
            "model": fw["model"],
            "version": fw["version"],
            "memory_map": mem.header,
            "category_id_map": {f"0x{k:02x}": v for k, v in CATEGORY_ID_NAMES.items()},
            "summary": {
                "ui_categories": len(categories),
                "ui_total_effects": total_effects,
                "ui_total_params": total_params,
                "ui_contiguous_param_blocks": total_contig,
                "dsp_algorithm_categories": len(dsp_tables),
                "dsp_total_algorithms": sum(v["count"] for v in dsp_tables.values()),
                "ipc_command_count": len(ipc_cmds),
            },
            "crc_tables": crc_info,
            "dsp_ipc_commands": ipc_cmds,
            "dsp_algorithm_tables": dsp_tables,
            "categories": categories,
        }
        with open(fw["out_json"], "w", encoding="utf-8") as fh:
            json.dump(catalog, fh, indent=2)
        print(f"  -> Wrote {fw['out_json']}: {len(categories)}/18 cats, {total_effects} UI effects, "
              f"{total_params} params ({total_contig}/{total_effects} contig), "
              f"{catalog['summary']['dsp_total_algorithms']} DSP IDs, {len(ipc_cmds)} IPC cmds")
        summaries[fw["name"]] = catalog

    print("\n=== MP-350 v1.4.0 vs MP-380 v1.7.0 Diff ===")
    s350, s380 = summaries["mp350_v1.4.0"], summaries["mp380_v1.7.0"]
    diffs = 0
    for cat, _, _ in CATEGORY_FILES:
        c1 = s350["categories"].get(cat, {})
        c2 = s380["categories"].get(cat, {})
        n1, n2 = c1.get("effect_count", 0), c2.get("effect_count", 0)
        p1 = sum(e["param_count"] for e in c1.get("effects", []))
        p2 = sum(e["param_count"] for e in c2.get("effects", []))
        if n1 != n2 or p1 != p2:
            print(f"  {cat}: MP-350=({n1} eff, {p1} params) vs MP-380=({n2} eff, {p2} params)")
            diffs += 1
        e1 = {(e["effect_id"], e["name"]) for e in c1.get("effects", [])}
        e2 = {(e["effect_id"], e["name"]) for e in c2.get("effects", [])}
        if e1 != e2:
            print(f"    names/ids only_350={sorted(e1 - e2)[:5]}  only_380={sorted(e2 - e1)[:5]}")
            diffs += 1
    if diffs == 0:
        print("  All 18 UI effect catalogs are IDENTICAL in count/IDs/params!")
    cmds1 = set(s350["dsp_ipc_commands"].keys())
    cmds2 = set(s380["dsp_ipc_commands"].keys())
    print(f"  IPC cmds only MP-350: {sorted(cmds1 - cmds2)}")
    print(f"  IPC cmds only MP-380: {sorted(cmds2 - cmds1)}")
    print(f"  CRC-8 tables: MP-350={s350['crc_tables']}  MP-380={s380['crc_tables']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
