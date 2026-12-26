#!/usr/bin/env python3
"""Analyze ESP32-PICO firmware (sec_20.bin, sec_21.bin) and MIMXRT1052 host comms (sec_00.bin)."""

from __future__ import annotations

import hashlib
import re
import struct
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from capstone import CS_ARCH_ARM, CS_MODE_THUMB, Cs

REPO_ROOT = Path(__file__).resolve().parent.parent
FW_MP380 = REPO_ROOT / "firmware" / "mp380_v1.7.0"
FW_MP350 = REPO_ROOT / "firmware" / "mp350_v1.4.0"

SPI_MODES = {0: "QIO", 1: "QOUT", 2: "DIO", 3: "DOUT", 4: "FAST_READ", 5: "SLOW_READ"}
SPI_SPEEDS = {0: "40MHz", 1: "26.7MHz", 2: "20MHz", 0xF: "80MHz"}
SPI_SIZES = {0: "1MB", 1: "2MB", 2: "4MB", 3: "8MB", 4: "16MB", 5: "32MB", 6: "64MB", 7: "128MB"}
CHIP_IDS = {0x0000: "ESP32", 0x0002: "ESP32-S2", 0x0005: "ESP32-C3", 0x0009: "ESP32-S3", 0x000C: "ESP32-C2", 0x000D: "ESP32-C6"}

BLE_MIDI_SVC_UUID = "03b80e5a-ede8-4b33-a751-6ce34ec4c700"
BLE_MIDI_CHR_UUID = "7772e5db-3868-4112-a1a9-f2669d106bf3"

# First 0x40000 bytes of sec_00.bin have a 0x1C-byte container header before the ITCM vector table.
SEC00_VA_BASE = -0x1C


def classify_esp32_addr(addr: int) -> str:
    if 0x3F400000 <= addr < 0x3F800000:
        return "DROM (flash rodata)"
    if 0x400D0000 <= addr < 0x40400000:
        return "IROM (flash text)"
    if 0x40080000 <= addr < 0x400A0000:
        return "IRAM (internal)"
    if 0x3FFB0000 <= addr < 0x40000000:
        return "DRAM (internal)"
    if 0x3FF80000 <= addr < 0x3FF82000:
        return "RTC_DRAM"
    if 0x400C0000 <= addr < 0x400C2000:
        return "RTC_IRAM"
    if 0x50000000 <= addr < 0x50002000:
        return "RTC_SLOW"
    if 0x3F800000 <= addr < 0x3FC00000:
        return "EXT_PSRAM"
    return "UNKNOWN"


