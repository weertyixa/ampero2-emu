"""Virtual 16 MB QSPI NOR Flash (FlexSPI @ 0x402A8000 / AHB @ 0x60000000)."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

FLASH_SIZE = 0x01000000  # 16 MB
FLASH_AHB_BASE = 0x60000000
SECTOR_SIZE = 0x1000  # 4 KB

ADDR_APP = 0x00040000       # sec_00.bin
ADDR_PRESETS = 0x00580000   # sec_02.bin (124/125 x 0x400)
ADDR_FACTORY_IR = 0x005A0000  # sec_01.bin (30 x 0x2020)
ADDR_BOOTCFG = 0x00FFF000   # 4 KB calibration / valid-app sector

# Winbond W25Q128JV-style JEDEC ID bytes (manufacturer 0xEF, device 0x4018)
DEFAULT_FLASH_ID = 0xEF


class FlexSPIFlash:
    """16 MB virtual QSPI NOR flash backed by a mutable bytearray."""

    def __init__(self, fw_dir: Optional[Path] = None) -> None:
        self.data = bytearray(b"\xFF" * FLASH_SIZE)
        self.read_count = 0
        self.write_count = 0
        self.erase_count = 0
        self.last_read_range: tuple[int, int] = (0, 0)

        if fw_dir is not None:
            self.preload_firmware(Path(fw_dir))

    def preload_firmware(self, fw_dir: Path) -> None:
        """Load sec_00.bin, sec_02.bin, and sec_01.bin at their verified offsets."""
        mappings = [
            ("sec_00.bin", ADDR_APP),
            ("sec_02.bin", ADDR_PRESETS),
            ("sec_01.bin", ADDR_FACTORY_IR),
        ]
        for filename, offset in mappings:
            path = fw_dir / filename
            if path.is_file():
                blob = path.read_bytes()
                self._load_raw(offset, blob)

    def _load_raw(self, offset: int, blob: bytes) -> None:
        end = offset + len(blob)
        if offset < 0 or end > FLASH_SIZE:
            raise ValueError(f"Flash preload out of bounds: 0x{offset:X}..0x{end:X}")
        self.data[offset:end] = blob

    def read(self, addr: int, length: int) -> bytes:
        """Read `length` bytes from flash offset `addr` (masked to 16 MB)."""
        self.read_count += 1
        off = addr & (FLASH_SIZE - 1)
        length = max(0, int(length))
        self.last_read_range = (off, length)
        if length == 0:
            return b""
        if off + length <= FLASH_SIZE:
            return bytes(self.data[off : off + length])
        # Wrap safely if a read ever crosses 16 MB boundary
        out = bytearray()
        cur = off
        rem = length
        while rem > 0:
            chunk = min(rem, FLASH_SIZE - cur)
            out.extend(self.data[cur : cur + chunk])
            cur = (cur + chunk) & (FLASH_SIZE - 1)
            rem -= chunk
        return bytes(out)

    def write(self, addr: int, payload: bytes) -> None:
        """NOR page-program semantics: bits can only transition 1 -> 0."""
        self.write_count += 1
        off = addr & (FLASH_SIZE - 1)
        for i, b in enumerate(payload):
            idx = (off + i) & (FLASH_SIZE - 1)
            self.data[idx] &= b

    def erase_sector(self, addr: int) -> None:
        """Erase the 4 KB sector containing `addr` (fill with 0xFF)."""
        self.erase_count += 1
        base = addr & ~(SECTOR_SIZE - 1) & (FLASH_SIZE - 1)
        end = min(base + SECTOR_SIZE, FLASH_SIZE)
        self.data[base:end] = b"\xFF" * (end - base)

    def read_id(self) -> int:
        return DEFAULT_FLASH_ID
