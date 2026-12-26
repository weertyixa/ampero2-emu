"""Verified MIMXRT1052 front-panel hardware mapping for MP-350 & MP-380.

Pins, shift-register bus lines, ADC channels, timer IRQs, display, and touch
addresses are taken directly from static disassembly of:
  - firmware/mp350_v1.4.0/mcu_split/part1_itcm_00000000.bin
  - firmware/mp380_v1.7.0/mcu_split/part1_itcm_00000000.bin

See docs/FRONT_PANEL_IO.md for full disassembly evidence and verification tags.
Human silkscreen labels assigned to individual `btn_idx` / shift-register bits
are explicitly flagged with `label_provisional=True`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


# ---------------------------------------------------------------------------
# MIMXRT1052 Peripheral Bases (verified on both MP-350 and MP-380)
# ---------------------------------------------------------------------------
GPIO_BASES: Dict[int, int] = {
    1: 0x401B8000,
    2: 0x401BC000,
    3: 0x401C0000,
}

LCDIF_BASE = 0x402B8000
LCDIF_IRQ = 42
LCD_WIDTH = 800
LCD_HEIGHT = 480
LCD_STRIDE = LCD_WIDTH * 2
LCD_FB_SIZE = LCD_WIDTH * LCD_HEIGHT * 2  # 0x000BB800 (768,000 bytes)
LCD_FB_BASE = 0x808001C0
LCD_PIXEL_FORMAT = "RGB565"

LPI2C1_BASE = 0x403F0000
GT911_I2C_ADDR = 0x14
GT911_RST_PIN = (1, 3)   # GPIO1_IO03
GT911_INT_PIN = (3, 3)   # GPIO3_IO03

DSP_RESET_PIN = (3, 27)  # GPIO3_IO27
DSP_READY_PIN = (1, 16)  # GPIO1_IO16
PWR_DETECT_PIN = (1, 21) # GPIO1_IO21 (GPIO1_Combined_16_31 IRQ 81)

# 2-bit Gray-code quadrature sequence for rotary encoders: (B << 1) | A
GRAY_SEQ = (0b00, 0b01, 0b11, 0b10)


@dataclass(frozen=True)
class PinRef:
    port: int
    pin: int
    active_low: bool = True
    verified: bool = True
    note: str = ""

    @property
    def base_addr(self) -> int:
        return GPIO_BASES[self.port]

    @property
    def name(self) -> str:
        return f"GPIO{self.port}_IO{self.pin:02d}"


@dataclass(frozen=True)
class ShiftRegBit:
    raw_bit: int
    buffer_addr: int
    active_low: bool = True
    verified: bool = True
    note: str = ""

    @property
    def byte_idx(self) -> int:
        return self.raw_bit >> 3

    @property
    def bit_idx(self) -> int:
        return self.raw_bit & 7


@dataclass(frozen=True)
class EncoderSpec:
    index: int
    label: str
    pin_a: PinRef
    pin_b: PinRef
    verified_hw: bool = True
    label_provisional: bool = True
    note: str = ""


@dataclass(frozen=True)
class ButtonSpec:
    index: int
    label: str
    source: str  # "gpio" | "shift_reg"
    pin: Optional[PinRef] = None
    sr_bit: Optional[ShiftRegBit] = None
    role: str = ""
    footswitch_num: Optional[int] = None  # 1..4 (MP-350) or 1..8 (MP-380)
    verified_hw: bool = True
    label_provisional: bool = True
    ui_event_id: Optional[int] = None  # Verified UI_PostEvent(type=2, id=ui_event_id, state) ID


@dataclass(frozen=True)
class AdcSpec:
    adc_num: int  # 1 or 2
    base_addr: int
    irq: int
    channel: int
    label: str
    verified_hw: bool = True
    label_provisional: bool = True


@dataclass(frozen=True)
class ShiftRegBusSpec:
    clk: PinRef
    mosi: PinRef
    miso: PinRef
    load_n: PinRef
    latch: PinRef
    led_buf_addr: int
    led_bytes: int
    sw_buf_addr: int
    sw_bytes: int
    dirty_flag_addr: int
    refresh_func: int
    read_bit_func: int
    write_bit_func: int


@dataclass(frozen=True)
class ModelPanelMap:
    model_id: str          # "mp350" or "mp380"
    display_name: str      # "Ampero II" or "Ampero II Stage"
    model_code: str        # "MP-350" or "MP-380"
    firmware_version: str  # "V1.4.0" or "V1.7.0"
    scene_count: int
    footswitch_count: int
    has_builtin_exp: bool
    has_wireless: bool
    shift_reg: ShiftRegBusSpec
    encoders: Tuple[EncoderSpec, ...]
    buttons: Tuple[ButtonSpec, ...]
    adcs: Tuple[AdcSpec, ...]
    tmr_handlers: Dict[int, int]
    systick_handler: int
    lcdif_handler: int
    frame_pending_addr: int
    adc_table_addr: int
    extra_pins: Dict[str, PinRef] = field(default_factory=dict)

    def get_footswitch(self, fs_num: int) -> Optional[ButtonSpec]:
        for btn in self.buttons:
            if btn.footswitch_num == fs_num:
                return btn
        return None


# Shared verified bit-banged shift-register GPIO pins (74HC595 + 74HC165)
_SR_CLK = PinRef(1, 0, active_low=False, note="Shared 74HC595/165 clock")
_SR_MOSI = PinRef(1, 1, active_low=False, note="74HC595 SER data out (MSB first)")
_SR_MISO = PinRef(1, 2, active_low=False, note="74HC165 QH data in (MSB first)")
_SR_LOAD_N = PinRef(1, 17, active_low=True, note="74HC165 SH/LD latch")
_SR_LATCH = PinRef(1, 27, active_low=False, note="74HC595 RCLK latch")

_SHARED_ADCS: Tuple[AdcSpec, ...] = (
    AdcSpec(
        adc_num=1,
        base_addr=0x400C4000,
        irq=67,
        channel=11,
        label="EXP1",
        verified_hw=True,
        label_provisional=True,
    ),
    AdcSpec(
        adc_num=2,
        base_addr=0x400C8000,
        irq=68,
        channel=1,
        label="EXP2_OR_MASTER",
        verified_hw=True,
        label_provisional=True,
    ),
)

MP350_PANEL = ModelPanelMap(
    model_id="mp350",
    display_name="Ampero II",
    model_code="MP-350",
    firmware_version="V1.4.0",
    scene_count=4,
    footswitch_count=4,
    has_builtin_exp=True,
    has_wireless=False,
    shift_reg=ShiftRegBusSpec(
        clk=_SR_CLK,
        mosi=_SR_MOSI,
        miso=_SR_MISO,
        load_n=_SR_LOAD_N,
        latch=_SR_LATCH,
        led_buf_addr=0x200042B5,
        led_bytes=2,
        sw_buf_addr=0x200042B7,
        sw_bytes=2,
        dirty_flag_addr=0x200042B4,
        refresh_func=0x00023D34,
        read_bit_func=0x00023D1C,
        write_bit_func=0x00023D60,
    ),
    encoders=(
        EncoderSpec(1, "KNOB_1", PinRef(1, 15), PinRef(2, 31), label_provisional=False, note="Verified UI_PostEvent enc=1 (K1)"),
        EncoderSpec(2, "KNOB_2", PinRef(2, 30), PinRef(1, 9), label_provisional=False, note="Verified UI_PostEvent enc=2 (K2)"),
        EncoderSpec(3, "KNOB_3", PinRef(1, 10), PinRef(1, 11), label_provisional=False, note="Verified UI_PostEvent enc=3 (K3)"),
        EncoderSpec(4, "MAIN_ENC", PinRef(1, 9), PinRef(1, 10), label_provisional=False, note="Verified UI_PostEvent enc=4 (MENU/VALUE)"),
    ),
    buttons=(
        ButtonSpec(0, "FS1", "shift_reg", sr_bit=ShiftRegBit(9, 0x200042B7), role="A", footswitch_num=1, label_provisional=False, ui_event_id=0),
        ButtonSpec(1, "FS2", "shift_reg", sr_bit=ShiftRegBit(10, 0x200042B7), role="B", footswitch_num=2, label_provisional=False, ui_event_id=1),
        ButtonSpec(2, "FS3", "shift_reg", sr_bit=ShiftRegBit(11, 0x200042B7), role="C", footswitch_num=3, label_provisional=False, ui_event_id=2),
        ButtonSpec(3, "FS4", "shift_reg", sr_bit=ShiftRegBit(12, 0x200042B7), role="D", footswitch_num=4, label_provisional=False, ui_event_id=3),
        ButtonSpec(4, "ENC_PUSH", "shift_reg", sr_bit=ShiftRegBit(8, 0x200042B7), role="Main push", label_provisional=False, ui_event_id=13),
        ButtonSpec(5, "BTN_LOCK", "gpio", pin=PinRef(1, 23), role="Lock", label_provisional=False, ui_event_id=12),
        ButtonSpec(6, "BTN_EXP_TOE", "gpio", pin=PinRef(2, 26), role="EXP 1/2", label_provisional=False, ui_event_id=10),
        ButtonSpec(7, "BTN_SAVE", "gpio", pin=PinRef(1, 28), role="Save"),
        ButtonSpec(8, "BTN_MENU", "gpio", pin=PinRef(1, 24), role="Menu"),
    ),
    adcs=_SHARED_ADCS,
    tmr_handlers={2: 0x0002AD14, 3: 0x0002AD44, 4: 0x0002AD6C},
    systick_handler=0x0002A865,
    lcdif_handler=0x00004324,
    frame_pending_addr=0x20004068,
    adc_table_addr=0x20026960,
    extra_pins={
        "GT911_RST": PinRef(1, 3, active_low=True),
        "GT911_INT": PinRef(3, 3, active_low=True),
        "DSP_RESET": PinRef(3, 27, active_low=True),
        "DSP_READY": PinRef(1, 16, active_low=False),
        "PWR_DETECT": PinRef(1, 21, active_low=True),
        "AUX_DATA": PinRef(3, 2, active_low=False, note="0x4465C secondary 2-wire"),
        "AUX_CLK": PinRef(3, 17, active_low=False, note="0x4465C secondary 2-wire"),
    },
)

MP380_PANEL = ModelPanelMap(
    model_id="mp380",
    display_name="Ampero II Stage",
    model_code="MP-380",
    firmware_version="V1.7.0",
    scene_count=5,
    footswitch_count=8,
    has_builtin_exp=False,
    has_wireless=True,
    shift_reg=ShiftRegBusSpec(
        clk=_SR_CLK,
        mosi=_SR_MOSI,
        miso=_SR_MISO,
        load_n=_SR_LOAD_N,
        latch=_SR_LATCH,
        led_buf_addr=0x200042D3,
        led_bytes=3,
        sw_buf_addr=0x200042D1,
        sw_bytes=2,
        dirty_flag_addr=0x200042D0,
        refresh_func=0x0002A9F0,
        read_bit_func=0x0002A9D8,
        write_bit_func=0x0002AA1C,
    ),
    encoders=(
        EncoderSpec(1, "KNOB_1", PinRef(1, 15), PinRef(2, 31), label_provisional=False, note="Verified UI_PostEvent enc=1 (K1)"),
        EncoderSpec(2, "KNOB_2", PinRef(2, 30), PinRef(1, 9), label_provisional=False, note="Verified UI_PostEvent enc=2 (K2)"),
        EncoderSpec(3, "KNOB_3", PinRef(1, 10), PinRef(1, 11), label_provisional=False, note="Verified UI_PostEvent enc=3 (K3)"),
        EncoderSpec(4, "MAIN_ENC", PinRef(2, 26), PinRef(2, 27), label_provisional=False, note="Verified UI_PostEvent enc=4 (MENU/VALUE)"),
    ),
    buttons=(
        ButtonSpec(4, "FS1", "shift_reg", sr_bit=ShiftRegBit(8, 0x200042D1), role="A", footswitch_num=1, label_provisional=False, ui_event_id=0),
        ButtonSpec(5, "FS2", "shift_reg", sr_bit=ShiftRegBit(9, 0x200042D1), role="B", footswitch_num=2, label_provisional=False, ui_event_id=1),
        ButtonSpec(6, "FS3", "shift_reg", sr_bit=ShiftRegBit(10, 0x200042D1), role="C", footswitch_num=3, label_provisional=False, ui_event_id=2),
        ButtonSpec(7, "FS4", "shift_reg", sr_bit=ShiftRegBit(11, 0x200042D1), role="D", footswitch_num=4, label_provisional=False, ui_event_id=3),
        ButtonSpec(8, "FS5", "shift_reg", sr_bit=ShiftRegBit(12, 0x200042D1), role="E", footswitch_num=5, label_provisional=False, ui_event_id=4),
        ButtonSpec(1, "FS6", "gpio", pin=PinRef(2, 24), role="BANK-", footswitch_num=6, label_provisional=False, ui_event_id=5),
        ButtonSpec(2, "FS7", "gpio", pin=PinRef(1, 20), role="BANK+", footswitch_num=7, label_provisional=False, ui_event_id=6),
        ButtonSpec(0, "FS8", "gpio", pin=PinRef(1, 23), role="HOLD:BYP", footswitch_num=8, label_provisional=False, ui_event_id=7),
        ButtonSpec(10, "BTN_LOCK", "shift_reg", sr_bit=ShiftRegBit(14, 0x200042D1), role="Lock", label_provisional=False, ui_event_id=12),
        ButtonSpec(3, "ENC_PUSH", "gpio", pin=PinRef(2, 25), role="Main push", label_provisional=False, ui_event_id=13),
        ButtonSpec(13, "BTN_EXP_TOE", "gpio", pin=PinRef(1, 28), role="EXP 1/2", label_provisional=False, ui_event_id=10),
        ButtonSpec(9, "BTN_SAVE", "shift_reg", sr_bit=ShiftRegBit(13, 0x200042D1), role="Save"),
        ButtonSpec(11, "BTN_MENU", "gpio", pin=PinRef(1, 22), role="Menu"),
        ButtonSpec(12, "BTN_HOME", "gpio", pin=PinRef(1, 26), role="Home"),
    ),
    adcs=_SHARED_ADCS,
    tmr_handlers={2: 0x00031A40, 3: 0x00031A70, 4: 0x00031A98},
    systick_handler=0x00031591,
    lcdif_handler=0x00005E14,
    frame_pending_addr=0x20004068,
    adc_table_addr=0x2002741C,
    extra_pins={
        "GT911_RST": PinRef(1, 3, active_low=True),
        "GT911_INT": PinRef(3, 3, active_low=True),
        "DSP_RESET": PinRef(3, 27, active_low=True),
        "DSP_READY": PinRef(1, 16, active_low=False),
        "PWR_DETECT": PinRef(1, 21, active_low=True),
        "ESP32_CS": PinRef(2, 20, active_low=True, note="LPSPI4 ESP32-PICO link"),
    },
)

PANEL_MAPS: Dict[str, ModelPanelMap] = {
    "mp350": MP350_PANEL,
    "mp380": MP380_PANEL,
}


def get_panel_map(model: str) -> ModelPanelMap:
    key = model.strip().lower().replace("-", "")
    if key not in PANEL_MAPS:
        raise ValueError(f"Unknown model {model!r}; expected 'mp350' or 'mp380'")
    return PANEL_MAPS[key]


class PanelStateBridge:
    """Translates UI interactions into MIMXRT1052 GPIO/ADC/quadrature calls."""

    def __init__(self, panel: ModelPanelMap):
        self.panel = panel
        self._enc_phase: Dict[int, int] = {e.index: 0 for e in panel.encoders}
        self._sr_sw_bits: int = (1 << (panel.shift_reg.sw_bytes * 8)) - 1  # active-low idle high

    def set_model(self, panel: ModelPanelMap) -> None:
        self.panel = panel
        self._enc_phase = {e.index: 0 for e in panel.encoders}
        self._sr_sw_bits = (1 << (panel.shift_reg.sw_bytes * 8)) - 1

    def set_button(self, mcu_backend, label_or_idx, pressed: bool, long_press: bool = False) -> None:
        btn = self._find_button(label_or_idx)
        if btn is None:
            return
        # Prefer verified instant UI_PostEvent injection when supported (zero debounce lag!)
        if (
            mcu_backend is not None
            and btn.ui_event_id is not None
            and hasattr(mcu_backend, "post_ui_event")
        ):
            ev_state = 1 if pressed else (4 if long_press else 3)
            mcu_backend.post_ui_event(2, btn.ui_event_id, ev_state, 0)
        if btn.source == "gpio" and btn.pin is not None:
            level = 0 if (pressed == btn.pin.active_low) else 1
            if mcu_backend is not None and hasattr(mcu_backend, "set_gpio_pin"):
                mcu_backend.set_gpio_pin(btn.pin.port, btn.pin.pin, level)
        elif btn.source == "shift_reg" and btn.sr_bit is not None:
            bit_mask = 1 << btn.sr_bit.raw_bit
            active_zero = btn.sr_bit.active_low
            if (pressed and active_zero) or (not pressed and not active_zero):
                self._sr_sw_bits &= ~bit_mask
            else:
                self._sr_sw_bits |= bit_mask
            if mcu_backend is not None and hasattr(mcu_backend, "set_shift_reg_switches"):
                mcu_backend.set_shift_reg_switches(self._sr_sw_bits)

    def step_encoder(self, mcu_backend, enc_idx: int, delta: int) -> None:
        if delta == 0:
            return
        if mcu_backend is not None and hasattr(mcu_backend, "post_ui_event"):
            # Verified firmware direction: 1 = CW/UP (+), 0 = CCW/DOWN (-)
            direction = 1 if delta > 0 else 0
            speed = max(1, min(10, abs(int(delta))))
            mcu_backend.post_ui_event(3, int(enc_idx), direction, speed)
            return
        enc = next((e for e in self.panel.encoders if e.index == enc_idx), None)
        if enc is None:
            return
        step_dir = 1 if delta > 0 else -1
        for _ in range(abs(delta)):
            phase = (self._enc_phase.get(enc_idx, 0) + step_dir) & 3
            self._enc_phase[enc_idx] = phase
            code = GRAY_SEQ[phase]
            a_lvl = code & 1
            b_lvl = (code >> 1) & 1
            if mcu_backend is not None and hasattr(mcu_backend, "set_gpio_pin"):
                mcu_backend.set_gpio_pin(enc.pin_a.port, enc.pin_a.pin, a_lvl)
                mcu_backend.set_gpio_pin(enc.pin_b.port, enc.pin_b.pin, b_lvl)

    def set_adc_normalized(self, mcu_backend, adc_num: int, norm_0_to_1: float) -> int:
        clamped = max(0.0, min(1.0, float(norm_0_to_1)))
        val_12 = int(round(clamped * 4095.0))
        if mcu_backend is not None and hasattr(mcu_backend, "set_adc"):
            mcu_backend.set_adc(adc_num, val_12)
        return val_12

    def _find_button(self, label_or_idx) -> Optional[ButtonSpec]:
        if isinstance(label_or_idx, int):
            return next((b for b in self.panel.buttons if b.index == label_or_idx), None)
        key = str(label_or_idx).upper()
        return next((b for b in self.panel.buttons if b.label.upper() == key), None)
