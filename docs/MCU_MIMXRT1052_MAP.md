# Hotone Ampero II (MP-350) & Ampero II Stage (MP-380) — MIMXRT1052 MCU Map

Verified static analysis of the main application MCU firmware (`sec_00.bin`) for both models:

- **MP-350 (Ampero II) V1.4.0**: `firmware/mp350_v1.4.0/sec_00.bin` — **4,583,424 bytes (`0x45F000`)**
- **MP-380 (Ampero II Stage) V1.7.0**: `firmware/mp380_v1.7.0/sec_00.bin` — **4,939,776 bytes (`0x4B6000`)**

Target SoC: **NXP i.MX RT1052** (`MIMXRT1052`, Arm Cortex-M7 @ **600 MHz**, Thumb-2 + VFPv5-D16).  
Confirmed directly from embedded NXP MCUXpresso SDK assertion paths (`..\..\Drivers\devices\MIMXRT1052\drivers\fsl_*.c`).

All splits and manifests were generated and verified by [`tools/mcu_analyze.py`](../tools/mcu_analyze.py) (exit code 0).

---

## 1. `sec_00.bin` Container Format (28-Byte Header) — SOLVED

`sec_00.bin` is **100% self-contained** (no third hidden region, no encrypted blob, no external code needed to execute from `Reset_Handler`). Trailing bytes are strictly `0x00` padding up to a 4 KB (`0x1000`) QSPI flash erase-sector boundary.

| Offset | Field | MP-350 V1.4.0 | MP-380 V1.7.0 | Meaning |
|---|---|---|---|---|
| `0x00` | `h0` | `0x0004001C` | `0x0004001C` | Flash app base (`0x00040000`) + header size (`0x1C`) |
| `0x04` | `h1` | `0x00045740` (284,480 B) | `0x0004C36C` (312,172 B) | **Part 1 length** → copied to **ITCM @ `0x00000000`** |
| `0x08` | `h2` | `0x0008575C` | `0x0008C388` | `h0 + h1` (verified exact on both images) |
| `0x0C` | `h3` | `0x00419288` (4,297,352 B) | `0x00469698` (4,626,072 B) | **Part 2 length** → copied to **SDRAM @ `0x80000000`** |
| `0x10` | `magic0` | `0x55555555` | `0x55555555` | Container magic word 0 |
| `0x14` | `magic1` | `0xAAAAAAAA` | `0xAAAAAAAA` | Container magic word 1 |
| `0x18` | `magic2` | `0xA5A5A5A5` | `0xA5A5A5A5` | Container magic word 2 |

### Exact File Layout

| File Offset Range | MP-350 V1.4.0 | MP-380 V1.7.0 | Load Address (Runtime) | Extracted Artifact (`mcu_split/`) |
|---|---|---|---|---|
| `0x000000..0x00001B` | `0x1C` B | `0x1C` B | Header (not mapped) | — |
| `0x00001C..0x00001C+h1` | `0x045740` B | `0x04C36C` B | **ITCM `0x00000000`** | `part1_itcm_00000000.bin` |
| `0x00001C+h1..0x00001C+h1+h3` | `0x419288` B | `0x469698` B | **SDRAM `0x80000000`** | `part2_sdram_load_80000000.bin` |
| `0x00001C+h1+h3..EOF` | `0x00061C` B | `0x0005E0` B | Zero pad to 4 KB | `trailing_pad.bin` |

### Proof of Load Addresses

1. **Part 1 → ITCM `0x00000000`**:
   - Vector table at Part 1 offset `0x00`: `SP = 0x20004000` (DTCM), `Reset_Handler = 0x000004E9` (MP-350) / `0x00000521` (MP-380).
   - `Reset_Handler` literal pool explicitly sets `SCB->VTOR (0xE000ED08) = 0x00000000`, `SystemInit = 0x0002A981` / `0x000316AD`, `__main = 0x80000025`.
   - Part 2 startup veneer at `0x80000018` executes `movw ip, #0x4c9; movt ip, #0; bx ip` (MP-350) / `#0x4cd` (MP-380), jumping directly into ITCM `__rt_entry`.
2. **Part 2 → SDRAM `0x80000000`**:
   - First 16 bytes of Part 2 carry the ASCII firmware tag: `"V1.4.0\0\0MP-350\0\0"` / `"V1.7.0\0\0MP-380\0\0"`.
   - `Reset_Handler` branches directly to `0x80000025` (`__main` / `__scatterload`).
   - Part 2's ARMCC scatterload table (`0x80000128`) uses **absolute** `0x80000000`-based source, destination, and handler addresses (`__decompress1 = 0x80000060`, `__scatterload_copy = 0x800000BC`, `__scatterload_zeroinit = 0x800000D8`).
   - Executing all 3 `__decompress1` entries consumes bytes up to **exact offset `h3`** (`0x419288` on MP-350; `0x469695`, 4-byte aligned to `0x469698`, on MP-380).
