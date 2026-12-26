"""SHARC+ ADSP-21573 DSP LPSPI1 IPC bridge (fixed 512-byte MP-d frames)."""

from __future__ import annotations

import struct
from typing import Callable, Optional

FRAME_SIZE = 0x200
PAYLOAD_AREA_LEN = FRAME_SIZE - 0x16  # 0x01EA = 490 bytes
TX_BUF_ADDR = 0x20200200
RX_BUF_ADDR = 0x20200000


def build_dsp_ack(
    cmd_id: int,
    pkt_type: int = 0x11,
    status: int = 1,
    extra_nibbles: bytes = b"",
) -> bytes:
    """Build a valid 512-byte MP-d ACK frame matching 0x0220C4 / 0x028B84."""
    buf = bytearray(FRAME_SIZE)
    buf[0:8] = b"\xF0\x21\x25\x00MP-d"
    buf[8] = pkt_type & 0xFF
    buf[9:13] = (cmd_id & 0xFFFFFFFF).to_bytes(4, "little")
    for k in range(4):
        buf[13 + k] = (PAYLOAD_AREA_LEN >> (4 * k)) & 0x0F
    buf[0x11] = status & 0x0F
    if extra_nibbles:
        end = min(0x1FB, 0x12 + len(extra_nibbles))
        buf[0x12:end] = extra_nibbles[: end - 0x12]
    csum = sum(buf[0:0x1FB]) & 0xFFFF
    for k in range(4):
        buf[0x1FB + k] = (csum >> (4 * k)) & 0x0F
    buf[0x1FF] = 0xF7
    return bytes(buf)


