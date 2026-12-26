# Hotone Ampero II (MP-350) & Ampero II Stage (MP-380) — Front-Panel I/O Map

Static disassembly of `part1_itcm_00000000.bin` for both models:
- **MP-350 (Ampero II) V1.4.0**: `firmware/mp350_v1.4.0/mcu_split/part1_itcm_00000000.bin` (284,480 B)
- **MP-380 (Ampero II Stage) V1.7.0**: `firmware/mp380_v1.7.0/mcu_split/part1_itcm_00000000.bin` (312,172 B)

> **Verification Legend**
> - **VERIFIED**: Pin, port, register, bit index, IRQ, or buffer address read directly from ARM Thumb-2 disassembly of `sec_00.bin`.
> - **PROVISIONAL**: Physical front-panel control *label* (e.g., which specific footswitch cap `FS1..FS8` maps to a given `btn_idx` or shift-register bit) assigned virtually in `emu/ui/panel_map.py` because the firmware `tbb` tables index buttons numerically without embedded silkscreen strings.

---

## 1. Shared Verified Hardware Buses & Display / Touch

Identical on both **MP-350** and **MP-380**:

| Subsystem | Peripheral / Pin | Address / Value | Status | Evidence |
|---|---|---|---|---|
| Display (`eLCDIF`) | `LCDIF` RGB565 `800×480` | `0x402B8000`, IRQ `42`, FB `0x808001C0`, stride `1600` B, size `0xBB800` | **VERIFIED** | `elcdif_rgb_mode_config_t` |
| Backlight PWM | `FLEXPWM4` | `0x403E8000` | **VERIFIED** | `FLEXPWM4_BacklightInit` |
| Touch Controller | Goodix `GT911` on `LPI2C1` (200 kHz) | `0x403F0000`, 7-bit addr `0x14`, IRQ `28` | **VERIFIED** | `GT911_Init` / `GT911_Poll` |
| Touch `RST` | `GPIO1_IO03` | `0x401B8000` bit `3` | **VERIFIED** | `GT911_Reset` |
| Touch `INT` | `GPIO3_IO03` | `0x401C0000` bit `3` | **VERIFIED** | `GT911_Init` |
| `DSP_RESET` | `GPIO3_IO27` | `0x401C0000` bit `27` | **VERIFIED** | MP-350 `0x0330C`/`0x0331C` |
| `DSP_READY/BUSY` | `GPIO1_IO16` | `0x401B8000` bit `16` | **VERIFIED** | MP-350 `0x09E0C`/`0x09E1C` |
| SHARC+ IPC SPI | `LPSPI1` @ 33 MHz (CPOL=0, CPHA=1) | `0x40394000`, IRQ `32`, eDMA IRQ `2` (TX `0x20200200`, RX `0x20200000`) | **VERIFIED** | `audio.c` (NOT front-panel scan!) |
| Power / Detect IRQ | `GPIO1_IO21` (falling edge) | `0x401B8000` bit `21`, IRQ `81` (`GPIO1_Combined_16_31`) | **VERIFIED** | MP-350 `0x0D66C`, MP-380 `0x127BC` |

---

## 2. Front-Panel Shift-Register Bus (74HC595 LEDs + 74HC165 Switches)

> **Key Discovery**: Neither MP-350 nor MP-380 scans front-panel switches/LEDs over `LPSPI1` (which is dedicated to the SHARC+ DSP IPC link). Instead, **both models bit-bang daisy-chained 74HC595 (LED output) and 74HC165 (switch input) shift registers on `GPIO1` (`0x401B8000`)**.

