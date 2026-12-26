"""Hotone Ampero II / II Stage SysEx protocol engine.

Implements the exact framing, CRC-8 (poly 0x31), 7-bit CRC, high-nibble-first
encoding, and object handlers verified from MP-380 firmware & ref/gp150-htfw:
  - Universal MIDI Device Inquiry (F0 7E 7F 06 01 F7 -> Hotone ID 00 21 25)
  - 0x2000 Device Info (model MP-350 / MP-380, version, serial)
  - 0x1070 Handshake / Keepalive
  - 0x1080 Current State (preset, scene, patch volume, BPM)
  - 0x1010 Preset List
  - 0x1042 / 0x1052 / 0x1092 Effect & IR catalogs
  - 0x3011 / 0x3020 Current patch read / write
  - 0x3031 / 0x3032 / 0x3033 Live edit (preset switch, slot bypass, param edit)
"""

from __future__ import annotations

import json
import struct
from typing import Any, Callable, Dict, List, Optional, Tuple


# CRC-8/0x31 table (MSB-first, matches MP-380 sec_00 @ 0x102704 & ht_sysex.py)
def _build_crc8_table() -> Tuple[int, ...]:
    table = []
    for i in range(256):
        c = i
        for _ in range(8):
            if c & 0x80:
                c = ((c << 1) ^ 0x31) & 0xFF
            else:
                c = (c << 1) & 0xFF
        table.append(c)
    return tuple(table)


CRC8_TABLE = _build_crc8_table()


def crc8(data: bytes | bytearray) -> int:
    c = 0x00
    for b in data:
        c = CRC8_TABLE[(c ^ b) & 0xFF]
    return c


def crc7(data: bytes | bytearray) -> int:
    """CRC-8/0x31 masked to 7 bits — matches real Hotone firmware & ht_sysex.py."""
    return crc8(data) & 0x7F


def encode_nibbles(data: bytes) -> bytes:
    """High-nibble-first 4-bit packing used inside Hotone SysEx packets."""
    out = bytearray(len(data) * 2)
    for i, b in enumerate(data):
        out[i * 2] = (b >> 4) & 0x0F
        out[i * 2 + 1] = b & 0x0F
    return bytes(out)


def decode_nibbles(nibbles: bytes) -> bytes:
    n = len(nibbles) // 2
    out = bytearray(n)
    for i in range(n):
        out[i] = ((nibbles[i * 2] & 0x0F) << 4) | (nibbles[i * 2 + 1] & 0x0F)
    return bytes(out)


def _u14_encode(v: int) -> bytes:
    """14-bit value, low 7-bit half first (matches ht_sysex.py p14)."""
    v &= 0x3FFF
    return bytes((v & 0x7F, (v >> 7) & 0x7F))


def _u14_decode(data: bytes, off: int) -> int:
    """14-bit value, low 7-bit half first (matches ht_sysex.py u14)."""
    return (data[off] & 0x7F) | ((data[off + 1] & 0x7F) << 7)


def build_packet(cmd: int, typ: int, dst: int, src: int, data: bytes = b"") -> bytes:
    """Build raw inner Hotone packet: 01 <crc8> <len16 LE> <cmd> <typ> <dst16> <src16> <size16> <data>."""
    body = struct.pack("<BBHHH", cmd & 0xFF, typ & 0xFF, dst & 0xFFFF, src & 0xFFFF, len(data) & 0xFFFF) + data
    pkt_crc = crc8(body)
    return struct.pack("<BBH", 0x01, pkt_crc, len(body)) + body


def parse_packet(raw: bytes) -> Optional[Dict[str, Any]]:
    if len(raw) < 12 or raw[0] != 0x01:
        return None
    pkt_crc = raw[1]
    body_len = struct.unpack_from("<H", raw, 2)[0]
    if 4 + body_len > len(raw):
        return None
    body = raw[4 : 4 + body_len]
    if crc8(body) != pkt_crc:
        return None
    cmd, typ, dst, src, size = struct.unpack_from("<BBHHH", body, 0)
    data = body[8 : 8 + size]
    return {"cmd": cmd, "type": typ, "dst": dst, "src": src, "size": size, "data": data}