def parse_esp_image(path: Path) -> Dict[str, object]:
    data = path.read_bytes()
    (
        magic,
        seg_count,
        spi_mode,
        spi_speed_size,
        entry_addr,
        wp_pin,
    ) = struct.unpack_from("<BBBBIB", data, 0)
    flash_drv = data[9:12]
    chip_id, min_chip_rev = struct.unpack_from("<HB", data, 12)
    min_rev_full, max_rev_full = struct.unpack_from("<HH", data, 15)
    hash_appended = data[23]

    spi_speed = spi_speed_size & 0x0F
    spi_size = (spi_speed_size >> 4) & 0x0F

    off = 24
    checksum = 0xEF
    segments = []
    for i in range(seg_count):
        load_addr, data_len = struct.unpack_from("<II", data, off)
        off += 8
        seg_data = data[off : off + data_len]
        for b in seg_data:
            checksum ^= b
        segments.append(
            {
                "index": i,
                "load_addr": load_addr,
                "data_len": data_len,
                "file_off": off,
                "file_end": off + data_len,
                "region": classify_esp32_addr(load_addr),
            }
        )
        off += data_len

    # ESP-IDF appends padding up to (len % 16 == 15), then stores the 1-byte XOR checksum.
    pad_end = (off + 16) & ~15
    stored_checksum = data[pad_end - 1]
    checksum_ok = checksum == stored_checksum

    stored_sha: Optional[str] = None
    calc_sha: Optional[str] = None
    sha_ok: Optional[bool] = None
    end_off = pad_end
    if hash_appended == 1:
        stored_sha = data[pad_end : pad_end + 32].hex()
        calc_sha = hashlib.sha256(data[:pad_end]).digest().hex()
        sha_ok = stored_sha == calc_sha
        end_off = pad_end + 32

    # Real esp_app_desc_t sits at offset 0 of seg[0] (DROM).
    app_desc = None
    desc_off = segments[0]["file_off"]
    desc_magic = struct.unpack_from("<I", data, desc_off)[0]
    if desc_magic == 0xABCD5432:
        secure_ver = struct.unpack_from("<I", data, desc_off + 4)[0]
        version = data[desc_off + 16 : desc_off + 48].split(b"\x00", 1)[0].decode("utf-8", "replace")
        project_name = data[desc_off + 48 : desc_off + 80].split(b"\x00", 1)[0].decode("utf-8", "replace")
        compile_time = data[desc_off + 80 : desc_off + 96].split(b"\x00", 1)[0].decode("utf-8", "replace")
        compile_date = data[desc_off + 96 : desc_off + 112].split(b"\x00", 1)[0].decode("utf-8", "replace")
        idf_ver = data[desc_off + 112 : desc_off + 144].split(b"\x00", 1)[0].decode("utf-8", "replace")
        app_elf_sha256 = data[desc_off + 144 : desc_off + 176].hex()
        app_desc = {
            "file_off": desc_off,
            "magic": desc_magic,
            "secure_ver": secure_ver,
            "version": version,
            "project_name": project_name,
            "compile_time": compile_time,
            "compile_date": compile_date,
            "idf_ver": idf_ver,
            "app_elf_sha256": app_elf_sha256,
        }

    return {
        "file": path.name,
        "size": len(data),
        "magic": magic,
        "seg_count": seg_count,
        "spi_mode": f"{spi_mode} ({SPI_MODES.get(spi_mode, '?')})",
        "spi_speed": f"{spi_speed} ({SPI_SPEEDS.get(spi_speed, '?')})",
        "spi_size": f"{spi_size} ({SPI_SIZES.get(spi_size, '?')})",
        "entry_addr": entry_addr,
        "wp_pin": wp_pin,
        "flash_drv": flash_drv.hex(),
        "chip_id": f"0x{chip_id:04X} ({CHIP_IDS.get(chip_id, '?')})",
        "min_chip_rev": min_chip_rev,
        "min_rev_full": min_rev_full,
        "max_rev_full": max_rev_full,
        "hash_appended": hash_appended,
        "segments": segments,
        "checksum_calc": checksum,
        "checksum_stored": stored_checksum,
        "checksum_ok": checksum_ok,
        "sha256_calc": calc_sha,
        "sha256_stored": stored_sha,
        "sha256_ok": sha_ok,
        "trailing_bytes": len(data) - end_off,
        "app_desc": app_desc,
    }


def decode_ble_ad_structures(adv_bytes: bytes) -> List[Tuple[int, bytes]]:
    out = []
    i = 0
    while i < len(adv_bytes):
        length = adv_bytes[i]
        if length == 0 or i + 1 + length > len(adv_bytes):
            break
        ad_type = adv_bytes[i + 1]
        ad_data = adv_bytes[i + 2 : i + 1 + length]
        out.append((ad_type, ad_data))
        i += 1 + length
    return out


def analyze_esp_capabilities(s20: bytes, s21: bytes) -> Dict[str, object]:
    custom_c_20 = sorted(set(m.group(0).decode("ascii") for m in re.finditer(rb"\.?/\./components/[a-zA-Z0-9_./-]+\.[ch]", s20)))
    custom_c_21 = sorted(set(m.group(0).decode("ascii") for m in re.finditer(rb"\.?/\./components/[a-zA-Z0-9_./-]+\.[ch]", s21)))
    urls_21 = sorted(set(m.group(0).decode("ascii") for m in re.finditer(rb"https?://[a-zA-Z0-9._:/?=&%#-]+", s21)))

    svc_le = bytes.fromhex(BLE_MIDI_SVC_UUID.replace("-", ""))[::-1]
    chr_le = bytes.fromhex(BLE_MIDI_CHR_UUID.replace("-", ""))[::-1]
    svc_off = s21.find(svc_le)
    chr_off = s21.find(chr_le)

    # Locate adv_data block starting immediately before the first occurrence of BLE MIDI AD (0x11 0x06 <uuid_le>)
    ad_needle = b"\x02\x01\x06\x03\x03\x01\x80\x11\x06" + svc_le
    adv_off = s21.find(ad_needle)
    adv_decoded = []
    if adv_off != -1:
        for ad_type, ad_data in decode_ble_ad_structures(s21[adv_off : adv_off + len(ad_needle)]):
            if ad_type == 0x01:
                adv_decoded.append(f"Flags (0x01): 0x{ad_data.hex()}")
            elif ad_type == 0x03:
                uuids = [f"0x{struct.unpack_from('<H', ad_data, j)[0]:04X}" for j in range(0, len(ad_data), 2)]
                adv_decoded.append(f"Complete 16-bit Service UUIDs (0x03): {', '.join(uuids)}")
            elif ad_type == 0x06:
                u = ad_data[::-1].hex()
                fmt = f"{u[0:8]}-{u[8:12]}-{u[12:16]}-{u[16:20]}-{u[20:32]}"
                adv_decoded.append(f"Incomplete 128-bit Service UUIDs (0x06): {fmt}")

    # Check shell commands registered in sec_21 (non-sensitive identifiers only)
    shell_cmds = []
    for kw in (b"version", b"wifi", b"hostname", b"http", b"md5", b"spiFlash", b"flash", b"task", b"help", b"cmds", b"vars", b"keys", b"users", b"clear", b"setVar"):
        if kw in s21[:0x51774]:
            shell_cmds.append(kw.decode("ascii"))

    return {
        "custom_components_dfu": custom_c_20,
        "custom_components_app": custom_c_21,
        "ble_midi_svc_le_off": svc_off,
        "ble_midi_chr_le_off": chr_off,
        "ble_adv_off": adv_off,
        "ble_adv_hex": ad_needle.hex(" ") if adv_off != -1 else None,
        "ble_adv_decoded": adv_decoded,
        "hostname_present": b"Ampero-II-Stage" in s21,
        "bt_classic_a2dp_avrc": (b"A2DP" in s21 and b"AVTG" in s21 and b"AVRC" in s21),
        "urls": urls_21,
        "shell_cmds": shell_cmds,
    }


