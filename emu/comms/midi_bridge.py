"""Pure-ctypes Windows Multimedia (`winmm.dll`) MIDI bridge for Hotone SysEx.

Zero pip dependencies required! Automatically discovers and binds to virtual MIDI
ports matching "Ampero", "Hotone", or "loopMIDI" (or an explicit port substring).
"""

from __future__ import annotations

from collections import deque
import ctypes
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Callable, Deque, List, Optional, Tuple

from .hotone_sysex import HotoneSysExEngine

IS_WINDOWS = sys.platform == "win32"

MIM_DATA = 0x3C3
MIM_LONGDATA = 0x3C4
CALLBACK_FUNCTION = 0x00030000

TE_VM_FLAGS_PARSE_RX = 1
ERROR_ALREADY_EXISTS = 183
ERROR_ALIAS_EXISTS = 1379


def find_tevirtualmidi_dll() -> Optional[Path]:
    """Return path to Tobias Erichsen's teVirtualMIDI64.dll if installed."""
    if not IS_WINDOWS:
        return None
    for cand in (
        Path(r"C:\Windows\System32\teVirtualMIDI64.dll"),
        Path(r"C:\Windows\System32\teVirtualMIDI.dll"),
    ):
        if cand.is_file():
            return cand
    return None


def is_tevirtualmidi_available() -> bool:
    return find_tevirtualmidi_dll() is not None


class _MIDIINCAPSA(ctypes.Structure):
    _fields_ = [
        ("wMid", ctypes.c_uint16),
        ("wPid", ctypes.c_uint16),
        ("vDriverVersion", ctypes.c_uint32),
        ("szPname", ctypes.c_char * 32),
        ("dwSupport", ctypes.c_uint32),
    ]


class _MIDIOUTCAPSA(ctypes.Structure):
    _fields_ = [
        ("wMid", ctypes.c_uint16),
        ("wPid", ctypes.c_uint16),
        ("vDriverVersion", ctypes.c_uint32),
        ("szPname", ctypes.c_char * 32),
        ("wTechnology", ctypes.c_uint16),
        ("wVoices", ctypes.c_uint16),
        ("wNotes", ctypes.c_uint16),
        ("wChannelMask", ctypes.c_uint16),
        ("dwSupport", ctypes.c_uint32),
    ]


class _MIDIHDR(ctypes.Structure):
    pass


_MIDIHDR._fields_ = [
    ("lpData", ctypes.c_void_p),
    ("dwBufferLength", ctypes.c_uint32),
    ("dwBytesRecorded", ctypes.c_uint32),
    ("dwUser", ctypes.c_size_t),
    ("dwFlags", ctypes.c_uint32),
    ("lpNext", ctypes.POINTER(_MIDIHDR)),
    ("reserved", ctypes.c_size_t),
    ("dwOffset", ctypes.c_uint32),
    ("dwReserved", ctypes.c_size_t * 8),
]