def wrap_sysex(packet: bytes, chunk_size: int = 119, seq: int = 1) -> List[bytes]:
    """Frame a Hotone inner packet into one or more F0 7F ... F7 SysEx messages.

    Matches ht_sysex.py wire format exactly:
      F0 7F <crc7> <len14_lo len14_hi> <off14_lo off14_hi> <seq> <chunk_num> <nibbles> F7
    """
    total = len(packet)
    msgs: List[bytes] = []
    chunk_num = 1
    off = 0
    while off < total or (total == 0 and off == 0):
        chunk = packet[off : off + chunk_size]
        nib = encode_nibbles(chunk)
        hdr = _u14_encode(total) + _u14_encode(off) + bytes((seq & 0x7F, chunk_num & 0x7F))
        payload = hdr + nib
        c7 = crc7(payload)
        msgs.append(b"\xF0\x7F" + bytes((c7,)) + payload + b"\xF7")
        off += len(chunk)
        chunk_num += 1
        if total == 0:
            break
    return msgs


def unwrap_sysex(msg: bytes) -> Optional[Tuple[int, int, int, int, bytes]]:
    """Decode one F0 7F <crc7> [len14] [off14] [seq] [chunk_num] <nibbles> F7 frame."""
    if len(msg) < 11 or msg[0] != 0xF0 or msg[-1] != 0xF7 or msg[1] != 0x7F:
        return None
    c7 = msg[2]
    payload = msg[3:-1]
    if crc7(payload) != c7:
        return None
    total = _u14_decode(payload, 0)
    off = _u14_decode(payload, 2)
    seq = payload[4]
    chunk_num = payload[5]
    raw_chunk = decode_nibbles(payload[6:])
    return total, off, seq, chunk_num, raw_chunk


# Hotone Official USB/MIDI Identity Constants
HOTONE_MFG_ID = b"\x00\x21\x25"
MODEL_META = {
    "mp350": {"name": "Ampero II",       "code": "MP-350", "family": 0x0350, "ver": (1, 4, 0)},
    "mp380": {"name": "Ampero II Stage", "code": "MP-380", "family": 0x0380, "ver": (1, 7, 0)},
}


