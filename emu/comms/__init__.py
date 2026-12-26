"""Communication bridges for Hotone Ampero II / II Stage:
- hotone_sysex: Official Hotone SysEx protocol engine (CRC-8/0x31, framing, objects)
- midi_bridge: Pure winmm.dll virtual MIDI bridge (auto-detects Ampero/Hotone/loopMIDI)
- ble_bridge: Native Windows WinRT BLE MIDI GATT Server wrapper
- wifi_remote: Mobile-first WebSocket/HTTP remote control server (aiohttp)
"""
