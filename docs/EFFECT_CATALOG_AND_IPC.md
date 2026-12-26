# Ampero II (MP-350 v1.4.0) & Ampero II Stage (MP-380 v1.7.0)
# Effect Catalog & SHARC+ DSP LPSPI1 IPC Protocol

Generated and verified by [`tools/extract_effects_ipc.py`](file:///C:/Users/warde/.gemini/antigravity/scratch/ampero2-emu/tools/extract_effects_ipc.py) against:
- `firmware/mp350_v1.4.0/sec_00.bin` (and `mcu_split/`)
- `firmware/mp380_v1.7.0/sec_00.bin` (and `mcu_split/`)

Machine-readable catalogs:
- [`docs/effects_catalog_mp350.json`](file:///C:/Users/warde/.gemini/antigravity/scratch/ampero2-emu/docs/effects_catalog_mp350.json)
- [`docs/effects_catalog_mp380.json`](file:///C:/Users/warde/.gemini/antigravity/scratch/ampero2-emu/docs/effects_catalog_mp380.json)

---

## 1. MCU Memory Map & Pointer Resolution (`sec_00.bin`)

The 28-byte header at offset `0x00` contains `{h0, h1, h2, h3, 0x55555555, 0xAAAAAAAA, 0xA5A5A5A5}`:

| Region | MP-350 v1.4.0 | MP-380 v1.7.0 | Runtime VA | Delta (`VA - file_off`) |
|---|---|---|---|---|
| 28-byte header | `0x000000..0x00001C` | `0x000000..0x00001C` | — | — |
| ITCM (vector table + fast code) | `0x00001C..0x04001C` | `0x00001C..0x04001C` | `0x00000000` | `-0x1C` |
| ITCM ext / seg1a | `0x04001C..0x045904` | `0x04001C..0x04C530` | `0x00040000` | `-0x1C` |
| SDRAM exec + rodata + strings | `0x045904..EOF` (`0x4164FC` B) | `0x04C530..EOF` (`0x4666E4` B) | `0x80E00000` | `+0x80DBA6FC` / `+0x80DB3AD0` |
| SDRAM RW `.data` (`__decompress1`) | `0x45BE00` (5,448 B packed) | `0x4B2C14` (5,848 B packed) | `0x812164FC` (7,600 B) / `0x812666E4` (8,320 B) | Decompressed via ARM RVCT `__decompress1` |

Verification:
- **61/107** (MP-350) and **69/120** (MP-380) `MOVW`/`MOVT` veneer targets from ITCM into `0x80E00000..0x80E40000` land directly on `PUSH {..., lr}` function prologues.
- `Region$$Table` sits immediately before the SDRAM `.text` start (`0x045888` in MP-350, `0x04C4B4` in MP-380).
- ARM Compiler `__decompress1` decodes RW `.data` to the exact byte (`0x1DB0 == 0x1DB0` MP-350, `0x2080 == 0x2080` MP-380), resolving every `Group_Name[]` and `Effect_Name[]` pointer (e.g., AMP groups: `['Clean', 'Drive', 'Hi Gain', 'Bass', 'Power Amp']`).

---

## 2. Effect & Parameter Catalog Summary

Every `algorithmParaNameConstData<CAT>.c` module stores parallel getter tables indexed by `[group][idx]` (with `MAX_PER_GROUP = 70` for multi-group categories). For every single effect (`609 / 609 = 100.0%`), the parameter metadata sits in one contiguous block:

```c
struct EffectParamBlock {
    float       step[param_count];
    float       min[param_count];
    float       max[param_count];
    float       default_val[param_count];
    const char *name[param_count];
};
```

### 2.1 UI Effect Catalog (18 Categories, 609 Effects, 3,214 Parameters)

| Category | Preset Cat ID (`eff_id >> 24`) | Groups | Effects | Named | Parameters | Contiguous | Group Names |
|---|---:|---:|---:|---:|---:|---:|---|
| `AMP` | `0x07` | 5 | 93 | 93 | 561 | 93/93 | Clean, Drive, Hi Gain, Bass, Power Amp |
| `CAB` | `0x09` | 3 | 68 | 68 | 348 | 68/68 | Guitar Cab S, Guitar Cab L, Bass Cab |
| `CATCH` | `0x0F` | 1 | 30 | 0\* | 150 | 30/30 | CATCH (Sound Clone slots 1–30) |
| `DLY` | `0x0B` | 1 | 32 | 32 | 288 | 32/32 | DLY |
| `DRV` | `0x03` | 4 | 39 | 39 | 157 | 39/39 | Overdrive, Fuzz, Distortion, Bass |
| `DYN` | `0x00` | 4 | 19 | 19 | 58 | 19/19 | Compressor, Boost, Noise Gate, Limiter |
| `EQ` | `0x01` | 1 | 10 | 10 | 91 | 10/10 | EQ |
| `FREQ` | `0x01` | 7 | 49 | 49 | 270 | 49/49 | Acoustic, Filter, Envelope Filter, Auto Filter, Pitch, Special, Vocal |
| `FXLOOP` | `0x06` | 1 | 1 | 1 | 4 | 1/1 | FXLOOP |
| `FXRTN` | `0x06` | 1 | 1 | 1 | 3 | 1/1 | FXRTN |
| `FXSND` | `0x06` | 1 | 1 | 1 | 3 | 1/1 | FXSND |
| `IR` | `0x0A` | 3 | 80 | 0\* | 320 | 80/80 | Acoustic IR, Celestion® IR, User IR (`sec_01.bin` slots) |
| `MOD` | `0x04` | 9 | 30 | 30 | 136 | 30/30 | Chorus, Flanger, Vibrato, Phaser, Tremolo, Rotary, Expanding, Slow Attack, Special |
| `NAM` | `0x10` | 1 | 30 | 0\* | 150 | 30/30 | NAM (NAM Loader slots 1–30) |
| `PREAMP` | `0x08` | 5 | 98 | 98 | 515 | 98/98 | Clean, Drive, Hi Gain, Bass, Acoustic |
| `RVB` | `0x0C` | 1 | 14 | 14 | 102 | 14/14 | RVB |
| `VOL` | `0x06` | 1 | 1 | 1 | 1 | 1/1 | VOL |
| `WAH` | `0x05` | 1 | 13 | 13 | 57 | 13/13 | WAH |
| **TOTAL** | — | **51** | **609** | **469** | **3,214** | **609/609 (100%)** | — |

*\* `CATCH` (30), `IR` (80), and `NAM` (30) resolve display names dynamically from user/IR/clone storage (`sec_01.bin` for factory IRs `60..89` and flash storage for user slots).*

### 2.2 SHARC+ DSP Algorithm ID Tables (`Hotone_*.c`, 17 Categories, 1,101 IDs)

Every effect ID is a 32-bit value `(category_id << 24) | sub_flags | algorithm_index`:

| `Hotone_*.c` Table | Cat ID | Count | ID Range |
|---|---:|---:|---|
| `Dynamic` | `0x00` | 36 | `0x00000000..0x00000023` |
| `Frequency` | `0x01` | 127 | `0x01000000..0x01010026` |
| `Synth` | `0x02` | 2 | `0x02000000..0x02000001` |
| `Drive` | `0x03` | 79 | `0x03000000..0x03000054` |
| `Modulation` | `0x04` | 53 | `0x04000000..0x04000035` |
| `Wah` | `0x05` | 13 | `0x05000000..0x0500000C` |
| `Routing` | `0x06` | 7 | `0x06000000..0x06000006` |
| `Amplifier` | `0x07` | 140 | `0x07000000..0x0700008B` |
| `Preamp` | `0x08` | 145 | `0x08000000..0x08000091` |
| `Cabinet` | `0x09` | 141 | `0x09000000..0x0900008C` |
| `IR` | `0x0A` | 180 | `0x0A000000..0x0A100031` |
| `Delay` | `0x0B` | 55 | `0x0B000000..0x0B000036` |
| `Reverb` | `0x0C` | 26 | `0x0C000000..0x0C000019` |
| `Special` | `0x0D` | 34 | `0x0D000000..0x0D000021` |
| `Vocal` | `0x0E` | 3 | `0x0E000000..0x0E000002` |
| `ToneCatch` | `0x0F` | 30 | `0x0F000000..0x0F00001D` |
| `NAM` | `0x10` | 30 | `0x10000000..0x1000001D` |
| **TOTAL** | — | **1,101** | (+ 7 `InputSource` entries) |

### 2.3 Differences Between MP-350 v1.4.0 and MP-380 v1.7.0

1. **Effect catalog**: All 18 UI effect categories (**609 effects, 3,214 parameters, all IDs & ranges**) and all 17 `Hotone_*.c` DSP algorithm ID tables (**1,101 IDs**) are **identical** between MP-350 v1.4.0 and MP-380 v1.7.0.
2. **String pool**: `algorithmParaNameConstDataMOD.c` in MP-380 v1.7.0 contains one additional string: **`"Momentary"`** (+12 bytes padded in rodata).
3. **DSP IPC commands**:
   - MP-350 v1.4.0 only: `0x30080080`
   - MP-380 v1.7.0 only: `0x30050002` (extended DSP status/query in Stage `0x005238`, 100 ms wait before RX)
4. **CRC-8 lookup tables**:
   - MP-350 v1.4.0: CRC-8/0x07 (`ht_packet.py`) at file `0x0E71A0`; **no** CRC-8/0x31 table.
   - MP-380 v1.7.0: CRC-8/0x07 at file `0x102A04` **and** CRC-8/0x31 (`ht_sysex.py`) at file `0x102704`.
5. **ESP32-PICO wireless link** (MP-380 Stage only): Uses **`LPSPI4`** (`0x403A0000`, `dev=3` via `dtcm_rw @ 0x20004208`), `8 MHz`, `GPIO2_IO20`, `0x55AA` magic, `0xF5`/`0xFA` framing, and `api/v1/lowerComputer/*` cloud endpoints (not present on MP-350).

---

## 3. SHARC+ DSP `LPSPI1` IPC Protocol

### 3.1 Hardware Assignment & Peripherals (Identical on MP-350 & MP-380)

| Resource | Address / Value | Notes |
|---|---|---|
| **SPI Instance** | **`LPSPI1` (`0x40394000`)** | Master mode, **SHARC+ ADSP-21573 DSP link** |
| **Baud Rate** | **33,000,000 bps** (`0x01F78A40`) | `CCM->CBCMR` (`0x400FC018`), `PODF=7` (`/8`) |
| **SPI Format** | 8-bit, **CPOL=0, CPHA=1**, MSB-first, PCS0 active-low | Verified at MP-350 `0x019D9A` / MP-380 `0x01FFE0` |
| **eDMA / DMAMUX** | `eDMA` `0x400E8000`, `DMAMUX` `0x400EC000` | `CHCFG[2] = 0x10E` (RX?), `CHCFG[18] = 0x10D` (TX?) |
| **NVIC IRQ** | **IRQ #2 (`DMA2_DMA18`)** (`0x0000859C` MP-350) | Clears CH2 (`0x239CC`) and CH18 (`0x214DC`) |
| **TX / RX Buffers** | TX = **`0x20200200`**, RX = **`0x20200000`** | OCRAM, **512 bytes (`0x200`)** each |
| **DSP_RESET GPIO** | **`GPIO3_IO27`** (`0x401C0000`, pin `0x1B`) | `0x330C` drives LOW (reset), `0x331C` drives HIGH (release) |
| **DSP_READY / BUSY GPIO** | **`GPIO1_IO16`** (`0x401B8000`, pin `0x10`) | Read by `0x9E0C` / `0x9E1C` (handshaking before TX and RX) |

> **Do not confuse with ESP32-PICO**: On MP-380 Stage, `lpspi.c` uses `dev=3` → `dtcm_rw[0x20004208 + 12] = 0x403A0000` (**`LPSPI4`**) at 8 MHz with `GPIO2_IO20` and `0x55AA` magic for `espcom.c` (Wi-Fi/BT/cloud). `spi size fail!` / `spi crc fail!` in MP-380 belong to `espcom.c`, **not** the SHARC+ DSP.

---

### 3.2 Packet Framing (Fixed 512-Byte Frame)

Implemented in MP-350 `0x02202C` (builder), `0x0220C4` (validator), and `0x003810` (chunked sender):

```
Offset     Size   Field           Encoding
------     ----   -----           --------
0x00       1      SOF             0xF0
0x01..0x02 2      Manufacturer    0x21, 0x25 (Hotone)
0x03       1      Reserved        0x00
0x04..0x07 4      Magic           "MP-d" (0x4D, 0x50, 0x2D, 0x64)
0x08       1      pkt_type        0x11 = boot/ping (0x30050001)
                                  0x12 = chunked IPC command (0x3810)
0x09..0x0C 4      cmd_id          uint32 little-endian (e.g. 0x30050001)
0x0D..0x10 4      payload_len     uint16 as 4 nibbles, LOW nibble first
                                  (0x200 - 0x16 = 0x01EA -> 0x0A, 0x0E, 0x01, 0x00)
0x11..0x1FA 490   payload_area    For pkt_type=0x12 (0x3810):
                                    [0x11..0x14] chunk_index (uint16, 4 nibbles LE)
                                    [0x15..0x1FA] up to 486 nibbles = 243 raw bytes,
                                                  LOW nibble first: (b & 0xF), (b >> 4)
                                  For pkt_type=0x11 (0x30050001):
                                    [0x11] arg & 0xF, [0x12] arg >> 4
0x1FB..0x1FE 4    checksum        16-bit additive byte sum over bytes [0x00..0x1FA],
                                  encoded as 4 nibbles LOW nibble first
0x1FF      1      EOF             0xF7
```

> **Note on nibble order**: The SHARC+ DSP SPI link encodes **LOW nibble first** `(b & 0x0F), (b >> 4)` — the **opposite** of `ht_sysex.py` (which encodes high nibble first).

Validator error codes written to `*(uint8_t*)0x20004118` by `0x0220C4`:
- `1`: byte 0 `!= 0xF0`
- `2`: bytes 1..2 `!= 0x21, 0x25`
- `3`: byte 3 `!= 0x00`
- `4`: bytes 4..7 `!= "MP-d"`
- `5`: `cmd_id` mismatch
- `6`: 16-bit additive checksum mismatch
- `7`: byte 511 `!= 0xF7`

---

### 3.3 Boot / Handshake Sequence (`audio.c` line `0xF7`, MP-350 `0x0046F0`)

To pass DSP initialization in the Unicorn MCU emulator:

1. **Release reset**: MCU drives `GPIO3_IO27` (`0x401C0000` bit 27) LOW (`0x330C`), delays, then HIGH (`0x331C`).
2. **Wait for `GPIO1_IO16`** (`0x401B8000` bit 16):
   - Before each SPI TX (`0x3810`), MCU polls `GPIO1_IO16 == 0` (timeout 3 ms).
   - After TX completes, MCU polls `GPIO1_IO16 == 1` (timeout 3 ms) before starting RX.
3. **Ping / Boot handshake (`0x3264(1)`)**:
   - MCU sends `512`-byte frame with `pkt_type = 0x11`, `cmd_id = 0x30050001`, `tx[0x11] = 1`, `tx[0x12] = 0`.
   - Delays 10 ms, reads `512`-byte RX frame.
   - Checks `0x220C4(rx, 0x30050001, 0x200)` **and** `rx[0x11] != 0`.
   - Retries up to 8,000 ms (`0x1F40`).
4. **Alive / Ready check (`0x32D8()`)**:
   - MCU sends `cmd_id = 0x3003000F`, payload length `1` byte (chunked, `pkt_type = 0x12`).
   - DSP responds with valid frame (`cmd_id = 0x3003000F`) and `rx[0x11] != 0` (ACK).
   - On timeout (> 8,000 ms), MCU retries reset loop up to **4 times** before `assert("0", "audio.c", 0xF7)`.
5. **Post-boot init (`0x2129C`)**: Sets DSP active flag `*(uint8_t*)0x20004119 = 1` (`0x32EC(1)`) and pushes initial preset (`0x30010002`).

#### Minimal ACK Frame Generator (for Unicorn DSP stub)

```python
def build_dsp_ack(cmd_id: int, pkt_type: int = 0x11, status: int = 1) -> bytes:
    buf = bytearray(0x200)
    buf[0:8] = b"\xF0\x21\x25\x00MP-d"
    buf[8] = pkt_type
    buf[9:13] = cmd_id.to_bytes(4, "little")
    plen = 0x200 - 0x16  # 0x01EA (490)
    for k in range(4):
        buf[13 + k] = (plen >> (4 * k)) & 0x0F
    buf[0x11] = status & 0x0F
    csum = sum(buf[0:0x1FB]) & 0xFFFF
    for k in range(4):
        buf[0x1FB + k] = (csum >> (4 * k)) & 0x0F
    buf[0x1FF] = 0xF7
    return bytes(buf)
```

Example header bytes for `0x30050001` boot ping ACK (`status = 1`):
```
F0 21 25 00 4D 50 2D 64 11 01 00 05 30 0A 0E 01 00 01 00 ... <csum_4nib> F7
```
Sum of bytes `[0x00..0x1FA]` = `0x02C5` → trailer: `05 0C 02 00 F7`.

Example header bytes for `0x3003000F` ready ACK (`pkt_type = 0x12`, `status = 1`):
```
F0 21 25 00 4D 50 2D 64 12 0F 00 03 30 0A 0E 01 00 01 00 ... <csum_4nib> F7
```

---

### 3.4 All 34 DSP IPC Commands (`0x300xxxxx`)

| Command ID | Payload Size (bytes) | MP-350 / MP-380 | Function / Role |
|---|---:|---|---|
| `0x30010002` | `0x648` (1,608) | Both (7 refs) | **Load full preset** (chain, routing, modules, params) |
| `0x30010004` | `0x004` (4) | Both | Single-word preset/bypass control |
| `0x30010006` | `0x006` (6) | Both | Short module/parameter update |
| `0x30010009` | `0x018` (24) | Both | Module block update (24 B) |
| `0x3001000A` | `0x07C` (124) | Both | Chain/routing/split config block |
| `0x3001000C` | `0x010` (16) | Both | Preset sub-block update (16 B, offset `+0x5DC`) |
| `0x3001000E` | `0x018` (24) | Both | Preset sub-block update (24 B, offset `+0x5EC`) |
| `0x30010010` | `0x01C` (28) | Both | Preset sub-block update (28 B, offset `+0x604`) |
| `0x30010012` | `0x028` (40) | Both | Preset sub-block update (40 B, offset `+0x620`) |
| `0x30010013` | `0x3004` (12,292) | Both | **Bulk transfer** (IR / NAM / ToneCatch bank) |
| `0x30010015` | `0x3004` (12,292) | Both | **Bulk transfer** (IR / NAM / ToneCatch bank) |
| `0x30010016` | `0x3004` (12,292) | Both | **Bulk transfer** (IR / NAM / ToneCatch bank) |
| `0x30020002` | `0x00A` (10) | Both | Global/audio config (10 B) |
| `0x30020004` | `0x01C` (28) | Both | Global/audio config (28 B) |
| `0x30020006` | `0x090` (144) | Both | Global EQ / IO config block |
| `0x30030002` | `0x002` (2) | Both | Control / state toggle (u16, e.g. bypass/tuner) |
| `0x30030003` | `0x004` (4) | Both | Float parameter / gain (`vcvt.f32.u32`) |
| `0x30030004` | `0x004` (4) | Both | Float parameter / level |
| `0x30030007` | `0x004` (4) | Both | Float parameter / level (`[0x2000CC20+0x10]`) |
| `0x30030008` | `0x004` (4) | Both | Float parameter / level (`[0x2000CC20+0x14]`) |
| `0x3003000D` | `0x010` (16) | Both | 8 × u16 block (e.g. metering / routing levels) |
| `0x3003000E` | variable | Both | Variable-length control / tempo / state write |
| `0x3003000F` | `0x001` (1) | Both | **DSP Ready / Alive check** (called in `audio.c` boot loop) |
| `0x30030010` | `0x070` (112) | Both | Status / query via `0x332C` (reads response) |
| `0x30040002` | `0x01C` (28) | Both | Looper / drum / control block (28 B) |
| `0x30040003` | `0x00A` (10) | Both | Tuner / control block (5 × u16 at `0x2000CC08`) |
| `0x30040004` | `0x002` (2) | Both | Short looper/drum trigger (u16) |
| `0x30040005` | `0x00C` (12) | Both | Looper/drum state block (12 B) |
| `0x30040006` | variable | Both | Query / readback via `0x332C` |
| `0x30040007` | variable | Both | Query / readback via `0x332C` |
| `0x30040008` | `0x004` (4) | Both | 32-bit control value |
| `0x30050001` | `0x200` (`pkt_type=0x11`) | Both | **Boot handshake / ping** (`audio.c` init) |
| `0x30050002` | `0x200` | **MP-380 only** | Extended Stage DSP handshake/status (100 ms delay) |
| `0x30080001` | — | Both | Special/service command |
| `0x30080080` | — | **MP-350 only** | MP-350-only preset/service constant |

---

## 4. Comparison with MIDI / USB SysEx (`gp150-htfw`)

- **`ht_packet.py` (updater protocol, CRC-8/0x07, init `0x00`)**: The exact 256-byte CRC-8/0x07 lookup table is present in **both** MP-350 (`file 0x0E71A0`) and MP-380 (`file 0x102A04`).
- **`ht_sysex.py` (editor protocol, CRC-8/0x31, `F0 7F <crc> ... F7`, high nibble first)**: The exact 256-byte CRC-8/0x31 lookup table is present in **MP-380 v1.7.0** (`file 0x102704`) but **absent** in MP-350 v1.4.0.
- **`MidiCore.c`**: Located at ITCM `0x023B87` (MP-350, USB MIDI name `"Ampero II MIDI"`, VID:PID `84EF:09D5` seen in tables) and ITCM `0x02A837` (MP-380, `"Ampero II Stage MIDI"`, `84EF:0C2F`). Both support DIN/USB/BT MIDI clock and channel routing (`SetMidiClock`, `SetMidiInSource`, `SetMidiOutUSBChannel`, etc.).
- **Key distinction**: The SHARC+ DSP `LPSPI1` protocol uses a **16-bit additive sum** and **low-nibble-first** encoding inside a fixed 512-byte frame (`0xF0 21 25 00 "MP-d"`), whereas both host SysEx protocols use CRC-8 (`0x07` or `0x31`) and high-nibble-first encoding.
