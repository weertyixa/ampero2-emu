#!/usr/bin/env python3
"""
htfw_unpack.py - Unpack and verify Hotone/Valeton HTFW firmware containers
(MP-350 Ampero II, MP-380 Ampero II Stage, MP-300 Ampero II Stomp).

Header layout (0x00..0x37):
  0x00  char[4]   "HTFW"
  0x04  uint16    whole-file CRC-16/MODBUS over blob[6:] (check BE and LE)
  0x06  uint16    format version (1)
  0x08  uint32    total file size (LE)
  0x0C  char[16]  model name (NUL padded)
  0x1C  uint8[4]  'V', major, minor, patch
  0x20  uint8[2]  unknown flags (0, 1)
  0x22  uint16    section count (LE)
  0x24  uint32    uncompressed image size (sum of section lengths, LE)
  0x38  section table: n_sec * 16-byte records:
          [0:2]   CRC-16/MODBUS of section bytes, BIG-ENDIAN
          [2]     flag (0)
          [3]     section tag (0x00, 0x01, 0x02, 0x10, 0x20, 0x21, ...)
          [4:8]   flash address (LE)
          [8:12]  offset in decompressed image (LE)
          [12:16] section length (LE)
  0x38 + n_sec*16:
          uint32 LE uncompressed length + LZO1X stream (if packed)
          OR raw body (if len(remaining) == image_size)
"""

import json
import os
import struct
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REF_TOOLS = os.path.abspath(os.path.join(SCRIPT_DIR, "..", "ref", "gp150-htfw", "tools"))
if os.path.isdir(REF_TOOLS) and REF_TOOLS not in sys.path:
    sys.path.insert(0, REF_TOOLS)


