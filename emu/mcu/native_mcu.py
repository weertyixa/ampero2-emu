"""Python wrapper for the native 64-bit C++ Unicorn MCU DLL (`ampero2_mcu.dll`).

Runs the entire MIMXRT1052 Cortex-M7 emulator, MMIO peripherals (`uc_mmio_map`),
SHARC+ DSP IPC bridge, GT911 touch, native ARMCC memcpy/memset accelerators, and
double-buffered RGB565->RGB888 conversion in pure C++ with zero Python GIL!
"""

from __future__ import annotations

import ctypes
import json
import os
import struct
import threading
import time
import zlib
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from .flexspi_flash import FlexSPIFlash
from .rt1052_emu import (
    DEFAULT_FW_ROOT,
    MODEL_CONFIGS,
    SNAP_MAGIC,
    ModelAddrs,
    _CORE_REGS,
)

LCD_W = 800
LCD_H = 480
DLL_PATH = Path(__file__).resolve().parents[1] / "mcu_native" / "build" / "Release" / "ampero2_mcu.dll"


class _AmperoMcuConfig(ctypes.Structure):
    _fields_ = [
        ("is_mp380", ctypes.c_int32),
        ("systick_interval", ctypes.c_uint32),
        ("step_size", ctypes.c_uint32),
        ("app_process", ctypes.c_uint32),
        ("flexspi_read", ctypes.c_uint32),
        ("flexspi_erase", ctypes.c_uint32),
        ("flexspi_page_write", ctypes.c_uint32),
        ("flexspi_read_id", ctypes.c_uint32),
        ("dsp_tx", ctypes.c_uint32),
        ("dsp_rx", ctypes.c_uint32),
        ("lpi2c_xfer", ctypes.c_uint32),
        ("esp_lpspi_xfer", ctypes.c_uint32),
        ("esp_lpspi_busy", ctypes.c_uint32),
        ("ui_post_event", ctypes.c_uint32),
        ("sr_refresh", ctypes.c_uint32),
        ("sr_sw_buf", ctypes.c_uint32),
        ("sr_led_buf", ctypes.c_uint32),
        ("aeabi_memcpy", ctypes.c_uint32),
        ("aeabi_memcpy4", ctypes.c_uint32),
        ("aeabi_memmove", ctypes.c_uint32),
        ("c_memset", ctypes.c_uint32),
        ("aeabi_memset", ctypes.c_uint32),
        ("aeabi_memclr", ctypes.c_uint32),
        ("aeabi_memclr4", ctypes.c_uint32),
        ("usb_connected_addr", ctypes.c_uint32),
        ("usb_midi_rx_fn", ctypes.c_uint32),
        ("usb_midi_tx_fn", ctypes.c_uint32),
    ]


class _AmperoMcuStats(ctypes.Structure):
    _fields_ = [
        ("instructions", ctypes.c_uint64),
        ("frame_count", ctypes.c_uint64),
        ("vsync_count", ctypes.c_uint64),
        ("dsp_cmd_count", ctypes.c_uint64),
        ("pc", ctypes.c_uint32),
        ("in_app_loop", ctypes.c_int32),
        ("active_slot", ctypes.c_int32),
        ("swap_only_mode", ctypes.c_int32),
        ("fault_count", ctypes.c_int32),
        ("mips", ctypes.c_double),
    ]


_LIB_CACHE = None
_DLL_DIR_HANDLES = []


def is_native_mcu_available() -> bool:
    return DLL_PATH.is_file()