class HotoneSysExEngine:
    """Stateful Hotone Ampero II / II Stage SysEx responder for desktop & mobile apps."""

    def __init__(
        self,
        model: str = "mp380",
        get_state: Optional[Callable[[], Dict[str, Any]]] = None,
        on_action: Optional[Callable[[str, Dict[str, Any]], None]] = None,
    ) -> None:
        self.model = model.lower() if model.lower() in MODEL_META else "mp380"
        self.get_state = get_state or (lambda: {"preset_idx": 0, "scene_idx": 0, "preset_name": "Ampero To Stage", "bpm": 120.0, "master_vol": 1.0, "slots": []})
        self.on_action = on_action or (lambda action, args: None)
        self._reasm_buf = bytearray()
        self._reasm_total = 0

    def handle_sysex(self, msg: bytes) -> List[bytes]:
        """Process one incoming MIDI SysEx message and return zero or more reply SysEx frames."""
        if not msg or msg[0] != 0xF0 or msg[-1] != 0xF7:
            return []

        # 1. Universal MIDI Device Inquiry (F0 7E <dev> 06 01 F7)
        if len(msg) >= 6 and msg[1] == 0x7E and msg[3] == 0x06 and msg[4] == 0x01:
            meta = MODEL_META[self.model]
            fam = meta["family"]
            v = meta["ver"]
            # F0 7E 00 06 02 <mfg 3B> <fam 2B> <model 2B> <ver 4B> F7
            reply = (
                b"\xF0\x7E\x00\x06\x02"
                + HOTONE_MFG_ID
                + bytes((fam & 0x7F, (fam >> 7) & 0x7F))
                + bytes((0x02, 0x00))
                + bytes((v[0] & 0x7F, v[1] & 0x7F, v[2] & 0x7F, 0x00))
                + b"\xF7"
            )
            return [reply]

        # 2. Hotone SysEx chunk reassembly
        un = unwrap_sysex(msg)
        if un is None:
            return []
        total, off, seq, _chunk_num, chunk = un
        # Real Hotone Suite sends len14=0 and off14=0 for single-frame requests
        if total == 0 and off == 0:
            pkt = parse_packet(chunk)
            if pkt is None:
                return []
            return self._dispatch_packet(pkt, seq=seq or 1)
        if off == 0:
            self._reasm_buf = bytearray(total)
            self._reasm_total = total
        if off + len(chunk) <= len(self._reasm_buf):
            self._reasm_buf[off : off + len(chunk)] = chunk
        if off + len(chunk) < self._reasm_total:
            return []

        pkt = parse_packet(bytes(self._reasm_buf))
        if pkt is None:
            return []
        return self._dispatch_packet(pkt, seq=seq or 1)

    def _reply(self, req: Dict[str, Any], obj_id: int, data: bytes, seq: int = 1) -> List[bytes]:
        # Real Hotone firmware uses cmd=0x03 on every reply
        pkt = build_packet(cmd=0x03, typ=req["type"], dst=req["src"], src=obj_id, data=data)
        return wrap_sysex(pkt, chunk_size=119, seq=seq)

    def _dispatch_packet(self, pkt: Dict[str, Any], seq: int = 1) -> List[bytes]:
        dst = pkt["dst"]
        data = pkt["data"]
        meta = MODEL_META[self.model]
        st = self.get_state()

        if dst == 0x2000:
            # Device info JSON-like binary descriptor
            info = json.dumps({
                "model": meta["code"],
                "name": meta["name"],
                "fw": "{}.{}.{}".format(*meta["ver"]),
                "serial": "HT-EMU-20260001",
                "usb_vid": "0x3664",
                "usb_pid": "0x0015" if self.model == "mp380" else "0x0013",
            }, separators=(",", ":")).encode("utf-8")
            return self._reply(pkt, 0x2000, info, seq=seq)

        if dst == 0x1070:
            # Handshake / alive ping ACK
            return self._reply(pkt, 0x1070, b"\x01\x00" + meta["code"].encode("ascii"), seq=seq)

        if dst == 0x1080:
            # Current state summary
            payload = struct.pack(
                "<HHf",
                int(st.get("preset_idx", 0)) & 0xFFFF,
                int(st.get("scene_idx", 0)) & 0xFFFF,
                float(st.get("bpm", 120.0)),
            )
            return self._reply(pkt, 0x1080, payload, seq=seq)

        if dst == 0x1010:
            # Preset list (compact list of preset names)
            names = st.get("preset_names") or [st.get("preset_name", "Ampero To Stage")]
            out = bytearray(struct.pack("<H", min(len(names), 128)))
            for nm in names[:128]:
                b = str(nm)[:24].encode("utf-8", errors="replace")
                out.append(len(b))
                out.extend(b)
            return self._reply(pkt, 0x1010, bytes(out), seq=seq)

        if dst in (0x1042, 0x1052, 0x1092):
            # Effect / Cab / IR catalog ACK
            return self._reply(pkt, dst, struct.pack("<H", len(st.get("slots") or [])), seq=seq)

        if dst in (0x3011, 0x3020):
            # Read (cmd=0x03) / Write (cmd=0x00) current patch
            if pkt["cmd"] == 0x03:
                blob = json.dumps({
                    "preset": st.get("preset_idx", 0),
                    "scene": st.get("scene_idx", 0),
                    "name": st.get("preset_name", ""),
                    "slots": st.get("slots", []),
                }, separators=(",", ":")).encode("utf-8")
                return self._reply(pkt, dst, blob, seq=seq)
            if len(data) >= 2:
                try:
                    parsed = json.loads(data.decode("utf-8"))
                    self.on_action("load_patch", parsed)
                except Exception:
                    pass
                return self._reply(pkt, dst, b"\x00", seq=seq)

        if dst == 0x3031 and len(data) >= 2:
            # Live edit: select preset
            idx = struct.unpack_from("<H", data, 0)[0]
            self.on_action("set_preset", {"preset_idx": idx})
            return self._reply(pkt, 0x3031, struct.pack("<H", idx), seq=seq)

        if dst == 0x3032 and len(data) >= 2:
            # Live edit: slot bypass toggle [slot, bypassed]
            slot_idx, byp = data[0], bool(data[1])
            self.on_action("set_slot_bypass", {"slot": slot_idx, "bypassed": byp})
            return self._reply(pkt, 0x3032, bytes((slot_idx, 1 if byp else 0)), seq=seq)

        if dst == 0x3033 and len(data) >= 6:
            # Live edit: param change [slot, param_idx, float32_le]
            slot_idx, param_idx = data[0], data[1]
            val = struct.unpack_from("<f", data, 2)[0]
            self.on_action("set_slot_param", {"slot": slot_idx, "param": param_idx, "value": float(val)})
            return self._reply(pkt, 0x3033, data[:6], seq=seq)

        # Default ACK for unknown objects so apps stay connected
        return self._reply(pkt, dst, b"\x00", seq=seq)

    def build_state_notification(self) -> List[bytes]:
        st = self.get_state()
        data = struct.pack(
            "<HHf",
            int(st.get("preset_idx", 0)) & 0xFFFF,
            int(st.get("scene_idx", 0)) & 0xFFFF,
            float(st.get("bpm", 120.0)),
        )
        return wrap_sysex(build_packet(cmd=0x03, typ=0x01, dst=0xFFFF, src=0x1080, data=data))
