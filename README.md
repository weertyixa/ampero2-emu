# Hotone Ampero II / Ampero II Stage Emulator (`ampero2-emu`)

Full desktop emulator for **Hotone Ampero II (`MP-350 V1.4.0`)** and **Ampero II Stage (`MP-380 V1.7.0`)** with live ARM Cortex-M7 firmware execution, native C++ 48 kHz DSP engine, prebuilt Windows binaries, bundled firmware images, and instant warm-boot snapshots.

## Features

- **Live MIMXRT1052 MCU emulation (60 FPS)**: Executes the real unmodified Cortex-M7 firmware in Unicorn (`emu/mcu/`, `emu/mcu_native/build/Release/ampero2_mcu.dll`) with native 800×480 LCD touchscreen rendering.
- **Native 48 kHz C++ DSP Engine**: `emu/dsp_engine/build/Release/ampero2_dsp.dll` with **3,728 SHARC+ cabinet IRs** (`emu/dsp_engine/assets/sharc_cab_irs.bin`) and **13 drum samples** (`emu/dsp_engine/assets/drum_kit.bin`).
- **Low-latency Audio I/O**: ASIO & WASAPI support (44.1 / 48 / 96 kHz, down to 64 samples).
- **VST3 Plugin**: Prebuilt `emu/vst3/build/Release/AmperoII.vst3` (+ `emu/vst3/install_vst3.bat`).
- **Connectivity**: USB-MIDI bridge (compatible with official Hotone editor via `teVirtualMIDI` / `loopMIDI`), BLE GATT (`ampero2_ble.dll`), and Wi-Fi Remote (`http://127.0.0.1:8380`).
- **WebView2 Launcher**: Pixel-art desktop console (`emu/launcher.py`) with firmware inspector, audio/MIDI configuration, and video splash intros.

## Included Firmware & Warm-Boot Snapshots

| Path | Description |
|------|-------------|
| `firmware/raw/MP-380_V1.7.0.bin` | Hotone Ampero II Stage firmware image (13.02 MB) |
| `firmware/raw/MP-350_V1.4.0.bin` | Hotone Ampero II firmware image (11.38 MB) |
| `firmware/raw/MP-300_V2.5.0.bin` | Hotone Ampero II Stomp firmware image (11.32 MB) |
| `firmware/mp380_v1.7.0/warm_boot.snap` | Instant warm-boot snapshot for MP-380 (~60 ms startup) |
| `firmware/mp350_v1.4.0/warm_boot.snap` | Instant warm-boot snapshot for MP-350 (~60 ms startup) |
| `firmware/mp380_v1.7.0/` & `firmware/mp350_v1.4.0/` | Unpacked MCU ITCM/SDRAM and SHARC+ DSP segments |

## Quick Start (Windows)

```powershell
pip install -r requirements.txt
.\run_ampero2.bat
```

Direct CLI launch:

```powershell
python emu\launcher.py                  # WebView2 launcher GUI
python emu\run.py --model mp380         # Ampero II Stage (uses warm_boot.snap)
python emu\run.py --model mp350         # Ampero II (uses warm_boot.snap)
python emu\test_integration.py          # DSP + MCU + UI smoke test suite
```

## Быстрый старт (RU)

1. Установите зависимости: `pip install -r requirements.txt`
2. Запустите `run_ampero2.bat` (или `python emu\launcher.py`).
3. Прошивки Hotone и готовые тёплые снапшоты (`warm_boot.snap`) уже лежат в `firmware/` — старт занимает ~60 мс.

## Rebuilding Native C++ Targets

The prebuilt Release binaries (`ampero2_dsp.dll`, `ampero2_mcu.dll`, `ampero2_ble.dll`, `AmperoII.vst3`) are included ready to run.
To rebuild `ampero2_dsp.dll` or `AmperoII.vst3` from source, clone [`dubshift-sdk`](https://github.com/dubshift-firmware/dubshift-sdk) into `ref/dubshift-sdk` and run CMake.

## Notes

- Tested on Windows 10/11 x64 with Python 3.12.
- All firmware images and snapshots remain the property of their respective owners; this repository is provided for research and educational emulation purposes.