3. **Why no separate bootloader is required for Unicorn**:
   - The bootloader lives at QSPI flash `0x00000000..0x0003EFFF` (below `h0 = 0x0004001C`) and only performs: SEMC/SDRAM init, copying Part 1 → ITCM and Part 2 → SDRAM, and jumping to `Reset_Handler`.
   - **Notice**: `SEMC` (`0x402F0000`) has **zero** references in `sec_00.bin` because the bootloader has already initialized external SDRAM before jumping to Part 1. In Unicorn, simply map RAM at `0x00000000`, `0x20000000`, `0x20200000`, and `0x80000000` and load the split images directly.

### Comparison with Valeton GP-150 (`ref/gp150-htfw/FINDINGS.md`)

| Aspect | GP-150 (RT1064) | Ampero II / II Stage (RT1052) |
|---|---|---|
| Container | `HTFW` multi-section container | Raw `sec_00.bin` (28-byte header) |
| Flash App Base | `0x00038000` | `0x00040000` (`h0 = 0x0004001C`) |
| Bootloader Region | `0x00000000..0x00037FFF` | `0x00000000..0x0003EFFF` (+ `0x3F000` metadata) |
| Version/Model Tag | `"V105"` at section `b` + 8 | `"V1.4.0\0\0MP-350"` / `"V1.7.0\0\0MP-380"` at Part 2 + 0 |
| Split Execution | ITCM (`0x00000000`) + SDRAM (`0x80000000`) | ITCM (`0x00000000`) + SDRAM (`0x80000000` load → `0x80E00000` exec) |
| Toolchain | ARM Thumb-2 + VFP | Keil MDK / ARMCC Thumb-2 + VFPv5 (standard `__scatterload` + `__decompress1`) |

---

## 2. Part 2 ARMCC Scatterload Layout

On entry to `__main` (`0x80000025`), Part 2 runs 8 scatterload records at `0x80000128` using:
- `0x80000060`: `__decompress1` (byte-level LZ77 + zero-run RLE)
- `0x800000BC`: `__scatterload_copy` (16/8/4-byte block copy)
- `0x800000D8`: `__scatterload_zeroinit` (16/8/4-byte zero fill)

### MP-350 V1.4.0

| # | Op | Source | Destination | Length | Comp. Size | Role |
|---|---|---|---|---|---|---|
| 0 | `COPY` | `0x800001A8` | `0x80E00000` | `0x004164FC` | — | Part 2 exec code, rodata, strings, emWin fonts/bitmaps |
| 1 | `DECOMPRESS1` | `0x804166A4` | `0x812164FC` | `0x00001DB0` | 5,446 B | SDRAM RW data |
| 2 | `DECOMPRESS1` | `0x80417BEC` | `0x20200000` | `0x00003FEC` | 130 B | OCRAM RW data |
| 3 | `DECOMPRESS1` | `0x80417C70` | `0x20004000` | `0x00002434` | 5,656 B | DTCM RW data |
| 4 | `ZEROINIT` | `0x800001A8` | `0x800001A8` | `0x009E6930` | — | Zero lower SDRAM (`0x800001A8..0x809E6AD8`: audio/DSP buffers + **framebuffers @ `0x808001C0`**) |
| 5 | `ZEROINIT` | `0x80417BEC` | `0x812182AC` | `0x00000E70` | — | SDRAM BSS |
| 6 | `ZEROINIT` | `0x80417C70` | `0x20203FEC` | `0x00000470` | — | OCRAM BSS |
| 7 | `ZEROINIT` | `0x80419288` | `0x20006434` | `0x00020E24` | — | DTCM BSS (`0x20006434..0x20027258`) |

### MP-380 V1.7.0

