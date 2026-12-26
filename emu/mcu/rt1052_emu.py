"""Unicorn Cortex-M7 emulator for NXP MIMXRT1052 (Hotone Ampero II / II Stage)."""

from __future__ import annotations

import json
import struct
import zlib
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import numpy as np
from unicorn import (
    UC_ARCH_ARM,
    UC_HOOK_CODE,
    UC_HOOK_MEM_READ,
    UC_HOOK_MEM_READ_UNMAPPED,
    UC_HOOK_MEM_WRITE,
    UC_HOOK_MEM_WRITE_UNMAPPED,
    UC_MODE_MCLASS,
    UC_MODE_THUMB,
    UC_PROT_ALL,
    Uc,
    UcError,
)
from unicorn.arm_const import (
    UC_ARM_REG_C1_C0_2,
    UC_ARM_REG_CPSR,
    UC_ARM_REG_D0,
    UC_ARM_REG_FPEXC,
    UC_ARM_REG_FPSCR,
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_PRIMASK,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
    UC_ARM_REG_R4,
    UC_ARM_REG_R5,
    UC_ARM_REG_R6,
    UC_ARM_REG_R7,
    UC_ARM_REG_R8,
    UC_ARM_REG_R9,
    UC_ARM_REG_R10,
    UC_ARM_REG_R11,
    UC_ARM_REG_R12,
    UC_ARM_REG_SP,
)

from .dsp_ipc_bridge import DSPIPCBridge
from .esp32_stub import ESP32Stub, MP380_ESP_STATE_ADDR
from .flexspi_flash import FLASH_AHB_BASE, FLASH_SIZE, FlexSPIFlash
from .peripherals import Peripherals

DEFAULT_FW_ROOT = Path(__file__).resolve().parents[2] / "firmware"

# Memory map
ITCM_BASE, ITCM_SIZE = 0x00000000, 0x00080000
DTCM_BASE, DTCM_SIZE = 0x20000000, 0x00080000
OCRAM_BASE, OCRAM_SIZE = 0x20200000, 0x00100000
SDRAM_BASE, SDRAM_SIZE = 0x80000000, 0x02000000
MMIO_BASE, MMIO_SIZE = 0x40000000, 0x00400000
PPB_BASE, PPB_SIZE = 0xE0000000, 0x00100000

IRQ_TRAP_ADDR = 0x0007FFF0
SYSTICK_EXC_NUM = 15  # vector index 15 (offset 0x3C)


@dataclass(frozen=True)
class ModelAddrs:
    fw_subdir: str
    app_process: int
    app_init: int
    systick_handler: int
    lcdif_handler: int
    flexspi_read: int
    flexspi_erase: int
    flexspi_page_write: int
    flexspi_read_id: int
    dsp_tx: int
    dsp_rx: int
    lpi2c_xfer: int
    aeabi_memcpy: Optional[int] = None
    aeabi_memmove: Optional[int] = None
    aeabi_memcpy4: Optional[int] = None
    c_memset: Optional[int] = None
    aeabi_memset: Optional[int] = None
    aeabi_memclr: Optional[int] = None
    aeabi_memclr4: Optional[int] = None
    esp_lpspi_xfer: Optional[int] = None
    esp_lpspi_busy: Optional[int] = None
    esp_tick_fn: Optional[int] = None
    ui_post_event: Optional[int] = None
    sr_refresh: Optional[int] = None
    sr_sw_buf: int = 0
    sr_led_buf: int = 0
    usb_connected_addr: int = 0
    usb_midi_rx_fn: int = 0
    usb_midi_tx_fn: int = 0