def crc16_modbus_fw_check(sec00: bytes) -> Dict[str, object]:
    hi_sig = bytes([0x00, 0xC1, 0x81, 0x40, 0x01, 0xC0, 0x80, 0x41])
    lo_sig = bytes([0x00, 0xC0, 0xC1, 0x01, 0xC3, 0x03, 0x02, 0xC2])
    hi_off = sec00.find(hi_sig)
    lo_off = sec00.find(lo_sig)
    if hi_off == -1 or lo_off == -1:
        return {"found": False}
    hi_tbl = sec00[hi_off : hi_off + 256]
    lo_tbl = sec00[lo_off : lo_off + 256]

    sample = b"123456789"
    r2, r3 = 0xFF, 0xFF
    for b in sample:
        idx = b ^ r2
        r2 = hi_tbl[idx] ^ r3
        r3 = lo_tbl[idx]
    fw_ret = (r2 << 8) | r3
    wire_bytes = struct.pack("<H", fw_ret)

    # Standard CRC-16/MODBUS on "123456789" is 0x4B37; stored big-endian = 4b 37.
    crc = 0xFFFF
    for b in sample:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if (crc & 1) else (crc >> 1)

    return {
        "found": True,
        "hi_off": hi_off,
        "lo_off": lo_off,
        "fw_ret_123456789": f"0x{fw_ret:04X}",
        "modbus_123456789": f"0x{crc:04X}",
        "wire_bytes_le_store": wire_bytes.hex(" "),
        "matches_be_modbus": wire_bytes == struct.pack(">H", crc),
    }


def find_bl_callers(data: bytes, target_va: int, end_off: int = 0x0B0000) -> List[int]:
    callers = []
    limit = min(len(data) - 4, end_off)
    for f in range(0, limit, 2):
        hw1, hw2 = struct.unpack_from("<HH", data, f)
        if (hw1 & 0xF800) == 0xF000 and (hw2 & 0xD000) == 0xD000:
            s = (hw1 >> 10) & 1
            j1 = (hw2 >> 13) & 1
            j2 = (hw2 >> 11) & 1
            i1 = ~(j1 ^ s) & 1
            i2 = ~(j2 ^ s) & 1
            imm = (s << 24) | (i1 << 23) | (i2 << 22) | ((hw1 & 0x3FF) << 12) | ((hw2 & 0x7FF) << 1)
            if s:
                imm -= 1 << 25
            if (f + SEC00_VA_BASE + 4 + imm) == target_va:
                callers.append(f + SEC00_VA_BASE)
    return callers