| # | Op | Source | Destination | Length | Comp. Size | Role |
|---|---|---|---|---|---|---|
| 0 | `COPY` | `0x800001A8` | `0x80E00000` | `0x004666E4` | — | Part 2 exec code, rodata, strings, emWin fonts/bitmaps |
| 1 | `DECOMPRESS1` | `0x8046688C` | `0x812666E4` | `0x00002080` | 5,847 B | SDRAM RW data |
| 2 | `DECOMPRESS1` | `0x80467F64` | `0x20200000` | `0x000043EC` | 138 B | OCRAM RW data |
| 3 | `DECOMPRESS1` | `0x80467FF0` | `0x20004000` | `0x00002570` | 5,797 B | DTCM RW data |
| 4 | `ZEROINIT` | `0x800001A8` | `0x800001A8` | `0x009E9150` | — | Zero lower SDRAM (`0x800001A8..0x809E92F8`: audio/DSP buffers + **framebuffers @ `0x808001C0`**) |
| 5 | `ZEROINIT` | `0x80467F64` | `0x81268764` | `0x00008AAC` | — | SDRAM BSS |
| 6 | `ZEROINIT` | `0x80467FF0` | `0x202043EC` | `0x00000870` | — | OCRAM BSS |
| 7 | `ZEROINIT` | `0x80469698` | `0x20006570` | `0x000218C0` | — | DTCM BSS (`0x20006570..0x20027E30`) |

> **Important for Unicorn**: Notice record #4 zeroes `0x800001A8..0x809Exxxx` (the original load address of Part 2 after it was copied to `0x80E00000`). **Do not skip `__scatterload`** or leave Part 2 only at `0x80000000` — if you bypass `__scatterload`, you must execute all 8 entries yourself (already pre-extracted in `mcu_split/`).

### Part 2 Runtime Memory Map (`0x80E00000..`)

| Region | Content |
|---|---|
| `0x80E00000..0x80E40000` | Executable Thumb-2 code (called via veneers from ITCM `0x0000xxxx`) |
| `0x80E40000..0x80EC0000` | Rodata, PLL/ELCDIF config structs, assert strings (`DlgEffectChain.c`, `DlgTestMode.c`, `Hotone_*.c`) |
| `0x80EC0000..0x80F80000` | UI strings (EN/CN UTF-8), parameter names, IR/AMP/NAM names |
| `0x80F80000..0x81200000` | Segger emWin fonts, bitmap glyphs, and UI icons (zero-heavy 4-bpp/8-bpp/RGB565 data) |
| `0x81200000..end` | Final rodata + decompressed RW (`0x812164FC` / `0x812666E4`) + BSS |

---

## 3. Boot Flow, Execution Model & Key Function Addresses

**Execution model: 100% Bare-Metal Superloop + Interrupt-Driven (NO RTOS / NO FreeRTOS).**
- `SVC_Handler`: infinite `b .` loop.
- `PendSV_Handler`: infinite `b .` loop.
- `SysTick_Handler`: **1000 Hz (1 ms)** — simply increments **3 tick counters** in DTCM and returns immediately.
- `main()` runs hardware/driver initialization once and enters a tight 2-instruction superloop calling `App_Process()`.

