"""ESP32-PICO wireless companion stub for Ampero II Stage (MP-380 LPSPI4)."""

from __future__ import annotations

import struct
from collections import deque

SPI_FRAME_SIZE = 0x200
MAX_SPI_PAYLOAD = SPI_FRAME_SIZE - 4  # 508 bytes
MAX_FRAG_CHUNK = 0x1F6  # 502 bytes per 0xF5 fragment

# Verified MP-380 DTCM addresses (espcom / spi state)
MP380_ESP_STATE_ADDR = 0x20004448


def crc16_modbus(data: bytes) -> int:
    """Standard CRC-16/MODBUS (poly 0xA001 reflected, init 0xFFFF)."""
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return crc & 0xFFFF


def wrap_spi_frame(payload: bytes) -> bytes:
    """Wrap an inner payload in a 512-byte SPI frame with LE len + CRC-16."""
    plen = min(len(payload), MAX_SPI_PAYLOAD)
    body = payload[:plen]
    # Note: host 0x00A0F4 returns CRC-16/MODBUS stored LE in bytes[2..3]
    # (for "123456789", 0x00A0F4 returns 0x374B -> wire bytes 4B 37 = BE 0x4B37).
    # Standard Modbus CRC-16 for "123456789" is 0x4B37, so byte-swap to match 0x00A0F4.
    crc_std = crc16_modbus(body)
    crc_host = ((crc_std & 0xFF) << 8) | ((crc_std >> 8) & 0xFF)
    frame = bytearray(SPI_FRAME_SIZE)
    struct.pack_into("<HH", frame, 0, plen, crc_host)
    frame[4 : 4 + plen] = body
    return bytes(frame)


def build_sys_info_body(sub: int) -> bytes:
    """Build the 56-byte Filter 0 cmd=0x01 response body from ESP32_STAGE.md §5."""
    body = bytearray(0x38)
    body[0:4] = bytes([0x00, 0x01, 0x00, 0x00])
    body[4:8] = bytes([0x00, 0x00, 0x00, 0x00])
    if sub == 0:
        name, ver, date = b"ESP32_APP", b"V1.0.3", b"Aug 28 2025"
    else:
        name, ver, date = b"ESP32_DFU", b"V1.0.0", b"Jan 13 2025"
    body[8:24] = name.ljust(16, b"\x00")
    body[24:40] = ver.ljust(16, b"\x00")
    body[40:56] = date.ljust(16, b"\x00")
    return bytes(body)


class ESP32Stub:
    """Emulates the ESP32-PICO SPI slave connected to MP-380 LPSPI4."""

    def __init__(self) -> None:
        self.tx_queue: deque[bytes] = deque()
        self.cs_low = False
        self._seq = 0
        self._rx_buf: dict[int, bytes] = {}
        self._rx_expected = 0
        self.events: list[str] = []
        self.crc_errors = 0

    @property
    def data_ready(self) -> int:
        """GPIO1_IO18: 1 when a response SPI frame is queued for the host."""
        return 1 if self.tx_queue else 0

    def set_cs_pin(self, level: int) -> None:
        self.cs_low = level == 0

    def _next_seq(self) -> int:
        s = self._seq
        self._seq = (self._seq + 1) & 0xFF
        return s

    def _queue_ack(self) -> None:
        self.tx_queue.append(wrap_spi_frame(b"\xFA"))

    def _queue_message(self, filt: int, cmd: int, sub: int, body: bytes) -> None:
        msg = struct.pack("<BBH", cmd, sub, len(body)) + body
        inner = struct.pack("<HHBB", 0x55AA, len(msg), filt & 0xFF, 0) + msg
        total_len = len(inner)
        offset = 0
        while offset < total_len:
            chunk = inner[offset : offset + MAX_FRAG_CHUNK]
            frag = struct.pack("<BBHH", 0xF5, self._next_seq(), total_len, offset) + chunk
            self.tx_queue.append(wrap_spi_frame(frag))
            offset += len(chunk)

    def _handle_inner_packet(self, inner: bytes) -> None:
        if len(inner) < 6:
            return
        magic, data_len, filt, _rsv = struct.unpack_from("<HHBB", inner, 0)
        if magic != 0x55AA:
            return
        msg = inner[6 : 6 + data_len]
        if len(msg) < 4:
            return
        cmd, sub, body_len = struct.unpack_from("<BBH", msg, 0)
        body = msg[4 : 4 + body_len]
        self.events.append(f"filt={filt} cmd=0x{cmd:02X} sub=0x{sub:02X} len={len(body)}")

        if filt == 0 and cmd == 0x01 and sub in (0, 1):
            self._queue_message(0, 0x01, sub, build_sys_info_body(sub))

    def handle_spi_transfer(self, host_tx: bytes) -> bytes:
        """Process one 512-byte full-duplex LPSPI4 transfer and return MISO frame."""
        # Pop outgoing slave frame first (if any)
        miso = self.tx_queue.popleft() if self.tx_queue else bytes(SPI_FRAME_SIZE)

        if len(host_tx) >= 4:
            plen, crc_wire = struct.unpack_from("<HH", host_tx, 0)
            if 0 < plen <= MAX_SPI_PAYLOAD:
                payload = host_tx[4 : 4 + plen]
                crc_std = crc16_modbus(payload)
                crc_host = ((crc_std & 0xFF) << 8) | ((crc_std >> 8) & 0xFF)
                if crc_wire != crc_host:
                    self.crc_errors += 1
                    self.events.append(
                        f"crc_mismatch wire=0x{crc_wire:04X} calc=0x{crc_host:04X}"
                    )
                elif payload[0] == 0xF5 and len(payload) >= 6:
                    _magic, _seq, total_len, frag_off = struct.unpack_from("<BBHH", payload, 0)
                    chunk = payload[6:]
                    self._queue_ack()
                    if frag_off == 0:
                        self._rx_buf.clear()
                        self._rx_expected = total_len
                    self._rx_buf[frag_off] = chunk
                    if sum(len(v) for v in self._rx_buf.values()) >= self._rx_expected:
                        assembled = bytearray()
                        for off in sorted(self._rx_buf.keys()):
                            assembled.extend(self._rx_buf[off])
                        self._rx_buf.clear()
                        self._handle_inner_packet(bytes(assembled[: self._rx_expected]))
        return miso
