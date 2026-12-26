#!/usr/bin/env python3
"""Extract Hotone Ampero II / II Stage factory IRs (sec_01.bin) and presets (sec_02.bin).

Outputs:
  - firmware/extracted_irs/*.wav + manifest.json (30 x 24-bit/44.1 kHz mono WAV)
  - firmware/extracted_presets_mp350.json (124 factory presets)
  - firmware/extracted_presets_mp380.json (125 factory presets)
"""

from __future__ import annotations

import json
import math
import re
import struct
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FW_DIR = ROOT / "firmware"
OUT_IR_DIR = FW_DIR / "extracted_irs"
OUT_MP350 = FW_DIR / "extracted_presets_mp350.json"
OUT_MP380 = FW_DIR / "extracted_presets_mp380.json"

IR_RECORD_SIZE = 32 + 2048 * 4  # 8224 bytes (0x2020)
IR_NAME_SIZE = 32
IR_SAMPLE_COUNT = 2048
IR_SAMPLE_RATE = 44100
IR_COUNT = 30

PRESET_BLOCK_SIZE = 1024  # 0x400
PRESET_HEADER_SIZE = 20   # 0x14
PRESET_DECOMP_SIZE = 8700  # 0x21FC
MAX_SLOTS = 14            # 12 active effect slots + 2 reserved
ACTIVE_SLOTS = 12
MAX_SCENES = 5
MAX_PARAMS = 25

CATEGORY_NAMES = {
    0: "DYN",
    1: "FREQ",
    2: "RESERVED_2",
    3: "DRV",
    4: "MOD",
    5: "WAH",
    6: "VOL",
    7: "AMP",
    8: "PREAMP",
    9: "CAB",
    10: "IR",
    11: "DLY",
    12: "RVB",
}


def lzo1x_decompress(src: bytes, max_out: int = 64 * 1024) -> bytes:
    """Pure-Python LZO1X-1 decompressor (matches Hotone firmware preset blocks)."""
    op = bytearray()
    ip = 0
    n = len(src)

    def lit(t: int) -> None:
        nonlocal ip
        op.extend(src[ip : ip + t])
        ip += t

    def cpy(mpos: int, cnt: int) -> None:
        for _ in range(cnt):
            op.append(op[mpos])
            mpos += 1

    if src[0] > 17:
        t = src[0] - 17
        ip = 1
        if t < 4:
            state = "match_next"
        else:
            lit(t)
            state = "first_literal_run"
    else:
        t = 0
        state = "loop"

    while True:
        if len(op) > max_out:
            raise ValueError("LZO1X output exceeds max_out")
        if state == "loop":
            if ip >= n:
                break
            t = src[ip]
            ip += 1
            if t >= 16:
                state = "match"
                continue
            if t == 0:
                while src[ip] == 0:
                    t += 255
                    ip += 1
                t += 15 + src[ip]
                ip += 1
            lit(t + 3)
            state = "first_literal_run"
            continue
        if state == "first_literal_run":
            t = src[ip]
            ip += 1
            if t >= 16:
                state = "match"
                continue
            mpos = len(op) - (1 + 0x0800) - (t >> 2) - (src[ip] << 2)
            ip += 1
            if mpos < 0:
                raise ValueError("bad back-ref (flr)")
            cpy(mpos, 3)
            state = "match_done"
            continue
        if state == "match":
            if t >= 64:
                mpos = len(op) - 1 - ((t >> 2) & 7) - (src[ip] << 3)
                ip += 1
                t = (t >> 5) - 1
            elif t >= 32:
                t &= 31
                if t == 0:
                    while src[ip] == 0:
                        t += 255
                        ip += 1
                    t += 31 + src[ip]
                    ip += 1
                mpos = len(op) - 1 - (src[ip] >> 2) - (src[ip + 1] << 6)
                ip += 2
            elif t >= 16:
                mpos = len(op) - ((t & 8) << 11)
                t &= 7
                if t == 0:
                    while src[ip] == 0:
                        t += 255
                        ip += 1
                    t += 7 + src[ip]
                    ip += 1
                mpos -= (src[ip] >> 2) + (src[ip + 1] << 6)
                ip += 2
                if mpos == len(op):
                    break  # EOF marker
                mpos -= 0x4000
            else:
                mpos = len(op) - 1 - (t >> 2) - (src[ip] << 2)
                ip += 1
                if mpos < 0:
                    raise ValueError("bad back-ref (m1)")
                cpy(mpos, 2)
                state = "match_done"
                continue
            if mpos < 0:
                raise ValueError("bad back-ref (match)")
            cpy(mpos, t + 2)
            state = "match_done"
            continue
        if state == "match_done":
            t = src[ip - 2] & 3
            state = "loop" if t == 0 else "match_next"
            continue
        if state == "match_next":
            lit(t)
            if ip >= n:
                break
            t = src[ip]
            ip += 1
            state = "match"
            continue

    return bytes(op)