def _load_lib():
    global _LIB_CACHE
    if _LIB_CACHE is not None:
        return _LIB_CACHE
    if not DLL_PATH.is_file():
        raise FileNotFoundError(f"Native MCU DLL not found: {DLL_PATH}")

    # Ensure unicorn.dll inside site-packages is discoverable on Windows
    import unicorn

    uc_lib_dir = Path(unicorn.__file__).parent / "lib"
    if hasattr(os, "add_dll_directory"):
        if uc_lib_dir.is_dir():
            _DLL_DIR_HANDLES.append(os.add_dll_directory(str(uc_lib_dir)))
        _DLL_DIR_HANDLES.append(os.add_dll_directory(str(DLL_PATH.parent)))

    lib = ctypes.CDLL(str(DLL_PATH))
    p_u8 = ctypes.POINTER(ctypes.c_uint8)
    p_u32 = ctypes.POINTER(ctypes.c_uint32)
    p_i32 = ctypes.POINTER(ctypes.c_int32)
    p_u64 = ctypes.POINTER(ctypes.c_uint64)

    lib.mcu_create.argtypes = [ctypes.POINTER(_AmperoMcuConfig)]
    lib.mcu_create.restype = ctypes.c_void_p
    lib.mcu_destroy.argtypes = [ctypes.c_void_p]
    lib.mcu_destroy.restype = None

    lib.mcu_load_boot_images.argtypes = [
        ctypes.c_void_p,
        p_u8, ctypes.c_uint32,
        p_u8, ctypes.c_uint32,
        p_u8, ctypes.c_uint32,
    ]
    lib.mcu_load_boot_images.restype = ctypes.c_int32

    lib.mcu_load_ram_snapshot.argtypes = [
        ctypes.c_void_p,
        p_u8, ctypes.c_uint32,
        p_u8, ctypes.c_uint32,
        p_u8, ctypes.c_uint32,
        p_u8, ctypes.c_uint32,
        p_i32, p_u32, ctypes.c_uint32,
        p_u64, ctypes.c_uint32,
        ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
        p_u32, ctypes.c_uint32,
        ctypes.c_uint64, ctypes.c_int32,
        ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_uint32, ctypes.c_int32,
        ctypes.c_int32, ctypes.c_uint32,
    ]
    lib.mcu_load_ram_snapshot.restype = ctypes.c_int32

    lib.mcu_set_periph_regs.argtypes = [
        ctypes.c_void_p,
        p_u32, p_u32, ctypes.c_uint32,
        p_u32,
    ]
    lib.mcu_set_periph_regs.restype = ctypes.c_int32

    lib.mcu_step.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    lib.mcu_step.restype = ctypes.c_uint32
    lib.mcu_start_thread.argtypes = [ctypes.c_void_p]
    lib.mcu_start_thread.restype = ctypes.c_int32
    lib.mcu_stop_thread.argtypes = [ctypes.c_void_p]
    lib.mcu_stop_thread.restype = None
    lib.mcu_set_systick_interval.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    lib.mcu_set_systick_interval.restype = None

    lib.mcu_set_touch.argtypes = [ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32]
    lib.mcu_set_touch.restype = None
    lib.mcu_post_ui_event.argtypes = [ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32]
    lib.mcu_post_ui_event.restype = None
    lib.mcu_set_gpio_pin.argtypes = [ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32]
    lib.mcu_set_gpio_pin.restype = None
    lib.mcu_set_adc.argtypes = [ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32]
    lib.mcu_set_adc.restype = None
    lib.mcu_set_sr_switches.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    lib.mcu_set_sr_switches.restype = None

    lib.mcu_get_fb_ptr.argtypes = [ctypes.c_void_p, p_u64]
    lib.mcu_get_fb_ptr.restype = ctypes.c_void_p
    lib.mcu_get_stats.argtypes = [ctypes.c_void_p, ctypes.POINTER(_AmperoMcuStats)]
    lib.mcu_get_stats.restype = None
    lib.mcu_get_led_bytes.argtypes = [ctypes.c_void_p, p_u8, ctypes.c_int32]
    lib.mcu_get_led_bytes.restype = ctypes.c_int32
    lib.mcu_get_last_fault.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int32]
    lib.mcu_get_last_fault.restype = ctypes.c_int32
    lib.mcu_pop_dsp_cmd.argtypes = [ctypes.c_void_p, p_u32, p_u8, ctypes.c_int32]
    lib.mcu_pop_dsp_cmd.restype = ctypes.c_int32
    lib.mcu_set_usb_connected.argtypes = [ctypes.c_void_p, ctypes.c_int32]
    lib.mcu_set_usb_connected.restype = None
    lib.mcu_push_usb_midi.argtypes = [ctypes.c_void_p, p_u8, ctypes.c_int32]
    lib.mcu_push_usb_midi.restype = None
    lib.mcu_pop_usb_midi.argtypes = [ctypes.c_void_p, p_u8, ctypes.c_int32]
    lib.mcu_pop_usb_midi.restype = ctypes.c_int32

    _LIB_CACHE = lib
    return lib


def _u8_ptr(data: bytes | bytearray):
    if not data:
        return None
    buf = (ctypes.c_uint8 * len(data)).from_buffer_copy(data)
    return buf, ctypes.cast(buf, ctypes.POINTER(ctypes.c_uint8))


