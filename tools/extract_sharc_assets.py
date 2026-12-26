#!/usr/bin/env python3
"""Extract SHARC+ cab IR banks (3,728 x 384 float16 -> float32 LE) and
Core 1 PCM drum kit (13 mono int16 samples @ 48 kHz) from reconstructed
MP-380 v1.7.0 SHARC+ segments into emu/dsp_engine/assets/.
"""

from __future__ import annotations

import json
import math
import pathlib
import sys
import numpy as np

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
SEG_DIR = REPO_ROOT / "firmware" / "mp380_v1.7.0" / "sharc_segments"
SEG_MAP_PATH = SEG_DIR / "segment_map.json"
OUT_DIR = REPO_ROOT / "emu" / "dsp_engine" / "assets"

IR_LEN = 384
DDR3_IR_ADDR = 0x8072D340
DDR3_IR_COUNT = 3696
L1_IR_ADDR = 0x28300000
L1_IR_COUNT = 32

# Verified Core 1 PCM drum sample blocks (DSP_SHARC_LDR.md section 5.2)
DRUM_SAMPLES = [
    (0x80632974, 8702,  "kick",        "Kick"),
    (0x806370EC, 19394, "low_tom",     "Low Tom"),
    (0x80640988, 14460, "snare_1",     "Snare 1"),
    (0x80647B3C, 8464,  "hihat_closed","Closed Hi-Hat"),
    (0x8064BD98, 18044, "snare_tom",   "Mid Tom / Snare"),
    (0x80654CE0, 24000, "snare_rim",   "Snare Rim"),
    (0x80660920, 16686, "clap",        "Clap / Perc"),
    (0x80668BDC, 21088, "hihat_open",  "Open Hi-Hat"),
    (0x806730F8, 32450, "ride",        "Ride Cymbal"),
    (0x80682EC4, 75672, "crash",       "Crash Cymbal"),
    (0x806A7E38, 17446, "shaker",      "Shaker / Tamb"),
    (0x806B0788, 23776, "floor_tom",   "Floor Tom"),
    (0x806BC2B8, 19596, "hihat_pedal", "Hi-Hat Pedal / Perc"),
]


def load_segment_by_region(seg_map: dict, core: str, addr: int) -> tuple[bytes, int]:
    for seg in seg_map["segments"]:
        if seg["core"] != core:
            continue
        start = int(seg["start_addr"], 16)
        end = int(seg["end_addr"], 16)
        if start <= addr < end:
            data = (SEG_DIR / seg["file"]).read_bytes()
            return data, start
    raise RuntimeError(f"No segment found for core={core} addr=0x{addr:08X}")


