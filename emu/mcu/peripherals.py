"""MIMXRT1052 MMIO peripheral models, eLCDIF RGB565 capture, and GT911 touch."""

from __future__ import annotations

import struct
import time
from typing import Callable, Optional

import numpy as np

from .dsp_ipc_bridge import DSPIPCBridge
from .esp32_stub import ESP32Stub

# Display geometry (identical on MP-350 and MP-380)
LCD_WIDTH = 800
LCD_HEIGHT = 480
LCD_FB_BYTES = LCD_WIDTH * LCD_HEIGHT * 2  # 0x000BB800 (768,000 B)
LCD_FB_BASE = 0x808001C0

# Key peripheral bases
CCM_ANALOG_BASE = 0x400D8000
PLL_REGS = {
    0x400D8000,  # PLL_ARM
    0x400D8010,  # PLL_USB1
    0x400D8030,  # PLL_SYS
    0x400D80A0,  # PLL_VIDEO
}
CCM_CDHIPR = 0x400FC048

LPUART_BASES = (
    0x40184000,
    0x40188000,
    0x4018C000,
    0x40190000,
    0x40194000,
    0x40198000,
    0x4019C000,
    0x401A0000,
)
LPUART_STAT_ADDRS = {b + 0x14 for b in LPUART_BASES}

GPIO_BASES = {
    1: 0x401B8000,
    2: 0x401BC000,
    3: 0x401C0000,
}
GPIO_ADDR_TO_PORT = {v: k for k, v in GPIO_BASES.items()}

DCDC_REG0 = 0x40080000

ADC1_BASE = 0x400C4000
ADC2_BASE = 0x400C8000
GPT1_BASE = 0x401EC000
GPT2_BASE = 0x401F0000
TMR_BASES = (0x401E0000, 0x401E4000, 0x401E8000)

FLEXIO1_BASE = 0x401AC000
FLEXIO2_BASE = 0x401B0000
FLEXSPI_BASE = 0x402A8000
LCDIF_BASE = 0x402B8000
LCDIF_CTRL = 0x402B8000
LCDIF_CTRL_SET = 0x402B8004
LCDIF_CTRL_CLR = 0x402B8008
LCDIF_CTRL_TOG = 0x402B800C
LCDIF_CTRL1 = 0x402B8010
LCDIF_CTRL1_SET = 0x402B8014
LCDIF_CTRL1_CLR = 0x402B8018
LCDIF_CTRL1_TOG = 0x402B801C
LCDIF_CUR_BUF = 0x402B8040
LCDIF_NEXT_BUF = 0x402B8050
LCDIF_IRQ = 42

USB1_USBCMD = 0x402E0140
SAI1_BASE = 0x40384000
SAI2_BASE = 0x40388000
SAI3_BASE = 0x4038C000
LPI2C1_BASE = 0x403F0000
LPSPI1_BASE = 0x40394000
LPSPI4_BASE = 0x403A0000


_RGB565_IDX = np.arange(65536, dtype=np.uint32)
_RGB565_R = ((_RGB565_IDX >> 11) & 0x1F).astype(np.uint8)
_RGB565_G = ((_RGB565_IDX >> 5) & 0x3F).astype(np.uint8)
_RGB565_B = (_RGB565_IDX & 0x1F).astype(np.uint8)
_RGB565_LUT = np.stack(
    (
        (_RGB565_R << 3) | (_RGB565_R >> 2),
        (_RGB565_G << 2) | (_RGB565_G >> 4),
        (_RGB565_B << 3) | (_RGB565_B >> 2),
    ),
    axis=-1,
)


def rgb565_to_rgb888(raw_bytes: bytes) -> np.ndarray:
    """Fast 64K-LUT vectorized little-endian RGB565 (800x480) -> uint8 RGB888 (480,800,3)."""
    pixels = np.frombuffer(raw_bytes, dtype="<u2", count=LCD_WIDTH * LCD_HEIGHT).reshape(
        (LCD_HEIGHT, LCD_WIDTH)
    )
    return _RGB565_LUT[pixels]