| Signal | Pin | Direction | Role | MP-350 Func | MP-380 Func | Status |
|---|---|---|---|---|---|---|
| `SR_CLK` | `GPIO1_IO00` | OUT | Shared shift clock (`SHCP`/`CP`) | `0x19BB8` / `0x19C20` | `0x1FE18` / `0x1FE80` | **VERIFIED** |
| `SR_MOSI` | `GPIO1_IO01` | OUT | 74HC595 serial data (`DS`/`SER`), MSB-first | `0x19C20` | `0x1FE80` | **VERIFIED** |
| `SR_MISO` | `GPIO1_IO02` | IN | 74HC165 serial data (`Q7`/`QH`), MSB-first | `0x19BB8` | `0x1FE18` | **VERIFIED** |
| `SR_LOAD_N` | `GPIO1_IO17` | OUT | 74HC165 parallel load (`SH/LD`, pulse LOW→HIGH) | `0x19BB8` | `0x1FE18` | **VERIFIED** |
| `SR_LATCH` | `GPIO1_IO27` | OUT | 74HC595 latch (`STCP`/`RCLK`, pulse HIGH→LOW) | `0x19C20` | `0x1FE80` | **VERIFIED** |

### Shift-Register DTCM Buffers

| Model | Refresh Func | Dirty Flag | LED Output Buffer (74HC595) | Switch Input Buffer (74HC165) | Bit Accessors |
|---|---|---|---|---|---|
| **MP-350** | `0x23D34` | `0x200042B4` | `0x200042B5` (2 B = **16 bits**) | `0x200042B7` (2 B = **16 bits**) | IN `0x23D1C(bit)`, OUT `0x23D60(bit, val)` |
| **MP-380** | `0x2A9F0` | `0x200042D0` | `0x200042D3` (3 B = **24 bits**) | `0x200042D1` (2 B = **16 bits**) | IN `0x2A9D8(bit)`, OUT `0x2AA1C(bit, val)` |

- Note on bit numbering in `0x23D1C` / `0x2A9D8`: `byte = buf[bit >> 3]`, `val = (byte >> (bit & 7)) & 1`.
- Note on MP-350 bit-banged secondary 2-wire bus (`0x4465C..0x4475A`): Uses `GPIO3_IO02` (data) and `GPIO3_IO17` (clock) with ~1000-loop delay (`0x44610`); likely auxiliary codec/EEPROM/LED expander bus (NOT the primary footswitch shift register).
- Note on MP-380 ESP32 link: `LPSPI4` (`0x403A0000`) + `GPIO2_IO20` (`0x0E580`) — wireless companion, NOT front panel.

---

## 3. Rotary Encoders (Direct Quadrature GPIO Pairs)

Both models read 2-bit Gray-code quadrature state `(pin_B << 1) | pin_A` directly from GPIO IDR registers.

### MP-350 (`0x1390C(enc_idx)`) — **VERIFIED pins**

| `enc_idx` | Pin A (LSB) | Pin B (MSB) | Init Func | Provisional UI Label |
|---:|---|---|---|---|
| `0` | `GPIO3_IO16` (`0x401C0000` b16) | `GPIO1_IO14` (`0x401B8000` b14) | `0x0A738` | `MAIN_ENC` (Menu/Value push-encoder) |
| `4` | `GPIO1_IO09` (`0x401B8000` b9) | `GPIO1_IO10` (`0x401B8000` b10) | `0x0A738` | `QUICK_KNOB` (Quick-access / parameter) |

*(Note: MP-350 physically has 3 quick-access knobs + 1 main encoder + master volume pot; knobs 1–3 on the hardware front panel may share ADC/mux or alternate scan slots not present in `0x1390C`, so virtual panel bindings in `panel_map.py` clearly mark those mappings `label_provisional=True`.)*

### MP-380 (`0x18A68(enc_idx)`) — **VERIFIED pins (ALL 5 encoders!)**