def main() -> int:
    if not SEG_MAP_PATH.is_file():
        print(f"ERROR: missing {SEG_MAP_PATH}", file=sys.stderr)
        return 1

    seg_map = json.loads(SEG_MAP_PATH.read_text(encoding="utf-8"))
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # --- 1. Extract L1 (32) + DDR3 (3,696) cab IRs ---
    l1_bytes, l1_start = load_segment_by_region(seg_map, "core1", L1_IR_ADDR)
    ddr_bytes, ddr_start = load_segment_by_region(seg_map, "core1", DDR3_IR_ADDR)

    l1_off = L1_IR_ADDR - l1_start
    l1_size = L1_IR_COUNT * IR_LEN * 2
    ddr_off = DDR3_IR_ADDR - ddr_start
    ddr_size = DDR3_IR_COUNT * IR_LEN * 2

    l1_f16 = np.frombuffer(l1_bytes[l1_off : l1_off + l1_size], dtype="<f2")
    ddr_f16 = np.frombuffer(ddr_bytes[ddr_off : ddr_off + ddr_size], dtype="<f2")

    assert l1_f16.size == L1_IR_COUNT * IR_LEN, f"L1 IR size mismatch: {l1_f16.size}"
    assert ddr_f16.size == DDR3_IR_COUNT * IR_LEN, f"DDR3 IR size mismatch: {ddr_f16.size}"

    # Verify zero NaNs / Infs
    l1_nan = int(np.sum(~np.isfinite(l1_f16)))
    ddr_nan = int(np.sum(~np.isfinite(ddr_f16)))
    if l1_nan or ddr_nan:
        print(f"ERROR: non-finite values in IRs: l1={l1_nan} ddr={ddr_nan}", file=sys.stderr)
        return 1

    # Pack L1 (indices 0..31) followed by DDR3 (indices 32..3727) as float32 LE
    all_irs_f32 = np.concatenate([l1_f16.astype("<f4"), ddr_f16.astype("<f4")])
    total_irs = L1_IR_COUNT + DDR3_IR_COUNT
    assert all_irs_f32.size == total_irs * IR_LEN

    irs_out_path = OUT_DIR / "sharc_cab_irs.bin"
    irs_out_path.write_bytes(all_irs_f32.tobytes())

    irs_2d = all_irs_f32.reshape(total_irs, IR_LEN)
    ir_min = float(np.min(irs_2d))
    ir_max = float(np.max(irs_2d))
    ir_std = float(np.std(irs_2d))

    # --- 2. Extract 13 Core 1 int16 PCM drum samples @ 48 kHz ---
    drum_chunks: list[bytes] = []
    drum_manifest: list[dict] = []
    cursor_samples = 0

    for idx, (addr, count, key, label) in enumerate(DRUM_SAMPLES):
        seg_data, seg_start = load_segment_by_region(seg_map, "core1", addr)
        off = addr - seg_start
        nbytes = count * 2
        if off + nbytes > len(seg_data):
            print(f"ERROR: drum sample {key} @ 0x{addr:08X} exceeds segment", file=sys.stderr)
            return 1
        raw = seg_data[off : off + nbytes]
        pcm = np.frombuffer(raw, dtype="<i2")
        peak_i16 = int(np.max(np.abs(pcm.astype(np.int32))))
        rms = float(np.sqrt(np.mean((pcm.astype(np.float64) / 32768.0) ** 2)))
        rms_dbfs = round(20.0 * math.log10(max(rms, 1e-12)), 2)
        zcr = round(float(np.mean((pcm[:-1] >= 0) != (pcm[1:] >= 0))), 4) if count > 1 else 0.0

        drum_chunks.append(raw)
        drum_manifest.append({
            "index": idx,
            "key": key,
            "name": label,
            "source_addr": f"0x{addr:08X}",
            "offset_samples": cursor_samples,
            "length_samples": count,
            "offset_bytes": cursor_samples * 2,
            "byte_length": nbytes,
            "duration_ms": round(count / 48.0, 2),
            "peak_int16": peak_i16,
            "rms_dbfs": rms_dbfs,
            "zero_cross_rate": zcr,
        })
        cursor_samples += count

    drum_out_path = OUT_DIR / "drum_kit.bin"
    drum_out_path.write_bytes(b"".join(drum_chunks))

    manifest = {
        "source_firmware": "MP-380 v1.7.0 (sec_10.bin reconstructed segments)",
        "target_dsp": seg_map.get("target_dsp_chip", "ADSP-21573"),
        "cab_irs": {
            "file": "sharc_cab_irs.bin",
            "format": "float32_le",
            "source_format": "float16_le",
            "sample_rate_hz": 48000,
            "ir_length_samples": IR_LEN,
            "total_count": total_irs,
            "l1_fast_count": L1_IR_COUNT,
            "l1_start_index": 0,
            "l1_source_addr": f"0x{L1_IR_ADDR:08X}",
            "ddr3_count": DDR3_IR_COUNT,
            "ddr3_start_index": L1_IR_COUNT,
            "ddr3_source_addr": f"0x{DDR3_IR_ADDR:08X}",
            "byte_size": irs_out_path.stat().st_size,
            "min_value": round(ir_min, 6),
            "max_value": round(ir_max, 6),
            "std_value": round(ir_std, 6),
            "nan_or_inf_count": l1_nan + ddr_nan,
        },
        "drum_kit": {
            "file": "drum_kit.bin",
            "format": "int16_le_mono",
            "sample_rate_hz": 48000,
            "sample_count": len(drum_manifest),
            "total_frames": cursor_samples,
            "byte_size": drum_out_path.stat().st_size,
            "samples": drum_manifest,
        },
    }

    manifest_path = OUT_DIR / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    print(f"Extracted {total_irs} cab IRs ({L1_IR_COUNT} L1 + {DDR3_IR_COUNT} DDR3) x {IR_LEN} f32 -> {irs_out_path.name} ({irs_out_path.stat().st_size:,} B)")
    print(f"  Range: [{ir_min:.4f}, {ir_max:.4f}], std={ir_std:.4f}, NaN/Inf=0")
    print(f"Extracted {len(drum_manifest)} drum samples ({cursor_samples:,} frames) -> {drum_out_path.name} ({drum_out_path.stat().st_size:,} B)")
    for d in drum_manifest:
        print(f"  [{d['index']:2d}] {d['key']:13s} @ {d['source_addr']}  len={d['length_samples']:6d}  peak={d['peak_int16']:5d}  zcr={d['zero_cross_rate']:.4f}")
    print(f"Wrote manifest -> {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