def crc16_modbus(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if (crc & 1) else (crc >> 1)
    return crc


def crc16_modbus_fast(data: bytes) -> int:
    table = crc16_modbus_fast._table
    if table is None:
        t = []
        for i in range(256):
            c = i
            for _ in range(8):
                c = (c >> 1) ^ 0xA001 if (c & 1) else (c >> 1)
            t.append(c)
        crc16_modbus_fast._table = t
        table = t
    crc = 0xFFFF
    for b in data:
        crc = (crc >> 8) ^ table[(crc ^ b) & 0xFF]
    return crc


crc16_modbus_fast._table = None


def lzo1x_decompress_fast(src: bytes, max_out: int = 64 * 1024 * 1024) -> bytes:
    op = bytearray()
    ip = 0
    n = len(src)
    state = "start"
    t = 0
    if src[0] > 17:
        t = src[0] - 17
        ip = 1
        if t < 4:
            state = "match_next"
        else:
            op.extend(src[ip : ip + t])
            ip += t
            state = "first_literal_run"
    else:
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
            cnt = t + 3
            op.extend(src[ip : ip + cnt])
            ip += cnt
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
            op.append(op[mpos])
            op.append(op[mpos + 1])
            op.append(op[mpos + 2])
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
                    break
                mpos -= 0x4000
            else:
                mpos = len(op) - 1 - (t >> 2) - (src[ip] << 2)
                ip += 1
                if mpos < 0:
                    raise ValueError("bad back-ref (m1)")
                op.append(op[mpos])
                op.append(op[mpos + 1])
                state = "match_done"
                continue
            if mpos < 0:
                raise ValueError("bad back-ref (match)")
            cnt = t + 2
            if mpos + cnt <= len(op):
                op.extend(op[mpos : mpos + cnt])
            else:
                for _ in range(cnt):
                    op.append(op[mpos])
                    mpos += 1
            state = "match_done"
            continue
        if state == "match_done":
            t = src[ip - 2] & 3
            if t == 0:
                state = "loop"
                continue
            state = "match_next"
            continue
        if state == "match_next":
            op.extend(src[ip : ip + t])
            ip += t
            if ip >= n:
                break
            t = src[ip]
            ip += 1
            state = "match"
            continue
    return bytes(op)


def unpack_firmware(bin_path: str, out_dir: str) -> int:
    with open(bin_path, "rb") as f:
        blob = f.read()

    if blob[:4] != b"HTFW":
        print(f"ERROR: {bin_path} is not HTFW (magic={blob[:4]!r})")
        return 1

    file_crc_be = struct.unpack_from(">H", blob, 4)[0]
    file_crc_le = struct.unpack_from("<H", blob, 4)[0]
    calc_file_crc = crc16_modbus_fast(blob[6:])
    fmt_ver = struct.unpack_from("<H", blob, 6)[0]
    total_size = struct.unpack_from("<I", blob, 8)[0]
    model = blob[12:28].rstrip(b"\x00").decode("ascii", "replace")
    ver_prefix = chr(blob[28])
    ver_tuple = tuple(blob[29:32])
    u20, u21, n_sec = struct.unpack_from("<BBH", blob, 32)
    image_size = struct.unpack_from("<I", blob, 36)[0]
    header_crc_word = struct.unpack_from("<I", blob, 0x38 - 8)[0]
    toc_end = 0x38 + n_sec * 16

    if calc_file_crc == file_crc_be:
        whole_crc_mode = "BE OK"
    elif calc_file_crc == file_crc_le:
        whole_crc_mode = "LE OK"
    else:
        whole_crc_mode = f"MISMATCH (stored BE=0x{file_crc_be:04X} LE=0x{file_crc_le:04X} calc=0x{calc_file_crc:04X})"

    remaining = len(blob) - toc_end
    if remaining == image_size:
        packed = False
        body = blob[toc_end:]
        raw_len = image_size
    else:
        packed = True
        raw_len = struct.unpack_from("<I", blob, toc_end)[0]
        body = lzo1x_decompress_fast(blob[toc_end + 4 :])

    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "header.bin"), "wb") as f:
        f.write(blob[:toc_end])

    print(f"=== {os.path.basename(bin_path)} -> {model} {ver_prefix}{ver_tuple[0]}.{ver_tuple[1]}.{ver_tuple[2]} ===")
    print(f"  file_size  : {len(blob)} (header={total_size})  fmt_ver={fmt_ver}  u20={u20} u21={u21}")
    print(f"  whole_crc  : {whole_crc_mode} (calc=0x{calc_file_crc:04X}, hdr@0x30=0x{header_crc_word:08X})")
    print(f"  packed     : {packed}  raw_len=0x{raw_len:X} (decompressed=0x{len(body):X}, hdr_image_size=0x{image_size:X})")
    print(f"  sections   : {n_sec}")

    sections_meta = []
    sum_len = 0
    failed = 0
    for i in range(n_sec):
        rec = 0x38 + i * 16
        crc_be = struct.unpack_from(">H", blob, rec)[0]
        flag = blob[rec + 2]
        tag = blob[rec + 3]
        flash_addr, off, length = struct.unpack_from("<III", blob, rec + 4)
        sec_bytes = body[off : off + length]
        calc_crc = crc16_modbus_fast(sec_bytes)
        ok = calc_crc == crc_be
        if not ok:
            failed += 1
        sum_len += length
        sec_name = f"sec_{tag:02x}.bin"
        with open(os.path.join(out_dir, sec_name), "wb") as f:
            f.write(sec_bytes)
        print(
            f"    [{i}] {sec_name}: tag=0x{tag:02X} flag={flag} flash=0x{flash_addr:08X} "
            f"off=0x{off:08X} len=0x{length:08X} ({length // 1024} KB) "
            f"crc=0x{crc_be:04X} calc=0x{calc_crc:04X} {'OK' if ok else 'FAIL'}"
        )
        sections_meta.append(
            {
                "index": i,
                "file": sec_name,
                "tag": f"0x{tag:02x}",
                "flag": flag,
                "flash_addr": f"0x{flash_addr:08x}",
                "offset": off,
                "length": length,
                "crc16_modbus_be": f"0x{crc_be:04x}",
                "crc_ok": ok,
            }
        )

    size_ok = (sum_len == image_size == len(body))
    print(f"  sum_len    : 0x{sum_len:X} ({'OK' if size_ok else 'MISMATCH'})")

    manifest = {
        "source_file": os.path.basename(bin_path),
        "model": model,
        "version": f"{ver_prefix}{ver_tuple[0]}.{ver_tuple[1]}.{ver_tuple[2]}",
        "format_version": fmt_ver,
        "total_file_size": len(blob),
        "header_file_size": total_size,
        "whole_file_crc_be": f"0x{file_crc_be:04x}",
        "whole_file_crc_le": f"0x{file_crc_le:04x}",
        "whole_file_crc_calc": f"0x{calc_file_crc:04x}",
        "whole_file_crc_status": whole_crc_mode,
        "header_size": toc_end,
        "packed_lzo1x": packed,
        "image_size": image_size,
        "decompressed_size": len(body),
        "sum_section_lengths": sum_len,
        "sections": sections_meta,
    }
    with open(os.path.join(out_dir, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)

    return 0 if (failed == 0 and size_ok) else 1


def main() -> int:
    if len(sys.argv) != 3:
        print("Usage: htfw_unpack.py <fw.bin> <out_dir>")
        return 1
    return unpack_firmware(sys.argv[1], sys.argv[2])


if __name__ == "__main__":
    sys.exit(main())