| `enc_idx` | Pin A (LSB) | Pin B (MSB) | Provisional UI Label |
|---:|---|---|---|
| `0` | `GPIO3_IO16` (`0x401C0000` b16) | `GPIO1_IO14` (`0x401B8000` b14) | `MAIN_ENC` (Menu/Value push-encoder) |
| `1` | `GPIO1_IO15` (`0x401B8000` b15) | `GPIO2_IO31` (`0x401BC000` b31) | `KNOB_1` (Quick-access 1) |
| `2` | `GPIO2_IO30` (`0x401BC000` b30) | `GPIO1_IO09` (`0x401B8000` b9) | `KNOB_2` (Quick-access 2) |
| `3` | `GPIO1_IO10` (`0x401B8000` b10) | `GPIO1_IO11` (`0x401B8000` b11) | `KNOB_3` (Quick-access 3) |
| `4` | `GPIO2_IO26` (`0x401BC000` b26) | `GPIO2_IO27` (`0x401BC000` b27) | `ENC_AUX` (Auxiliary / Menu encoder) |

---

## 4. Buttons & Footswitches (`tbb` Switch-Read Tables)

### MP-350 (`0x164F0(btn_idx)`, 9 inputs: `0..8`) — **VERIFIED sources**

| `btn_idx` | Hardware Source | Verified Pin / SR Bit | Address | Provisional Panel Label |
|---:|---|---|---|---|
| `0` | 74HC165 Shift Reg | `sr_bit = 9` (byte 1, bit 1) | `0x200042B8` b1 | `FS1` (Footswitch 1) |
| `1` | 74HC165 Shift Reg | `sr_bit = 10` (byte 1, bit 2) | `0x200042B8` b2 | `FS2` (Footswitch 2) |
| `2` | 74HC165 Shift Reg | `sr_bit = 11` (byte 1, bit 3) | `0x200042B8` b3 | `FS3` (Footswitch 3) |
| `3` | 74HC165 Shift Reg | `sr_bit = 12` (byte 1, bit 4) | `0x200042B8` b4 | `FS4` (Footswitch 4) |
| `4` | 74HC165 Shift Reg | `sr_bit = 8` (byte 1, bit 0) | `0x200042B8` b0 | `ENC_PUSH` (Main encoder push) |
| `5` | Direct GPIO | `GPIO1_IO23` | `0x401B8000` b23 | `BTN_BACK` / `HOME` |
| `6` | Direct GPIO | `GPIO2_IO26` | `0x401BC000` b26 | `BTN_GLOBAL` / `MENU` |
| `7` | Direct GPIO | `GPIO1_IO28` | `0x401B8000` b28 | `BTN_SAVE` |
| `8` | Direct GPIO | `GPIO1_IO24` | `0x401B8000` b24 | `BTN_MODE` |

### MP-380 (`0x1BB58(btn_idx)`, 15 inputs: `0..14`) — **VERIFIED sources**

| `btn_idx` | Hardware Source | Verified Pin / SR Bit | Address | Provisional Panel Label |
|---:|---|---|---|---|
| `0` | Direct GPIO | `GPIO1_IO23` | `0x401B8000` b23 | `FS1` (A / Bank-) |
| `1` | Direct GPIO | `GPIO2_IO24` | `0x401BC000` b24 | `FS2` (B) |
| `2` | Direct GPIO | `GPIO1_IO20` | `0x401B8000` b20 | `FS3` (C) |
| `3` | Direct GPIO | `GPIO2_IO25` | `0x401BC000` b25 | `FS4` (D / Bank+) |
| `4` | 74HC165 Shift Reg | `sr_bit = 8` (byte 1, bit 0) | `0x200042D2` b0 | `FS5` (CTRL1 / Scene 1) |
| `5` | 74HC165 Shift Reg | `sr_bit = 9` (byte 1, bit 1) | `0x200042D2` b1 | `FS6` (CTRL2 / Scene 2) |
| `6` | 74HC165 Shift Reg | `sr_bit = 10` (byte 1, bit 2) | `0x200042D2` b2 | `FS7` (CTRL3 / Scene 3) |
| `7` | 74HC165 Shift Reg | `sr_bit = 11` (byte 1, bit 3) | `0x200042D2` b3 | `FS8` (CTRL4 / Tap/Tuner) |
| `8` | 74HC165 Shift Reg | `sr_bit = 12` (byte 1, bit 4) | `0x200042D2` b4 | `BTN_MENU` |
| `9` | 74HC165 Shift Reg | `sr_bit = 13` (byte 1, bit 5) | `0x200042D2` b5 | `BTN_SAVE` |
| `10` | 74HC165 Shift Reg | `sr_bit = 14` (byte 1, bit 6) | `0x200042D2` b6 | `BTN_HOME` |
| `11` | Direct GPIO | `GPIO1_IO22` | `0x401B8000` b22 | `BTN_LOCK` / `MODE` |
| `12` | Direct GPIO | `GPIO1_IO26` | `0x401B8000` b26 | `BTN_SCENE` |
| `13` | Direct GPIO | `GPIO1_IO28` | `0x401B8000` b28 | `BTN_LOOPER` |
| `14` | Direct GPIO | `GPIO1_IO24` | `0x401B8000` b24 | `ENC_PUSH` (Main encoder push) |