def sanitize_filename(name: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9]+", "_", name.strip()).strip("_")
    return clean or "unnamed"


def write_wav_24bit_mono(path: Path, samples_i24: list[int], sample_rate: int = IR_SAMPLE_RATE) -> None:
    """Write standard RIFF/WAVE 24-bit signed little-endian mono PCM."""
    pcm = bytearray(len(samples_i24) * 3)
    for idx, s in enumerate(samples_i24):
        if s < -0x800000:
            s = -0x800000
        elif s > 0x7FFFFF:
            s = 0x7FFFFF
        u = s & 0xFFFFFF
        o = idx * 3
        pcm[o] = u & 0xFF
        pcm[o + 1] = (u >> 8) & 0xFF
        pcm[o + 2] = (u >> 16) & 0xFF

    num_channels = 1
    bits_per_sample = 24
    byte_rate = sample_rate * num_channels * (bits_per_sample // 8)
    block_align = num_channels * (bits_per_sample // 8)
    data_size = len(pcm)
    riff_size = 36 + data_size

    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        riff_size,
        b"WAVE",
        b"fmt ",
        16,
        1,  # PCM
        num_channels,
        sample_rate,
        byte_rate,
        block_align,
        bits_per_sample,
        b"data",
        data_size,
    )
    path.write_bytes(header + pcm)


def extract_irs(sec01_path: Path, out_dir: Path) -> list[dict]:
    data = sec01_path.read_bytes()
    if len(data) != IR_COUNT * IR_RECORD_SIZE:
        raise ValueError(f"Unexpected sec_01.bin size: {len(data)} (expected {IR_COUNT * IR_RECORD_SIZE})")

    out_dir.mkdir(parents=True, exist_ok=True)
    # Remove any stale wav files from prior runs
    for old in out_dir.glob("*.wav"):
        old.unlink()

    manifest_entries = []
    for i in range(IR_COUNT):
        off = i * IR_RECORD_SIZE
        raw_name = data[off : off + IR_NAME_SIZE].split(b"\x00", 1)[0].decode("ascii", "replace")
        samples = list(struct.unpack_from(f"<{IR_SAMPLE_COUNT}i", data, off + IR_NAME_SIZE))

        mn = min(samples)
        mx = max(samples)
        if mn < -0x800000 or mx > 0x7FFFFF:
            raise ValueError(f"IR {i} ({raw_name}) exceeds 24-bit signed range: [{mn}, {mx}]")

        group = "acoustic" if i < 10 else "celestion"
        filename = f"{i:02d}_{group}_{sanitize_filename(raw_name)}.wav"
        wav_path = out_dir / filename
        write_wav_24bit_mono(wav_path, samples, IR_SAMPLE_RATE)

        peak_abs = max(abs(mn), abs(mx))
        peak_idx = max(range(IR_SAMPLE_COUNT), key=lambda k: abs(samples[k]))
        norm = [s / 8388608.0 for s in samples]
        rms = math.sqrt(sum(x * x for x in norm) / IR_SAMPLE_COUNT)
        dc = sum(norm) / IR_SAMPLE_COUNT
        tail_rms = math.sqrt(sum(x * x for x in norm[-128:]) / 128)
        trailing_zeros = 0
        for s in reversed(samples):
            if s == 0:
                trailing_zeros += 1
            else:
                break

        manifest_entries.append(
            {
                "index": i,
                "effect_alg_id": 60 + i,
                "group": group,
                "raw_name": raw_name,
                "filename": filename,
                "offset_hex": f"0x{off:06x}",
                "sample_rate": IR_SAMPLE_RATE,
                "bit_depth": 24,
                "channels": 1,
                "sample_count": IR_SAMPLE_COUNT,
                "duration_ms": round(IR_SAMPLE_COUNT * 1000.0 / IR_SAMPLE_RATE, 3),
                "min_sample": mn,
                "max_sample": mx,
                "peak_dbfs": round(20.0 * math.log10(peak_abs / 8388608.0), 3) if peak_abs else -144.0,
                "peak_sample_index": peak_idx,
                "rms_dbfs": round(20.0 * math.log10(rms), 3) if rms > 0 else -144.0,
                "dc_offset": round(dc, 6),
                "tail_128_rms_dbfs": round(20.0 * math.log10(tail_rms), 3) if tail_rms > 0 else -240.0,
                "trailing_zero_samples": trailing_zeros,
            }
        )

    manifest = {
        "source_file": str(sec01_path.name),
        "source_size_bytes": len(data),
        "source_crc32": f"0x{zlib.crc32(data) & 0xFFFFFFFF:08x}",
        "record_size_bytes": IR_RECORD_SIZE,
        "count": IR_COUNT,
        "sample_rate_hz": IR_SAMPLE_RATE,
        "sample_format": "int24_signed_in_int32_le",
        "export_format": "PCM_24_WAV_MONO",
        "sample_count": IR_SAMPLE_COUNT,
        "irs": manifest_entries,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest_entries


def clean_float(val: float) -> float | None:
    if math.isnan(val) or math.isinf(val):
        return None
    # Round cleanly to eliminate float32 representation noise while preserving real decimals
    r = round(val, 5)
    return 0.0 if r == 0.0 else r


def decode_cstr(buf: bytes) -> str | None:
    if all(b == 0xFF for b in buf):
        return None
    raw = buf.split(b"\x00", 1)[0]
    if not raw or all(b == 0xFF for b in raw):
        return None
    return raw.decode("ascii", "replace")


def decode_preset_record(raw: bytes, index: int, block_meta: dict, num_model_scenes: int, ir_names: dict[int, str]) -> dict:
    if len(raw) != PRESET_DECOMP_SIZE:
        raise ValueError(f"Preset {index}: unexpected decompressed size {len(raw)} (expected {PRESET_DECOMP_SIZE})")

    struct_ver = struct.unpack_from("<I", raw, 0x00)[0]
    name = raw[0x04:0x44].split(b"\x00", 1)[0].decode("ascii", "replace")

    routing = {
        "chain_meta_0x65_0x6a": list(raw[0x65:0x6B]),
        "io_node_ids_0x6b_0x6f": list(raw[0x6B:0x70]),
        "chain_io_flags_0x70_0x82": list(raw[0x70:0x83]),
        "slot_order_0x83_0x8e": list(raw[0x83:0x8F]),
        "slot_position_map_0x91_0x9c": list(raw[0x91:0x9D]),
        "topology_mode_0x1c92_0x1c96": list(raw[0x1C92:0x1C97]),
    }

    slot_defs = []
    for s in range(ACTIVE_SLOTS):
        eff_id = struct.unpack_from("<I", raw, 0xA0 + s * 4)[0]
        if eff_id == 0xFFFFFFFF:
            slot_defs.append(
                {
                    "slot": s,
                    "empty": True,
                    "raw_effect_id": None,
                    "category_id": None,
                    "category": None,
                    "algorithm_id": None,
                }
            )
        else:
            cat = (eff_id >> 24) & 0xFF
            alg = eff_id & 0xFFFFFF
            entry = {
                "slot": s,
                "empty": False,
                "raw_effect_id": f"0x{eff_id:08x}",
                "category_id": cat,
                "category": CATEGORY_NAMES.get(cat, f"UNKNOWN_{cat}"),
                "algorithm_id": alg,
            }
            if cat == 10 and alg in ir_names:
                entry["ir_name"] = ir_names[alg]
            slot_defs.append(entry)

    scenes = []
    for sc in range(MAX_SCENES):
        en_bytes = list(raw[0x1C30 + sc * 14 : 0x1C30 + sc * 14 + 12])
        vol = struct.unpack_from("<H", raw, 0x1C76 + sc * 2)[0]
        bpm = struct.unpack_from("<H", raw, 0x1C80 + sc * 2)[0]
        active_flag = raw[0x1C8A + sc]
        sc_name = decode_cstr(raw[0x2176 + sc * 8 : 0x217E + sc * 8])

        populated = sc < num_model_scenes or any(b != 0xFF for b in en_bytes) or vol != 0xFFFF or bpm != 0xFFFF
        if not populated:
            continue

        slot_states = []
        for s in range(ACTIVE_SLOTS):
            p_off = 0xD8 + sc * 1400 + s * 100
            params = [clean_float(v) for v in struct.unpack_from(f"<{MAX_PARAMS}f", raw, p_off)]
            # Trim trailing zeros/nulls for readability while keeping full non-empty prefix
            last_nz = -1
            for k, v in enumerate(params):
                if v is not None and v != 0.0:
                    last_nz = k
            en = en_bytes[s]
            slot_states.append(
                {
                    "slot": s,
                    "enabled": None if en == 0xFF else bool(en),
                    "enabled_raw": en,
                    "params": params[: last_nz + 1] if last_nz >= 0 else [],
                }
            )

        scenes.append(
            {
                "scene_index": sc,
                "name": sc_name,
                "active_flag": None if active_flag == 0xFF else int(active_flag),
                "patch_volume": None if vol == 0xFFFF else int(vol),
                "bpm": None if bpm == 0xFFFF else int(bpm),
                "slots": slot_states,
            }
        )

    # CTRL / footswitch assignments (0x1F90..0x1FF9)
    ctrl_enabled = [None if b == 0xFF else int(b) for b in raw[0x1F90:0x1F98]]
    ctrl_assignments = []
    for c in range(7):
        row = list(raw[0x1F98 + c * 14 : 0x1F98 + c * 14 + 12])
        targets = [s for s, b in enumerate(row) if b == 1]
        if targets or (ctrl_enabled[c] is not None and ctrl_enabled[c] != 0):
            ctrl_assignments.append(
                {
                    "ctrl_index": c,
                    "enabled": ctrl_enabled[c],
                    "target_slots": targets,
                }
            )

    # Per-parameter scene-link active-low bitmask (0x2018..0x2175, 14 x 25)
    unlinked_params = []
    for s in range(ACTIVE_SLOTS):
        for k in range(MAX_PARAMS):
            b = raw[0x2018 + s * MAX_PARAMS + k]
            if b != 0xFF:
                unlinked_scenes = [sc for sc in range(MAX_SCENES) if not (b & (1 << sc))]
                unlinked_params.append(
                    {
                        "slot": s,
                        "param_index": k,
                        "mask_hex": f"0x{b:02x}",
                        "overridden_in_scenes": unlinked_scenes,
                    }
                )

    return {
        "index": index,
        "bank": index // 4,
        "patch_in_bank": index % 4,
        "name": name,
        "struct_version": struct_ver,
        "block": block_meta,
        "routing": routing,
        "slots": slot_defs,
        "scene_count": len(scenes),
        "scenes": scenes,
        "ctrl_enabled_raw": ctrl_enabled,
        "ctrl_assignments": ctrl_assignments,
        "scene_param_overrides": unlinked_params,
    }


def extract_presets(sec02_path: Path, model_name: str, fw_version: str, num_model_scenes: int, ir_names: dict[int, str], out_path: Path) -> int:
    data = sec02_path.read_bytes()
    if len(data) % PRESET_BLOCK_SIZE != 0:
        raise ValueError(f"{sec02_path}: size {len(data)} not multiple of {PRESET_BLOCK_SIZE}")

    count = len(data) // PRESET_BLOCK_SIZE
    presets = []
    crc_ok = 0

    for i in range(count):
        blk = data[i * PRESET_BLOCK_SIZE : (i + 1) * PRESET_BLOCK_SIZE]
        blk_ver, plen, crc_stored, r1, r2 = struct.unpack_from("<IIIII", blk, 0)
        if PRESET_HEADER_SIZE + plen > PRESET_BLOCK_SIZE:
            raise ValueError(f"{model_name} preset {i}: payload length {plen} exceeds block")
        payload = blk[PRESET_HEADER_SIZE : PRESET_HEADER_SIZE + plen]
        crc_calc = zlib.crc32(payload) & 0xFFFFFFFF
        if crc_calc != crc_stored:
            raise ValueError(
                f"{model_name} preset {i}: CRC32 mismatch stored=0x{crc_stored:08x} calc=0x{crc_calc:08x}"
            )
        crc_ok += 1
        raw = lzo1x_decompress(payload)
        block_meta = {
            "offset_hex": f"0x{i * PRESET_BLOCK_SIZE:06x}",
            "header_version": blk_ver,
            "compressed_bytes": plen,
            "crc32": f"0x{crc_stored:08x}",
            "crc32_valid": True,
            "reserved": [r1, r2],
            "decompressed_bytes": len(raw),
        }
        presets.append(decode_preset_record(raw, i, block_meta, num_model_scenes, ir_names))

    doc = {
        "model": model_name,
        "firmware": fw_version,
        "source_file": sec02_path.name,
        "source_size_bytes": len(data),
        "source_crc32": f"0x{zlib.crc32(data) & 0xFFFFFFFF:08x}",
        "block_size_bytes": PRESET_BLOCK_SIZE,
        "decompressed_record_bytes": PRESET_DECOMP_SIZE,
        "compression": "LZO1X-1",
        "preset_count": count,
        "crc32_verified": crc_ok,
        "max_scenes": num_model_scenes,
        "category_map": {str(k): v for k, v in CATEGORY_NAMES.items()},
        "presets": presets,
    }
    out_path.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    return count


def main() -> int:
    sec01_350 = FW_DIR / "mp350_v1.4.0" / "sec_01.bin"
    sec01_380 = FW_DIR / "mp380_v1.7.0" / "sec_01.bin"
    if zlib.crc32(sec01_350.read_bytes()) != zlib.crc32(sec01_380.read_bytes()):
        raise ValueError("sec_01.bin differs between MP-350 and MP-380!")

    irs = extract_irs(sec01_350, OUT_IR_DIR)
    ir_names = {entry["effect_alg_id"]: entry["raw_name"] for entry in irs}

    n350 = extract_presets(
        FW_DIR / "mp350_v1.4.0" / "sec_02.bin",
        "Ampero II (MP-350)",
        "v1.4.0",
        num_model_scenes=4,
        ir_names=ir_names,
        out_path=OUT_MP350,
    )
    n380 = extract_presets(
        FW_DIR / "mp380_v1.7.0" / "sec_02.bin",
        "Ampero II Stage (MP-380)",
        "v1.7.0",
        num_model_scenes=5,
        ir_names=ir_names,
        out_path=OUT_MP380,
    )

    print(f"Extracted {len(irs)} IR WAV files -> {OUT_IR_DIR}")
    print(f"Extracted {n350} MP-350 presets -> {OUT_MP350}")
    print(f"Extracted {n380} MP-380 presets -> {OUT_MP380}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