MODEL_CONFIGS: dict[str, ModelAddrs] = {
    "mp350": ModelAddrs(
        fw_subdir="mp350_v1.4.0",
        app_process=0x0001A7CE,
        app_init=0x0001A7DC,
        systick_handler=0x0002A864,
        lcdif_handler=0x00004324,
        flexspi_read=0x0001F860,
        flexspi_erase=0x0000A804,
        flexspi_page_write=0x000442D2,
        flexspi_read_id=0x0000CE30,
        dsp_tx=0x000221C4,
        dsp_rx=0x000221C8,
        lpi2c_xfer=0x00018758,
        aeabi_memcpy=0x00000F4A,
        aeabi_memmove=0x00000FD4,
        aeabi_memcpy4=0x00001058,
        c_memset=0x000010BC,
        aeabi_memset=0x000010D2,
        aeabi_memclr=0x000010E2,
        aeabi_memclr4=0x00001126,
        ui_post_event=0x000335AC,
        sr_refresh=0x00023D34,
        sr_sw_buf=0x200042B7,
        sr_led_buf=0x200042B5,
        usb_connected_addr=0x20004752,
        usb_midi_rx_fn=0x0002DD10,
        usb_midi_tx_fn=0x0002DCDC,
    ),
    "mp380": ModelAddrs(
        fw_subdir="mp380_v1.7.0",
        app_process=0x000209CA,
        app_init=0x000209D8,
        systick_handler=0x00031590,
        lcdif_handler=0x00005E14,
        flexspi_read=0x0002621C,
        flexspi_erase=0x0000E09C,
        flexspi_page_write=0x0004A87A,
        flexspi_read_id=0x00011F80,
        dsp_tx=0x00028C84,
        dsp_rx=0x00028C88,
        lpi2c_xfer=0x0001DDD8,
        aeabi_memcpy=0x00001170,
        aeabi_memmove=0x000011FA,
        aeabi_memcpy4=0x00001286,
        c_memset=0x000012EA,
        aeabi_memset=0x00001300,
        aeabi_memclr=0x00001310,
        aeabi_memclr4=0x00001354,
        esp_lpspi_xfer=0x0001FCD8,
        esp_lpspi_busy=0x0001FC60,
        esp_tick_fn=0x0000E768,
        ui_post_event=0x0003AB3C,
        sr_refresh=0x0002A9F0,
        sr_sw_buf=0x200042D1,
        sr_led_buf=0x200042D3,
        usb_connected_addr=0x200047C6,
        usb_midi_rx_fn=0x00034AF4,
        usb_midi_tx_fn=0x00034AC0,
    ),
}

_CORE_REGS = (
    UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
    UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
    UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11,
    UC_ARM_REG_R12, UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC,
    UC_ARM_REG_CPSR, UC_ARM_REG_PRIMASK,
)

_IRQ_SAVE_REGS = (
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
    UC_ARM_REG_R12,
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_CPSR,
    UC_ARM_REG_SP,
    UC_ARM_REG_FPSCR,
)
_IRQ_SAVE_CORE_REGS = _IRQ_SAVE_REGS[:-1]
_IRQ_PC_IDX = 6
_IRQ_CPSR_IDX = 7

SNAP_MAGIC = b"AMP2SNP1"