class NativeMCUBackend:
    """High-speed C++ Unicorn MIMXRT1052 backend (drop-in for ProcessMCUBackend)."""

    def __init__(
        self,
        model: str = "mp380",
        on_dsp_cmd: Optional[Callable[[int, bytes], None]] = None,
        systick_interval: int = 20_000,
        step_size: int = 50_000,
        use_snapshot: bool = True,
        fw_dir: Optional[Path] = None,
        model_addrs: Optional[ModelAddrs] = None,
    ) -> None:
        self.model = model.lower()
        if self.model not in MODEL_CONFIGS:
            raise ValueError(f"Unsupported model {model!r}")
        self.cfg = model_addrs if model_addrs is not None else MODEL_CONFIGS[self.model]
        self.fw_dir = Path(fw_dir) if fw_dir is not None else (DEFAULT_FW_ROOT / self.cfg.fw_subdir)
        self._on_dsp_cmd = on_dsp_cmd
        self._on_usb_midi_tx: Optional[Callable[[bytes], None]] = None
        self._lib = _load_lib()
        self.loaded_from_snapshot = False

        c_cfg = _AmperoMcuConfig(
            is_mp380=1 if self.model == "mp380" else 0,
            systick_interval=int(systick_interval),
            step_size=int(step_size),
            app_process=int(self.cfg.app_process or 0),
            flexspi_read=int(self.cfg.flexspi_read or 0),
            flexspi_erase=int(self.cfg.flexspi_erase or 0),
            flexspi_page_write=int(self.cfg.flexspi_page_write or 0),
            flexspi_read_id=int(self.cfg.flexspi_read_id or 0),
            dsp_tx=int(self.cfg.dsp_tx or 0),
            dsp_rx=int(self.cfg.dsp_rx or 0),
            lpi2c_xfer=int(self.cfg.lpi2c_xfer or 0),
            esp_lpspi_xfer=int(self.cfg.esp_lpspi_xfer or 0),
            esp_lpspi_busy=int(self.cfg.esp_lpspi_busy or 0),
            ui_post_event=int(getattr(self.cfg, "ui_post_event", 0) or 0),
            sr_refresh=int(getattr(self.cfg, "sr_refresh", 0) or 0),
            sr_sw_buf=int(getattr(self.cfg, "sr_sw_buf", 0) or 0),
            sr_led_buf=int(getattr(self.cfg, "sr_led_buf", 0) or 0),
            aeabi_memcpy=int(self.cfg.aeabi_memcpy or 0),
            aeabi_memcpy4=int(self.cfg.aeabi_memcpy4 or 0),
            aeabi_memmove=int(self.cfg.aeabi_memmove or 0),
            c_memset=int(self.cfg.c_memset or 0),
            aeabi_memset=int(self.cfg.aeabi_memset or 0),
            aeabi_memclr=int(self.cfg.aeabi_memclr or 0),
            aeabi_memclr4=int(self.cfg.aeabi_memclr4 or 0),
            usb_connected_addr=int(getattr(self.cfg, "usb_connected_addr", 0) or 0),
            usb_midi_rx_fn=int(getattr(self.cfg, "usb_midi_rx_fn", 0) or 0),
            usb_midi_tx_fn=int(getattr(self.cfg, "usb_midi_tx_fn", 0) or 0),
        )
        self._handle = self._lib.mcu_create(ctypes.byref(c_cfg))
        if not self._handle:
            raise RuntimeError("mcu_create() failed")

        # Load flash + boot images
        self.flash = FlexSPIFlash(self.fw_dir)
        part1 = (self.fw_dir / "mcu_split" / "part1_itcm_00000000.bin").read_bytes()
        part2 = (self.fw_dir / "mcu_split" / "part2_sdram_load_80000000.bin").read_bytes()
        _b1, p1 = _u8_ptr(part1)
        _b2, p2 = _u8_ptr(part2)
        _bf, pf = _u8_ptr(self.flash.data)
        self._lib.mcu_load_boot_images(self._handle, p1, len(part1), p2, len(part2), pf, len(self.flash.data))

        snap_file = self.fw_dir / "warm_boot.snap"
        if use_snapshot and snap_file.is_file():
            self.load_snapshot(snap_file)

        self._running = False
        self._dsp_thread: Optional[threading.Thread] = None

    def load_snapshot(self, path: str | Path) -> None:
        raw = Path(path).read_bytes()
        if raw[:8] != SNAP_MAGIC:
            raise ValueError(f"Invalid snapshot magic in {path}")
        blob = zlib.decompress(raw[8:])
        lm, li, ld, lo, ls = struct.unpack_from("<IIIII", blob, 0)
        off = 20
        meta = json.loads(blob[off : off + lm].decode("utf-8"))
        off += lm
        itcm = blob[off : off + li]; off += li
        dtcm = blob[off : off + ld]; off += ld
        ocram = blob[off : off + lo]; off += lo
        sdram = blob[off : off + ls]; off += ls

        # Build peripheral register arrays first
        pregs = meta.get("periph_regs", {})
        n_pr = len(pregs)
        p_addrs = (ctypes.c_uint32 * max(1, n_pr))()
        p_vals = (ctypes.c_uint32 * max(1, n_pr))()
        for i, (k, v) in enumerate(pregs.items()):
            p_addrs[i] = int(k) & 0xFFFFFFFF
            p_vals[i] = int(v) & 0xFFFFFFFF
        gdr_map = meta.get("gpio_dr", {})
        gdr = (ctypes.c_uint32 * 3)(
            int(gdr_map.get("1", 0)) & 0xFFFFFFFF,
            int(gdr_map.get("2", 0)) & 0xFFFFFFFF,
            int(gdr_map.get("3", 0)) & 0xFFFFFFFF,
        )
        self._lib.mcu_set_periph_regs(self._handle, p_addrs, p_vals, n_pr, gdr)

        core = meta["core_regs"]
        reg_ids = (ctypes.c_int32 * len(_CORE_REGS))()
        reg_vals = (ctypes.c_uint32 * len(_CORE_REGS))()
        for i, r in enumerate(_CORE_REGS):
            reg_ids[i] = int(r)
            reg_vals[i] = int(core[str(r)]) & 0xFFFFFFFF

        vfp = meta.get("vfp_regs", {})
        d_vals = (ctypes.c_uint64 * 16)()
        for i in range(16):
            d_vals[i] = int(vfp.get(f"d{i}", 0))

        nvic_list = [int(x) & 0xFFFFFFFF for x in meta.get("nvic_iser", [])]
        nvic_arr = (ctypes.c_uint32 * max(1, len(nvic_list)))(*nvic_list) if nvic_list else (ctypes.c_uint32 * 1)(0)

        _bi, pi = _u8_ptr(itcm)
        _bd, pd = _u8_ptr(dtcm)
        _bo, po = _u8_ptr(ocram)
        _bs, ps = _u8_ptr(sdram)

        self._lib.mcu_load_ram_snapshot(
            self._handle,
            pi, len(itcm),
            pd, len(dtcm),
            po, len(ocram),
            ps, len(sdram),
            reg_ids, reg_vals, len(_CORE_REGS),
            d_vals, 16,
            int(vfp.get("fpscr", 0)) & 0xFFFFFFFF,
            int(vfp.get("cpacr", 0x00F00000)) & 0xFFFFFFFF,
            int(vfp.get("fpexc", 0x40000000)) & 0xFFFFFFFF,
            nvic_arr, len(nvic_list),
            int(meta.get("instructions", 0)),
            1 if meta.get("in_app_loop") else 0,
            int(meta.get("systick_accum", 0)) & 0xFFFFFFFF,
            int(meta.get("tick_count", 0)) & 0xFFFFFFFF,
            int(meta.get("last_fb_addr", 0x808001C0)) & 0xFFFFFFFF,
            1 if meta.get("lcdif_active", True) else 0,
            1 if meta.get("dsp_booted", True) else 0,
            len(meta.get("dsp_cmd_log", [])),
        )
        self.loaded_from_snapshot = True

    def start(self) -> None:
        if self._running or not self._handle:
            return
        self._running = True
        self._lib.mcu_start_thread(self._handle)
        if self._on_dsp_cmd is not None:
            self._dsp_thread = threading.Thread(
                target=self._dsp_poll_loop,
                name=f"native-mcu-dsp-{self.model}",
                daemon=True,
            )
            self._dsp_thread.start()

    def _dsp_poll_loop(self) -> None:
        cmd_id = ctypes.c_uint32(0)
        buf = (ctypes.c_uint8 * 16384)()
        buf_ptr = ctypes.cast(buf, ctypes.POINTER(ctypes.c_uint8))
        while self._running and self._handle:
            got_any = False
            for _ in range(32):
                ln = self._lib.mcu_pop_dsp_cmd(self._handle, ctypes.byref(cmd_id), buf_ptr, 16384)
                if ln < 0:
                    break
                got_any = True
                cp = min(ln, 16384)
                payload = bytes(buf[:cp])
                try:
                    self._on_dsp_cmd(int(cmd_id.value), payload)
                except Exception:
                    pass
            tx_cb = self._on_usb_midi_tx
            if tx_cb is not None:
                for _ in range(32):
                    ln = self._lib.mcu_pop_usb_midi(self._handle, buf_ptr, 16384)
                    if ln < 0:
                        break
                    got_any = True
                    cp = min(ln, 16384)
                    try:
                        tx_cb(bytes(buf[:cp]))
                    except Exception:
                        pass
            if not got_any:
                time.sleep(0.004)

    def set_usb_connected(self, connected: bool) -> None:
        if self._handle:
            self._lib.mcu_set_usb_connected(self._handle, 1 if connected else 0)

    def push_usb_midi(self, data: bytes) -> None:
        if self._handle and data:
            arr = (ctypes.c_uint8 * len(data)).from_buffer_copy(data)
            self._lib.mcu_push_usb_midi(self._handle, arr, len(data))

    def set_usb_midi_tx_callback(self, cb: Optional[Callable[[bytes], None]]) -> None:
        self._on_usb_midi_tx = cb

    def stop(self) -> None:
        self._running = False
        if self._handle:
            self._lib.mcu_stop_thread(self._handle)
        if self._dsp_thread is not None:
            self._dsp_thread.join(timeout=1.0)
            self._dsp_thread = None

    def close(self) -> None:
        self.stop()
        if getattr(self, "_handle", None):
            self._lib.mcu_destroy(self._handle)
            self._handle = None

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    def step(self, max_instructions: int = 200_000) -> int:
        if not self._handle:
            return 0
        return int(self._lib.mcu_step(self._handle, int(max_instructions)))

    def set_touch(self, x: int, y: int, pressed: bool) -> None:
        if self._handle:
            self._lib.mcu_set_touch(self._handle, int(x), int(y), 1 if pressed else 0)

    def post_ui_event(self, ev_type: int, ev_id: int, ev_state: int, ev_extra: int = 0) -> None:
        if self._handle:
            self._lib.mcu_post_ui_event(self._handle, int(ev_type), int(ev_id), int(ev_state), int(ev_extra))

    def set_gpio_pin(self, port: int, pin: int, level: int) -> None:
        if self._handle:
            self._lib.mcu_set_gpio_pin(self._handle, int(port), int(pin), 1 if level else 0)

    def set_adc(self, adc_num: int, value_12bit: int) -> None:
        if self._handle:
            self._lib.mcu_set_adc(self._handle, int(adc_num), int(value_12bit))

    def set_shift_reg_switches(self, mask16: int) -> None:
        if self._handle:
            self._lib.mcu_set_sr_switches(self._handle, int(mask16) & 0xFFFF)

    def get_framebuffer_rgb(self) -> np.ndarray:
        fc = ctypes.c_uint64(0)
        ptr = self._lib.mcu_get_fb_ptr(self._handle, ctypes.byref(fc))
        if not ptr:
            return np.zeros((LCD_H, LCD_W, 3), dtype=np.uint8)
        arr_type = ctypes.c_uint8 * (LCD_H * LCD_W * 3)
        return np.frombuffer(arr_type.from_address(ptr), dtype=np.uint8).reshape((LCD_H, LCD_W, 3))

    def get_led_bytes(self) -> bytes:
        buf = (ctypes.c_uint8 * 3)()
        n = self._lib.mcu_get_led_bytes(self._handle, buf, 3)
        return bytes(buf[:n])

    def get_last_fault(self) -> str:
        buf = ctypes.create_string_buffer(256)
        n = self._lib.mcu_get_last_fault(self._handle, buf, 256)
        return buf.value.decode("utf-8", "replace") if n > 0 else ""

    def get_stats(self) -> dict:
        st = _AmperoMcuStats()
        if self._handle:
            self._lib.mcu_get_stats(self._handle, ctypes.byref(st))
        return {
            "frames": int(st.frame_count),
            "dsp_cmds": int(st.dsp_cmd_count),
            "instructions": int(st.instructions),
            "in_app_loop": bool(st.in_app_loop),
            "pc": int(st.pc),
            "vsyncs": int(st.vsync_count),
            "mips": float(st.mips),
            "model": self.model,
            "native": True,
        }
