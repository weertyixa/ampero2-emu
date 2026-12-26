"""Python ctypes wrapper for the native Windows WinRT BLE MIDI GATT Server (`ampero2_ble.dll`)."""

from __future__ import annotations

import ctypes
from pathlib import Path
from typing import Optional

from .hotone_sysex import HotoneSysExEngine

BLE_DLL_PATH = Path(__file__).resolve().parents[1] / "comms_ble" / "build" / "Release" / "ampero2_ble.dll"

_RX_CB_TYPE = ctypes.CFUNCTYPE(None, ctypes.POINTER(ctypes.c_uint8), ctypes.c_int32, ctypes.c_void_p)


class HotoneBleBridge:
    """Hosts a real BLE MIDI GATT Server on the PC's Bluetooth adapter for mobile apps."""

    def __init__(self, sysex_engine: HotoneSysExEngine, device_name: str = "Ampero II Stage") -> None:
        self.sysex = sysex_engine
        self.device_name = device_name
        self.active = False
        self.status = "BLE: idle"
        self.last_error = ""
        self._lib = None
        self._handle = None
        self._cb_ref = None

    def start(self) -> tuple[bool, str]:
        if not BLE_DLL_PATH.is_file():
            self.last_error = f"BLE DLL missing: {BLE_DLL_PATH}"
            self.status = "BLE: not built"
            return False, self.last_error
        try:
            lib = ctypes.CDLL(str(BLE_DLL_PATH))
            lib.ampero_ble_create.argtypes = [ctypes.c_char_p, _RX_CB_TYPE, ctypes.c_void_p]
            lib.ampero_ble_create.restype = ctypes.c_void_p
            lib.ampero_ble_start.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int32]
            lib.ampero_ble_start.restype = ctypes.c_int32
            lib.ampero_ble_stop.argtypes = [ctypes.c_void_p]
            lib.ampero_ble_stop.restype = None
            lib.ampero_ble_send_sysex.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint8), ctypes.c_int32]
            lib.ampero_ble_send_sysex.restype = ctypes.c_int32
            lib.ampero_ble_is_advertising.argtypes = [ctypes.c_void_p]
            lib.ampero_ble_is_advertising.restype = ctypes.c_int32
            lib.ampero_ble_get_client_count.argtypes = [ctypes.c_void_p]
            lib.ampero_ble_get_client_count.restype = ctypes.c_int32
            lib.ampero_ble_destroy.argtypes = [ctypes.c_void_p]
            lib.ampero_ble_destroy.restype = None
            self._lib = lib

            self._cb_ref = _RX_CB_TYPE(self._on_ble_sysex)
            self._handle = lib.ampero_ble_create(self.device_name.encode("utf-8"), self._cb_ref, None)
            if not self._handle:
                self.last_error = "ampero_ble_create returned NULL"
                self.status = "BLE: init err"
                return False, self.last_error

            err_buf = ctypes.create_string_buffer(512)
            ok = int(lib.ampero_ble_start(self._handle, err_buf, len(err_buf)))
            err = err_buf.value.decode("utf-8", errors="replace")
            if ok:
                self.active = True
                self.last_error = ""
                self.status = "BLE: Advertising"
                return True, ""
            self.active = False
            self.last_error = err or "BLE start failed"
            self.status = "BLE: unavailable"
            return False, self.last_error
        except Exception as exc:
            self.last_error = str(exc)
            self.status = "BLE: error"
            return False, self.last_error

    def _on_ble_sysex(self, data_ptr, length: int, _user_data) -> None:
        if not data_ptr or length <= 0:
            return
        raw = bytes(data_ptr[:length])
        try:
            replies = self.sysex.handle_sysex(raw)
            for rep in replies:
                self.send_sysex(rep)
        except Exception:
            pass

    def send_sysex(self, data: bytes) -> bool:
        if not self.active or not self._handle or not self._lib or not data:
            return False
        arr = (ctypes.c_uint8 * len(data)).from_buffer_copy(data)
        return bool(self._lib.ampero_ble_send_sysex(self._handle, arr, len(data)))

    @property
    def client_count(self) -> int:
        if not self._handle or not self._lib:
            return 0
        return int(self._lib.ampero_ble_get_client_count(self._handle))

    @property
    def is_advertising(self) -> bool:
        if not self._handle or not self._lib:
            return False
        return bool(self._lib.ampero_ble_is_advertising(self._handle))

    def stop(self) -> None:
        if self._handle and self._lib:
            try:
                self._lib.ampero_ble_destroy(self._handle)
            except Exception:
                pass
            self._handle = None
        self.active = False
        self.status = "BLE: stopped"