| Symbol / Role | MP-350 V1.4.0 | MP-380 V1.7.0 | Notes |
|---|---|---|---|
| Initial `SP` | `0x20004000` | `0x20004000` | Top of lower 16 KB DTCM stack |
| `Reset_Handler` | `0x000004E9` | `0x00000521` | `cpsid i`, sets `VTOR=0`, `MSP=0x20004000`, `blx SystemInit`, `cpsie i`, `bx 0x80000025` |
| `NMI`..`UsageFault` | `0x00000501`..`0x00000509` | `0x00000539`..`0x00000541` | `b .` stubs |
| `SVC_Handler` | `0x0000050B` | `0x00000543` | `b .` stub (no RTOS) |
| `PendSV_Handler` | `0x0000050F` | `0x00000547` | `b .` stub (no RTOS) |
| `SysTick_Handler` | `0x0002A865` | `0x00031591` | Increments 3 DTCM counters at `1000 Hz` |
| `DefaultISR` | `0x000005CF` | `0x00000607` | `b .` stub for unused IRQs |
| `SystemInit` | `0x0002A981` | `0x000316AD` | Enables FPU (`CPACR |= 0xF00000`), disables `WDOG1`/`WDOG2`/`RTWDOG`, disables SysTick, enables I-Cache & D-Cache |
| `__main` (`__scatterload`) | `0x80000025` | `0x80000025` | Runs 8 scatterload records, then branches via veneer `0x80000018` |
| `__rt_entry` | `0x000004C8` | `0x000004CC` | Calls `__rt_lib_init`, `main()`, `exit()` |
| **`main()`** | **`0x00044EA0`** | **`0x0004BA78`** | Entry point (full init sequence below) |
| `Cache_Reset` (first callee) | `0x00004B10` | `0x000066B8` | Disables/invalidates/re-enables I/D-Cache |
| `BOARD_BootClockRUN` | `0x00004A14` | `0x000065BC` | Sets `DCDC->REG3` = 1.25V (`0x12`), configures `PLL_ARM` (1200 MHz → core 600 MHz), `PLL_SYS` (528 MHz), `PLL_USB1` (480 MHz) |
| `BOARD_InitPins` | `0x0001FB0C` | `0x00026468` | Calls IOMUXC mux/pad configs (first callee `0x0000C5F0` sets up LCD/GPIO pins) |
| `FlexSPI_Reset` | `0x0001601C` | `0x0001B414` | Called with `r0 = 0x402A8000` |
| `FlexSPI_ReadBlocking` | `0x0001F860` | `0x0002621C` | `(flash_addr, len, dst)` |
| `FlexSPI_EraseSector` | `0x0000A804` | `0x0000E09C` | `(flash_addr)` — 4 KB sector erase |
| `FileSys_Init` | `0x0000BC1C` | `0x0001050C` | Reads 64-byte header, checks magic `0x8F99` |
| `FileSys_Read` | `0x0000BCB0` | — | `(region, slot, dst, len)` |
| `BootConfig_Read` | `0x00008B38` | `0x0000B4E8` | Reads `0x88` B from flash `0x00FFF000` → DTCM (`0x2000900C` / `0x200097E8`) |
| `Enter_UpdateMode` | `0x0001D188` | `0x000233FC` | Erases flash `0x00FFF000`, delays 3000 ms, `cpsid i`, `NVIC_SystemReset` |
| `App_Init` | `0x0001A7DC` | `0x000209D8` | Initializes UI, audio, MIDI, Bluetooth/ESP32, touch |
| **`App_Process` (superloop)** | **`0x0001A7CE`** | **`0x000209CA`** | Called forever in `while (1)` |
| `LCDIF_RgbModeInit` | `0x000042DC` | `0x00005DCC` | Loads 24-byte `elcdif_rgb_mode_config_t`, enables IRQ 42, sets `CTRL_SET = 0x20001` |
| `LCDIF_IRQHandler` (IRQ 42) | `0x00004324` | `0x00005E14` | Clears `s_framePending` (`0x20004068`) to `-1` on `CUR_FRAME_DONE` (`bit 9`) |
| `LCD_X_DisplayDriver` | `0x0001736C` | `0x0001C9EC` | Segger emWin driver (`cmd 1 = INIT`, `cmd 14 = SHOWBUFFER`) |
| `GT911_Init` / `GT911_Reset` | `0x0000E15C` / `0x0000E170` | `0x00013308` / `0x0001331C` | `LPI2C1` @ 200 kHz, RST `GPIO1_IO03`, INT `GPIO3_IO03` |
| `GT911_Poll` | `0x0000E1B4` | `0x00013360` | Reads `0x814E` (status) & `0x814F` (8-byte point) from 7-bit I2C addr **`0x14`** |
| `USB1_PhyInit` | `0x0000706C` | `0x00009834` | Enables `CCM->CCGR6` USB bits, resets `USB1->USBCMD`, clears `USBPHY1->PWD` |
| `ADC_StateInit` | `0x00003134` | `0x00004AC4` | Registers `ADC1` (IRQ 67, ch `11`) and `ADC2` (IRQ 68, ch `1`) |
| `FLEXPWM4_BacklightInit` | `0x00020CBE` | `0x00027640` | Configures LCD backlight PWM via `FLEXPWM4` |
| `PLL_ARM` / `SYS` / `USB1` Set | `0x000075F0` / `0x0000760C` / `0x00007658` | `0x00009DB8` / `0x00009DD4` / `0x00009E20` | Lock-bit polling functions |

---

## 4. Active Interrupt Vector Table (47 Implemented IRQs — Identical Set on Both Models)

All other external IRQs (out of 160) point to `DefaultISR`.

