# Ampero II / II Stage — Factory IR (`sec_01.bin`) & Preset (`sec_02.bin`) Formats

Verified across firmware packages in `firmware/`:
- **Ampero II Stomp (`MP-300_V2.5.0`)**: `sec_01.bin` (246,720 B), `sec_02.bin` (101,376 B)
- **Ampero II (`MP-350_V1.4.0`)**: `sec_01.bin` (246,720 B), `sec_02.bin` (126,976 B)
- **Ampero II Stage (`MP-380_V1.7.0`)**: `sec_01.bin` (246,720 B), `sec_02.bin` (128,000 B)

All three models share the **exact same** `sec_01.bin` binary (CRC32 `0xea0e35a1`, HTFW section CRC `0x0edb`) and the **exact same** 1,024-byte block container + 8,700-byte (`0x21FC`) decompressed preset record structure in `sec_02.bin`.

---

## 1. Factory Impulse Responses — `sec_01.bin`

### 1.1 Container Layout

`sec_01.bin` is **uncompressed raw PCM** — a flat array of **30 fixed-size records** (`30 × 8,224 = 246,720 bytes`).

```c
// Total record size: 8,224 bytes (0x2020) — matches literal 0x2020 in sec_00.bin
struct HotoneFactoryIR {
    char    name[32];        // +0x0000: NUL-padded ASCII (max 31 chars + '\0')
    int32_t samples[2048];   // +0x0020: 24-bit signed PCM, sign-extended to int32_le
};
```

### 1.2 Verified Audio Format

| Property | Value | Evidence |
|---|---|---|
| Compression | **None** (raw PCM) | Direct waveform decay & full-scale bounds |
| Record count | **30** (10 acoustic/bass + 20 Celestion) | `246,720 / 8,224 = 30.0` exact |
| Record stride | **8,224 bytes (`0x2020`)** | Referenced as `0x2020` in `sec_00.bin` (`0x07adb4`, `0x07af28`, `0x085708`) |
| Sample format | **24-bit signed integer** sign-extended in `int32_le` | Global min `-8,388,608` (`-2^23`), max `+8,388,607` (`2^23 - 1`) |
| Samples per IR | **2,048** | `(8,224 - 32) / 4 = 2,048` |
| Sample rate | **44,100 Hz** | `sec_00.bin` has 8 `float32(44100.0)` hits (`0x47f1c`, `0x484b8`, `0x48a54`, `0x48ff0`, `0x75c18`, `0x761b4`, `0x78150`, `0x786f4`) and 0 hits for 48,000 / 96,000 / 88,200 / 22,050 Hz |
| Duration | **46.44 ms** | `2048 / 44100` |
| Preset ID mapping | `effect_alg_id = 60 + index` (category `10` = `IR`) | Verified across MP-350/MP-380 (`AC Sim` uses `60..65`; `Ampero II` uses `89` = V30 4x12) |

### 1.3 IR Groups & Signal Characteristics

- **Entries `0..9` (10 Acoustic / Bass Body IRs)**:
  - Names: `Dreadnought 1`, `Dreadnought 2`, `Orchestal` (verbatim typo in binary), `Jumbo`, `Hum Bird`, `Auditorium`, `Classical`, `Mandolin`, `Fretless Bass`, `Double Bass`.
  - Peak: `0.00 dBFS` (except Classical `-0.11 dBFS`), RMS `-13.59` to `-22.51 dBFS`, DC `< 0.0017`.
  - Tail: completely zero-padded (≥100 trailing zero samples; last 128-sample RMS = `-240 dBFS`).
- **Entries `10..29` (20 Celestion Guitar Cabinet IRs)**:
  - Names truncated to 31 chars in the 32-byte field (e.g., `Cel Blue 112 C Hi-Gn All Celest`, `V30 412 C Hi-Gn All Celestion`).
  - Peak: `-0.12` to `-1.02 dBFS`, loudness-matched RMS `-25.70` to `-26.18 dBFS`, DC `< 0.00022`.
  - All peaks land at sample index **10**; natural tail decay sits at `-52.8` to `-58.5 dBFS` over the final 128 samples.
  - Note: `sec_00.bin` (`algorithmParaNameConstDataIR.c` at `0x455070`) stores shorter UI display names in a different menu order than the raw flash table order in `sec_01.bin`.