def analyze_mp380_host(s00: bytes) -> Dict[str, object]:
    # Verify key instructions in EspDevInit (0x00E528) and EspComInit (0x00E2F4)
    lpspi4_clk = struct.unpack_from("<I", s00, 0x00E5A0 - SEC00_VA_BASE)[0]
    tx_buf_addr = struct.unpack_from("<I", s00, 0x00E5A8 - SEC00_VA_BASE)[0]
    esp_cb_table = struct.unpack_from("<I", s00, 0x00E1B8 - SEC00_VA_BASE)[0]
    esp_sys_info = struct.unpack_from("<I", s00, 0x00EB54 - SEC00_VA_BASE)[0]

    # Decode sys_cb jump table (6 entries) at 0x00E910
    sys_tbb = 0x00E910
    sys_cmds = {i: sys_tbb + s00[sys_tbb - SEC00_VA_BASE + i] * 2 for i in range(6)}

    # Decode bt_cb jump table (20 entries) at 0x0079C4
    bt_tbb = 0x0079C4
    bt_evts = {i: bt_tbb + s00[bt_tbb - SEC00_VA_BASE + i] * 2 for i in range(20)}

    # Verify Capstone can decode EspSysInit (0x00F0F4) and extract BL targets
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    sys_init_calls = [
        f"0x{ins.address:06X}: {ins.mnemonic} {ins.op_str}"
        for ins in md.disasm(s00[0x00F0F4 - SEC00_VA_BASE : 0x00F134 - SEC00_VA_BASE], 0x00F0F4)
        if ins.mnemonic in ("bl", "b.w")
    ]

    return {
        "lpspi4_clk_hz": lpspi4_clk,
        "spi_dma_buf_base": tx_buf_addr,
        "esp_cb_table": esp_cb_table,
        "esp_sys_info": esp_sys_info,
        "crc16_check": crc16_modbus_fw_check(s00),
        "reg_cb_callers": find_bl_callers(s00, 0x00E318),
        "send_callers": find_bl_callers(s00, 0x00E234),
        "sys_init_callers": find_bl_callers(s00, 0x00F0F4),
        "sys_init_calls": sys_init_calls,
        "sys_cmds": sys_cmds,
        "bt_evts_count": len(bt_evts),
    }


def analyze_mp350_check(s350: bytes) -> Dict[str, object]:
    keywords = [
        "EspSysInit",
        "spi crc fail",
        "esp communication timeout",
        "esp32 fw write",
        "ESP32_MP-",
        "ESP32_APP",
        "ESP32_DFU",
        "networktrade.c",
        "bluetooth.c",
        "espcom.c",
        "LPSPI\\lpspi.c",
        "LPUART\\uart.c",
        "Wifi Test",
        "ESP32 VER:",
    ]
    counts = {kw: s350.count(kw.encode("ascii")) for kw in keywords}
    lpspi4_refs = sum(1 for i in range(0, len(s350) - 4, 4) if s350[i : i + 4] == struct.pack("<I", 0x403A0000))
    return {"string_counts": counts, "lpspi4_base_refs": lpspi4_refs}


def print_esp_image(info: Dict[str, object]) -> None:
    print(f"\n=== {info['file']} ({info['size']:,} bytes) ===")
    print(f"  Magic:           0x{info['magic']:02X}  Segments: {info['seg_count']}  Hash appended: {info['hash_appended']}")
    print(f"  SPI mode/spd/sz: {info['spi_mode']} / {info['spi_speed']} / {info['spi_size']}")
    print(f"  Entry addr:      0x{info['entry_addr']:08X}  WP pin: 0x{info['wp_pin']:02X}  Flash drv: {info['flash_drv']}")
    print(f"  Chip ID:         {info['chip_id']}  Min rev: {info['min_chip_rev']} (full: {info['min_rev_full']}..{info['max_rev_full']})")
    print(f"  Checksum:        calc=0x{info['checksum_calc']:02X} stored=0x{info['checksum_stored']:02X} ok={info['checksum_ok']}")
    if info["sha256_stored"] is not None:
        print(f"  SHA-256:         {info['sha256_stored']} (ok={info['sha256_ok']})")
    print(f"  Trailing bytes:  {info['trailing_bytes']}")
    print("  Segments:")
    for seg in info["segments"]:
        print(
            f"    [{seg['index']}] load=0x{seg['load_addr']:08X} len={seg['data_len']:>7} (0x{seg['data_len']:06X}) "
            f"file=0x{seg['file_off']:06X}..0x{seg['file_end']:06X}  {seg['region']}"
        )
    desc = info["app_desc"]
    if desc:
        print("  esp_app_desc_t:")
        print(f"    magic=0x{desc['magic']:08X} @ file 0x{desc['file_off']:02X}  secure_ver={desc['secure_ver']}")
        print(f"    project={desc['project_name']!r}  version={desc['version']!r}")
        print(f"    built={desc['compile_date']} {desc['compile_time']}  idf={desc['idf_ver']}")
        print(f"    app_elf_sha256={desc['app_elf_sha256']}")


