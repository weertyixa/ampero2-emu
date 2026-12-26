#!/usr/bin/env python3
"""Parse, validate, reconstruct, and diff ADI SHARC+ (ADSP-215xx/SC5xx) LDR boot streams.

Tailored for Hotone Ampero II / II Stage / II Stomp firmware sec_10.bin images
(ADSP-21573 dual-core SHARC+ boot stream: initcode + Core 1 + Core 2).

Header format (16 bytes, little-endian):
    uint32 block_code : [31:24] HDRSIGN (0xAC = Core 1 / init, 0xAB = Core 2)
                        [23:16] HDRCHK  (XOR checksum byte; XOR of all 16 header bytes == 0)
                        [15:0]  BFLAG_* bits:
                                  0x000F  DMACODE (observed: 0x0002 = 32-bit DMA)
                                  0x0100  BFLAG_FILL   (no payload; fill byte_count bytes with argument)
                                  0x0800  BFLAG_INIT   (execute initcode at target_addr)
                                  0x1000  BFLAG_IGNORE (skip / metadata block; argument = jump offset)
                                  0x4000  BFLAG_FIRST  (first block of a DXE stream)
                                  0x8000  BFLAG_FINAL  (final block; jump to target_addr)
    uint32 target_addr
    uint32 byte_count
    uint32 argument

Usage:
    python tools/sharc_ldr_unpack.py firmware/mp380_v1.7.0/sec_10.bin \
        -o firmware/mp380_v1.7.0/sharc_segments
    python tools/sharc_ldr_unpack.py firmware/mp380_v1.7.0/sec_10.bin \
        --diff firmware/mp350_v1.4.0/sec_10.bin firmware/mp300_v2.5.0/sec_10.bin
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import struct
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

BFLAG_FILL = 0x0100
BFLAG_INIT = 0x0800
BFLAG_IGNORE = 0x1000
BFLAG_FIRST = 0x4000
BFLAG_FINAL = 0x8000


@dataclass
class LdrBlock:
    index: int
    dxe_index: int
    file_offset: int
    block_code: int
    hdrsign: int
    hdrchk: int
    flags: int
    target_addr: int
    byte_count: int
    argument: int
    payload: bytes
    xor_ok: bool

    @property
    def is_fill(self) -> bool:
        return bool(self.flags & BFLAG_FILL)

    @property
    def is_init(self) -> bool:
        return bool(self.flags & BFLAG_INIT)

    @property
    def is_ignore(self) -> bool:
        return bool(self.flags & BFLAG_IGNORE)

    @property
    def is_first(self) -> bool:
        return bool(self.flags & BFLAG_FIRST)

    @property
    def is_final(self) -> bool:
        return bool(self.flags & BFLAG_FINAL)

    @property
    def end_addr(self) -> int:
        return self.target_addr + self.byte_count

    @property
    def kind(self) -> str:
        if self.is_final:
            return "FINAL"
        if self.is_init:
            return "INIT"
        if self.is_first:
            return "FIRST"
        if self.is_fill:
            return "FILL"
        return "DATA"

    @property
    def payload_sha1(self) -> str:
        if self.is_fill:
            return f"FILL({self.argument:08X})"
        return hashlib.sha1(self.payload).hexdigest()


@dataclass
class Segment:
    name: str
    dxe_index: int
    core: str
    region: str
    start_addr: int
    end_addr: int
    data: bytearray
    block_indices: List[int] = field(default_factory=list)
    data_bytes: int = 0
    fill_bytes: int = 0
    gap_bytes: int = 0
    has_init: bool = False
    has_final: bool = False

    @property
    def size(self) -> int:
        return self.end_addr - self.start_addr


def shannon_entropy(buf: bytes) -> float:
    if not buf:
        return 0.0
    counts = Counter(buf)
    total = len(buf)
    return -sum((c / total) * math.log2(c / total) for c in counts.values())


def parse_ldr(path: Path) -> Tuple[List[LdrBlock], int]:
    raw = path.read_bytes()
    size = len(raw)
    blocks: List[LdrBlock] = []
    off = 0
    idx = 0
    dxe_idx = -1

    while off < size:
        if off + 16 > size:
            raise ValueError(
                f"Truncated header at offset 0x{off:X} ({size - off} bytes left)"
            )
        hdr = raw[off : off + 16]
        code, addr, cnt, arg = struct.unpack("<IIII", hdr)
        xor_val = 0
        for b in hdr:
            xor_val ^= b
        sig = (code >> 24) & 0xFF
        chk = (code >> 16) & 0xFF
        flags = code & 0xFFFF

        if xor_val != 0:
            raise ValueError(
                f"Block {idx} @ 0x{off:X}: bad header XOR checksum 0x{xor_val:02X} "
                f"(code=0x{code:08X})"
            )
        if (sig & 0xF0) != 0xA0:
            raise ValueError(
                f"Block {idx} @ 0x{off:X}: unexpected HDRSIGN 0x{sig:02X} "
                f"(code=0x{code:08X})"
            )

        if flags & BFLAG_FIRST:
            dxe_idx += 1

        is_fill = bool(flags & BFLAG_FILL)
        payload_len = 0 if is_fill else cnt
        if off + 16 + payload_len > size:
            raise ValueError(
                f"Block {idx} @ 0x{off:X}: payload overruns EOF "
                f"(need {payload_len}, have {size - off - 16})"
            )
        payload = b"" if is_fill else raw[off + 16 : off + 16 + payload_len]

        blocks.append(
            LdrBlock(
                index=idx,
                dxe_index=dxe_idx,
                file_offset=off,
                block_code=code,
                hdrsign=sig,
                hdrchk=chk,
                flags=flags,
                target_addr=addr,
                byte_count=cnt,
                argument=arg,
                payload=payload,
                xor_ok=True,
            )
        )
        off += 16 + payload_len
        idx += 1

    if off != size:
        raise ValueError(f"Stream walk ended at 0x{off:X}, expected EOF 0x{size:X}")
    return blocks, size


def classify_region(addr: int) -> Tuple[str, str]:
    """Map an ADSP-21573 system byte address to (core_label, region_label)."""
    if 0x28240000 <= addr < 0x28260000:
        return ("core1", "L1_blk0")
    if 0x282C0000 <= addr < 0x282E0000:
        return ("core1", "L1_blk1")
    if 0x28300000 <= addr < 0x28310000:
        return ("core1", "L1_blk2")
    if 0x28380000 <= addr < 0x28390000:
        return ("core1", "L1_blk3")
    if 0x28A40000 <= addr < 0x28A60000:
        return ("core2", "L1_blk0")
    if 0x28AC0000 <= addr < 0x28AE0000:
        return ("core2", "L1_blk1")
    if 0x28B00000 <= addr < 0x28B10000:
        return ("core2", "L1_blk2")
    if 0x28B80000 <= addr < 0x28B90000:
        return ("core2", "L1_blk3")
    if 0x20000000 <= addr < 0x20100000:
        return ("shared", "L2_SRAM")
    if 0x80000000 <= addr < 0xC0000000:
        return ("shared", "DDR3_DMC0")
    return ("unknown", f"addr_{addr:08X}")


def core_name_for_dxe(dxe_index: int) -> str:
    return {0: "init", 1: "core1", 2: "core2"}.get(dxe_index, f"dxe{dxe_index}")


def reconstruct_segments(blocks: List[LdrBlock], max_gap: int = 0x1000) -> List[Segment]:
    """Coalesce DATA/FILL blocks per (dxe_index, region) into contiguous memory images.

    Blocks separated by <= max_gap bytes inside the same region are merged (with
    gaps explicitly zero-padded and recorded in gap_bytes). Larger gaps produce
    separate segment files so sparse DDR3 spaces do not inflate outputs.
    """
    dxe_flags: Dict[int, Tuple[bool, bool]] = {}
    grouped: Dict[Tuple[int, str], List[LdrBlock]] = {}

    for b in blocks:
        hi, hf = dxe_flags.get(b.dxe_index, (False, False))
        dxe_flags[b.dxe_index] = (hi or b.is_init, hf or b.is_final)
        if b.is_first or b.is_init or b.is_final or b.byte_count == 0:
            continue
        _, region = classify_region(b.target_addr)
        grouped.setdefault((b.dxe_index, region), []).append(b)

    segments: List[Segment] = []
    for (dxe_idx, region), blks in sorted(grouped.items()):
        blks_sorted = sorted(blks, key=lambda x: (x.target_addr, x.index))
        core = core_name_for_dxe(dxe_idx)
        hi, hf = dxe_flags.get(dxe_idx, (False, False))

        # Partition into runs separated by <= max_gap
        runs: List[List[LdrBlock]] = []
        for b in blks_sorted:
            if not runs:
                runs.append([b])
                continue
            cur_end = max(x.end_addr for x in runs[-1])
            if b.target_addr - cur_end <= max_gap:
                runs[-1].append(b)
            else:
                runs.append([b])

        for r_idx, run in enumerate(runs):
            start = min(x.target_addr for x in run)
            end = max(x.end_addr for x in run)
            buf = bytearray(end - start)
            covered = bytearray(end - start)
            data_bytes = 0
            fill_bytes = 0
            for b in run:
                rel = b.target_addr - start
                if b.is_fill:
                    fill_word = struct.pack("<I", b.argument)
                    # Repeat 32-bit fill pattern across byte_count bytes
                    full = (fill_word * ((b.byte_count + 3) // 4))[: b.byte_count]
                    buf[rel : rel + b.byte_count] = full
                    fill_bytes += b.byte_count
                else:
                    buf[rel : rel + b.byte_count] = b.payload
                    data_bytes += b.byte_count
                covered[rel : rel + b.byte_count] = b"\x01" * b.byte_count
            gap_bytes = len(covered) - sum(covered)

            seg_name = f"{core}_{region}_{start:08x}.bin"
            if len(runs) > 1:
                seg_name = f"{core}_{region}_{r_idx}_{start:08x}.bin"
            segments.append(
                Segment(
                    name=seg_name,
                    dxe_index=dxe_idx,
                    core=core,
                    region=region,
                    start_addr=start,
                    end_addr=end,
                    data=buf,
                    block_indices=[b.index for b in run],
                    data_bytes=data_bytes,
                    fill_bytes=fill_bytes,
                    gap_bytes=gap_bytes,
                    has_init=hi,
                    has_final=hf,
                )
            )
    return segments


def guess_segment_type(seg: Segment) -> str:
    if seg.data_bytes == 0:
        return "bss_zero"
    raw = bytes(seg.data)
    if seg.core == "init":
        return "initcode_visa_and_tables"
    if seg.start_addr in (0x28240000, 0x28A40000) and seg.size >= 0x300:
        return "ivt_and_l1_blk0"
    if seg.start_addr in (0x8072D340, 0x8866C2E0) or (
        seg.size == 0x2B5004 and seg.region == "DDR3_DMC0"
    ):
        return "cab_ir_bank_f16_3696x384"
    if seg.start_addr in (0x28300000, 0x28B00000) and seg.size == 0x8000:
        return "l1_ir_bank_f16_32x384_plus_data"
    if seg.start_addr in (0x20010000, 0x200A0000):
        return "code_visa_l2"
    if seg.start_addr in (0x80A00000, 0x80D00000):
        return "code_visa_ddr3"
    if seg.start_addr == 0x80632974 or (
        seg.core == "core1" and 0x80600000 <= seg.start_addr < 0x80700000
    ):
        return "tables_f32_and_pcm_samples_i16"
    if 0x88600000 <= seg.start_addr < 0x8866C2E0:
        return "tables_f32_and_bss"
    return "data_and_bss"


def find_dxe_names(blocks: List[LdrBlock]) -> List[Dict[str, str]]:
    found = []
    for b in blocks:
        if not b.is_fill and b".dxe" in b.payload:
            for m in re.finditer(rb"[A-Za-z0-9_\-\.]+\.dxe", b.payload):
                found.append(
                    {
                        "dxe_index": b.dxe_index,
                        "core": core_name_for_dxe(b.dxe_index),
                        "addr": f"0x{b.target_addr + m.start():08X}",
                        "name": m.group().decode("ascii", "ignore"),
                    }
                )
    return found


def diff_streams(base_path: Path, other_paths: List[Path]) -> None:
    base_blks, base_sz = parse_ldr(base_path)
    print(f"=== Base: {base_path.name} ({base_sz:,} B, {len(base_blks)} blocks) ===")
    for op in other_paths:
        o_blks, o_sz = parse_ldr(op)
        print(f"\n--- Compare vs {op} ({o_sz:,} B, {len(o_blks)} blocks, delta={base_sz - o_sz:+d} B) ---")
        for dxe_idx in sorted(set(b.dxe_index for b in base_blks) | set(b.dxe_index for b in o_blks)):
            b_sub = [b for b in base_blks if b.dxe_index == dxe_idx]
            o_sub = [b for b in o_blks if b.dxe_index == dxe_idx]
            b_data = sum(b.byte_count for b in b_sub if not b.is_fill)
            o_data = sum(b.byte_count for b in o_sub if not b.is_fill)
            b_fill = sum(b.byte_count for b in b_sub if b.is_fill)
            o_fill = sum(b.byte_count for b in o_sub if b.is_fill)
            exact = 0
            raw_same = 0
            for a, b in zip(b_sub, o_sub):
                if (
                    a.hdrsign == b.hdrsign
                    and a.flags == b.flags
                    and a.target_addr == b.target_addr
                    and a.byte_count == b.byte_count
                    and a.payload_sha1 == b.payload_sha1
                ):
                    exact += 1
                if a.payload_sha1 == b.payload_sha1 and a.byte_count == b.byte_count:
                    raw_same += 1
            cname = core_name_for_dxe(dxe_idx)
            print(
                f"  {cname:5s}: blocks {len(b_sub)} vs {len(o_sub)} | "
                f"exact={exact} payload_same={raw_same} | "
                f"DATA delta={b_data - o_data:+d} B | FILL delta={b_fill - o_fill:+d} B"
            )


def main() -> int:
    ap = argparse.ArgumentParser(description="Unpack and inspect ADI SHARC+ LDR boot streams.")
    ap.add_argument("ldr_file", type=Path, help="Input sec_10.bin / .ldr file")
    ap.add_argument("-o", "--out-dir", type=Path, default=None, help="Output directory for segments and segment_map.json")
    ap.add_argument("--max-gap", type=lambda x: int(x, 0), default=0x1000, help="Max gap bytes to zero-fill when coalescing (default 0x1000)")
    ap.add_argument("--diff", type=Path, nargs="*", default=[], help="Optional other .ldr files to diff against input")
    args = ap.parse_args()

    if not args.ldr_file.is_file():
        print(f"ERROR: file not found: {args.ldr_file}", file=sys.stderr)
        return 1

    blocks, file_size = parse_ldr(args.ldr_file)
    dxe_names = find_dxe_names(blocks)
    dxe_summary = []
    for dxe_idx in sorted(set(b.dxe_index for b in blocks)):
        sub = [b for b in blocks if b.dxe_index == dxe_idx]
        first = next((b for b in sub if b.is_first), None)
        dxe_summary.append(
            {
                "dxe_index": dxe_idx,
                "core": core_name_for_dxe(dxe_idx),
                "hdrsign": f"0x{sub[0].hdrsign:02X}",
                "block_range": [sub[0].index, sub[-1].index],
                "block_count": len(sub),
                "file_start": f"0x{sub[0].file_offset:06X}",
                "first_addr": f"0x{first.target_addr:08X}" if first else None,
                "first_jump_arg": f"0x{first.argument:08X}" if first else None,
                "data_bytes": sum(b.byte_count for b in sub if not b.is_fill),
                "fill_bytes": sum(b.byte_count for b in sub if b.is_fill),
                "has_init": any(b.is_init for b in sub),
                "has_final": any(b.is_final for b in sub),
            }
        )

    print(
        f"Parsed {args.ldr_file}: {file_size:,} bytes (0x{file_size:X}), "
        f"{len(blocks)} blocks, ALL header XOR checksums OK, exact EOF match."
    )
    for d in dxe_summary:
        print(
            f"  DXE {d['dxe_index']} ({d['core']:5s}) sig={d['hdrsign']} "
            f"blks={d['block_range'][0]}..{d['block_range'][1]} ({d['block_count']:3d}) "
            f"first_addr={d['first_addr']} DATA={d['data_bytes']:,}B FILL={d['fill_bytes']:,}B "
            f"init={d['has_init']} final={d['has_final']}"
        )
    if dxe_names:
        print("  Embedded DXE names:", ", ".join(f"{n['name']} @ {n['addr']}" for n in dxe_names))

    if args.out_dir is not None:
        args.out_dir.mkdir(parents=True, exist_ok=True)
        # Clean previous .bin outputs if regenerating
        segments = reconstruct_segments(blocks, max_gap=args.max_gap)
        seg_entries = []
        for seg in segments:
            out_path = args.out_dir / seg.name
            out_path.write_bytes(seg.data)
            ent = round(shannon_entropy(bytes(seg.data)), 4)
            sha1 = hashlib.sha1(seg.data).hexdigest()
            seg_type = guess_segment_type(seg)
            entry = {
                "file": seg.name,
                "dxe_index": seg.dxe_index,
                "core": seg.core,
                "region": seg.region,
                "type": seg_type,
                "start_addr": f"0x{seg.start_addr:08X}",
                "end_addr": f"0x{seg.end_addr:08X}",
                "size_bytes": seg.size,
                "data_bytes": seg.data_bytes,
                "fill_bytes": seg.fill_bytes,
                "gap_bytes": seg.gap_bytes,
                "entropy": ent,
                "sha1": sha1,
                "has_init": seg.has_init,
                "has_final": seg.has_final,
                "block_count": len(seg.block_indices),
                "first_block": seg.block_indices[0],
                "last_block": seg.block_indices[-1],
            }
            seg_entries.append(entry)
            print(
                f"    -> {seg.name:34s} {entry['start_addr']}..{entry['end_addr']} "
                f"({seg.size:9,d} B, ent={ent:.3f}) [{seg_type}]"
            )

        manifest = {
            "source_file": str(args.ldr_file),
            "file_size_bytes": file_size,
            "file_size_hex": f"0x{file_size:X}",
            "total_blocks": len(blocks),
            "xor_checksum_errors": 0,
            "exact_eof_match": True,
            "target_dsp_chip": "ADSP-21573 (dual-core SHARC+, 1 MB L2 @ 0x20000000, DMC0 DDR3 @ 0x80000000)",
            "dxe_streams": dxe_summary,
            "embedded_dxe_names": dxe_names,
            "segments": seg_entries,
        }
        map_path = args.out_dir / "segment_map.json"
        map_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote {len(segments)} segment binaries and {map_path}")

    if args.diff:
        print()
        diff_streams(args.ldr_file, args.diff)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