Exported as 30 bit-exact **24-bit / 44.1 kHz mono PCM WAV** files plus `manifest.json` in `firmware/extracted_irs/`.

---

## 2. Factory Presets — `sec_02.bin`

### 2.1 Outer Block Container (1,024 bytes per preset)

`sec_02.bin` is a flat array of fixed **1,024-byte (`0x400`) flash blocks**, one per factory preset. Unused bytes after the compressed payload are filled with erased-flash `0xFF`.

```c
// Offset 0x0000..0x03FF (1,024 bytes)
struct PresetFlashBlock {
    uint32_t block_version;     // +0x00: Always 0 across all 348 presets
    uint32_t compressed_len;    // +0x04: Byte length of LZO1X payload
    uint32_t crc32;             // +0x08: Standard IEEE CRC32 of payload[0..compressed_len]
    uint32_t reserved[2];       // +0x0C: Always {0, 0}
    uint8_t  payload[];         // +0x14: LZO1X-1 compressed preset struct (8,700 B uncompressed)
    // padded with 0xFF through +0x3FF
};
```

**Verification:** **348 / 348** blocks across MP-300 (99), MP-350 (124), and MP-380 (125) pass IEEE CRC32 (`zlib.crc32(blk[0x14 : 0x14 + plen])`) and decompress via **LZO1X-1** to **exactly 8,700 bytes (`0x21FC`)**.

### 2.2 Cross-Model Comparison

| Field / Metric | Ampero II Stomp (`MP-300 v2.5.0`) | Ampero II (`MP-350 v1.4.0`) | Ampero II Stage (`MP-380 v1.7.0`) |
|---|---|---|---|
| `sec_02.bin` size | 101,376 B (`99 × 1024`) | 126,976 B (`124 × 1024`) | 128,000 B (`125 × 1024`) |
| Factory preset count | **99** | **124** | **125** |
| Compressed payload size | 437–572 B (avg 498.3 B) | 455–832 B (avg 555.8 B) | 446–916 B (avg 565.3 B) |
| Decompressed record size | **8,700 B (`0x21FC`)** | **8,700 B (`0x21FC`)** | **8,700 B (`0x21FC`)** |
| `struct_version` (`+0x00`) | `2` | `2` | `2` |
| Active scenes (bypass & BPM) | **3** (98 presets use 1 bypass row, 1 uses 3; all 99 populate 3 BPM/vol slots) | **4** (all 124 populate scenes 0..3; scene 4 is `0xFF`) | **5** (all 125 populate scenes 0..4) |
| Custom scene names (`0x2176`) | 0 / 99 | 1 / 124 (`Ampero II`: `Scene 1..4`) | 21 / 125 (`Scene 1..5`) |
| BPM range | 100–160 | 67–160 | 67–160 |
| `ctrl_enabled` max index (`0x1F90`) | 7 | 4 | 8 |
| Effect categories used | `{0,1,3,4,5,6,7,8,9,10,11,12}` | `{0,1,3,4,5,6,7,8,9,10,11,12}` | `{0,1,3,4,5,6,7,8,9,10,11,12}` |

### 2.3 Decompressed Preset Struct (`0x0000..0x21FB`, 8,700 bytes)

All multi-byte integers and IEEE-754 floats are **little-endian**. Empty/unused fields are filled with `0xFF` (note that `float32` `0xFFFFFFFF` decodes as `NaN`).