def main() -> int:
    s20_path = FW_MP380 / "sec_20.bin"
    s21_path = FW_MP380 / "sec_21.bin"
    s00_path = FW_MP380 / "sec_00.bin"
    s350_path = FW_MP350 / "sec_00.bin"

    for p in (s20_path, s21_path, s00_path, s350_path):
        if not p.is_file():
            print(f"ERROR: Missing input file: {p}", file=sys.stderr)
            return 1

    print("Hotone Ampero II Stage (MP-380 V1.7.0) ESP32 & Host Comms Analysis")
    print("=" * 68)

    img20 = parse_esp_image(s20_path)
    img21 = parse_esp_image(s21_path)
    print_esp_image(img20)
    print_esp_image(img21)

    if not (img20["checksum_ok"] and img20["sha256_ok"] and img21["checksum_ok"] and img21["sha256_ok"]):
        print("ERROR: Image checksum or SHA-256 verification failed!", file=sys.stderr)
        return 1

    s20 = s20_path.read_bytes()
    s21 = s21_path.read_bytes()
    s00 = s00_path.read_bytes()
    s350 = s350_path.read_bytes()

    caps = analyze_esp_capabilities(s20, s21)
    print("\n=== ESP32 Capabilities ===")
    print(f"  DFU custom components ({len(caps['custom_components_dfu'])}): {', '.join(caps['custom_components_dfu'])}")
    print(f"  APP custom components ({len(caps['custom_components_app'])}): {', '.join(caps['custom_components_app'])}")
    print(f"  BLE MIDI Service UUID LE offset: 0x{caps['ble_midi_svc_le_off']:05X} ({BLE_MIDI_SVC_UUID.upper()})")
    print(f"  BLE MIDI Char UUID LE offset:    0x{caps['ble_midi_chr_le_off']:05X} ({BLE_MIDI_CHR_UUID.upper()})")
    print(f"  BLE ADV data @ 0x{caps['ble_adv_off']:05X}: {caps['ble_adv_hex']}")
    for line in caps["ble_adv_decoded"]:
        print(f"    - {line}")
    print(f"  Hostname 'Ampero-II-Stage' present: {caps['hostname_present']}")
    print(f"  BT Classic A2DP Sink + AVRCP present: {caps['bt_classic_a2dp_avrc']}")
    print(f"  URLs in sec_21.bin: {', '.join(caps['urls'])}")
    print(f"  Shell commands present: {', '.join(caps['shell_cmds'])}")

    host = analyze_mp380_host(s00)
    print("\n=== MIMXRT1052 Host-Side ESP32 Interface (mp380 sec_00.bin) ===")
    print(f"  Transport: LPSPI4 (base 0x403A0000, index 3) @ {host['lpspi4_clk_hz']:,} Hz")
    print(f"  SPI DMA buffers: TX=0x{host['spi_dma_buf_base']:08X} (512B), RX=0x{host['spi_dma_buf_base'] + 0x200:08X} (512B)")
    print(f"  Callback table:  0x{host['esp_cb_table']:08X} (8 slots: filter 0..7)")
    print(f"  esp_sys_info:    0x{host['esp_sys_info']:08X}")
    crc = host["crc16_check"]
    print(
        f"  CRC-16/MODBUS:   hi@0x{crc['hi_off']:06X} lo@0x{crc['lo_off']:06X} "
        f"fw('123456789')={crc['fw_ret_123456789']} wire={crc['wire_bytes_le_store']} "
        f"matches_BE_modbus={crc['matches_be_modbus']}"
    )
    print(f"  espcom_reg_cb callers ({len(host['reg_cb_callers'])}): {[hex(x) for x in host['reg_cb_callers']]}")
    print(f"  espcom_send callers ({len(host['send_callers'])}): {[hex(x) for x in host['send_callers']]}")
    print(f"  EspSysInit callers: {[hex(x) for x in host['sys_init_callers']]}")
    print(f"  sys_cb (filter 0) jump table: { {k: hex(v) for k, v in host['sys_cmds'].items()} }")
    print(f"  bt_cb  (filter 1) jump table entries: {host['bt_evts_count']}")

    mp350 = analyze_mp350_check(s350)
    print("\n=== MP-350 V1.4.0 ESP32 Presence Check ===")
    print(f"  LPSPI4 base (0x403A0000) refs: {mp350['lpspi4_base_refs']}")
    for kw, cnt in mp350["string_counts"].items():
        print(f"  {kw:<28} {cnt}")

    print("\nOK: All checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