def list_midi_ports() -> dict:
    """Return available Windows MIDI input and output device names."""
    if not IS_WINDOWS:
        return {"inputs": [], "outputs": []}
    winmm = ctypes.windll.winmm
    ins: List[str] = []
    for i in range(int(winmm.midiInGetNumDevs())):
        caps = _MIDIINCAPSA()
        if winmm.midiInGetDevCapsA(i, ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
            ins.append(caps.szPname.decode("mbcs", errors="replace"))
    outs: List[str] = []
    for i in range(int(winmm.midiOutGetNumDevs())):
        caps = _MIDIOUTCAPSA()
        if winmm.midiOutGetDevCapsA(i, ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
            outs.append(caps.szPname.decode("mbcs", errors="replace"))
    return {"inputs": ins, "outputs": outs}


class HotoneMidiBridge:
    """Connects HotoneSysExEngine to a Windows virtual MIDI port pair."""

    def __init__(
        self,
        sysex_engine: HotoneSysExEngine,
        port_hint: str = "",
        on_cc: Optional[Callable[[int, int, int], None]] = None,
        on_pc: Optional[Callable[[int], None]] = None,
        on_raw_sysex: Optional[Callable[[bytes], None]] = None,
    ) -> None:
        self.sysex = sysex_engine
        self.port_hint = port_hint.strip().lower()
        self.on_cc = on_cc
        self.on_pc = on_pc
        self.on_raw_sysex = on_raw_sysex

        self.in_name: str = ""
        self.out_name: str = ""
        self.active: bool = False
        self.status: str = "MIDI: idle"
        self.rx_count: int = 0
        self.tx_count: int = 0

        self._h_in = ctypes.c_void_p()
        self._h_out = ctypes.c_void_p()
        self._vm_dll = None
        self._vm_port = None
        self._vm_cb_ref = None
        self.backend: str = ""
        self._cb_ref = None
        self._sysex_hdrs: List[_MIDIHDR] = []
        self._sysex_bufs: List[ctypes.Array] = []
        self._lock = threading.Lock()
        self._closing = False
        self._recent_tx: Deque[Tuple[float, bytes]] = deque(maxlen=32)
        self._hotplug_thread: Optional[threading.Thread] = None

    def _resolve_virtual_port_name(self) -> str:
        hint = self.port_hint
        if "stomp" in hint or "mp350" in hint or "mp-350" in hint:
            return "Ampero II Stomp"
        if "stap" in hint:
            return "Ampero II Stap"
        if "stage" in hint or "mp380" in hint or "mp-380" in hint or not hint:
            return "Ampero II Stage"
        return self.port_hint

    def _vm_rx_callback(self, _port, data_ptr, length: int, _instance: int) -> None:
        if self._closing or not data_ptr or length <= 0:
            return
        raw = ctypes.string_at(data_ptr, int(length))
        if not raw:
            return
        b0 = raw[0]
        if b0 == 0xF0:
            self.rx_count += 1
            print(f"[MIDI RX] {len(raw)}B: {raw[:28].hex(' ')}", flush=True)
            try:
                if self.on_raw_sysex is not None:
                    self.on_raw_sysex(raw)
                else:
                    replies = self.sysex.handle_sysex(raw)
                    for rep in replies:
                        self.send_sysex(rep)
            except Exception:
                pass
        elif (b0 & 0xF0) == 0xB0 and len(raw) >= 3 and self.on_cc:
            self.rx_count += 1
            try:
                self.on_cc(b0 & 0x0F, raw[1] & 0x7F, raw[2] & 0x7F)
            except Exception:
                pass
        elif (b0 & 0xF0) == 0xC0 and len(raw) >= 2 and self.on_pc:
            self.rx_count += 1
            try:
                self.on_pc(raw[1] & 0x7F)
            except Exception:
                pass

    def _try_open_tevirtualmidi(self) -> bool:
        dll_path = find_tevirtualmidi_dll()
        if dll_path is None:
            return False
        port_name = self._resolve_virtual_port_name()
        try:
            vm = ctypes.WinDLL(str(dll_path))
            cb_type = ctypes.WINFUNCTYPE(
                None,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_uint8),
                ctypes.c_uint32,
                ctypes.c_size_t,
            )
            vm.virtualMIDICreatePortEx2.argtypes = [
                ctypes.c_wchar_p,
                cb_type,
                ctypes.c_size_t,
                ctypes.c_uint32,
                ctypes.c_uint32,
            ]
            vm.virtualMIDICreatePortEx2.restype = ctypes.c_void_p
            vm.virtualMIDISendData.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
            vm.virtualMIDISendData.restype = ctypes.c_int32
            vm.virtualMIDIShutdown.argtypes = [ctypes.c_void_p]
            vm.virtualMIDIShutdown.restype = ctypes.c_int32
            vm.virtualMIDIClosePort.argtypes = [ctypes.c_void_p]
            vm.virtualMIDIClosePort.restype = None

            self._vm_cb_ref = cb_type(self._vm_rx_callback)
            ctypes.set_last_error(0)
            handle = vm.virtualMIDICreatePortEx2(port_name, self._vm_cb_ref, 0, 65535, TE_VM_FLAGS_PARSE_RX)
            if not handle:
                err = ctypes.windll.kernel32.GetLastError()
                if err in (ERROR_ALREADY_EXISTS, ERROR_ALIAS_EXISTS):
                    # Release port held by loopback loopMIDI.exe so we get a true echo-free device
                    chk = subprocess.run(
                        ["tasklist", "/FI", "IMAGENAME eq loopMIDI.exe"],
                        capture_output=True, text=True, errors="ignore",
                    )
                    if "loopMIDI.exe" in (chk.stdout or ""):
                        subprocess.run(
                            ["taskkill", "/IM", "loopMIDI.exe", "/F"],
                            capture_output=True, text=True, errors="ignore",
                        )
                        time.sleep(0.35)
                        handle = vm.virtualMIDICreatePortEx2(port_name, self._vm_cb_ref, 0, 65535, TE_VM_FLAGS_PARSE_RX)
                if not handle:
                    return False

            self._vm_dll = vm
            self._vm_port = handle
            self.backend = "teVirtualMIDI"
            self.in_name = port_name
            self.out_name = port_name
            self.active = True
            self.status = f"teVM: {port_name}"
            print(f"[comms] Created non-loopback virtual MIDI port '{port_name}' (teVirtualMIDI64)", flush=True)
            return True
        except Exception as exc:
            print(f"[comms] teVirtualMIDI init failed: {exc}", flush=True)
            return False

    def _pick_port(self, names: List[str]) -> Optional[int]:
        if not names:
            return None
        if self.port_hint:
            for i, nm in enumerate(names):
                if self.port_hint in nm.lower():
                    return i
        # Exact priority order matching Hotone Ampero II.exe (HTUSBTools.dll)
        for kw in (
            "ampero ii stage",
            "ampero ii stomp",
            "ampero ii stap",
            "ampero ii",
            "ampero",
            "hotone",
            "loopmidi",
            "midi",
        ):
            for i, nm in enumerate(names):
                if kw in nm.lower() and "wavetable" not in nm.lower():
                    return i
        return None

    def _try_open_ports(self) -> bool:
        ports = list_midi_ports()
        in_idx = self._pick_port(ports["inputs"])
        out_idx = self._pick_port(ports["outputs"])
        if in_idx is None and out_idx is None:
            return False

        winmm = ctypes.windll.winmm
        if out_idx is not None:
            if winmm.midiOutOpen(ctypes.byref(self._h_out), out_idx, 0, 0, 0) == 0:
                self.out_name = ports["outputs"][out_idx]

        if in_idx is not None:
            cb_type = ctypes.WINFUNCTYPE(None, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t)
            self._cb_ref = cb_type(self._midi_in_callback)
            if winmm.midiInOpen(ctypes.byref(self._h_in), in_idx, self._cb_ref, 0, CALLBACK_FUNCTION) == 0:
                self.in_name = ports["inputs"][in_idx]
                for _ in range(4):
                    buf = ctypes.create_string_buffer(4096)
                    hdr = _MIDIHDR()
                    hdr.lpData = ctypes.addressof(buf)
                    hdr.dwBufferLength = 4096
                    winmm.midiInPrepareHeader(self._h_in, ctypes.byref(hdr), ctypes.sizeof(hdr))
                    winmm.midiInAddBuffer(self._h_in, ctypes.byref(hdr), ctypes.sizeof(hdr))
                    self._sysex_bufs.append(buf)
                    self._sysex_hdrs.append(hdr)
                winmm.midiInStart(self._h_in)

        self.active = bool(self._h_in.value or self._h_out.value)
        if self.active:
            nm = self.in_name or self.out_name
            self.status = f"MIDI: {nm[:18]}"
        return self.active

    def _hotplug_loop(self) -> None:
        while not self._closing and not self.active:
            time.sleep(2.0)
            if self._closing or self.active:
                break
            try:
                if self._try_open_ports():
                    print(f"[comms] MIDI bridge hot-plugged: {self.in_name or self.out_name}")
                    break
            except Exception:
                pass

    def start(self) -> bool:
        if not IS_WINDOWS:
            self.status = "MIDI: Windows only"
            return False
        self._closing = False
        # Primary: true non-loopback virtual MIDI device (zero echo into Ampero II.exe!)
        if self._try_open_tevirtualmidi():
            return True
        # Fallback: standard WinMM loopback port (only when teVirtualMIDI64.dll is absent)
        if self._try_open_ports():
            self.backend = "winmm"
            return True
        self.status = "MIDI: waiting for virtual port"
        if self._hotplug_thread is None or not self._hotplug_thread.is_alive():
            self._hotplug_thread = threading.Thread(
                target=self._hotplug_loop, name="ampero-midi-hotplug", daemon=True
            )
            self._hotplug_thread.start()
        return False

    def _is_loopback_echo(self, raw: bytes) -> bool:
        now = time.monotonic()
        with self._lock:
            while self._recent_tx and (now - self._recent_tx[0][0]) > 0.35:
                self._recent_tx.popleft()
            for idx, (_ts, sent) in enumerate(self._recent_tx):
                if sent == raw:
                    del self._recent_tx[idx]
                    return True
        return False

    def _midi_in_callback(self, h_in, msg: int, _inst: int, param1: int, _param2: int) -> None:
        if self._closing:
            return
        if msg == MIM_DATA:
            status = param1 & 0xFF
            d1 = (param1 >> 8) & 0x7F
            d2 = (param1 >> 16) & 0x7F
            typ = status & 0xF0
            self.rx_count += 1
            if typ == 0xB0 and self.on_cc:
                try:
                    self.on_cc(status & 0x0F, d1, d2)
                except Exception:
                    pass
            elif typ == 0xC0 and self.on_pc:
                try:
                    self.on_pc(d1)
                except Exception:
                    pass
        elif msg == MIM_LONGDATA and param1:
            hdr = _MIDIHDR.from_address(param1)
            n = int(hdr.dwBytesRecorded)
            if n > 0:
                raw = ctypes.string_at(hdr.lpData, n)
                if not self._is_loopback_echo(raw):
                    self.rx_count += 1
                    print(f"[MIDI RX] {len(raw)}B: {raw[:24].hex(' ')}")
                    try:
                        if self.on_raw_sysex is not None:
                            self.on_raw_sysex(raw)
                        else:
                            replies = self.sysex.handle_sysex(raw)
                            for rep in replies:
                                self.send_sysex(rep)
                    except Exception:
                        pass
            if not self._closing and self._h_in.value:
                hdr.dwBytesRecorded = 0
                ctypes.windll.winmm.midiInAddBuffer(self._h_in, ctypes.byref(hdr), ctypes.sizeof(hdr))

    def send_sysex(self, data: bytes) -> bool:
        if not IS_WINDOWS or not data:
            return False
        if self._vm_port and self._vm_dll is not None:
            with self._lock:
                buf = ctypes.create_string_buffer(data, len(data))
                ok = int(self._vm_dll.virtualMIDISendData(self._vm_port, buf, len(data)))
                if ok:
                    self.tx_count += 1
                    print(f"[MIDI TX] {len(data)}B: {data[:28].hex(' ')}", flush=True)
                    return True
                return False
        if not self._h_out.value:
            return False
        with self._lock:
            self._recent_tx.append((time.monotonic(), bytes(data)))
            winmm = ctypes.windll.winmm
            buf = ctypes.create_string_buffer(data, len(data))
            hdr = _MIDIHDR()
            hdr.lpData = ctypes.addressof(buf)
            hdr.dwBufferLength = len(data)
            hdr.dwBytesRecorded = len(data)
            if winmm.midiOutPrepareHeader(self._h_out, ctypes.byref(hdr), ctypes.sizeof(hdr)) != 0:
                return False
            rc = winmm.midiOutLongMsg(self._h_out, ctypes.byref(hdr), ctypes.sizeof(hdr))
            time.sleep(0.001)
            winmm.midiOutUnprepareHeader(self._h_out, ctypes.byref(hdr), ctypes.sizeof(hdr))
            if rc == 0:
                self.tx_count += 1
                print(f"[MIDI TX] {len(data)}B: {data[:28].hex(' ')}", flush=True)
                return True
            return False

    def stop(self) -> None:
        self._closing = True
        if self._hotplug_thread is not None and self._hotplug_thread.is_alive():
            self._hotplug_thread.join(timeout=0.5)
        self._hotplug_thread = None
        if not IS_WINDOWS:
            return
        if self._vm_port and self._vm_dll is not None:
            try:
                self._vm_dll.virtualMIDIShutdown(self._vm_port)
            except Exception:
                pass
            try:
                self._vm_dll.virtualMIDIClosePort(self._vm_port)
            except Exception:
                pass
            self._vm_port = None
            self._vm_dll = None
            self._vm_cb_ref = None
            self.backend = ""
            self.active = False
            self.status = "MIDI: stopped"
            return
        winmm = ctypes.windll.winmm
        if self._h_in.value:
            winmm.midiInStop(self._h_in)
            winmm.midiInReset(self._h_in)
            for hdr in self._sysex_hdrs:
                winmm.midiInUnprepareHeader(self._h_in, ctypes.byref(hdr), ctypes.sizeof(hdr))
            winmm.midiInClose(self._h_in)
            self._h_in = ctypes.c_void_p()
        if self._h_out.value:
            winmm.midiOutReset(self._h_out)
            winmm.midiOutClose(self._h_out)
            self._h_out = ctypes.c_void_p()
        self._sysex_hdrs.clear()
        self._sysex_bufs.clear()
        self.active = False
        self.status = "MIDI: stopped"