def parse_dsp_frame(frame: bytes) -> Optional[dict]:
    """Parse and validate a 512-byte MP-d TX frame."""
    if len(frame) < FRAME_SIZE:
        return None
    if frame[0] != 0xF0 or frame[1:3] != b"\x21\x25" or frame[3] != 0x00:
        return None
    if frame[4:8] != b"MP-d" or frame[0x1FF] != 0xF7:
        return None

    csum_calc = sum(frame[0:0x1FB]) & 0xFFFF
    csum_wire = sum((frame[0x1FB + k] & 0x0F) << (4 * k) for k in range(4))
    if csum_calc != csum_wire:
        return None

    pkt_type = frame[8]
    cmd_id = int.from_bytes(frame[9:13], "little")
    plen = sum((frame[13 + k] & 0x0F) << (4 * k) for k in range(4))

    info: dict = {
        "pkt_type": pkt_type,
        "cmd_id": cmd_id,
        "payload_len_field": plen,
        "raw": frame,
    }
    if pkt_type == 0x12:
        chunk_idx = sum((frame[0x11 + k] & 0x0F) << (4 * k) for k in range(4))
        # Up to 486 nibbles = 243 raw bytes, LOW nibble first
        nibs = frame[0x15:0x1FB]
        data = bytearray(len(nibs) // 2)
        for i in range(len(data)):
            data[i] = (nibs[2 * i] & 0x0F) | ((nibs[2 * i + 1] & 0x0F) << 4)
        info["chunk_idx"] = chunk_idx
        info["chunk_bytes"] = bytes(data)
    elif pkt_type == 0x11:
        info["arg"] = (frame[0x11] & 0x0F) | ((frame[0x12] & 0x0F) << 4)
    return info


class DSPIPCBridge:
    """Emulates the SHARC+ DSP side of LPSPI1 IPC.

    Handles both single-frame (`pkt_type=0x11`) handshakes and multi-chunk
    (`pkt_type=0x12`) commands, reassembling full payloads and invoking
    `on_dsp_cmd(cmd_id, payload_bytes)`.
    """

    def __init__(
        self,
        model: str = "mp380",
        on_dsp_cmd: Optional[Callable[[int, bytes], None]] = None,
    ) -> None:
        self.model = model
        self.on_dsp_cmd = on_dsp_cmd
        self.dsp_reset_low = False
        self.dsp_ready_level = 0  # GPIO1_IO16: 0 before TX, 1 before RX / after boot
        self.dsp_booted = False
        self._last_tx_cmd: Optional[int] = None
        self.last_rx_frame: bytes = build_dsp_ack(0x30050001, 0x11, 1)
        self.rx_pending = False

        self.cmd_log: list[tuple[int, int]] = []  # (cmd_id, payload_len)
        self.cmd_payloads: dict[int, bytes] = {}
        self.total_tx_frames = 0
        self.total_rx_frames = 0

        # Active chunked command reassembly
        self._active_cmd: Optional[int] = None
        self._chunks: dict[int, bytes] = {}

    def set_reset_pin(self, level: int) -> None:
        """Track GPIO3_IO27 (DSP_RESET, active-low)."""
        if level == 0:
            self.dsp_reset_low = True
            self.dsp_ready_level = 0
            self.dsp_booted = False
            self._last_tx_cmd = None
            self.rx_pending = False
            self._active_cmd = None
            self._chunks.clear()
        else:
            self.dsp_reset_low = False
            self.dsp_ready_level = 0

    def get_ready_pin(self) -> int:
        """Return GPIO1_IO16: 0 in reset/before boot, 1 when idle for TX, 0 when RX ACK ready."""
        if not self.dsp_booted:
            return 0
        return 0 if self.rx_pending else 1

    def _emit_cmd(self, cmd_id: int, payload: bytes) -> None:
        self._last_tx_cmd = cmd_id
        self.cmd_log.append((cmd_id, len(payload)))
        self.cmd_payloads[cmd_id] = payload
        if self.on_dsp_cmd is not None:
            self.on_dsp_cmd(cmd_id, payload)

    def _flush_chunks(self) -> None:
        if self._active_cmd is None or not self._chunks:
            return
        cmd_id = self._active_cmd
        buf = bytearray()
        for idx in sorted(self._chunks.keys()):
            buf.extend(self._chunks[idx])
        self._active_cmd = None
        self._chunks.clear()
        self._emit_cmd(cmd_id, bytes(buf))

    def handle_tx(self, tx_bytes: bytes) -> bytes:
        """Process a host -> DSP SPI transfer (512 B or larger like 0x30050002)."""
        self.total_tx_frames += 1

        if len(tx_bytes) < FRAME_SIZE:
            self.last_rx_frame = build_dsp_ack(0x30050001, 0x11, 1)
            self.rx_pending = True
            return self.last_rx_frame

        # Large single-frame command (e.g., MP-380 0x30050002 sends 0x206C bytes)
        if len(tx_bytes) > FRAME_SIZE and tx_bytes[0] == 0xF0 and tx_bytes[4:8] == b"MP-d":
            pkt_type = tx_bytes[8]
            cmd_id = int.from_bytes(tx_bytes[9:13], "little")
            # Decode raw nibbles from payload area if possible
            raw_len = (len(tx_bytes) - 0x16) // 2
            nibs = tx_bytes[0x11 : 0x11 + raw_len * 2]
            decoded = bytes(
                (nibs[2 * i] & 0x0F) | ((nibs[2 * i + 1] & 0x0F) << 4)
                for i in range(raw_len)
            )
            self._flush_chunks()
            self._emit_cmd(cmd_id, decoded)
            self.last_rx_frame = build_dsp_ack(cmd_id, pkt_type, 1)
            self.rx_pending = True
            return self.last_rx_frame

        parsed = parse_dsp_frame(tx_bytes[:FRAME_SIZE])
        if parsed is None:
            # Keep handshake moving even if caller sent a zero/dummy clock frame
            self.rx_pending = True
            return self.last_rx_frame

        pkt_type = parsed["pkt_type"]
        cmd_id = parsed["cmd_id"]

        if pkt_type == 0x11:
            self._flush_chunks()
            arg = parsed.get("arg", 0)
            self._emit_cmd(cmd_id, bytes([arg]))
            self.last_rx_frame = build_dsp_ack(cmd_id, 0x11, 1)
        elif pkt_type == 0x12:
            chunk_idx = parsed["chunk_idx"]
            chunk_bytes = parsed["chunk_bytes"]
            # Flush previous command if cmd_id changed or chunk restarted at 0
            if self._active_cmd is not None and (
                self._active_cmd != cmd_id or chunk_idx == 0
            ):
                self._flush_chunks()
            self._active_cmd = cmd_id
            self._chunks[chunk_idx] = chunk_bytes

            # Emit immediately on single-chunk commands / ready check / known sizes
            known_sizes = {
                0x3003000F: 1,
                0x30010002: 0x648,
                0x30010004: 4,
                0x30010006: 6,
                0x30010009: 24,
                0x3001000A: 124,
                0x3001000C: 16,
                0x3001000E: 24,
                0x30010010: 28,
                0x30010012: 40,
                0x30010013: 0x3004,
                0x30010015: 0x3004,
                0x30010016: 0x3004,
                0x30020002: 10,
                0x30020004: 28,
                0x30020006: 144,
                0x30030002: 2,
                0x30030003: 4,
                0x30030004: 4,
                0x30030007: 4,
                0x30030008: 4,
                0x3003000D: 16,
                0x30030010: 112,
                0x30040002: 28,
                0x30040003: 10,
                0x30040004: 2,
                0x30040005: 12,
                0x30040008: 4,
            }
            expected = known_sizes.get(cmd_id)
            assembled_len = sum(len(v) for v in self._chunks.values())
            if expected is not None and assembled_len >= expected:
                buf = bytearray()
                for idx in sorted(self._chunks.keys()):
                    buf.extend(self._chunks[idx])
                self._active_cmd = None
                self._chunks.clear()
                self._emit_cmd(cmd_id, bytes(buf[:expected]))
            elif expected is None and chunk_idx == 0:
                self._flush_chunks()

            self.last_rx_frame = build_dsp_ack(cmd_id, 0x12, 1)
        else:
            self._emit_cmd(cmd_id, tx_bytes[0x11:0x1FB])
            self.last_rx_frame = build_dsp_ack(cmd_id, pkt_type, 1)

        self.rx_pending = True
        return self.last_rx_frame

    def handle_rx(self, length: int = FRAME_SIZE) -> bytes:
        """Return the prepared ACK frame to the host."""
        self.total_rx_frames += 1
        self.rx_pending = False
        if self._last_tx_cmd == 0x30050001:
            self.dsp_booted = True
        frame = self.last_rx_frame
        if len(frame) < length:
            return frame + b"\x00" * (length - len(frame))
        return frame[:length]