| IRQ # | Exc # | MIMXRT1052 Peripheral | MP-350 Handler | MP-380 Handler | Role |
|---|---|---|---|---|---|
| 0..15 | 16..31 | `DMA0`..`DMA15` (`eDMA`) | `0x00008384`..`0x000084E8` | `0x0000AD34`..`0x0000AE98` | Audio (SAI1/SAI2), LPSPI, LPUART DMA |
| 20..27 | 36..43 | `LPUART1`..`LPUART8` | `0x000191FC`..`0x00019330` | `0x0001E87C`..`0x0001E9B0` | MIDI / ESP32 BT (`espcom.c`) / debug UART |
| 28..30 | 44..46 | `LPI2C1`..`LPI2C3` | `0x0001812C`..`0x00018144` | `0x0001D7AC`..`0x0001D7C4` | GT911 Touch (`LPI2C1`) + codec/misc |
| 32..35 | 48..51 | `LPSPI1`..`LPSPI4` | `0x00018924`..`0x00018A80` | `0x0001DFA4`..`0x0001E100` | External shift registers / LEDs / DAC / codec control |
| **42** | **58** | **`LCDIF`** | **`0x00004324`** | **`0x00005E14`** | **eLCDIF `CUR_FRAME_DONE` VSYNC handshake** |
| 56 | 72 | `SAI1` | `0x000216B4` | `0x00028174` | Audio I2S/TDM |
| 57 | 73 | `SAI2` | `0x00021700` | `0x000281C0` | Audio I2S |
| 67 | 83 | `ADC1` | `0x00002CE4` | `0x000046C8` | Expression pedal / knobs (`ch 11`) |
| 68 | 84 | `ADC2` | `0x00002D00` | `0x000046E4` | Expression pedal / knobs (`ch 1`) |
| 81 | 97 | `GPIO1_Combined_16_31` | `0x0000D66C` | `0x000127BC` | Buttons / footswitches / encoder / detect |
| 90..91 | 106..107 | `GPIO3_Combined_0_15` / `16_31` | `0x0000AD1E` / `0x0000AD22` | `0x0000F682` / `0x0000F686` | **GT911 Touch INT (`GPIO3_IO03`)** / buttons |
| 100..101 | 116..117 | `GPT1` / `GPT2` | `0x0000D9xx` (see `manifest.json`) | `0x00012B28` / `0x00012B44` | Microsecond/high-res timing |
| 108 | 124 | `FLEXSPI` | `0x0000FAxx` (see `manifest.json`) | `0x0000FA68` | QSPI NOR flash |
| 112..113 | 128..129 | `USB_OTG2` / `USB_OTG1` | `0x0002D5A0` / `0x0002D594` | `0x0003430C` / `0x00034300` | USB Audio / MIDI (`MidiCore.c`) |
| 134..136 | 150..152 | `TMR2` / `TMR3` / `TMR4` | `0x0002AD14`..`0x0002AD6C` | `0x00031A40`..`0x00031A98` | QuadTimer (scanning / debounce / PWM) |

---

## 5. Complete Verified MMIO Peripheral Map (Part 1 Capstone Sweep)

48 active peripheral blocks (identical set on MP-350 and MP-380; exact per-register counts in each `mcu_split/manifest.json`).

| Base Address | Peripheral | MP-350 Refs | MP-380 Refs | Purpose |
|---|---|---|---|---|
| `0x40080000` | `DCDC` | 1 | 1 | Sets `REG3` (`+0x0C`) `TRG = 0x12` (1.25 V for 600 MHz) |
| `0x400B8000` | `WDOG1` | 1 | 1 | Disabled in `SystemInit` |
| `0x400BC000` | `WDOG2` | 1 | 1 | Disabled in `SystemInit` |
| `0x400C4000` | `ADC1` | 1 | 1 | Ch `11` (`0x0B`), IRQ 67 — Expression pedal / analog |
| `0x400C8000` | `ADC2` | 1 | 1 | Ch `1` (`0x01`), IRQ 68 — Expression pedal / analog |
| `0x400D0000` | `RTWDOG` | 1 | 1 | Disabled in `SystemInit` |
| `0x400D8000` | `CCM_ANALOG` | 17 | 17 | `PLL_ARM` (+0x00), `PLL_USB1` (+0x10), `PLL_SYS` (+0x30), `PLL_VIDEO` (+0xA0), `PFD_480` (+0xF0), `MISC2` (+0x120) |
| `0x400D9000` | `USBPHY1` | 1 | 1 | Clears `PWD` power-down bits (+0x30) |
| `0x400E8000` | `DMA0` | 25 | 27 | 32-channel eDMA controller |
| `0x400EC000` | `DMAMUX` | 1 | 2 | DMA request routing |
| `0x400F8000` | `SRC` | 1 | 1 | System Reset Controller |
| `0x400FC000` | `CCM` | 41 | 41 | Clock dividers (`+0x18..+0x38`), `CDHIPR` (`+0x48`), `CCGR0..6` (`+0x68..+0x80`) |
| `0x40184000..0x401A0000` | `LPUART1..8` | 8×1 | 8×1 | Generic MCUXpresso driver table (`espcom.c` BT/ESP32, MIDI DIN, log) |
| `0x401B8000` | `GPIO1` | 25 | 23 | GT911 RST (`GPIO1_IO03`), switches/LEDs |
| `0x401BC000` | `GPIO2` | 2 | 9 | Switches / LEDs / control |
| `0x401C0000` | `GPIO3` | 16 | 16 | GT911 INT (`GPIO3_IO03`), switches / encoders |
| `0x401E0000..0x401E8000` | `TMR2..4` | 11 | 11 | QuadTimers |
| `0x401EC000..0x401F0000` | `GPT1..2` | 3 | 3 | General Purpose Timers |
| `0x401F8000` | `IOMUXC` | 144 (142 regs) | 164 (162 regs) | Pin mux & pad electrical config |
| `0x402A8000` | `FLEXSPI` | 6 | 7 | 16 MB QSPI NOR flash (`FileSys.c`) |
| `0x402B8000` | `LCDIF` | 3 | 3 | 800×480 RGB565 display controller |
| `0x402E0000` | `USB1` | 1 (`0x402E0140`) | 1 (`0x402E0140`) | `USB_OTG1` (`USBCMD` reset) |
| `0x40384000..0x40388000` | `SAI1..2` | 3 | 3 | Audio codec serial interface (DMA-driven) |
| `0x40394000..0x403A0000` | `LPSPI1..4` | 9 | 9 | SPI (`LPSPI1` primary: 6 refs) |
| `0x403BC000` | `XBARA1` | 1 | 1 | Crossbar switch (`fsl_xbara.c`) |
| `0x403E8000` | `FLEXPWM4` | 2 | 2 | **LCD backlight PWM** |
| `0x403F0000..0x403F8000` | `LPI2C1..3` | 5 | 5 | **`LPI2C1` (`0x403F0000`) = GT911 Touch** |
| `0xE000E000` | `SCS/SysTick` | 11 | 11 | SysTick 1000 Hz |
| `0xE000E100` | `NVIC` | 11 | 11 | Interrupt enable/priority |
| `0xE000ED00` | `SCB` | 9 | 10 | `VTOR`, `AIRCR`, `CCR`, `CPACR` |
| `0xE000ED90` | `MPU` | 2 | 2 | MPU config |
| `0xE000EF00` | `CACHE_SCS` | 5 | 5 | I-Cache / D-Cache invalidate |

