# Ampero II Stage (MP-380 V1.7.0) — ESP32-PICO & Host Comms Analysis

Generated and verified by [esp32_analyze.py](file:///C:/Users/warde/.gemini/antigravity/scratch/ampero2-emu/tools/esp32_analyze.py).

## 1. Key Findings Summary

- **Both ESP32 sections in `MP-380_V1.7.0.bin` are valid ESP-IDF `v4.4.8-dirty` images** targeting ESP32 silicon rev `3.00..3.99` (e.g., ESP32-PICO-V3-02), `DIO` flash mode, `80 MHz`, `16 MB` header setting, with valid trailing XOR checksums and SHA-256 hashes.
- **Physical host-to-ESP32 bus is `LPSPI4` (SPI), NOT LPUART.** `sec_00.bin` initializes `LPSPI4` (`0x403A0000`, driver index `3`) at **8 MHz** (`0x007A1200`) with 512-byte full-duplex DMA buffers and manual CS/IRQ GPIOs. `espdev.c` on both sides logs under the `SPI` tag and verifies packets with **CRC-16/MODBUS** (big-endian on wire).
- **LPUART is NOT used for ESP32.** `Drivers\LPUART\uart.c` is present in both MP-350 and MP-380, but `Drivers\esp32\espdev.c` / `espcom.c` route exclusively through `Drivers\LPSPI\lpspi.c` (index `3`, `LPSPI4`).
- **Wireless capabilities in `ESP32_APP` (`sec_21.bin`)** include:
  - **BLE MIDI** server & client (standard UUIDs `03B80E5A-EDE8-4B33-A751-6CE34EC4C700` / `7772E5DB-3868-4112-A1A9-F2669D106BF3`) + custom 16-bit service UUID `0x8001` in BLE advertising data.
  - **Bluetooth Classic A2DP Sink + AVRCP** (`A2DP`, `AVTG`, `AVRC`, SBC decoding, I2S audio output via `i2s_stream.c`).
  - **Wi-Fi STA** (`Ampero-II-Stage` netif hostname), HTTP/HTTPS client (`esp_http_client`, multipart uploads, mbedTLS root CA bundle), font downloads (`fonts_render.c` + external SPI flash), and OTA firmware downloads.
  - **miniLZO (LZO1X)** compression for Filter `4` (`networktrade.c` / `net_report.c`) payloads.
- **MP-350 V1.4.0** contains leftover shared ESP32 source references (`bluetooth.c`, `espcom.c`, `ESP32_APP`, `ESP32_DFU`, `Wifi Test`, `ESP32 VER:`), **no** `sec_20.bin`/`sec_21.bin` firmware sections, **no** `EspSysInit`, **no** `networktrade.c`, **no** `LPSPI\lpspi.c` driver string, and **no** SPI CRC/OTA protocol code.

---

## 2. ESP-IDF Image Headers & Segment Tables

### `esp_image_header_t` (common fields)

| Field | `sec_20.bin` (`ESP32_DFU`) | `sec_21.bin` (`ESP32_APP`) |
|---|---:|---:|
| File size | `219,040` bytes (`0x357A0`) | `1,653,360` bytes (`0x193A70`) |
| `magic` | `0xE9` | `0xE9` |
| `segment_count` | `5` | `5` |
| `spi_mode` | `2` (`DIO`) | `2` (`DIO`) |
| `spi_speed` / `spi_size` | `0xF` (`80 MHz`) / `4` (`16 MB`) | `0xF` (`80 MHz`) / `4` (`16 MB`) |
| `entry_addr` | `0x400812BC` | `0x400817E0` |
| `wp_pin` / `spi_pin_drv` | `0xEE` / `00 00 00` | `0xEE` / `00 00 00` |
| `chip_id` | `0x0000` (`ESP32`) | `0x0000` (`ESP32`) |
| `min_chip_rev` (`full` range) | `3` (`300..399`) | `3` (`300..399`) |
| `hash_appended` | `1` | `1` |
| Trailing XOR checksum (init `0xEF`) | calc `0xEC` == stored `0xEC` (**OK**) | calc `0x08` == stored `0x08` (**OK**) |
| Trailing SHA-256 | `239d2b43...74adfbf26` (**OK**) | `d36a0dc1...1fd4f308b` (**OK**) |
| Trailing extra bytes | `0` | `0` |

### `esp_app_desc_t` (at offset `0x20`, start of `seg[0]`)

| Field | `sec_20.bin` | `sec_21.bin` |
|---|---|---|
| `magic_word` | `0xABCD5432` | `0xABCD5432` |
| `secure_version` | `0` | `0` |
| `project_name` | `ESP32_DFU` | `ESP32_APP` |
| `version` | `V1.0.0` | `V1.0.3` |
| `date` / `time` | `Jan 13 2025` / `10:33:09` | `Aug 28 2025` / `11:22:25` |
| `idf_ver` | `v4.4.8-dirty` | `v4.4.8-dirty` |
| `app_elf_sha256` | `2d4800821f8122152644499ac242497ee46e729ebfd7baa296249526a529eb66` | `8c70f4a73faaa099f99359628c0bfc89e845efbab36b14dc70f3db9a0edd14e8` |

*(Note: raw byte pattern `0xABCD5432` also appears inside IROM data tables at `sec_20.bin+0x10BC8` and `sec_21.bin+0xDEF80`, which are false positives.)*

### Segment Tables

**`sec_20.bin` (`ESP32_DFU V1.0.0`):**

| # | `load_addr` | `data_len` | File Range | Region |
|---:|---:|---:|---|---|
| 0 | `0x3F400020` | `44,112` (`0x00AC50`) | `0x000020..0x00AC70` | `DROM` (flash rodata) |
| 1 | `0x3FFB0000` | `7,216` (`0x001C30`) | `0x00AC78..0x00C8A8` | `DRAM` (internal) |
| 2 | `0x40080000` | `14,184` (`0x003768`) | `0x00C8B0..0x010018` | `IRAM` (internal) |
| 3 | `0x400D0020` | `116,496` (`0x01C710`) | `0x010020..0x02C730` | `IROM` (flash text) |
| 4 | `0x40083768` | `36,928` (`0x009040`) | `0x02C738..0x035778` | `IRAM` (internal) |

**`sec_21.bin` (`ESP32_APP V1.0.3`):**

| # | `load_addr` | `data_len` | File Range | Region |
|---:|---:|---:|---|---|
| 0 | `0x3F400020` | `333,652` (`0x051754`) | `0x000020..0x051774` | `DROM` (flash rodata) |
| 1 | `0x3FFBDB60` | `21,248` (`0x005300`) | `0x05177C..0x056A7C` | `DRAM` (internal) |
| 2 | `0x40080000` | `38,292` (`0x009594`) | `0x056A84..0x060018` | `IRAM` (internal) |
| 3 | `0x400D0020` | `1,173,980` (`0x11E9DC`) | `0x060020..0x17E9FC` | `IROM` (flash text) |
| 4 | `0x40089594` | `86,084` (`0x015044`) | `0x17EA04..0x193A48` | `IRAM` (internal) |

---

## 3. `ESP32_APP` (`sec_21.bin`) & `ESP32_DFU` (`sec_20.bin`) Capabilities

### Custom Components

- **`ESP32_DFU` (`sec_20.bin`)**:
  - `./components/filesys/file.c`
  - `/./components/device/spi.c` (SPI slave transport)
  - `/./components/espcom/espcom.c`, `/./components/espcom/espdev.c`
  - `/./components/system/sys_report.c` (Local & Wi-Fi OTA, MD5 check, `ota0`/`ota1` partition switching, reboot)
- **`ESP32_APP` (`sec_21.bin`)**:
  - `./components/filesys/file.c`, `/./components/filesystem/filesystem.c`
  - `/./components/device/spi.c`
  - `/./components/espcom/espcom.c`, `/./components/espcom/espdev.c`
  - `/./components/ext_spi_flash/ext_spi_flash.c` (external SPI flash for downloaded fonts/firmware staging)
  - `/./components/fonts_render/fonts_render.c` (font download & rendering support)
  - `/./components/i2s_stream/i2s_stream.c` (BT A2DP audio output)
  - `/./components/minilzo/minilzo.c` (LZO1X compression/decompression)
  - `/./components/network/net_report.c` (Wi-Fi STA, HTTP/HTTPS requests, font/fw downloads)
  - `/./components/system/sys_report.c` (version report, firmware update trigger, restart)
  - `/./components/wthread/wthread.c`

### BLE GATT / Advertising & BT Classic

- **Advertising payload (`sec_21.bin` @ `0x079FC`)**:
  `02 01 06 03 03 01 80 11 06 00 c7 c4 4e e3 6c 51 a7 33 4b e8 ed 5a 0e b8 03`
  - AD `0x01` Flags: `0x06` (LE General Discoverable, BR/EDR Not Supported)
  - AD `0x03` Complete 16-bit Service UUIDs: **`0x8001`**
  - AD `0x06` Incomplete 128-bit Service UUIDs: **`03B80E5A-EDE8-4B33-A751-6CE34EC4C700`** (BLE MIDI Service)
- **BLE MIDI GATT Database (`sec_21.bin` @ `0x07C46..0x07C6D`)**:
  - Service UUID (LE bytes @ `0x07C56` and `0x07A05`): `03B80E5A-EDE8-4B33-A751-6CE34EC4C700`
  - Characteristic UUID (LE bytes @ `0x07C46`): `7772E5DB-3868-4112-A1A9-F2669D106BF3`
  - Descriptors/declarations present: `0x2800` (Primary Service), `0x2803` (Characteristic), `0x2902` (CCCD).
  - Supports **both** BLE MIDI Server (`BLES`) and BLE MIDI Client (`BLEC`, `ble_client_midi_event_handler`).
- **BT Classic**: A2DP Sink (`A2DP`, SBC codec, sample rate/channel callbacks -> `i2s_stream.c`) and AVRCP Target/Controller (`AVTG`, `AVRC` passthrough & metadata).
- **Dynamic Naming**: Both `BTC_GAP` (`BT NAME: %s`, `btc_name_set`) and `BLE_GAP` (`BLE NAME: %s`, `ble_gap_name_set`) are set at runtime by the MIMXRT1052 host.

### Wi-Fi, HTTP & DFU/OTA

- **Wi-Fi**: STA mode (`sta_netif`), hostname string `Ampero-II-Stage` (`sec_21.bin` @ `0x3FAA1`), scan/connect/reconnect/abort commands. (Note: `.rodata` around `0x0907F` contains hardcoded developer test AP SSID/password literals; values are intentionally omitted here.)
- **HTTP Endpoints in `sec_21.bin`**:
  - `http://hctestapi.hotoneaudio.com.cn/api/v1/lowerComputer/uploadSpecialFile` (multipart `form-data` upload, `application/octet-stream`, filename `"%d&%d&%d&%d&%d"` — matches host log `filter:%d, cnt:%d, size:%d, Sid:%d,%d,%d,%d,%d`)
  - `http://httpbin.org/get` (shell connectivity test)
- **HTTP client features (`NET_REQ` / `NET_DL`)**: `application/json`, `application/x-www-form-urlencoded`, `multipart/form-data`, `application/octet-stream`, `application/xml`, image/audio/video MIME types, MD5 verification on downloaded fonts and firmware images, bundled mbedTLS root CAs.
- **Debug Shell**: Interactive UART console (`shell`) with commands: `version`, `wifi`, `hostname`, `http`, `md5`, `spiFlash`, `flash`, `task`, `help`, `cmds`, `vars`, `keys`, `users`, `clear`, `setVar`.
- **`ESP32_DFU` (`sec_20.bin`) OTA flow**:
  - `ESP32_APP` checks update command, switches boot partition/restart (`set enter update and restart`) into `ESP32_DFU`.
  - `ESP32_DFU` receives firmware over SPI (Local OTA, 4 KiB blocks) or reads staged Wi-Fi OTA from external SPI flash (`ext_flash`), verifies MD5 (`FILE MD5` vs `CALC MD5`), writes `ota0`/`ota1` partition (`esp_ota_begin`/`esp_ota_end`/`esp_ota_set_boot_partition`), checks `update firmware version`, and reboots back into `ESP32_APP`.

---

## 4. MIMXRT1052 ↔ ESP32-PICO Communication Protocol

Analyzed from `firmware/mp380_v1.7.0/sec_00.bin` (note: first `0x40000` bytes have a `0x1C`-byte header before the ITCM vector table, so `VA = file_off - 0x1C`).

### 4.1 Hardware Bus & Pinmux (`0x00E0D4`, `0x00E528`, `0x00E646`)

| Signal | MIMXRT1052 Register / Pad | Mux / Config | Function |
|---|---|---|---|
| **Bus** | **`LPSPI4`** (`0x403A0000`, index `3`) | **8 MHz** (`0x007A1200`), 512 B transfers | Full-duplex master↔slave |
| `LPSPI4_SDO` | `GPIO_B1_05` (`0x401F8190` = `0x11`, DAISY `0x401F8524` = `1`) | ALT1, pad `0x0001B0B0` | MOSI (host → ESP32) |
| `LPSPI4_SDI` | `GPIO_B1_06` (`0x401F8194` = `0x11`, DAISY `0x401F8528` = `1`) | ALT1, pad `0x0001B0B0` | MISO (ESP32 → host) |
| `LPSPI4_SCK` | `GPIO_B1_07` (`0x401F8198` = `0x11`, DAISY `0x401F8520` = `1`) | ALT1, pad `0x0001B0B0` | SCLK (8 MHz) |
| `CS` (manual) | `GPIO_B1_04` (`0x401F818C` = `0x15`) → **`GPIO2_IO20`** (`0x401BC000` pin 20) | ALT5 GPIO, active-LOW | Driven LOW before SPI xfer, HIGH in completion CB (`0x00E73C`) |
| `DATA_READY` | `GPIO_AD_B1_02` (`0x401F8104` = `0x15`) → **`GPIO1_IO18`** (`0x401B8000` pin 18) | ALT5 GPIO input | Polled via `GPIO1->DR` bit 18 (`0x00E646`); if HIGH and TX idle, host clocks 512 B read |
| `CTRL` | `GPIO_AD_B1_03` (`0x401F8108` = `0x15`) → **`GPIO1_IO19`** (`0x401B8000` pin 19) | ALT5 GPIO | Configured alongside `GPIO1_IO18` |

- DMA buffers: TX at `0x20203DEC` (`512` B), RX at `0x20203FEC` (`512` B).
- State machine (`0x20004448`): `0` = idle, `1` = SPI DMA in flight, `2` = post-transfer cooldown (`50` ticks via `0x00E768`).
- `espcom` TX ring buffer: SDRAM `0x809836C0` (capacity `0x1FFFA` = `131,062` B); RX reassembly buffer: SDRAM `0x809A36C0`; timeout: `15,000` ms (`0x3A98` at `0x00E302`).

### 4.2 Layered Packet Framing

1. **Layer 1 — SPI Frame (`512` bytes fixed, `0x00E5B4` / `0x00E710`)**
   ```text
   [0..1]   uint16_t payload_len   (LE, 0..508 / 0x01FC; 0 = poll/empty)
   [2..3]   uint16_t crc16         (CRC-16/MODBUS of bytes [4..4+payload_len-1], BIG-ENDIAN on wire)
   [4..511] uint8_t  payload[508]
   ```
   *CRC-16 verification*: Host function `0x00A0F4` uses split lookup tables at file offsets `0x102804` / `0x102904` (same table in `sec_21.bin` @ `0x07295`). For `"123456789"`, `0x00A0F4` returns `0x374B`, stored LE as wire bytes `4B 37` = big-endian standard CRC-16/MODBUS (`0x4B37`).

2. **Layer 2 — Fragmentation & ACK (`espcom.c` `0x00E32C..0x00E4A4`)**
   - **ACK frame**: `byte[0] == 0xFA` clears the waiting-for-ACK flag (`[0x2001AC5C + 0x439] = 0`).
   - **Data fragment frame**:
     ```text
     [0]      uint8_t  magic = 0xF5
     [1]      uint8_t  seq           (wrapping mod 256)
     [2..3]   uint16_t total_len     (LE, full inner packet length)
     [4..5]   uint16_t frag_offset   (LE, offset into reassembly buffer)
     [6..]    uint8_t  chunk[]       (up to 0x1F6 = 502 bytes per SPI frame)
     ```

3. **Layer 3 — Filter Dispatch (`espcom.c` `0x00E194` / `0x00E1BC`)**
   ```text
   [0..1]   uint16_t magic = 0x55AA  (LE -> wire bytes AA 55)
   [2..3]   uint16_t data_len        (LE)
   [4]      uint8_t  filter          (0..7; callback table at 0x2001AC5C)
   [5]      uint8_t  reserved        (0x00)
   [6..]    uint8_t  msg[data_len]
   ```

4. **Layer 4 — Message Header (all filters)**
   ```text
   [0]      uint8_t  cmd
   [1]      uint8_t  sub / ack / type
   [2..3]   uint16_t body_len        (LE)
   [4..]    uint8_t  body[body_len]
   ```

### 4.3 Registered Filters & Command IDs

`EspSysInit` (`0x00F0F4`, called from `0x04BAE2`) registers exactly **3** filters:

| Filter | Module | Callback | Notes |
|---:|---|---|---|
| **`0`** | `SYS` (`sys_report`) | `0x00E8F9` | System info, version check, DFU/OTA, restart (`cmd 0..5`) |
| **`1`** | `BT/BLE` (`bluetooth.c`) | `0x0079B9` | BT Classic & BLE MIDI control (`cmd 0x00..0x13`, 20 jump-table entries) |
| **`4`** | `NET` (`networktrade.c`) | `0x0111C9` | Wi-Fi & HTTP trade; **LZO1X-compressed** (`0x00B414`, 128 KiB temp buffer) |

**Filter `0` (`SYS`) Commands:**
- **Host → ESP32 boot handshake** (`0x00F0AC`, sent immediately after registering filters):
  - `[cmd=0x01, sub=0x00, len=0x0004, body=00 00 00 00]` — request running APP info
  - `[cmd=0x01, sub=0x01, len=0x0004, body=00 00 00 00]` — request secondary/DFU info
- **Host → ESP32 control**:
  - `cmd=0x00, sub=0x5A, len=4, body=0` — restart ESP32 (`0x00E862`)
  - `cmd=0x06, sub=0x01, len=4, body=0` — query/trigger (`0x00F17A`)
  - `cmd=0x07, sub=0x01, len=4, body=0` — query/trigger (`0x00F19E`)
- **ESP32 → Host `sys_cb` (`0x00E8F8`)**:
  - `cmd=0x01` (`sub=0` running info / `sub=1` secondary info): copies `52` bytes into `esp_sys_info` (`0x2001ABEC`):
    - `body[1]` → `esp_sys_info+0x6F` (flag; `sub=0` only)
    - `body[4..7]` (`uint32_t`) → `+0x04` (`sub=0`) / `+0x38` (`sub=1`)
    - `body[8..23]` (`char[16]`) → `+0x08` (`sub=0`) / `+0x3C` (`sub=1`) — **checked against `"ESP32_DFU"`, `"ESP32_APP"`, `"ESP32_MP-380"`** (`0x00F238`, `0x00F2AC`)
    - `body[24..39]` (`char[16]`) → `+0x18` (`sub=0`) / `+0x4C` (`sub=1`)
    - `body[40..55]` (`char[16]`) → `+0x28` (`sub=0`) / `+0x5C` (`sub=1`)
    - On `sub=0`: sets `esp_sys_info+0x00 = 1` (ready) and `+0x6E = 0`.
  - `cmd=0x02` (`sub=1`): OTA header ACK (`0x5A5A` = partition write OK, `0xA5A5` = error, or `16`-byte update geometry `fwid/ack/crc/base/size`).
  - `cmd=0x03`: OTA completion (`body[0]==1` → complete, triggers restart if `update_state==2`; else fail).
  - `cmd=0x04`: OTA 4 KiB (`0x1000`) block data request (`offset`, `size`, `status==1`).
  - `cmd=0x05`: status byte → `esp_sys_info+0x03`.

**Filter `1` (`BT/BLE`) TX Commands observed in `bluetooth.c` (`espcom_send(1, ...)`):**
- `0x04` (sub `0`, u32 arg @ `0x6912`)
- `0x0A` (sub `0`, u32 arg @ `0x7838`)
- `0x10` (sub `0`, u32 `1` or `0` @ `0x77A2`, `0x7802`)
- `0x11` (sub `0`, u32 `0` @ `0x758E`, `0x76E2`, `0x77CE`)
- `0x12` (sub `0`, u32 `0` @ `0x764E`, `0x77E8`)
- Variable-length payload commands (e.g., `len=0x68` @ `0x7610`, dynamic @ `0x6964`, `0x78D4`, `0x7948`)

---

## 5. Unicorn Emulator Stub Specification

To boot MP-380 `sec_00.bin` cleanly with zero timeouts (`esp communication timeout`) or CRC errors (`spi crc fail!`):

1. **GPIO stubs**:
   - `GPIO1_IO18` (`0x401B8000` DR bit 18): return `0` when the ESP32 stub TX queue is empty, `1` when a response 512 B frame is queued.
   - `GPIO2_IO20` (`0x401BC000` pin 20): track as SPI CS (active-LOW).
2. **`LPSPI4` (`0x403A0000`) stub**:
   - Complete 512-byte transfers immediately and invoke the DMA/transfer completion callback (`0x00E73C`) so state transitions `1 → 2 → 0`.
   - When receiving a host 512 B frame with `payload_len > 0`:
     - Verify CRC-16/MODBUS (big-endian in `bytes[2..3]`).
     - Parse `0xF5` fragment(s); queue a 1-byte `0xFA` ACK frame (inside a 512 B SPI frame with valid CRC-16) and raise `GPIO1_IO18 = 1` so `espcom` clears the 15 s ACK timeout timer immediately.
3. **Handshake responses on Filter `0` (`SYS`)**:
   - On receiving `cmd=0x01, sub=0x00`, queue a valid `0xF5` → `0x55AA` (filter `0`) reply with `cmd=0x01, sub=0x00, body_len=0x38` (56 bytes):
     - `body[0..3] = 00 01 00 00`
     - `body[4..7] = 00 00 00 00`
     - `body[8..23] = b"ESP32_APP".ljust(16, b"\x00")` (marks ESP32 as running normal app, **not** DFU)
     - `body[24..39] = b"V1.0.3".ljust(16, b"\x00")`
     - `body[40..55] = b"Aug 28 2025".ljust(16, b"\x00")`
   - On receiving `cmd=0x01, sub=0x01`, send the same structure with `sub=0x01`, `body[8..23] = b"ESP32_DFU".ljust(16, b"\x00")`, `body[24..39] = b"V1.0.0".ljust(16, b"\x00")`, `body[40..55] = b"Jan 13 2025".ljust(16, b"\x00")`.
4. **Filter `1` (`BT/BLE`) & Filter `4` (`NET`)**:
   - Simply return `0xFA` ACK for any outgoing `0xF5` frame; no asynchronous events are required for basic boot/UI/DSP emulation.
   - If mocking Filter `4` HTTP replies later, wrap the message payload with LZO1X compression.

---

## 6. MP-350 V1.4.0 Comparison

| Indicator | MP-380 V1.7.0 `sec_00.bin` | MP-350 V1.4.0 `sec_00.bin` |
|---|---:|---:|
| `sec_20.bin` / `sec_21.bin` in firmware package | Yes (`ESP32_DFU` + `ESP32_APP`) | **No** |
| `EspSysInit` | Yes (`0x00F0F4`, called at `0x04BAE2`) | **0** hits |
| `LPSPI\lpspi.c` / `spi crc fail` | Yes | **0** hits |
| `networktrade.c` | Yes (2 hits) | **0** hits |
| `esp32 fw write` / `ESP32_MP-` | Yes | **0** hits |
| `bluetooth.c` / `espcom.c` | Yes | 1 hit each (shared BSP remnant) |
| `ESP32_APP` / `ESP32_DFU` | Yes | 1 hit each (shared BSP remnant) |
| `Wifi Test` / `ESP32 VER:` | Yes | 2 / 1 hits (shared UI/factory test strings) |
| `LPSPI4` base (`0x403A0000`) refs | 4 hits | 2 hits (SDK peripheral table only) |

**Conclusion**: MP-350 V1.4.0 does **not** ship ESP32 firmware or the active `EspSysInit` / `LPSPI4` / `networktrade` stack; its sparse `espcom.c` / `bluetooth.c` / `Wifi Test` strings are leftover shared codebase remnants from the MP-300/350/380 platform.