---

## 5. Analog Inputs (`ADC1` & `ADC2`, 12-bit `0..4095`)

Identical registration on both models (`ADC_StateInit`: MP-350 `0x03134` → DTCM `0x20026960`; MP-380 `0x04AC4` → DTCM `0x2002741C`):

| Peripheral | Base Address | IRQ # | Channel | Verified? | Provisional Function |
|---|---|---:|---:|---|---|
| `ADC1` | `0x400C4000` | `67` (`0x43`) | **`11` (`0x0B`)** | **VERIFIED** | Expression pedal (`EXP1` on MP-350 built-in / external EXP on MP-380) |
| `ADC2` | `0x400C8000` | `68` (`0x44`) | **`1` (`0x01`)** | **VERIFIED** | Master volume pot / external `EXP2` / AUX analog input |

---

## 6. QuadTimers (`TMR2`, `TMR3`, `TMR4`)

Identical interrupt structure on both models:

| Timer | Base Address | IRQ # | MP-350 Handler | MP-380 Handler | Channel / Role |
|---|---|---:|---|---|---|
| `TMR2` | `0x401E0000` | `134` | `0x0002AD14` | `0x00031A40` | Ch `0` — callback via `*(0x2000400C)` + `0x2AF68` + `0x0A974` (periodic UI / switch scan & debounce tick) |
| `TMR3` | `0x401E4000` | `135` | `0x0002AD44` | `0x00031A70` | Ch `1` (`+0x20` = `TMR3[1]`) — PWM / tempo / LED scan |
| `TMR4` | `0x401E8000` | `136` | `0x0002AD6C` | `0x00031A98` | Ch `2` (`+0x40` = `TMR4[2]`) — callback via `*(0x2000400C + 4)` (auxiliary periodic scan / blink timer) |

---

## 7. Other Notable Hardware Diffs (MP-350 vs MP-380)

| Feature | MP-350 (Ampero II) | MP-380 (Ampero II Stage) |
|---|---|---|
| Footswitches | **4** (`FS1..FS4`) + built-in **EXP** pedal | **8** (`FS1..FS8`: A/B/C/D + Scene/CTRL) |
| Factory Presets | **124** (4 scenes each) | **125** (5 scenes each) |
| Shift-Register LEDs | **16 bits** (2 bytes @ `0x200042B5`) | **24 bits** (3 bytes @ `0x200042D3`) |
| Shift-Register Inputs | **16 bits** (2 bytes @ `0x200042B7`, bits `8..12`) | **16 bits** (2 bytes @ `0x200042D1`, bits `8..14`) |
| Wireless Co-Processor | None | ESP32-PICO over `LPSPI4` (`0x403A0000`) + `GPIO2_IO20` (BT/Wi-Fi badge LED) |