---

## 6. Busy-Wait Polling Loops (Unicorn Anti-Hang Checklist)

To boot cleanly from `Reset_Handler` to `App_Process()` without hanging, a Unicorn MMIO hook **must** satisfy these exact register read conditions:

| Register | Address | Condition Waited For | Return Value |
|---|---|---|---|
| `CCM_ANALOG->PLL_ARM` | `0x400D8000` | `bit 31 (LOCK) == 1` | Write value `\| 0x80000000` |
| `CCM_ANALOG->PLL_USB1` | `0x400D8010` | `bit 31 (LOCK) == 1` | Write value `\| 0x80000000` |
| `CCM_ANALOG->PLL_SYS` | `0x400D8030` | `bit 31 (LOCK) == 1` | Write value `\| 0x80000000` |
| `CCM_ANALOG->PLL_VIDEO` | `0x400D80A0` | `bit 31 (LOCK) == 1` | Write value `\| 0x80000000` |
| `CCM->CDHIPR` | `0x400FC048` | `(val & mask) == 0` | `0x00000000` |
| `LPUARTx->STAT` | `0x40184014`..`0x401A0014` | `bit 23 (TDRE) == 1` | `0x00C00000` (TDRE + TC ready) |
| `LCDIF` VSYNC | `0x20004068` (`s_framePending`) | `< 0` (cleared by **IRQ 42**) | Fire `LCDIF_IRQHandler` whenever `LCDIF->NEXT_BUF (0x402B8050)` is written (set `LCDIF->CTRL1` `bit 9 = 0x200`, clear `s_framePending = -1`) |
| `LPI2C1` (GT911) | `0x403F0000` | Master status ready / NACK cleanly | Return NAK/idle status or emulate minimal GT911 register map (`0x814E` = `0x80 \| num_points`, `0x814F` = point data) |
| `FLEXSPI` | `0x402A8000` | Command/FIFO ready | Backed by 16 MB virtual flash buffer (fill with `0xFF` or loaded dump) |
| `SysTick` | `0xE000E010` | 1 ms tick | Trigger `SysTick_Handler` periodically so delay loops (`0x15E94` / `0x1B28E`) advance |
| `DCDC` / `WDOG1/2` / `RTWDOG` / `USBPHY1` / `USB1` / `FLEXPWM4` | various | Write-and-readback | Simple register backing store (for `USB1->USBCMD` `bit 1` RST, auto-clear bit 1 on read!) |

---

## 7. Display (`eLCDIF`) & Backlight (`FLEXPWM4`)

