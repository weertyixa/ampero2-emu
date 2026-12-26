#!/usr/bin/env python3
"""Unified launcher for the Hotone Ampero II (MP-350) & Ampero II Stage (MP-380) emulator.

Wires together:
  - emu.mcu.RT1052Emulator       (Unicorn Cortex-M7 running real MP-350 / MP-380 firmware
                                  in a dedicated OS process with SharedMemory framebuffer — zero GIL!)
  - emu.dsp_engine.AmperoDSPEngine (native C++ x64 audio DSP DLL with dubshift-sdk + SHARC+ IRs + drums + NAM)
  - emu.ui.app.run_app           (interactive Pygame hardware chassis + 800x480 touchscreen + audio I/O)

Usage:
  python emu/run.py --model mp380
  python emu/run.py --model mp350
  python emu/run.py --model mp380 --dsp-only
  python emu/run.py --model mp380 --headless-smoke --smoke-out emu/full_smoke_mp380.png
"""

from __future__ import annotations

import argparse
import multiprocessing as mp
import os
import queue as py_queue
import sys
import threading
import time
from multiprocessing.shared_memory import SharedMemory
from pathlib import Path
from typing import Any, Optional

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dataclasses import asdict
from emu.dsp_engine.dsp_wrapper import AmperoDSPEngine
from emu.mcu.firmware_loader import prepare_firmware
from emu.mcu.native_mcu import NativeMCUBackend, is_native_mcu_available
from emu.mcu.rt1052_emu import ModelAddrs, RT1052Emulator
from emu.ui.app import run_app

LCD_W = 800
LCD_H = 480
FB_BYTES = LCD_W * LCD_H * 3


class DSPHostAdapter:
    """Adapts AmperoDSPEngine to the duck-typed dsp_backend contract of emu.ui.app."""

    def __init__(self, engine: AmperoDSPEngine) -> None:
        self.engine = engine
        self._current_preset: Optional[dict[str, Any]] = None
        self._current_scene: int = 0
        self._lock = threading.Lock()
        self.ipc_count: int = 0
        self.last_ipc_cmd: Optional[int] = None
        self._ipc_err_logged: bool = False

    def process(self, in_stereo_f32: np.ndarray) -> np.ndarray:
        with self._lock:
            return self.engine.process(in_stereo_f32)

    def load_preset(self, preset_dict: dict[str, Any]) -> None:
        self._current_preset = preset_dict
        with self._lock:
            self.engine.load_preset_dict(preset_dict, self._current_scene)

    def set_scene(self, scene_idx: int) -> None:
        self._current_scene = int(scene_idx)
        if self._current_preset is not None:
            with self._lock:
                self.engine.load_preset_dict(self._current_preset, self._current_scene)

    def set_param(self, slot_idx: int, param_idx: int, real_val: float) -> None:
        with self._lock:
            self.engine.set_slot_param(int(slot_idx), int(param_idx), float(real_val))

    def set_slot_bypass(self, slot_idx: int, enabled: bool) -> None:
        # Note: app.py passes `new_en` (True=ON), while AmperoDSPEngine expects `bypassed` (True=OFF).
        with self._lock:
            self.engine.set_slot_bypass(int(slot_idx), not bool(enabled))

    def set_drums(self, playing: bool, pattern: int = 0, bpm: float = 120.0, level: float = 0.7) -> None:
        with self._lock:
            self.engine.set_drum(bool(playing), int(pattern), float(bpm), float(level))

    def set_looper(self, action: int, level: float = 0.8) -> None:
        with self._lock:
            self.engine.set_looper(int(action), float(level))

    def set_master_volume(self, vol: float) -> None:
        with self._lock:
            self.engine.set_master_volume(float(vol))

    def load_ir(self, path: str, slot_idx: int = -1) -> tuple[bool, str]:
        with self._lock:
            return self.engine.load_ir_wav(path, slot_idx=slot_idx)

    def load_nam(self, path: str, slot_idx: int = -1) -> tuple[bool, str]:
        with self._lock:
            return self.engine.load_nam(path, slot_idx=slot_idx)

    def get_tuner(self) -> dict[str, Any]:
        with self._lock:
            return self.engine.get_tuner()

    def get_meters(self) -> dict[str, float]:
        with self._lock:
            return self.engine.get_meters()

    def get_cpu_load(self) -> float:
        with self._lock:
            return self.engine.get_cpu_load()

    def apply_dsp_ipc(self, cmd_id: int, payload: bytes) -> None:
        self.ipc_count += 1
        self.last_ipc_cmd = cmd_id
        with self._lock:
            try:
                self.engine.apply_dsp_ipc(cmd_id, payload)
            except Exception as exc:
                if not self._ipc_err_logged:
                    self._ipc_err_logged = True
                    print(f"[dsp-ipc] Error applying 0x{cmd_id:08X} ({len(payload)}B): {exc}", flush=True)