| Offset | Size | Type | Field & Description |
|---|---|---|---|
| `0x0000` | 4 | `uint32_t` | `struct_version` — always `2` |
| `0x0004` | 97 | `char[97]` | `name` — NUL-padded ASCII preset name (`0x0004..0x005A` zeros; observed max len = 16 chars; `0x005B..0x0064` are `0x00` or `0xFF` flags/padding) |
| `0x0065` | 6 | `uint8_t[6]` | `chain_meta` — chain/routing header (`0x65`: 0..9, `0x66`: 0..11, `0x67`: 2..12, `0x68`: 0..2, `0x69`: 0..5, `0x6A`: 0 or 2) |
| `0x006B` | 5 | `uint8_t[5]` | `io_node_ids` — Input/Splitter/Mixer/Output node IDs (e.g., `[12, 32, 33, 13, 0xFF]` on MP-350, `[12, 32, 33, 0xFF, 13]` on MP-380) |
| `0x0070` | 19 | `uint8_t[19]` | `chain_io_flags` — Chain A/B I/O routing bytes (`0x0F`, `0x10`, `0x11`, `0x12`, `0x00`, `0xFF`) |
| `0x0083` | 12 | `uint8_t[12]` | `slot_order` — permutation of `0..11` giving the signal-chain execution order |
| `0x008F` | 2 | `uint8_t[2]` | Reserved/padding (`0x00` or `0xFF`) |
| `0x0091` | 12 | `uint8_t[12]` | `slot_position_map` — dual-chain/display slot placement (`0..11`, `0x0F` = split/mix node, `0xFF` = empty) |
| `0x009D` | 3 | `uint8_t[3]` | Reserved/padding (`0x00` or `0xFF`) |
| `0x00A0` | 56 | `uint32_t[14]` | `slot_effect_id[14]` — 12 active slots + 2 reserved. Packed as `(category_id << 24) \| algorithm_id`; `0xFFFFFFFF` = empty |
| `0x00D8` | 7,000 | `float[5][14][25]` | `scene_params` — **5 scenes × 14 slots × 25 `float32` parameters** (`1,400 = 0x578` bytes per scene; `100 = 0x64` bytes per slot). Slots 12..13 are unused (`0x00`/`0xFF`) |
| `0x1C30` | 70 | `uint8_t[5][14]` | `scene_slot_enable` — per-scene slot bypass state (`1` = ON, `0` = OFF, `0xFF` = empty/unused scene) |
| `0x1C76` | 10 | `uint16_t[5]` | `scene_patch_vol` — per-scene patch level (`0..100`, `0xFFFF` = unused) |
| `0x1C80` | 10 | `uint16_t[5]` | `scene_bpm` — per-scene tempo in BPM (`67..160` observed, `0xFFFF` = unused) |
| `0x1C8A` | 6 | `uint8_t[6]` | `scene_active[5]` + 1B pad (`1` = enabled, `0` = disabled, `0xFF` = unavailable on model) |
| `0x1C90` | 408 | `uint8_t[408]` | Routing/topology flags — `0x1C92..0x1C96` holds only two modes across MP-350: `[5,0,2,0,0]` (standard/series) and `[6,0,0,0,3]` (parallel/dual) |
| `0x1E28` | 360 | `struct` | EXP pedal / Split-Mixer / Input-Output level blocks (includes float clusters at `0x1E30`, `0x1E5C`, `0x1E84`, and `float[12]` at `0x1F10..0x1F3F` defaulting to `100.0`) |
| `0x1F90` | 8 | `uint8_t[8]` | `ctrl_enabled[8]` — CTRL/footswitch active flags (`1`/`0`/`0xFF`) |
| `0x1F98` | 98 | `uint8_t[7][14]` | `ctrl_slot_map` — 7 CTRL/footswitch entries × 14 chain slots (`1` = toggles slot) |
| `0x1FFA` | 30 | `uint8_t[30]` | Non-slot / preset-level scene-override active-low bitmask (`0x2008..0x2017` observed) |
| `0x2018` | 350 | `uint8_t[14][25]` | `param_scene_link` — active-low bitmask per slot/param (`1` = linked across scenes, bit `s` = `0` = overridden in scene `s`; verified **112/137** exact matches against scene value diffs on MP-350, with remaining diffs being parameters tweaked and returned to Scene 0's value) |
| `0x2176` | 40 | `char[5][8]` | `scene_names` — 5 NUL-terminated ASCII scene names (`"Scene 1"`..`"Scene 5"`, `0xFF` if unused) |
| `0x219E` | 94 | `uint8_t[94]` | Trailing reserved / MIDI PC-CC table (all `0x00`/`0xFF` in factory presets; repeating `0xFF 0x00 0x00` pattern in `Ampero II`) |

*Byte accounting check:* `0x219E + 94 = 0x21FC = 8,700 bytes` exact.

### 2.4 Effect Category IDs (`slot_effect_id >> 24`)

Verified across all 348 factory presets and cross-referenced with `algorithmParaNameConstData*.c` strings in `sec_00.bin`:

| ID | Hex | Category | Notes / Parameter Signature |
|---|---|---|---|
| 0 | `0x00` | `DYN` | Noise Gate (`alg=29`), Gate (`alg=27`), Compressor (`alg=3`), Boost |
| 1 | `0x01` | `FREQ` | Combined Filter / Pitch / EQ (`alg=67` = graphic EQ `[-12..+12 dB]`, `alg=53` = parametric EQ, `alg=42` = pitch/harmonizer) |
| 2 | `0x02` | *(unused)* | Not used in any MP-300/350/380 factory preset |
| 3 | `0x03` | `DRV` | Overdrive / Distortion / Fuzz |
| 4 | `0x04` | `MOD` | Chorus / Flanger / Phaser / Tremolo / Vibe |
| 5 | `0x05` | `WAH` | Expression Wah (typically bypassed with `[50, 50, 50, 100]`) |
| 6 | `0x06` | `VOL` | Volume Pedal (`alg=3` only, `[0..100]`) |
| 7 | `0x07` | `AMP` | Guitar / Bass Amp models (48 unique models used, max `alg=133`) |
| 8 | `0x08` | `PREAMP` | Preamp models (`alg=118`, `alg=125` Acoustic Preamp) |
| 9 | `0x09` | `CAB` | Built-in Cabinet simulations (50 unique models; Low/High Cut `19..20001 Hz`) |
| 10 | `0x0A` | `IR` | Factory IRs (`alg = 60..89` → `sec_01.bin[alg - 60]`) |
| 11 | `0x0B` | `DLY` | Delay effects (18 unique models used) |
| 12 | `0x0C` | `RVB` | Reverb effects (11 unique models used) |

### 2.5 Exact `Pop Drive` Diff: MP-350 vs MP-380

Preset index `1` (`"Pop Drive"`) is identical in both models except for **784 bytes**, all corresponding to **Scene 4** (`sc = 4`, the 5th scene added on Ampero II Stage) plus minor MP-380 routing slot padding:
- `0x006F..0x0071`, `0x0078..0x0079`, `0x007F`: `io_node_ids` / `chain_io_flags` (`0xFF` on MP-350 → `0x0D..0x11` on MP-380)
- `0x17E4..0x197B` (408 B), `0x198C..0x1993`, `0x19D8..0x19E3`, `0x1A3C..0x1B67`: Scene 4 slot parameters (`0xFF` on MP-350 → copied/valid floats on MP-380)
- `0x1C6A..0x1C73` (10 B): Scene 4 `scene_slot_enable`
- `0x1C7E..0x1C7F` (2 B): Scene 4 `scene_patch_vol` (`0xFFFF` → `40`)
- `0x1C88..0x1C89` (2 B): Scene 4 `scene_bpm` (`0xFFFF` → `120`)
- `0x1C8E` (1 B): Scene 4 `scene_active` (`0xFF` → `0`)
- `0x1F94..0x1F96`, `0x1FD0..0x1FF7`: MP-380 extra CTRL rows (`0xFF` → `0x00`/`0x01`)

---

## 3. Reproducing the Extraction

```powershell
python tools\extract_presets_irs.py
```

Outputs:
- `firmware/extracted_irs/*.wav` — 30 mono 24-bit / 44.1 kHz PCM WAV files
- `firmware/extracted_irs/manifest.json` — metadata, `effect_alg_id`, peak/RMS/DC/tail metrics
- `firmware/extracted_presets_mp350.json` — all 124 MP-350 factory presets (4 scenes each)
- `firmware/extracted_presets_mp380.json` — all 125 MP-380 factory presets (5 scenes each)