Decoded verbatim from `elcdif_rgb_mode_config_t` in Part 2 (`0x80E492B0` on MP-350, `0x80E5D4E0` on MP-380). **Identical on both models.**

| Parameter | Value |
|---|---|
| Controller | `eLCDIF` (`0x402B8000`), IRQ 42 |
| Resolution | **800 × 480** |
| Timing | `hsw=8, hfp=80, hbp=80, vsw=8, vfp=20, vbp=20` |
| `polarityFlags` | `0x03000000` (`DataEnableActiveHigh \| DriveDataOnRisingClkEdge`) |
| Pixel Format | **`RGB565`** (`pixelFormat = 1`, 16 bpp, little-endian) |
| Data Bus | 16-bit (`dataBus = 0`) |
| Stride | **1,600 bytes/line** (`800 × 2`) |
| Framebuffer Size | **768,000 bytes (`0x000BB800` = `0x177 << 11`)** per buffer |
| **Framebuffer Base Address** | **`0x808001C0`** (buffer `i` = `0x808001C0 + i × 0xBB800`) |
| Page-Flip Trigger | Write `LCDIF->NEXT_BUF (0x402B8050)`, set `s_framePending (0x20004068) = idx`, spin until IRQ 42 clears `s_framePending = -1` |
| Backlight PWM | `FLEXPWM4` (`0x403E8000`), controlled by `SetLCDBacklight` |
| GUI Stack | **Segger emWin** (`GUI_FONT`, `GUI_CHARINFO`, `LCD_X_DisplayDriver` cmd `1=INIT`, `14=SHOWBUFFER`) + Hotone `WinManager.c` / `DlgEffectChain.c` / `DlgTestMode.c` |

> **Display Capture Tip for Unicorn**: Whenever the guest writes to `LCDIF->NEXT_BUF (0x402B8050)`, read `800 * 480 * 2` bytes from that address as little-endian `RGB565`, push the frame to your UI window, and immediately invoke `LCDIF_IRQHandler` (with `LCDIF->CTRL1` `bit 9` set) so `LCD_X_SHOWBUFFER` completes without deadlocking.

---

## 8. Touch Controller (Goodix GT911)

Verified verbatim from `LPI2C1` driver disassembly (`0x0000E0D0..0x0000E230` MP-350 / `0x000132BA..0x000133D0` MP-380):

| Parameter | Value |
|---|---|
| Controller | **Goodix GT911** (register `0x814E` status, `0x814F` point 1) |
| I2C Peripheral | **`LPI2C1` (`0x403F0000`)**, **200 kHz** (`0x30D40`), IRQ 28 |
| **7-bit I2C Slave Address** | **`0x14`** (hardcoded `movs r4, #0x14` at `0x0000E0D8`) |
| **RST Pin** | **`GPIO1_IO03`** (`0x401B8000`, pin 3) |
| **INT Pin** | **`GPIO3_IO03`** (`0x401C0000`, pin 3) |

---

## 9. QSPI NOR Flash Map (`FLEXSPI` `0x402A8000`, 16 MB)

Verified directly from `FlexSPI_ReadBlocking`, `FlexSPI_EraseSector`, `BootConfig_Read`, `Enter_UpdateMode`, and `FileSys.c` disassembly (**identical layout on MP-350 and MP-380**):

| Flash Address | Size / Slot Layout | Purpose |
|---|---|---|
| `0x00000000..0x0003EFFF` | 252 KB | Bootloader (never in `sec_00.bin`) |
| `0x0003F000` | `0x14C` (332 B) | Firmware/factory metadata read directly at boot |
| `0x00040000..~0x0057FFFF` | ~5.25 MB | Application image (`sec_00.bin` header + Part 1 + Part 2; `h0 = 0x0004001C`) |
| `0x00580000..0x0059EFFF` | `124 × 0x400` (1 KB/slot) | Direct preset fallback (`0x0000C690`); tries `mFileSys` region 0 (`0x800` B/slot) first |
| `0x005A0000..0x005DC3BF` | `30 × 0x2020` (8,224 B/slot) | **Factory IRs (`idx 0..29`)**: 32-byte header + `0x2000` (8 KB) IR data |
| `mFileSys` Region `0` | `0x800` (2 KB/slot) | User presets (magic `0x8F99`, `mFileSys @ 0x2000DE44` on MP-350) |
| `mFileSys` Region `2` | `50 × 0x2020` (8,224 B/slot) | **User IRs (`idx 30..79`)**: 32-byte header + `0x2000` (8 KB) IR data |
| `0x00FFF000..0x00FFFFFF` | `0x1000` (4 KB top sector; reads `0x88` = 136 B) | **Device calibration / serial / valid-app flag** (erased by `Enter_UpdateMode` to boot updater) |