# ---------------------------------------------------------------------------
# Dedicated OS-Process Unicorn Backend (Zero Python GIL Contention!)
# ---------------------------------------------------------------------------
def _mcu_worker_main(
    model: str,
    shm_name: str,
    input_q: mp.Queue,
    dsp_q: mp.Queue,
    stats_arr: Any,  # mp.Array('Q', 7): [frames, dsp_cmds, instructions, in_app, pc, vsyncs, active_slot]
    stop_event: Any,
    systick_interval: int,
    step_size: int,
    use_snapshot: bool,
    fw_dir_str: Optional[str] = None,
    model_addrs_dict: Optional[dict[str, Any]] = None,
) -> None:
    """Spawn-safe top-level worker running Unicorn on its own CPU core."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    shm = SharedMemory(name=shm_name)
    fb_slots = np.ndarray((2, LCD_H, LCD_W, 3), dtype=np.uint8, buffer=shm.buf)
    last_frame_cnt = 0

    def on_dsp_cmd(cmd_id: int, payload: bytes) -> None:
        try:
            dsp_q.put_nowait((int(cmd_id), bytes(payload)))
        except Exception:
            pass

    try:
        resolved_addrs = ModelAddrs(**model_addrs_dict) if model_addrs_dict is not None else None
        emu = RT1052Emulator(
            model=model,
            on_dsp_cmd=on_dsp_cmd,
            systick_interval=systick_interval,
            use_snapshot=use_snapshot,
            fw_dir=(Path(fw_dir_str) if fw_dir_str else None),
            model_addrs=resolved_addrs,
        )
        # Immediately publish warm-boot frame on startup!
        if emu.periph.frame_count > 0:
            write_slot = 1 - (int(stats_arr[6]) & 1)
            np.copyto(fb_slots[write_slot], emu.periph.framebuffer)
            stats_arr[6] = write_slot
            last_frame_cnt = emu.periph.frame_count
            stats_arr[0] = last_frame_cnt
            stats_arr[1] = len(emu.dsp.cmd_log)
            stats_arr[2] = emu.instructions
            stats_arr[3] = 1 if emu.in_app_loop else 0
            stats_arr[4] = emu.get_stats()["pc"]
            stats_arr[5] = emu.periph.vsync_count
        # Keep non-swap RGB565->RGB888 capture capped at 30 FPS inside the worker
        emu.periph.min_capture_interval = 1.0 / 30.0

        while not stop_event.is_set():
            # Drain queued UI inputs non-blockingly
            while True:
                try:
                    msg = input_q.get_nowait()
                except py_queue.Empty:
                    break
                kind = msg[0]
                if kind == "stop":
                    return
                elif kind == "touch":
                    emu.set_touch(msg[1], msg[2], msg[3])
                elif kind == "gpio":
                    emu.set_gpio_pin(msg[1], msg[2], msg[3])
                elif kind == "adc":
                    emu.set_adc(msg[1], msg[2])
                elif kind == "ui_evt":
                    emu.post_ui_event(msg[1], msg[2], msg[3], msg[4])
                elif kind == "sr_sw":
                    emu.set_shift_reg_switches(msg[1])

            emu.step(step_size)

            cur_fc = emu.periph.frame_count
            if cur_fc != last_frame_cnt and cur_fc > 0:
                write_slot = 1 - (int(stats_arr[6]) & 1)
                np.copyto(fb_slots[write_slot], emu.periph.framebuffer)
                stats_arr[6] = write_slot
                stats_arr[0] = cur_fc
                last_frame_cnt = cur_fc

            stats_arr[1] = len(emu.dsp.cmd_log)
            stats_arr[2] = emu.instructions
            stats_arr[3] = 1 if emu.in_app_loop else 0
            stats_arr[4] = emu.get_stats()["pc"]
            stats_arr[5] = emu.periph.vsync_count

            if emu.faults:
                break
    finally:
        try:
            shm.close()
        except Exception:
            pass


class ProcessMCUBackend:
    """Runs RT1052Emulator in a separate OS process with SharedMemory framebuffer."""

    def __init__(
        self,
        model: str,
        on_dsp_cmd=None,
        systick_interval: int = 20_000,
        step_size: int = 60_000,
        use_snapshot: bool = True,
        fw_dir: Optional[Path] = None,
        model_addrs: Optional[ModelAddrs] = None,
    ) -> None:
        self.model = model
        self._on_dsp_cmd = on_dsp_cmd
        self._systick_interval = systick_interval
        self._step_size = step_size
        self._use_snapshot = use_snapshot
        self._fw_dir_str = str(fw_dir) if fw_dir is not None else None
        self._model_addrs_dict = asdict(model_addrs) if model_addrs is not None else None

        ctx = mp.get_context("spawn")
        self._ctx = ctx
        self._shm = SharedMemory(create=True, size=2 * FB_BYTES)
        self._fb_slots = np.ndarray((2, LCD_H, LCD_W, 3), dtype=np.uint8, buffer=self._shm.buf)
        self._fb_slots.fill(0)

        self._input_q: mp.Queue = ctx.Queue()
        self._dsp_q: mp.Queue = ctx.Queue()
        self._stats_arr = ctx.Array("Q", 7, lock=False)
        self._stop_event = ctx.Event()
        self._proc: Optional[mp.Process] = None
        self._dsp_thread: Optional[threading.Thread] = None
        self._running = False

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._stop_event.clear()
        self._proc = self._ctx.Process(
            target=_mcu_worker_main,
            args=(
                self.model,
                self._shm.name,
                self._input_q,
                self._dsp_q,
                self._stats_arr,
                self._stop_event,
                self._systick_interval,
                self._step_size,
                self._use_snapshot,
                self._fw_dir_str,
                self._model_addrs_dict,
            ),
            name=f"rt1052-{self.model}",
            daemon=True,
        )
        self._proc.start()

        if self._on_dsp_cmd is not None:
            self._dsp_thread = threading.Thread(
                target=self._dsp_listener,
                name=f"rt1052-dsp-ipc-{self.model}",
                daemon=True,
            )
            self._dsp_thread.start()

    def _dsp_listener(self) -> None:
        while self._running:
            try:
                item = self._dsp_q.get(timeout=0.1)
            except py_queue.Empty:
                continue
            except Exception:
                break
            if item is None:
                break
            cmd_id, payload = item
            try:
                self._on_dsp_cmd(cmd_id, payload)
            except Exception:
                pass

    def stop(self) -> None:
        self._running = False
        self._stop_event.set()
        try:
            self._input_q.put_nowait(("stop",))
        except Exception:
            pass
        try:
            self._dsp_q.put_nowait(None)
        except Exception:
            pass

        if self._proc is not None:
            self._proc.join(timeout=2.0)
            if self._proc.is_alive():
                self._proc.terminate()
                self._proc.join(timeout=1.0)
            self._proc = None

        if self._dsp_thread is not None:
            self._dsp_thread.join(timeout=1.0)
            self._dsp_thread = None

        try:
            self._input_q.close()
            self._dsp_q.close()
        except Exception:
            pass

        if self._shm is not None:
            try:
                self._shm.close()
            except Exception:
                pass
            try:
                self._shm.unlink()
            except Exception:
                pass
            self._shm = None

    # --- Public duck-typed mcu_backend interface ---

    def step(self, max_instructions: int = 200_000) -> int:
        return 0

    def set_touch(self, x: int, y: int, pressed: bool) -> None:
        try:
            self._input_q.put_nowait(("touch", int(x), int(y), bool(pressed)))
        except Exception:
            pass

    def set_gpio_pin(self, port: int, pin: int, level: int) -> None:
        try:
            self._input_q.put_nowait(("gpio", int(port), int(pin), int(level)))
        except Exception:
            pass

    def set_adc(self, adc_num: int, value_12bit: int) -> None:
        try:
            self._input_q.put_nowait(("adc", int(adc_num), int(value_12bit)))
        except Exception:
            pass

    def post_ui_event(self, ev_type: int, ev_id: int, ev_state: int, ev_extra: int = 0) -> None:
        try:
            self._input_q.put_nowait(("ui_evt", int(ev_type), int(ev_id), int(ev_state), int(ev_extra)))
        except Exception:
            pass

    def set_shift_reg_switches(self, mask16: int) -> None:
        try:
            self._input_q.put_nowait(("sr_sw", int(mask16) & 0xFFFF))
        except Exception:
            pass

    def get_framebuffer_rgb(self) -> np.ndarray:
        return self._fb_slots[int(self._stats_arr[6]) & 1]

    def get_stats(self) -> dict:
        arr = self._stats_arr
        return {
            "frames": int(arr[0]),
            "dsp_cmds": int(arr[1]),
            "instructions": int(arr[2]),
            "in_app_loop": bool(arr[3]),
            "pc": int(arr[4]),
            "vsyncs": int(arr[5]),
            "model": self.model,
        }


class InProcessMCUBackend:
    """In-process wrapper used strictly for fast --headless-smoke runs (zero spawn overhead)."""

    def __init__(
        self,
        model: str,
        on_dsp_cmd=None,
        systick_interval: int = 20_000,
        use_snapshot: bool = True,
        fw_dir: Optional[Path] = None,
        model_addrs: Optional[ModelAddrs] = None,
    ) -> None:
        self.emu = RT1052Emulator(
            model=model,
            on_dsp_cmd=on_dsp_cmd,
            systick_interval=systick_interval,
            use_snapshot=use_snapshot,
            fw_dir=fw_dir,
            model_addrs=model_addrs,
        )

    def preboot_sync(self, max_steps: int = 4500, step_size: int = 200_000, wait_for_app: bool = True) -> dict:
        if self.emu.loaded_from_snapshot:
            self.emu.step(step_size)
            self.emu.periph.refresh_framebuffer_from_mem()
            return self.emu.get_stats()
        for _ in range(max_steps):
            self.emu.step(step_size)
            if self.emu.faults:
                break
            if self.emu.periph.vsync_count > 0 or self.emu.periph.frame_count > 0:
                if (not wait_for_app) or self.emu.in_app_loop:
                    for _ in range(5):
                        self.emu.step(step_size)
                    break
        self.emu.periph.refresh_framebuffer_from_mem()
        if self.emu.periph.frame_count == 0 and self.emu.periph.vsync_count > 0:
            self.emu.periph._capture_frame(self.emu.periph.last_fb_addr)
        return self.emu.get_stats()

    def step(self, max_instructions: int = 200_000) -> int:
        return self.emu.step(max_instructions)

    def set_touch(self, x: int, y: int, pressed: bool) -> None:
        self.emu.set_touch(x, y, pressed)

    def set_gpio_pin(self, port: int, pin: int, level: int) -> None:
        self.emu.set_gpio_pin(port, pin, level)

    def set_adc(self, adc_num: int, value_12bit: int) -> None:
        self.emu.set_adc(adc_num, value_12bit)

    def get_framebuffer_rgb(self) -> np.ndarray:
        return self.emu.get_framebuffer_rgb()

    def get_stats(self) -> dict:
        return self.emu.get_stats()

    def stop(self) -> None:
        pass


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Hotone Ampero II (MP-350) & Ampero II Stage (MP-380) Emulator")
    parser.add_argument("--model", choices=("mp380", "mp350"), default=None, help="Hardware model override (auto-detected if --firmware is set)")
    parser.add_argument("--firmware", type=str, default=None, help="Path to Hotone firmware .bin, .zip, or unpacked directory")
    parser.add_argument("--dsp-only", action="store_true", help="Skip Unicorn MCU emulation and use procedural UI + live DSP")
    parser.add_argument("--ui-mode", choices=("live", "fast"), default="live", help="Initial display mode when MCU is active (toggle anytime with [F])")
    parser.add_argument("--sample-rate", type=int, default=48000, help="Audio DSP sample rate (default: 48000)")
    parser.add_argument("--block-size", type=int, default=128, help="WASAPI buffer size in samples (default: 128)")
    parser.add_argument("--systick-interval", type=int, default=20000, help="Unicorn MCU SysTick interval in instructions (default: 20000)")
    parser.add_argument("--headless-smoke", action="store_true", help="Render 1 frame to PNG and exit 0")
    parser.add_argument("--smoke-out", type=str, default=None, help="Output PNG path for --headless-smoke")
    parser.add_argument("--boot-steps", type=int, default=4500, help="Max preboot steps in --headless-smoke live MCU mode")
    parser.add_argument("--cold-boot", action="store_true", help="Skip warm_boot.snap and run full boot animation from Reset_Handler")
    parser.add_argument("--audio", choices=("auto", "asio", "wasapi", "none"), default="auto", help="Audio backend (default: auto = ASIO first -> WASAPI)")
    parser.add_argument("--asio-driver", type=str, default="", help="Exact ASIO driver name (empty = auto-select first, e.g. BEHRINGER USB AUDIO)")
    parser.add_argument("--asio-input-mode", type=int, choices=(0, 1, 2, 3), default=0, help="ASIO input routing: 0=Auto, 1=IN1, 2=IN2, 3=Stereo")
    parser.add_argument("--wasapi-in", type=int, default=None, help="WASAPI/sounddevice input device index")
    parser.add_argument("--wasapi-out", type=int, default=None, help="WASAPI/sounddevice output device index")
    parser.add_argument("--ir", type=str, default=None, help="Initial cabinet IR (.wav) to load on startup")
    parser.add_argument("--nam", type=str, default=None, help="Initial NAM capture (.nam/.json) to load on startup")
    parser.add_argument("--test-di", action="store_true", help="Enable built-in guitar DI test riff on startup")
    parser.add_argument("--midi-bridge", action="store_true", help="Enable Hotone SysEx virtual MIDI bridge (loopMIDI/Hotone)")
    parser.add_argument("--midi-port", type=str, default="", help="Optional virtual MIDI port name substring")
    parser.add_argument("--ble", action="store_true", help="Enable PC Bluetooth LE MIDI GATT server for mobile apps")
    parser.add_argument("--wifi-remote", action="store_true", help="Enable PC Wi-Fi/LAN mobile remote web UI")
    parser.add_argument("--wifi-port", type=int, default=8380, help="Wi-Fi mobile remote HTTP/WS port (default: 8380)")
    args = parser.parse_args(argv)
    use_snapshot = not args.cold_boot

    # Resolve optional custom .bin/.zip firmware file
    custom_fw_dir: Optional[Path] = None
    custom_addrs: Optional[ModelAddrs] = None
    firmware_label: Optional[str] = None
    model = args.model or "mp380"

    if args.firmware:
        print(f"[ampero2-emu] Preparing firmware: {args.firmware}")
        custom_fw_dir, model, fw_info, custom_addrs = prepare_firmware(
            args.firmware,
            model_override=args.model,
        )
        firmware_label = f"{fw_info.model_raw} {fw_info.version}"
        print(
            f"[ampero2-emu] Firmware ready: {fw_info.model_raw} {fw_info.version} "
            f"(model={model}, crc={fw_info.crc_detail}, snap={fw_info.has_warm_snap}, dir={custom_fw_dir.name})"
        )
        if fw_info.note:
            print(f"[ampero2-emu] Note: {fw_info.note}")

    if args.headless_smoke:
        os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
        os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

    smoke_out = args.smoke_out
    if args.headless_smoke and not smoke_out:
        tag = "dsp" if args.dsp_only else "full"
        smoke_out = str(ROOT / "emu" / f"{tag}_smoke_{model}.png")

    print(f"[ampero2-emu] Initializing {model.upper()} DSP engine @ {args.sample_rate} Hz...")
    dsp_engine = AmperoDSPEngine(sample_rate=args.sample_rate)
    dsp_adapter = DSPHostAdapter(dsp_engine)
    print(
        f"[ampero2-emu] DSP ready: {dsp_engine.get_sharc_ir_count()} SHARC+ IRs, "
        f"{dsp_engine.get_drum_sample_count()} drum samples"
    )

    mcu_holder: list[Any] = [None]

    def switch_mcu_model(new_model: str) -> Any:
        old = mcu_holder[0]
        if old is not None:
            old.stop()
        if is_native_mcu_available():
            print(f"[ampero2-emu] Switching native C++ MCU -> {new_model.upper()}...")
            nxt = NativeMCUBackend(
                model=new_model,
                on_dsp_cmd=dsp_adapter.apply_dsp_ipc,
                systick_interval=args.systick_interval,
                use_snapshot=use_snapshot,
            )
        else:
            print(f"[ampero2-emu] Switching MCU process -> {new_model.upper()}...")
            nxt = ProcessMCUBackend(
                model=new_model,
                on_dsp_cmd=dsp_adapter.apply_dsp_ipc,
                systick_interval=args.systick_interval,
                use_snapshot=use_snapshot,
            )
        nxt.start()
        mcu_holder[0] = nxt
        return nxt

    if not args.dsp_only:
        if args.headless_smoke:
            print(f"[ampero2-emu] Starting in-process Unicorn MIMXRT1052 MCU ({model.upper()}) for smoke test...")
            mcu_backend = InProcessMCUBackend(
                model=model,
                on_dsp_cmd=dsp_adapter.apply_dsp_ipc,
                systick_interval=args.systick_interval,
                use_snapshot=use_snapshot,
                fw_dir=custom_fw_dir,
                model_addrs=custom_addrs,
            )
            t0 = time.perf_counter()
            stats = mcu_backend.preboot_sync(max_steps=args.boot_steps, wait_for_app=True)
            dt = time.perf_counter() - t0
            print(
                f"[ampero2-emu] Headless MCU boot done in {dt:.2f}s (snap={mcu_backend.emu.loaded_from_snapshot}): "
                f"in_app={stats['in_app_loop']} frames={stats['frames']} "
                f"dsp_cmds={stats['dsp_cmds']} ipc_forwarded={dsp_adapter.ipc_count}"
            )
            mcu_holder[0] = mcu_backend
        elif is_native_mcu_available():
            print(f"[ampero2-emu] Starting NATIVE C++ Unicorn MIMXRT1052 MCU ({model.upper()}, warm_snap={use_snapshot})...")
            mcu_backend = NativeMCUBackend(
                model=model,
                on_dsp_cmd=dsp_adapter.apply_dsp_ipc,
                systick_interval=args.systick_interval,
                use_snapshot=use_snapshot,
                fw_dir=custom_fw_dir,
                model_addrs=custom_addrs,
            )
            mcu_backend.start()
            mcu_holder[0] = mcu_backend
        else:
            print(f"[ampero2-emu] Starting isolated Unicorn MIMXRT1052 MCU process ({model.upper()}, warm_snap={use_snapshot})...")
            mcu_backend = ProcessMCUBackend(
                model=model,
                on_dsp_cmd=dsp_adapter.apply_dsp_ipc,
                systick_interval=args.systick_interval,
                use_snapshot=use_snapshot,
                fw_dir=custom_fw_dir,
                model_addrs=custom_addrs,
            )
            mcu_backend.start()
            mcu_holder[0] = mcu_backend

    try:
        return run_app(
            model=model,
            mcu_backend=mcu_holder[0],
            dsp_backend=dsp_adapter,
            dsp_only=args.dsp_only,
            headless_smoke=args.headless_smoke,
            smoke_out=smoke_out,
            on_model_switch=(None if (args.dsp_only or args.headless_smoke) else switch_mcu_model),
            audio_mode=args.audio,
            asio_driver=args.asio_driver,
            asio_input_mode=args.asio_input_mode,
            wasapi_in=args.wasapi_in,
            wasapi_out=args.wasapi_out,
            sample_rate=args.sample_rate,
            block_size=args.block_size,
            start_fast_ui=(args.ui_mode == "fast"),
            initial_ir=args.ir,
            initial_nam=args.nam,
            initial_test_di=args.test_di,
            firmware_label=firmware_label,
            comms_config={
                "midi_bridge": bool(args.midi_bridge),
                "midi_port": args.midi_port,
                "ble": bool(args.ble),
                "wifi_remote": bool(args.wifi_remote),
                "wifi_port": int(args.wifi_port),
            },
        )
    finally:
        if mcu_holder[0] is not None:
            mcu_holder[0].stop()


if __name__ == "__main__":
    mp.freeze_support()
    raise SystemExit(main())