class RT1052Emulator:
    """Unicorn-based MIMXRT1052 emulator for MP-350 and MP-380 firmware."""

    def __init__(
        self,
        model: str = "mp380",
        on_frame: Optional[Callable[[np.ndarray], None]] = None,
        on_dsp_cmd: Optional[Callable[[int, bytes], None]] = None,
        fw_root: Optional[Path] = None,
        fw_dir: Optional[Path] = None,
        model_addrs: Optional[ModelAddrs] = None,
        systick_interval: int = 20_000,
        use_snapshot: bool = True,
        snapshot_path: Optional[Path] = None,
    ) -> None:
        model = model.lower()
        if model not in MODEL_CONFIGS:
            raise ValueError(f"Unsupported model {model!r}; expected 'mp350' or 'mp380'")
        self.model = model
        self.cfg = model_addrs if model_addrs is not None else MODEL_CONFIGS[model]
        self.fw_dir = Path(fw_dir) if fw_dir is not None else ((Path(fw_root) if fw_root else DEFAULT_FW_ROOT) / self.cfg.fw_subdir)
        self.systick_interval = systick_interval
        self.loaded_from_snapshot = False
        self._tick_count = 0

        # Stats & execution state
        self.instructions = 0
        self._systick_accum = 0
        self.in_app_loop = False
        self.irq_queue: deque[int] = deque()
        self._nvic_iser: list[int] = [0] * 8
        self._in_irq = False
        self._need_irq_stop = False
        self._sr_switches = 0xFFFF
        self.faults: list[str] = []
        self._unmapped_warn_count = 0

        # Subsystems
        self.flash = FlexSPIFlash(self.fw_dir)
        self.dsp = DSPIPCBridge(model=model, on_dsp_cmd=on_dsp_cmd)
        self.esp32 = ESP32Stub() if model == "mp380" else None

        # Create Unicorn Cortex-M7 engine (omit UC_MODE_MCLASS because Unicorn 2.1.4
        # disables VFPv5 double-precision instructions when UC_MODE_MCLASS is set)
        self.uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
        try:
            from unicorn.arm_const import UC_CPU_ARM_CORTEX_M7

            self.uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_M7)
        except Exception:
            pass

        self.periph = Peripherals(
            model=model,
            dsp=self.dsp,
            esp32=self.esp32,
            enqueue_irq=self._enqueue_irq,
            read_mem=lambda a, n: bytes(self.uc.mem_read(a, n)),
            on_frame=on_frame,
        )

        # Map memory regions
        for base, size in (
            (ITCM_BASE, ITCM_SIZE),
            (DTCM_BASE, DTCM_SIZE),
            (OCRAM_BASE, OCRAM_SIZE),
            (SDRAM_BASE, SDRAM_SIZE),
            (FLASH_AHB_BASE, FLASH_SIZE),
            (MMIO_BASE, MMIO_SIZE),
            (PPB_BASE, PPB_SIZE),
        ):
            self.uc.mem_map(base, size, UC_PROT_ALL)

        # Load firmware splits & virtual flash AHB view
        part1 = (self.fw_dir / "mcu_split" / "part1_itcm_00000000.bin").read_bytes()
        part2 = (self.fw_dir / "mcu_split" / "part2_sdram_load_80000000.bin").read_bytes()
        self.uc.mem_write(ITCM_BASE, part1)
        self.uc.mem_write(SDRAM_BASE, part2)
        self.uc.mem_write(FLASH_AHB_BASE, bytes(self.flash.data))

        # Vector table entries
        init_sp, reset_vec = struct.unpack_from("<II", part1, 0)
        self.vector_table: list[int] = list(struct.unpack_from("<176I", part1, 0))
        self.uc.reg_write(UC_ARM_REG_SP, init_sp)
        self.uc.reg_write(UC_ARM_REG_PC, reset_vec | 1)
        self.uc.reg_write(UC_ARM_REG_LR, 0xFFFFFFFF)

        # Enable VFPv5/FPU so floating-point instructions never fault
        try:
            self.uc.reg_write(UC_ARM_REG_C1_C0_2, 0x00F00000)
            self.uc.reg_write(UC_ARM_REG_FPEXC, 0x40000000)
        except UcError:
            pass
        # Pre-seed CPACR mirror
        self.uc.mem_write(0xE000ED88, struct.pack("<I", 0x00F00000))

        # Install hooks
        self._install_hooks()

        # Optional instant warm-boot snapshot restore
        snap_file = Path(snapshot_path) if snapshot_path else (self.fw_dir / "warm_boot.snap")
        if use_snapshot and snap_file.is_file():
            self.load_snapshot(snap_file)

    # --- Hook helpers ---

    def _force_return(self, r0: int = 0) -> None:
        self.uc.reg_write(UC_ARM_REG_R0, r0 & 0xFFFFFFFF)
        lr = self.uc.reg_read(UC_ARM_REG_LR)
        self.uc.reg_write(UC_ARM_REG_PC, lr | 1)

    def _enqueue_irq(self, irq_num: int) -> None:
        exc = irq_num + 16
        if exc not in self.irq_queue:
            self.irq_queue.append(exc)
        if not self._in_irq:
            self._need_irq_stop = True
            try:
                self.uc.emu_stop()
            except UcError:
                pass

    def _enqueue_exc(self, exc_num: int) -> None:
        if exc_num not in self.irq_queue:
            self.irq_queue.append(exc_num)

    def _install_hooks(self) -> None:
        uc = self.uc

        # MMIO read/write hooks
        uc.hook_add(UC_HOOK_MEM_READ, self._hook_mmio_read, begin=MMIO_BASE, end=MMIO_BASE + MMIO_SIZE - 1)
        uc.hook_add(UC_HOOK_MEM_WRITE, self._hook_mmio_write, begin=MMIO_BASE, end=MMIO_BASE + MMIO_SIZE - 1)
        uc.hook_add(UC_HOOK_MEM_READ, self._hook_ppb_read, begin=PPB_BASE, end=PPB_BASE + PPB_SIZE - 1)
        uc.hook_add(UC_HOOK_MEM_WRITE, self._hook_ppb_write, begin=PPB_BASE, end=PPB_BASE + PPB_SIZE - 1)

        # Unmapped memory guard (log & record instead of crashing silently)
        uc.hook_add(UC_HOOK_MEM_READ_UNMAPPED | UC_HOOK_MEM_WRITE_UNMAPPED, self._hook_unmapped)

        # App_Process marker
        uc.hook_add(UC_HOOK_CODE, self._hook_app_process, begin=self.cfg.app_process, end=self.cfg.app_process)

        # FlexSPI flash hooks
        uc.hook_add(UC_HOOK_CODE, self._hook_flexspi_read, begin=self.cfg.flexspi_read, end=self.cfg.flexspi_read)
        uc.hook_add(UC_HOOK_CODE, self._hook_flexspi_erase, begin=self.cfg.flexspi_erase, end=self.cfg.flexspi_erase)
        uc.hook_add(UC_HOOK_CODE, self._hook_flexspi_page_write, begin=self.cfg.flexspi_page_write, end=self.cfg.flexspi_page_write)
        uc.hook_add(UC_HOOK_CODE, self._hook_flexspi_read_id, begin=self.cfg.flexspi_read_id, end=self.cfg.flexspi_read_id)

        # SHARC+ DSP LPSPI1 IPC hooks
        uc.hook_add(UC_HOOK_CODE, self._hook_dsp_tx, begin=self.cfg.dsp_tx, end=self.cfg.dsp_tx)
        uc.hook_add(UC_HOOK_CODE, self._hook_dsp_rx, begin=self.cfg.dsp_rx, end=self.cfg.dsp_rx)

        # LPI2C1 / GT911 touch transfer hook
        uc.hook_add(UC_HOOK_CODE, self._hook_lpi2c_xfer, begin=self.cfg.lpi2c_xfer, end=self.cfg.lpi2c_xfer)

        # MP-380 ESP32 LPSPI4 hooks
        if self.cfg.esp_lpspi_xfer is not None and self.esp32 is not None:
            uc.hook_add(UC_HOOK_CODE, self._hook_esp_lpspi_xfer, begin=self.cfg.esp_lpspi_xfer, end=self.cfg.esp_lpspi_xfer)
        if self.cfg.esp_lpspi_busy is not None and self.esp32 is not None:
            uc.hook_add(UC_HOOK_CODE, self._hook_esp_lpspi_busy, begin=self.cfg.esp_lpspi_busy, end=self.cfg.esp_lpspi_busy)
        # Shift-register refresh shortcut (74HC165/595)
        if self.cfg.sr_refresh is not None and self.cfg.sr_sw_buf:
            uc.hook_add(UC_HOOK_CODE, self._hook_sr_refresh, begin=self.cfg.sr_refresh, end=self.cfg.sr_refresh)

    # --- MMIO & PPB callbacks ---

    def _hook_mmio_read(self, uc: Uc, access: int, addr: int, size: int, value: int, user_data) -> None:
        val = self.periph.read_mmio(addr, size)
        if val is not None:
            shift = (addr & 3) * 8
            masked = (val >> shift) & ((1 << (size * 8)) - 1)
            uc.mem_write(addr, masked.to_bytes(size, "little"))

    def _hook_mmio_write(self, uc: Uc, access: int, addr: int, size: int, value: int, user_data) -> None:
        self.periph.write_mmio(addr, size, value)

    def _is_irq_enabled(self, irq_num: int) -> bool:
        word = irq_num >> 5
        if 0 <= word < len(self._nvic_iser):
            return bool((self._nvic_iser[word] >> (irq_num & 31)) & 1)
        return False

    def _hook_ppb_read(self, uc: Uc, access: int, addr: int, size: int, value: int, user_data) -> None:
        a32 = addr & ~3
        if a32 == 0xE000ED88:  # CPACR
            uc.mem_write(addr, struct.pack("<I", 0x00F00000)[:size])
        elif 0xE000E100 <= a32 <= 0xE000E11C:  # NVIC ISER[0..7]
            idx = (a32 - 0xE000E100) >> 2
            uc.mem_write(addr, struct.pack("<I", self._nvic_iser[idx])[:size])
        elif 0xE000E180 <= a32 <= 0xE000E19C:  # NVIC ICER[0..7]
            idx = (a32 - 0xE000E180) >> 2
            uc.mem_write(addr, struct.pack("<I", self._nvic_iser[idx])[:size])

    def _hook_ppb_write(self, uc: Uc, access: int, addr: int, size: int, value: int, user_data) -> None:
        a32 = addr & ~3
        if a32 == 0xE000ED88:  # CPACR
            try:
                uc.reg_write(UC_ARM_REG_C1_C0_2, 0x00F00000)
                uc.reg_write(UC_ARM_REG_FPEXC, 0x40000000)
            except UcError:
                pass
            uc.mem_write(addr, struct.pack("<I", 0x00F00000)[:size])
        elif 0xE000E100 <= a32 <= 0xE000E11C:  # NVIC ISER[0..7]
            idx = (a32 - 0xE000E100) >> 2
            self._nvic_iser[idx] |= value & 0xFFFFFFFF
        elif 0xE000E180 <= a32 <= 0xE000E19C:  # NVIC ICER[0..7]
            idx = (a32 - 0xE000E180) >> 2
            self._nvic_iser[idx] &= ~(value & 0xFFFFFFFF)

    def _hook_unmapped(self, uc: Uc, access: int, addr: int, size: int, value: int, user_data) -> bool:
        pc = uc.reg_read(UC_ARM_REG_PC)
        if self._unmapped_warn_count < 10:
            self.faults.append(f"unmapped addr=0x{addr:08X} size={size} pc=0x{pc:08X}")
            self._unmapped_warn_count += 1
        return False

    # --- Firmware function hooks ---

    def _hook_app_process(self, uc: Uc, addr: int, size: int, user_data) -> None:
        self.in_app_loop = True

    def _hook_flexspi_read(self, uc: Uc, addr: int, size: int, user_data) -> None:
        flash_addr = uc.reg_read(UC_ARM_REG_R0)
        length = uc.reg_read(UC_ARM_REG_R1)
        dst = uc.reg_read(UC_ARM_REG_R2)
        blob = self.flash.read(flash_addr, length)
        if blob:
            uc.mem_write(dst, blob)
        self._force_return(0)

    def _hook_flexspi_erase(self, uc: Uc, addr: int, size: int, user_data) -> None:
        flash_addr = uc.reg_read(UC_ARM_REG_R0)
        self.flash.erase_sector(flash_addr)
        # Keep AHB view coherent
        base = flash_addr & ~0xFFF & (FLASH_SIZE - 1)
        uc.mem_write(FLASH_AHB_BASE + base, b"\xFF" * 0x1000)
        self._force_return(0)

    def _hook_flexspi_page_write(self, uc: Uc, addr: int, size: int, user_data) -> None:
        # ABI: (base=r0, flash_addr=r1, src=r2) — 256-byte page program
        flash_addr = uc.reg_read(UC_ARM_REG_R1)
        src = uc.reg_read(UC_ARM_REG_R2)
        data = bytes(uc.mem_read(src, 0x100))
        self.flash.write(flash_addr, data)
        off = flash_addr & (FLASH_SIZE - 1)
        if off + 0x100 <= FLASH_SIZE:
            uc.mem_write(FLASH_AHB_BASE + off, bytes(self.flash.data[off : off + 0x100]))
        self._force_return(0)

    def _hook_flexspi_read_id(self, uc: Uc, addr: int, size: int, user_data) -> None:
        # ABI: read_unique_id(uint8_t out[8]) -> 0 on success
        # An erased 0xFFF000 UID sector decodes to 8 zero bytes.
        dst = uc.reg_read(UC_ARM_REG_R0)
        if dst:
            uc.mem_write(dst, b"\x00" * 8)
        self._force_return(0)

    def _hook_dsp_tx(self, uc: Uc, addr: int, size: int, user_data) -> None:
        # ABI: (buf_ptr=r0, length=r1, ...)
        buf_ptr = uc.reg_read(UC_ARM_REG_R0)
        length = uc.reg_read(UC_ARM_REG_R1)
        length = max(0, min(length, 0x4000))
        tx_bytes = bytes(uc.mem_read(buf_ptr, length)) if length > 0 else b""
        self.dsp.handle_tx(tx_bytes)
        self._force_return(1)

    def _hook_dsp_rx(self, uc: Uc, addr: int, size: int, user_data) -> None:
        # ABI: (buf_ptr=r0, length=r1, ...) -> returns 1 on success
        buf_ptr = uc.reg_read(UC_ARM_REG_R0)
        length = uc.reg_read(UC_ARM_REG_R1)
        length = max(0, min(length, 0x4000))
        rx_bytes = self.dsp.handle_rx(length)
        if length > 0:
            uc.mem_write(buf_ptr, rx_bytes)
        self._force_return(1)

    def _hook_lpi2c_xfer(self, uc: Uc, addr: int, size: int, user_data) -> None:
        # ABI: LPI2C_MasterTransferBlocking(base=r0, transfer_ptr=r1)
        base = uc.reg_read(UC_ARM_REG_R0)
        xfer_ptr = uc.reg_read(UC_ARM_REG_R1)
        try:
            raw = bytes(uc.mem_read(xfer_ptr, 24))
            _flags, slave_addr, direction, _pad, subaddr, _subsz, data_ptr, data_sz = struct.unpack(
                "<IHBBIIII", raw
            )
        except Exception:
            self._force_return(1)
            return

        if base == 0x403F0000 and slave_addr == 0x14 and data_sz <= 256:
            if direction == 1:  # Read
                data = self.periph.gt911_read(subaddr, data_sz)
                if data_ptr and data:
                    uc.mem_write(data_ptr, data)
            else:  # Write
                data = bytes(uc.mem_read(data_ptr, data_sz)) if data_ptr and data_sz else b""
                self.periph.gt911_write(subaddr, data)
            self._force_return(0)  # kStatus_Success
        else:
            # NAK other/unemulated I2C devices cleanly
            self._force_return(1)

    def _hook_esp_lpspi_busy(self, uc: Uc, addr: int, size: int, user_data) -> None:
        dev = uc.reg_read(UC_ARM_REG_R0)
        if dev == 3:
            self._force_return(0)  # LPSPI4 is always ready

    def _hook_esp_lpspi_xfer(self, uc: Uc, addr: int, size: int, user_data) -> None:
        # ABI: lpspi_xfer_dma(dev=r0, rx_buf=r1, tx_buf=r2, len=r3)
        dev = uc.reg_read(UC_ARM_REG_R0)
        if dev != 3 or self.esp32 is None:
            return
        rx_buf = uc.reg_read(UC_ARM_REG_R1)
        tx_buf = uc.reg_read(UC_ARM_REG_R2)
        length = min(uc.reg_read(UC_ARM_REG_R3), 0x400)
        tx_bytes = bytes(uc.mem_read(tx_buf, length)) if tx_buf and length else b""
        rx_bytes = self.esp32.handle_spi_transfer(tx_bytes)
        if rx_buf and length:
            uc.mem_write(rx_buf, rx_bytes[:length])

        # Perform exact state transition of MP-380 completion callback 0x00E73C
        self.periph.write_mmio(0x401BC084, 4, 1 << 20)  # GPIO2_IO20 HIGH (CS deassert)
        state = bytearray(uc.mem_read(MP380_ESP_STATE_ADDR, 0x18))
        state[0] = 0  # tx_active = 0
        state[1] = 2  # cooldown state
        # Write current tick count (lower 32 bits) into state+0x10
        tick_ms = self.instructions // max(1, self.systick_interval)
        struct.pack_into("<Q", state, 0x10, tick_ms)
        uc.mem_write(MP380_ESP_STATE_ADDR, bytes(state))
        self._force_return(1)

    def _hook_sr_refresh(self, uc: Uc, addr: int, size: int, user_data) -> None:
        if self.cfg.sr_sw_buf:
            uc.mem_write(self.cfg.sr_sw_buf, (self._sr_switches & 0xFFFF).to_bytes(2, "little"))
        self._force_return(0)

    def set_shift_reg_switches(self, mask16: int) -> None:
        self._sr_switches = int(mask16) & 0xFFFF

    def post_ui_event(self, ev_type: int, ev_id: int, ev_state: int, ev_extra: int = 0) -> None:
        fn = self.cfg.ui_post_event
        if not fn:
            return
        uc = self.uc
        saved = list(uc.reg_read_batch(_IRQ_SAVE_CORE_REGS))
        self._in_irq = True
        try:
            uc.reg_write(UC_ARM_REG_R0, int(ev_type) & 0xFFFFFFFF)
            uc.reg_write(UC_ARM_REG_R1, int(ev_id) & 0xFFFFFFFF)
            uc.reg_write(UC_ARM_REG_R2, int(ev_state) & 0xFFFFFFFF)
            uc.reg_write(UC_ARM_REG_R3, int(ev_extra) & 0xFFFFFFFF)
            uc.reg_write(UC_ARM_REG_LR, IRQ_TRAP_ADDR | 1)
            uc.emu_start(fn | 1, IRQ_TRAP_ADDR, count=20_000)
        except UcError as exc:
            self.faults.append(f"ui_evt err={exc}")
        finally:
            self._in_irq = False
            if saved[_IRQ_CPSR_IDX] & (1 << 5):
                saved[_IRQ_PC_IDX] |= 1
            uc.reg_write_batch(list(zip(_IRQ_SAVE_CORE_REGS, saved)))

    # --- Non-reentrant IRQ delivery ---

    def _deliver_irq(self, exc_num: int) -> None:
        if exc_num < 0 or exc_num >= len(self.vector_table):
            return
        handler = self.vector_table[exc_num]
        if handler == 0 or (handler & ~1) == 0:
            return

        uc = self.uc
        use_batch = hasattr(uc, "reg_read_batch") and hasattr(uc, "reg_write_batch")
        save_regs = _IRQ_SAVE_REGS
        if use_batch:
            try:
                saved_vals = list(uc.reg_read_batch(save_regs))
            except UcError:
                save_regs = _IRQ_SAVE_CORE_REGS
                saved_vals = list(uc.reg_read_batch(save_regs))
        else:
            saved_vals = []
            try:
                saved_vals = [uc.reg_read(r) for r in save_regs]
            except UcError:
                save_regs = _IRQ_SAVE_CORE_REGS
                saved_vals = [uc.reg_read(r) for r in save_regs]

        self._in_irq = True
        try:
            uc.reg_write(UC_ARM_REG_LR, IRQ_TRAP_ADDR | 1)
            uc.emu_start(handler | 1, IRQ_TRAP_ADDR, count=50_000)
        except UcError as exc:
            self.faults.append(f"irq={exc_num} handler=0x{handler:08X} err={exc}")
        finally:
            self._in_irq = False
            # Preserve Thumb mode bit on PC
            if saved_vals[_IRQ_CPSR_IDX] & (1 << 5):
                saved_vals[_IRQ_PC_IDX] |= 1
            if use_batch:
                try:
                    uc.reg_write_batch(list(zip(save_regs, saved_vals)))
                except UcError:
                    for reg, val in zip(save_regs, saved_vals):
                        try:
                            uc.reg_write(reg, val)
                        except UcError:
                            pass
            else:
                for reg, val in zip(save_regs, saved_vals):
                    try:
                        uc.reg_write(reg, val)
                    except UcError:
                        pass

    # --- Public API ---

    def step(self, max_instructions: int = 200_000) -> int:
        """Advance emulation by up to `max_instructions` instructions."""
        remaining = max(1, int(max_instructions))
        executed = 0
        uc = self.uc

        while remaining > 0:
            # Deliver any queued IRQs when not masked by PRIMASK
            while self.irq_queue:
                try:
                    primask = uc.reg_read(UC_ARM_REG_PRIMASK)
                except UcError:
                    primask = 0
                if primask & 1:
                    break
                exc = self.irq_queue.popleft()
                self._deliver_irq(exc)

            chunk = min(remaining, max(1, self.systick_interval - self._systick_accum))
            pc = uc.reg_read(UC_ARM_REG_PC)
            start_pc = pc | 1
            self._need_irq_stop = False

            try:
                uc.emu_start(start_pc, 0x0007FFFF, count=chunk)
            except UcError as exc:
                err_pc = uc.reg_read(UC_ARM_REG_PC)
                self.faults.append(f"step_err pc=0x{err_pc:08X} err={exc}")
                break

            # Account instructions (Unicorn doesn't expose exact count without a code hook,
            # so advance by chunk when full run completed, or half chunk on early IRQ stop)
            ran = chunk if not self._need_irq_stop else max(1, chunk // 2)
            executed += ran
            remaining -= ran
            self.instructions += ran
            self._systick_accum += ran

            if self._systick_accum >= self.systick_interval:
                self._systick_accum = 0
                self._tick_count += 1
                self._enqueue_exc(SYSTICK_EXC_NUM)
                self.periph.tick_frame()
                # Fire primary scheduler TMR2 (134) every tick; secondary timers every 4th tick
                if self._is_irq_enabled(134):
                    self._enqueue_exc(134 + 16)
                if (self._tick_count & 3) == 0:
                    for timer_irq in (136, 100, 101):
                        if self._is_irq_enabled(timer_irq):
                            self._enqueue_exc(timer_irq + 16)

            if self._need_irq_stop:
                continue

        return executed

    def set_touch(self, x: int, y: int, pressed: bool) -> None:
        self.periph.set_touch(x, y, pressed)

    def set_gpio_pin(self, port: int, pin: int, level: int) -> None:
        self.periph.set_gpio_pin(port, pin, level)

    def set_adc(self, adc_num: int, value_12bit: int) -> None:
        self.periph.set_adc(adc_num, value_12bit)

    def get_framebuffer_rgb(self) -> np.ndarray:
        return self.periph.framebuffer.copy()

    def save_snapshot(self, path: str | Path) -> None:
        """Save a fast zlib-compressed full MCU RAM + CPU + peripheral snapshot."""
        uc = self.uc
        core_regs = {str(r): int(uc.reg_read(r)) for r in _CORE_REGS}
        vfp_regs: dict[str, int] = {}
        try:
            vfp_regs["fpscr"] = int(uc.reg_read(UC_ARM_REG_FPSCR))
            vfp_regs["cpacr"] = int(uc.reg_read(UC_ARM_REG_C1_C0_2))
            vfp_regs["fpexc"] = int(uc.reg_read(UC_ARM_REG_FPEXC))
            for i in range(16):
                vfp_regs[f"d{i}"] = int(uc.reg_read(UC_ARM_REG_D0 + i))
        except UcError:
            pass

        meta = {
            "model": self.model,
            "instructions": int(self.instructions),
            "in_app_loop": bool(self.in_app_loop),
            "systick_accum": int(self._systick_accum),
            "tick_count": int(self._tick_count),
            "nvic_iser": list(self._nvic_iser),
            "core_regs": core_regs,
            "vfp_regs": vfp_regs,
            "periph_regs": {str(k): int(v) for k, v in self.periph.regs.items()},
            "gpio_dr": {str(k): int(v) for k, v in self.periph.gpio_dr.items()},
            "last_fb_addr": int(self.periph.last_fb_addr),
            "lcdif_active": bool(self.periph._lcdif_active),
            "dsp_booted": bool(getattr(self.dsp, "dsp_booted", True)),
            "dsp_cmd_log": [[int(c), len(p) if isinstance(p, (bytes, bytearray)) else int(p)] for c, p in self.dsp.cmd_log],
        }
        meta_bytes = json.dumps(meta).encode("utf-8")
        itcm = bytes(uc.mem_read(ITCM_BASE, ITCM_SIZE))
        dtcm = bytes(uc.mem_read(DTCM_BASE, DTCM_SIZE))
        ocram = bytes(uc.mem_read(OCRAM_BASE, OCRAM_SIZE))
        sdram = bytes(uc.mem_read(SDRAM_BASE, SDRAM_SIZE))
        blob = bytearray()
        blob.extend(struct.pack("<IIIII", len(meta_bytes), len(itcm), len(dtcm), len(ocram), len(sdram)))
        blob.extend(meta_bytes)
        blob.extend(itcm)
        blob.extend(dtcm)
        blob.extend(ocram)
        blob.extend(sdram)
        comp = zlib.compress(bytes(blob), level=1)
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(SNAP_MAGIC + comp)

    def load_snapshot(self, path: str | Path) -> None:
        """Restore a warm-boot snapshot in < 0.5 seconds."""
        raw = Path(path).read_bytes()
        if raw[:8] != SNAP_MAGIC:
            raise ValueError(f"Invalid snapshot magic in {path}")
        blob = zlib.decompress(raw[8:])
        lm, li, ld, lo, ls = struct.unpack_from("<IIIII", blob, 0)
        off = 20
        meta = json.loads(blob[off : off + lm].decode("utf-8"))
        off += lm
        if meta.get("model") != self.model:
            raise ValueError(f"Snapshot model {meta.get('model')} != {self.model}")

        uc = self.uc
        uc.mem_write(ITCM_BASE, blob[off : off + li]); off += li
        uc.mem_write(DTCM_BASE, blob[off : off + ld]); off += ld
        uc.mem_write(OCRAM_BASE, blob[off : off + lo]); off += lo
        uc.mem_write(SDRAM_BASE, blob[off : off + ls]); off += ls

        self.instructions = int(meta["instructions"])
        self.in_app_loop = bool(meta["in_app_loop"])
        self._systick_accum = int(meta["systick_accum"])
        self._tick_count = int(meta.get("tick_count", 0))
        self._nvic_iser = [int(x) for x in meta["nvic_iser"]]
        self.irq_queue.clear()

        self.periph.regs = {int(k): int(v) for k, v in meta["periph_regs"].items()}
        self.periph.gpio_dr = {int(k): int(v) for k, v in meta["gpio_dr"].items()}
        self.periph.last_fb_addr = int(meta["last_fb_addr"])
        self.periph._lcdif_active = bool(meta["lcdif_active"])
        self.dsp.dsp_booted = bool(meta.get("dsp_booted", True))
        self.dsp.rx_pending = False
        self.dsp.cmd_log = [(int(c), int(sz)) for c, sz in meta.get("dsp_cmd_log", [])]

        # Restore VFP first so CPSR/PC restore cleanly
        vfp = meta.get("vfp_regs", {})
        try:
            uc.reg_write(UC_ARM_REG_C1_C0_2, vfp.get("cpacr", 0x00F00000))
            uc.reg_write(UC_ARM_REG_FPEXC, vfp.get("fpexc", 0x40000000))
            if "fpscr" in vfp:
                uc.reg_write(UC_ARM_REG_FPSCR, vfp["fpscr"])
            for i in range(16):
                key = f"d{i}"
                if key in vfp:
                    uc.reg_write(UC_ARM_REG_D0 + i, vfp[key])
        except UcError:
            pass

        core = meta["core_regs"]
        for r in _CORE_REGS:
            val = int(core[str(r)])
            if r == UC_ARM_REG_PC:
                val |= 1
            uc.reg_write(r, val)

        # Immediately populate framebuffer & mark frame_count >= 1
        self.periph._capture_frame(self.periph.last_fb_addr)
        self.periph.swap_only_mode = True
        self.loaded_from_snapshot = True

    def get_stats(self) -> dict:
        return {
            "pc": self.uc.reg_read(UC_ARM_REG_PC),
            "instructions": self.instructions,
            "frames": self.periph.frame_count,
            "dsp_cmds": len(self.dsp.cmd_log),
            "in_app_loop": self.in_app_loop,
            "model": self.model,
        }