*Note*: Specific `mFileSys` base address & region count for NAM / global settings are supplied via the `FileSys_Init` descriptor struct (`{base, size, nRegionNum}`) and depend on the flash image from a real unit (for Unicorn, backing a 16 MB `0xFF`-filled array and answering `mFileSys` header/magic or leaving blank safely lets the firmware format/init defaults).

---

## 10. Controls, Audio, USB & Companion Co-Processor

- **Buttons / Footswitches / Encoders / LEDs**:
  - `GPIO1` (`0x401B8000`), `GPIO2` (`0x401BC000`), `GPIO3` (`0x401C0000`) — IRQ 81 (`GPIO1_Combined_16_31`), IRQ 90/91 (`GPIO3_Combined_0_15/16_31`).
  - `LPSPI1` (`0x40394000`, primary, 6 refs) for shift-register LEDs / switch matrix / codec control.
  - `TMR2..4` (`0x401E0000..0x401E8000`) for scanning / debounce.
- **Expression Pedal / Analog Controls**:
  - `ADC1` (`0x400C4000`, IRQ 67, **channel 11**) and `ADC2` (`0x400C8000`, IRQ 68, **channel 1**).
- **Audio & DSP**:
  - `SAI1` (`0x40384000`, IRQ 56) & `SAI2` (`0x40388000`, IRQ 57) with `eDMA` (`DMA0..15`).
  - Note: Hotone's algorithm library (`Hotone_Amplifier.c`, `Hotone_IR.c`, `Hotone_Cabinet.c`, `Hotone_ToneCatch.c`, `Hotone_NAM`, etc.) is linked inside the main firmware and references the external DSP via IPC (see companion DSP analyst doc).
- **USB & MIDI (`MidiCore.c`)**:
  - `USB_OTG1` (`0x402E0000`, IRQ 113) + `USBPHY1` (`0x400D9000`).
  - `USB_OTG2` IRQ 112 is also wired in the vector table.
  - USB descriptor tables were not found as raw `12 01 00 02` bytes in `sec_00.bin` (likely constructed programmatically or stored in an unextracted DTCM/runtime table; `0x84EF` matches Hotone/Valeton VID convention).
- **Bluetooth / Wi-Fi Companion (ESP32)**:
  - `..\..\Drivers\esp32\bluetooth.c`, `espcom.c`, `networktrade.c` over `LPUART`.

---

## 11. Minimal Unicorn Bring-Up Recipe

1. **Map RAM** (RWX where code runs):
   - `ITCM`:  `0x00000000`, size `0x00080000` (512 KB) — load `mcu_split/part1_itcm_00000000.bin` @ `0x00000000`
   - `DTCM`:  `0x20000000`, size `0x00080000` (512 KB) — zero-filled
   - `OCRAM`: `0x20200000`, size `0x00100000` (1 MB) — zero-filled
   - `SDRAM`: `0x80000000`, size `0x02000000` (32 MB) — load `mcu_split/part2_sdram_load_80000000.bin` @ `0x80000000`
2. **Map MMIO Hook Window**:
   - `0x4007C000..0x40400000` (AIPS1–4 peripherals) — implement the anti-hang register rules from §6.
   - `0xE000E000..0xE000F000` (PPB / NVIC / SCB / SysTick / MPU / Cache) — Unicorn natively handles some SCS registers; hook reads/writes cleanly as needed.
3. **Initialize CPU**:
   - Architecture: `UC_ARCH_ARM`, mode `UC_MODE_THUMB | UC_MODE_MCLASS` (Cortex-M7 with VFP enabled via `CPACR`).
   - `SP = *(0x00000000) = 0x20004000`, `PC = *(0x00000004) = Reset_Handler | 1`.
4. **Drive Virtual Time & VSYNC**:
   - Every ~50,000 instructions (or 1 ms virtual), invoke `SysTick_Handler` (`0x0002A865` / `0x00031591`).
   - Whenever `LCDIF->NEXT_BUF (0x402B8050)` is written, blit `800×480 RGB565` from that address and fire `LCDIF_IRQHandler` (`0x00004324` / `0x00005E14`) so `s_framePending (0x20004068)` resets to `-1`.
5. **Re-run analysis** anytime on new firmware dumps:
   ```powershell
   python tools\mcu_analyze.py firmware\mp350_v1.4.0\sec_00.bin firmware\mp380_v1.7.0\sec_00.bin
   ```