class Peripherals:
    """Stateful MMIO store with anti-hang rules, eLCDIF capture, and GT911 touch."""

    def __init__(
        self,
        model: str,
        dsp: DSPIPCBridge,
        esp32: Optional[ESP32Stub],
        enqueue_irq: Callable[[int], None],
        read_mem: Callable[[int, int], bytes],
        on_frame: Optional[Callable[[np.ndarray], None]] = None,
    ) -> None:
        self.model = model
        self.dsp = dsp
        self.esp32 = esp32
        self.enqueue_irq = enqueue_irq
        self.read_mem = read_mem
        self.on_frame = on_frame

        # Generic backing store for MMIO and PPB registers
        self.regs: dict[int, int] = {}

        # GPIO input overrides: port -> {pin: level}
        self.gpio_inputs: dict[int, dict[int, int]] = {1: {}, 2: {}, 3: {}}
        # GPIO output latches (DR)
        self.gpio_dr: dict[int, int] = {1: 0, 2: 0, 3: 0}

        # Analog inputs (12-bit 0..4095)
        self.adc_values: dict[int, int] = {1: 2048, 2: 2048}

        # Free-running timer counters
        self._gpt_cnt: dict[int, int] = {GPT1_BASE: 0, GPT2_BASE: 0}
        self._tmr_cnt: dict[int, int] = {b: 0 for b in TMR_BASES}

        # Display framebuffer state
        self.framebuffer = np.zeros((LCD_HEIGHT, LCD_WIDTH, 3), dtype=np.uint8)
        self.last_fb_addr = LCD_FB_BASE
        self.frame_count = 0
        self.vsync_count = 0
        self._last_capture_t: float = 0.0
        self.min_capture_interval: float = 1.0 / 30.0
        self._lcdif_active = False
        self._lcdif_captured_this_tick = False
        self.swap_only_mode: bool = False
        self._seen_fb_addrs: set[int] = set()

        # Goodix GT911 touch state
        self.touch_x = 0
        self.touch_y = 0
        self.touch_pressed = False
        self.touch_dirty = False
        self.gt911_read_count = 0

        # Sensible initial register defaults
        for pll in PLL_REGS:
            self.regs[pll] = 0x80000000
        self.regs[CCM_CDHIPR] = 0
        self.regs[DCDC_REG0] = 0x80000000  # STS_DC_OK = 1
        for st in LPUART_STAT_ADDRS:
            self.regs[st] = 0x00C00000
        self.regs[LCDIF_CTRL] = 0xC0000000  # SFTRST | CLKGATE out of reset
        self.regs[LCDIF_CTRL1] = 0
        self.regs[FLEXSPI_BASE + 0xE0] = 0x00000002  # STS0: SEQIDLE | ARBIDLE

    # --- External stimulus API ---

    def set_touch(self, x: int, y: int, pressed: bool) -> None:
        self.touch_x = max(0, min(LCD_WIDTH - 1, int(x)))
        self.touch_y = max(0, min(LCD_HEIGHT - 1, int(y)))
        self.touch_pressed = bool(pressed)
        self.touch_dirty = True

    def set_gpio_pin(self, port: int, pin: int, level: int) -> None:
        if port in self.gpio_inputs and 0 <= pin < 32:
            self.gpio_inputs[port][pin] = 1 if level else 0

    def set_adc(self, adc_num: int, value_12bit: int) -> None:
        if adc_num in (1, 2):
            self.adc_values[adc_num] = max(0, min(4095, int(value_12bit)))

    # --- Goodix GT911 register emulation (for LPI2C1 hook) ---

    def gt911_read(self, reg: int, length: int) -> bytes:
        self.gt911_read_count += 1
        if reg == 0x814E:
            if self.touch_pressed:
                status = 0x81  # buffer ready + 1 active touch point (keeps drag/hold alive!)
            elif self.touch_dirty:
                status = 0x80  # buffer ready + 0 points (release event)
            else:
                status = 0x00
            return bytes([status]) + b"\x00" * max(0, length - 1)
        if reg == 0x814F:
            pkt = bytearray(8)
            if self.touch_pressed:
                pkt[0] = 0  # track_id
                struct.pack_into("<HHH", pkt, 1, self.touch_x, self.touch_y, 20)
            return bytes(pkt[:length]) if length <= 8 else bytes(pkt) + b"\x00" * (length - 8)
        if reg == 0x8140:
            return b"911\x00"[:length].ljust(length, b"\x00")
        return bytes(length)

    def gt911_write(self, reg: int, data: bytes) -> None:
        if reg == 0x814E and data and data[0] == 0:
            self.touch_dirty = False

    # --- eLCDIF framebuffer capture ---

    def _capture_frame(self, fb_addr: int) -> None:
        self.last_fb_addr = fb_addr
        try:
            raw = self.read_mem(fb_addr, LCD_FB_BYTES)
            if len(raw) == LCD_FB_BYTES:
                self.framebuffer = rgb565_to_rgb888(raw)
                self.frame_count += 1
                self._last_capture_t = time.perf_counter()
                if self.on_frame is not None:
                    self.on_frame(self.framebuffer)
        except Exception:
            pass

    def _should_capture(self) -> bool:
        return (
            self.frame_count == 0
            or (time.perf_counter() - self._last_capture_t) >= self.min_capture_interval
        )

    def tick_frame(self) -> None:
        """Simulate one eLCDIF VSYNC frame completion (prevents IRQ storms & copy storms)."""
        self._lcdif_captured_this_tick = False
        if not self._lcdif_active:
            return
        self.vsync_count += 1
        # Throttle expensive 768 KB RGB565->RGB888 conversion to <= 30 FPS wall-clock
        # Once double-buffering (swap_only_mode) is active, capture only on LCDIF_NEXT_BUF swaps.
        if (
            (not self.swap_only_mode)
            and self._should_capture()
            and 0x80000000 <= self.last_fb_addr < 0x82000000 - LCD_FB_BYTES + 1
        ):
            self._capture_frame(self.last_fb_addr)
        ctrl1 = self.regs.get(LCDIF_CTRL1, 0) | 0x200  # CUR_FRAME_DONE_IRQ
        self.regs[LCDIF_CTRL1] = ctrl1
        if ctrl1 & (1 << 13):  # CUR_FRAME_DONE_IRQ_EN (bit 13)
            self.enqueue_irq(LCDIF_IRQ)

    def refresh_framebuffer_from_mem(self) -> np.ndarray:
        """Read current framebuffer address directly (fallback if NEXT_BUF not rewritten)."""
        if self.last_fb_addr:
            try:
                raw = self.read_mem(self.last_fb_addr, LCD_FB_BYTES)
                if len(raw) == LCD_FB_BYTES:
                    self.framebuffer = rgb565_to_rgb888(raw)
            except Exception:
                pass
        return self.framebuffer

    # --- MMIO read / write handlers (0x40000000..0x40400000) ---

    def _compute_gpio_dr(self, port: int, base: int) -> int:
        # Active-low buttons/footswitches are pulled HIGH (1 = released) on input pins
        gdir = self.regs.get(base + 0x04, 0) & 0xFFFFFFFF
        output_val = self.gpio_dr.get(port, 0)
        input_default = 0xFFFFFFFF & ~gdir
        val = (output_val & gdir) | (input_default & ~gdir)
        # Apply explicit input overrides
        for pin, lvl in self.gpio_inputs[port].items():
            if lvl:
                val |= 1 << pin
            else:
                val &= ~(1 << pin)
        # Dynamic DSP ready (GPIO1_IO16)
        if port == 1 and 16 not in self.gpio_inputs[1]:
            if self.dsp.get_ready_pin():
                val |= 1 << 16
            else:
                val &= ~(1 << 16)
        # Dynamic ESP32 data ready (GPIO1_IO18) on MP-380
        if port == 1 and self.esp32 is not None and 18 not in self.gpio_inputs[1]:
            if self.esp32.data_ready:
                val |= 1 << 18
            else:
                val &= ~(1 << 18)
        # GT911 INT (GPIO3_IO03) active-low when touch dirty
        if port == 3 and 3 not in self.gpio_inputs[3]:
            if self.touch_dirty:
                val &= ~(1 << 3)
            else:
                val |= 1 << 3
        return val & 0xFFFFFFFF

    def _handle_gpio_write(self, port: int, offset: int, value: int) -> None:
        if offset == 0x00:  # DR
            old = self.gpio_dr.get(port, 0)
            self.gpio_dr[port] = value & 0xFFFFFFFF
            changed = old ^ self.gpio_dr[port]
            if port == 3 and (changed & (1 << 27)):
                self.dsp.set_reset_pin((value >> 27) & 1)
            if port == 2 and self.esp32 is not None and (changed & (1 << 20)):
                self.esp32.set_cs_pin((value >> 20) & 1)
        elif offset == 0x84:  # DR_SET
            self._handle_gpio_write(port, 0x00, self.gpio_dr[port] | value)
        elif offset == 0x88:  # DR_CLEAR
            self._handle_gpio_write(port, 0x00, self.gpio_dr[port] & ~value)
        elif offset == 0x8C:  # DR_TOGGLE
            self._handle_gpio_write(port, 0x00, self.gpio_dr[port] ^ value)

    def read_mmio(self, addr: int, size: int) -> Optional[int]:
        addr32 = addr & ~3
        # PLLs always report locked (bit 31 = 1)
        if addr32 in PLL_REGS:
            return self.regs.get(addr32, 0) | 0x80000000
        if addr32 == CCM_CDHIPR:
            return 0
        if addr32 == DCDC_REG0:
            return self.regs.get(DCDC_REG0, 0) | 0x80000000  # STS_DC_OK (bit 31)
        if addr32 in LPUART_STAT_ADDRS:
            return 0x00C00000
        if addr32 == USB1_USBCMD:
            val = self.regs.get(addr32, 0) & ~0x02  # auto-clear RST bit 1
            self.regs[addr32] = val
            return val

        # GPT1 / GPT2 control (+0x00) SWR (bit 15) auto-cleared, CNT (+0x24) incrementing
        if addr32 in (GPT1_BASE, GPT2_BASE):
            return self.regs.get(addr32, 0) & ~0x8000
        if addr32 in (GPT1_BASE + 0x24, GPT2_BASE + 0x24):
            base = addr32 - 0x24
            self._gpt_cnt[base] = (self._gpt_cnt[base] + 100) & 0xFFFFFFFF
            return self._gpt_cnt[base]

        # TMR2..4 CNTR registers (every 0x20 channel stride, offset +0x0A)
        for tb in TMR_BASES:
            if tb <= addr < tb + 0x80 and (addr & 0x1E) == 0x0A:
                self._tmr_cnt[tb] = (self._tmr_cnt[tb] + 16) & 0xFFFF
                return self._tmr_cnt[tb]

        # ADC1 / ADC2 ready (HS +0x08 bit 0 = 1), value (R0 +0x10), GC (+0x44), GS (+0x48)
        if addr32 in (ADC1_BASE + 0x08, ADC2_BASE + 0x08):
            return 0x01
        if addr32 == ADC1_BASE + 0x10:
            return self.adc_values[1]
        if addr32 == ADC2_BASE + 0x10:
            return self.adc_values[2]
        if addr32 in (ADC1_BASE + 0x44, ADC2_BASE + 0x44):  # GC: CAL (bit 7) always cleared
            return self.regs.get(addr32, 0) & ~0x80
        if addr32 in (ADC1_BASE + 0x48, ADC2_BASE + 0x48):  # GS: CALF (bit 1) = 0, ADACT = 0
            return 0

        # GPIO DR / PSR
        base = addr32 & 0xFFFFF000
        if base in GPIO_ADDR_TO_PORT:
            port = GPIO_ADDR_TO_PORT[base]
            off = addr32 - base
            if off in (0x00, 0x08):  # DR or PSR
                return self._compute_gpio_dr(port, base)

        # FLEXIO1 / FLEXIO2: CTRL (+0x00) SWRST cleared, SHIFTSTAT (+0x10) all shifters ready
        if addr32 in (FLEXIO1_BASE, FLEXIO2_BASE):
            return self.regs.get(addr32, 0) & ~0x02
        if addr32 in (FLEXIO1_BASE + 0x10, FLEXIO2_BASE + 0x10):
            return 0x0000000F  # SSF[3:0] = ready

        # FLEXSPI registers: MCR0 SWRESET auto-cleared, status always idle / TX+RX ready
        if FLEXSPI_BASE <= addr32 < FLEXSPI_BASE + 0x200:
            off = addr32 - FLEXSPI_BASE
            if off == 0x00:  # MCR0
                return self.regs.get(addr32, 0) & ~0x01
            if off == 0xE0:  # STS0
                return 0x00000003
            if off == 0x14:  # INTR
                return 0x00000061  # IPFWE | IPRXWA | IPCMDDONE
            if off == 0xF0:  # IPRXFSTS (FILL[7:0] in 64-bit / 8-byte units)
                return 0x000000FF
            if off == 0xF4:  # IPTXFSTS (FILL[7:0] = 0 -> TX FIFO empty/ready)
                return 0x00000000

        # SAI1..3 TCSR (+0x00) / RCSR (+0x80): software reset bits auto-cleared
        if SAI1_BASE <= addr32 < SAI3_BASE + 0x4000:
            off = addr32 & 0xFFF
            if off in (0x00, 0x80):
                return self.regs.get(addr32, 0) & ~0x03000000  # clear FR (25) & SR (24)

        # LPI2C1..4 master control/status: RST cleared, idle / TX ready
        if LPI2C1_BASE <= addr32 < LPI2C1_BASE + 0x10000:
            off = addr32 & 0xFFF
            if off == 0x10:  # MCR
                return self.regs.get(addr32, 0) & ~0x02  # clear RST (bit 1)
            if off == 0x14:  # MSR
                return 0x00000001  # TDF

        # LPSPI1..4 control/status: RST cleared, idle / TX ready
        if LPSPI1_BASE <= addr32 < LPSPI4_BASE + 0x4000:
            off = addr32 & 0xFFF
            if off == 0x10:  # CR
                return self.regs.get(addr32, 0) & ~0x02  # clear RST (bit 1)
            if off == 0x14:  # SR
                return 0x00000001  # TDF

        # LCDIF registers
        if addr32 == LCDIF_CTRL:
            return self.regs.get(LCDIF_CTRL, 0)
        if addr32 == LCDIF_CTRL1:
            return self.regs.get(LCDIF_CTRL1, 0)

        return self.regs.get(addr32, 0)

    def write_mmio(self, addr: int, size: int, value: int) -> None:
        addr32 = addr & ~3
        # CCM_ANALOG SET/CLR/TOG helper (+0x04/+0x08/+0x0C on PLLs)
        if CCM_ANALOG_BASE <= addr32 < CCM_ANALOG_BASE + 0x200:
            off = addr32 - CCM_ANALOG_BASE
            base_reg = CCM_ANALOG_BASE + (off & ~0xF)
            op = off & 0xF
            if base_reg in PLL_REGS:
                cur = self.regs.get(base_reg, 0x80000000)
                if op == 0x00:
                    cur = value
                elif op == 0x04:
                    cur |= value
                elif op == 0x08:
                    cur &= ~value
                elif op == 0x0C:
                    cur ^= value
                self.regs[base_reg] = cur | 0x80000000
                return

        if addr32 == USB1_USBCMD:
            # Auto-clear soft-reset bit 1 immediately
            self.regs[addr32] = value & ~0x02
            return

        # DCDC->REG0: preserve STS_DC_OK (bit 31)
        if addr32 == DCDC_REG0:
            self.regs[DCDC_REG0] = (value & 0xFFFFFFFF) | 0x80000000
            return

        # GPT1 / GPT2 CR (+0x00): auto-clear SWR (bit 15)
        if addr32 in (GPT1_BASE, GPT2_BASE):
            self.regs[addr32] = value & ~0x8000
            return

        # LPUART1..8 GLOBAL (+0x08): auto-clear RST (bit 1)
        if (addr32 - 0x08) in LPUART_BASES:
            self.regs[addr32] = value & ~0x02
            return

        # FLEXIO1 / FLEXIO2 CTRL (+0x00): auto-clear SWRST (bit 1)
        if addr32 in (FLEXIO1_BASE, FLEXIO2_BASE):
            self.regs[addr32] = value & ~0x02
            return

        # FLEXSPI->MCR0: auto-clear SWRESET (bit 0)
        if addr32 == FLEXSPI_BASE:
            self.regs[FLEXSPI_BASE] = value & ~0x01
            return

        # ADC1/2->GC: auto-clear CAL (bit 7)
        if addr32 in (ADC1_BASE + 0x44, ADC2_BASE + 0x44):
            self.regs[addr32] = value & ~0x80
            return

        # SAI1..3 TCSR (+0x00) / RCSR (+0x80): auto-clear SR (bit 24) & FR (bit 25)
        if SAI1_BASE <= addr32 < SAI3_BASE + 0x4000:
            off = addr32 & 0xFFF
            if off in (0x00, 0x80):
                self.regs[addr32] = value & ~0x03000000
                return

        # LPI2C1..4 MCR (+0x10): auto-clear RST (bit 1)
        if LPI2C1_BASE <= addr32 < LPI2C1_BASE + 0x10000 and (addr32 & 0xFFF) == 0x10:
            self.regs[addr32] = value & ~0x02
            return

        # LPSPI1..4 CR (+0x10): auto-clear RST (bit 1)
        if LPSPI1_BASE <= addr32 < LPSPI4_BASE + 0x4000 and (addr32 & 0xFFF) == 0x10:
            self.regs[addr32] = value & ~0x02
            return

        # GPIO writes
        base = addr32 & 0xFFFFF000
        if base in GPIO_ADDR_TO_PORT:
            port = GPIO_ADDR_TO_PORT[base]
            off = addr32 - base
            if off in (0x00, 0x84, 0x88, 0x8C):
                self._handle_gpio_write(port, off, value)
                return

        # eLCDIF CTRL SET/CLR/TOG: asserting SFTRST (bit 31) also sets CLKGATE (bit 30)
        if addr32 in (LCDIF_CTRL, LCDIF_CTRL_SET, LCDIF_CTRL_CLR, LCDIF_CTRL_TOG):
            cur = self.regs.get(LCDIF_CTRL, 0)
            if addr32 == LCDIF_CTRL:
                new_val = value & 0xFFFFFFFF
            elif addr32 == LCDIF_CTRL_SET:
                new_val = (cur | value) & 0xFFFFFFFF
            elif addr32 == LCDIF_CTRL_CLR:
                new_val = (cur & ~value) & 0xFFFFFFFF
            else:
                new_val = (cur ^ value) & 0xFFFFFFFF
            # On i.MXRT1052 eLCDIF, setting SFTRST asserts CLKGATE=1
            if (new_val & 0x80000000) and not (cur & 0x80000000):
                new_val |= 0x40000000
            self.regs[LCDIF_CTRL] = new_val
            return

        # eLCDIF CTRL1 SET/CLR/TOG and NEXT_BUF capture
        if addr32 == LCDIF_CTRL1:
            self.regs[LCDIF_CTRL1] = value & 0xFFFFFFFF
            return
        if addr32 == LCDIF_CTRL1_SET:
            self.regs[LCDIF_CTRL1] = (self.regs.get(LCDIF_CTRL1, 0) | value) & 0xFFFFFFFF
            return
        if addr32 == LCDIF_CTRL1_CLR:
            self.regs[LCDIF_CTRL1] = (self.regs.get(LCDIF_CTRL1, 0) & ~value) & 0xFFFFFFFF
            return
        if addr32 == LCDIF_CTRL1_TOG:
            self.regs[LCDIF_CTRL1] = (self.regs.get(LCDIF_CTRL1, 0) ^ value) & 0xFFFFFFFF
            return
        if addr32 == LCDIF_NEXT_BUF:
            fb_addr = value & 0xFFFFFFFF
            self.regs[LCDIF_NEXT_BUF] = fb_addr
            self.regs[LCDIF_CUR_BUF] = fb_addr
            self._lcdif_active = True
            self.last_fb_addr = fb_addr
            if 0x80000000 <= fb_addr < 0x82000000 - LCD_FB_BYTES + 1:
                self._seen_fb_addrs.add(fb_addr)
                if len(self._seen_fb_addrs) >= 2:
                    self.swap_only_mode = True
                # Always capture completed double-buffered swap immediately (no tearing, no skipped swaps!)
                self._capture_frame(fb_addr)
                self._lcdif_captured_this_tick = True
            return

        self.regs[addr32] = value & 0xFFFFFFFF
