"""Interactive Pygame hardware emulator host for Hotone Ampero II & II Stage.

Supports both:
  - Hotone Ampero II (MP-350): 4 footswitches, built-in Expression Pedal, 4 scenes
  - Hotone Ampero II Stage (MP-380): 8 footswitches, BT/Wi-Fi ESP32 badge, 5 scenes

Usage:
  python emu/ui/app.py --model mp380 --dsp-only
  python emu/ui/app.py --model mp350 --dsp-only --headless-smoke
  python emu/ui/app.py --model mp380 --dsp-only --headless-smoke --smoke-out out.png
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

# Ensure package imports work when invoked directly (`python emu/ui/app.py`)
_THIS_FILE = Path(__file__).resolve()
_REPO_ROOT = _THIS_FILE.parents[2]
if __package__ in (None, ""):
    if str(_REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(_REPO_ROOT))
    from emu.ui.audio_io import AudioHost
    from emu.ui.panel_map import (
        LCD_HEIGHT,
        LCD_WIDTH,
        ModelPanelMap,
        PanelStateBridge,
        get_panel_map,
    )
else:
    from .audio_io import AudioHost
    from .panel_map import (
        LCD_HEIGHT,
        LCD_WIDTH,
        ModelPanelMap,
        PanelStateBridge,
        get_panel_map,
    )

# Note: pygame is imported lazily inside run_app() / after SDL_VIDEODRIVER is set
# so `--headless-smoke` can always select the dummy video driver cleanly.


# ---------------------------------------------------------------------------
# Color Palette & Category Styling
# ---------------------------------------------------------------------------
BG_STUDIO = (14, 16, 20)
TOPBAR_BG = (20, 23, 29)
TOPBAR_BORDER = (42, 48, 58)
TUNER_STRIP_BG = (17, 20, 25)

CHASSIS_MP380 = (26, 29, 36)
CHASSIS_MP380_HI = (42, 47, 57)
CHASSIS_MP380_ACCENT = (0, 200, 235)

CHASSIS_MP350 = (33, 34, 40)
CHASSIS_MP350_HI = (54, 55, 64)
CHASSIS_MP350_ACCENT = (242, 154, 46)

TEXT_PRIMARY = (238, 242, 248)
TEXT_MUTED = (142, 152, 168)
TEXT_DIM = (92, 100, 114)

BTN_BG = (32, 37, 46)
BTN_HOVER = (46, 54, 68)
BTN_ACTIVE = (24, 130, 168)
BTN_GREEN = (28, 168, 96)
BTN_AMBER = (212, 132, 32)
BTN_RED = (204, 58, 62)

SCREEN_BG = (12, 15, 22)
SCREEN_PANEL = (20, 25, 36)
SCREEN_CARD = (28, 34, 48)
SCREEN_BORDER = (52, 62, 82)

CATEGORY_COLORS: Dict[str, Tuple[int, int, int]] = {
    "DYN": (56, 178, 246),
    "FREQ": (46, 206, 202),
    "EQ": (46, 206, 202),
    "SYNTH": (196, 112, 250),
    "DRV": (244, 114, 46),
    "MOD": (152, 108, 245),
    "WAH": (150, 218, 56),
    "VOL": (122, 136, 156),
    "FXLOOP": (122, 136, 156),
    "FXSND": (122, 136, 156),
    "FXRTN": (122, 136, 156),
    "AMP": (242, 174, 46),
    "PREAMP": (235, 148, 52),
    "CAB": (42, 192, 152),
    "IR": (38, 186, 172),
    "DLY": (48, 198, 118),
    "RVB": (92, 126, 248),
    "SPECIAL": (236, 98, 168),
    "VOCAL": (242, 106, 138),
    "CATCH": (228, 86, 196),
    "NAM": (224, 72, 182),
}

SCENE_COLORS: List[Tuple[int, int, int]] = [
    (38, 196, 122),   # Scene 1: Emerald
    (48, 168, 246),   # Scene 2: Sky
    (244, 162, 46),   # Scene 3: Amber
    (216, 92, 242),   # Scene 4: Violet
    (244, 86, 106),   # Scene 5: Coral
]

WIN_W, WIN_H = 1280, 860
TOPBAR_H = 62
STRIP_H = 30
DROPDOWN_MAX_ROWS = 14


# ---------------------------------------------------------------------------
# Preset & Effect Catalog Loader
# ---------------------------------------------------------------------------
def _make_fallback_preset(model_id: str) -> dict:
    scene_cnt = 5 if model_id == "mp380" else 4
    slots = []
    defs = [
        ("DYN", "0x00000000"),
        ("WAH", "0x05000005"),
        ("DRV", "0x03000000"),
        ("AMP", "0x07000000"),
        ("IR", "0x0a000059"),
        ("EQ", "0x01000035"),
        ("MOD", None),
        ("DLY", "0x0b00001a"),
        ("RVB", "0x0c00000b"),
        (None, None),
        (None, None),
        (None, None),
    ]
    for i, (cat, eid) in enumerate(defs):
        slots.append(
            {
                "slot": i,
                "empty": eid is None,
                "raw_effect_id": eid,
                "category": cat,
                "algorithm_id": 0 if eid else None,
            }
        )
    scenes = []
    for s in range(scene_cnt):
        scenes.append(
            {
                "scene_index": s,
                "name": None,
                "active_flag": 1 if s == 0 else 0,
                "patch_volume": 70,
                "bpm": 120,
                "slots": [
                    {
                        "slot": i,
                        "enabled": (not slots[i]["empty"]) and (i not in (1, 6)),
                        "params": [45.0, 50.0, 60.0, 40.0, 55.0, 50.0],
                    }
                    for i in range(12)
                ],
            }
        )
    return {
        "index": 0,
        "bank": 0,
        "patch_in_bank": 0,
        "name": "Ampero To Stage" if model_id == "mp380" else "Ampero II",
        "slots": slots,
        "scene_count": scene_cnt,
        "scenes": scenes,
        "routing": {"slot_order_0x83_0x8e": list(range(12))},
    }


def load_model_data(model_id: str) -> Tuple[List[dict], Dict[str, dict]]:
    """Load factory presets and effect catalog lookup for mp350 or mp380."""
    presets: List[dict] = []
    catalog: Dict[str, dict] = {}

    preset_path = _REPO_ROOT / "firmware" / f"extracted_presets_{model_id}.json"
    if preset_path.exists():
        try:
            raw = json.loads(preset_path.read_text(encoding="utf-8"))
            loaded = raw.get("presets", []) if isinstance(raw, dict) else raw
            if isinstance(loaded, list) and loaded:
                presets = loaded
        except Exception:
            pass
    if not presets:
        presets = [_make_fallback_preset(model_id)]

    cat_path = _REPO_ROOT / "docs" / f"effects_catalog_{model_id}.json"
    if cat_path.exists():
        try:
            raw_cat = json.loads(cat_path.read_text(encoding="utf-8"))
            cats = raw_cat.get("categories", {})
            for cat_name, cat_obj in cats.items():
                if not isinstance(cat_obj, dict):
                    continue
                for eff in cat_obj.get("effects", []):
                    eid = eff.get("effect_id")
                    if eid:
                        catalog[str(eid).lower()] = {
                            "name": eff.get("name") or f"{cat_name} #{eff.get('index_in_group', 0)}",
                            "category": eff.get("category") or cat_name,
                            "group_name": eff.get("group_name") or cat_name,
                            "params": eff.get("params") or [],
                        }
        except Exception:
            pass

    return presets, catalog


def _open_file_dialog(title: str, filetypes: List[Tuple[str, str]]) -> Optional[str]:
    """Lazy-import tkinter.filedialog so headless runs never load tkinter."""
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        path = filedialog.askopenfilename(title=title, filetypes=filetypes)
        root.destroy()
        return path if path else None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# UI State & Helper Structures
# ---------------------------------------------------------------------------
@dataclass
class KnobState:
    label: str
    value: float = 0.5  # normalized 0..1
    angle: float = 0.0
    enc_idx: int = 1
    dragging: bool = False


@dataclass
class EmulatorUIState:
    model_id: str = "mp380"
    dsp_only: bool = True
    preset_idx: int = 0
    scene_idx: int = 0
    selected_slot: int = 3  # Default to AMP slot for rich initial inspector view
    dropdown_open: bool = False
    dropdown_scroll: int = 0
    tuner_open: bool = False
    looper_open: bool = False
    looper_mode: str = "IDLE"  # IDLE | REC | PLAY | DUB | STOP
    looper_pos: float = 0.0
    looper_len: float = 0.0
    drums_on: bool = False
    exp_pedal: float = 0.72
    bpm: int = 120
    tap_times: List[float] = field(default_factory=list)
    loaded_ir: Optional[str] = None
    loaded_nam: Optional[str] = None
    status_toast: str = ""
    status_toast_until: float = 0.0
    active_fs_flash: Dict[int, float] = field(default_factory=dict)
    fs_pressed: Dict[int, bool] = field(default_factory=dict)
    btn_pressed: Dict[str, bool] = field(default_factory=dict)
    knobs: List[KnobState] = field(default_factory=list)
    main_enc_angle: float = 0.0
    # Mutable working copy of current scene slot bypass & params for procedural editing
    slot_enabled: List[bool] = field(default_factory=lambda: [False] * 12)
    slot_params: List[List[float]] = field(default_factory=lambda: [[] for _ in range(12)])
    patch_volume: int = 70
    # Screen touch forwarding state
    touch_down: bool = False
    last_touch_xy: Tuple[int, int] = (0, 0)
    # Simulated tuner pitch (used when dsp_backend doesn't supply one)
    tuner_note: str = "E2"
    tuner_hz: float = 82.41
    tuner_cents: float = 0.0
    # Frame pacing / stats
    fps: float = 0.0
    frame_count: int = 0
    start_time: float = field(default_factory=time.monotonic)


# ---------------------------------------------------------------------------
# Main Host Class
# ---------------------------------------------------------------------------
class AmperoEmulatorHost:
    def __init__(
        self,
        model: str = "mp380",
        mcu_backend=None,
        dsp_backend=None,
        dsp_only: bool = False,
        headless_smoke: bool = False,
        on_model_switch=None,
        audio_mode: str = "auto",
        asio_driver: str = "",
        asio_input_mode: int = 0,
        wasapi_in: Optional[int] = None,
        wasapi_out: Optional[int] = None,
        sample_rate: int = 48000,
        block_size: int = 128,
        start_fast_ui: bool = False,
        initial_ir: Optional[str] = None,
        initial_nam: Optional[str] = None,
        initial_test_di: bool = False,
        firmware_label: Optional[str] = None,
        comms_config: Optional[Dict[str, Any]] = None,
    ):
        import queue as _queue
        self.panel: ModelPanelMap = get_panel_map(model)
        self.bridge = PanelStateBridge(self.panel)
        self.mcu_backend = mcu_backend
        self.dsp_backend = dsp_backend
        self.headless_smoke = headless_smoke
        self.on_model_switch = on_model_switch
        self.firmware_label = firmware_label
        self._comms_config = dict(comms_config or {})
        self._remote_q: "_queue.SimpleQueue[Tuple[str, Dict[str, Any]]]" = _queue.SimpleQueue()
        self._midi_bridge = None
        self._ble_bridge = None
        self._wifi_server = None
        self._sysex_engine = None

        self.state = EmulatorUIState(
            model_id=self.panel.model_id,
            dsp_only=dsp_only or start_fast_ui or (mcu_backend is None),
        )
        self._init_knobs()

        self._presets_cache: Dict[str, List[dict]] = {}
        self._catalog_cache: Dict[str, Dict[str, dict]] = {}
        self._load_model_assets(self.panel.model_id)
        self._apply_preset(0, scene_idx=0, notify_dsp=True)

        # Audio host wired to optional native C++ ASIO engine + dsp_backend
        dsp_fn = None
        if dsp_backend is not None and hasattr(dsp_backend, "process"):
            dsp_fn = dsp_backend.process
        asio_eng = getattr(dsp_backend, "engine", dsp_backend) if dsp_backend is not None else None
        self.audio = AudioHost(
            sample_rate=sample_rate,
            block_size=block_size,
            input_device=wasapi_in,
            output_device=wasapi_out,
            dsp_process_fn=dsp_fn,
            asio_engine=asio_eng,
            audio_mode=audio_mode,
            asio_driver=asio_driver,
            asio_input_mode=asio_input_mode,
        )
        self.audio.start(headless=headless_smoke)

        # Optional initial IR / NAM / Test DI
        if initial_ir and Path(initial_ir).is_file():
            self.state.loaded_ir = initial_ir
            if self.dsp_backend is not None and hasattr(self.dsp_backend, "load_ir"):
                try:
                    self.dsp_backend.load_ir(initial_ir)
                except Exception:
                    pass
        if initial_nam and Path(initial_nam).is_file():
            self.state.loaded_nam = initial_nam
            if self.dsp_backend is not None and hasattr(self.dsp_backend, "load_nam"):
                try:
                    self.dsp_backend.load_nam(initial_nam)
                except Exception:
                    pass
        if initial_test_di:
            self.audio.set_test_di(True)
        if not headless_smoke and self._comms_config:
            self._start_comms()

        # Cached interactive rects rebuilt each render
        self.rects: Dict[str, object] = {}
        self._drag_kind: Optional[str] = None
        self._drag_idx: int = -1
        self._drag_start_y: int = 0
        self._drag_last_xy: Tuple[int, int] = (0, 0)
        self._drag_step_accum: float = 0.0
        self._drag_move_dist: int = 0
        self._drag_start_val: float = 0.0
        self._last_slot_click: Tuple[int, float] = (-1, 0.0)

        # Pygame handles (created in init_pygame)
        import pygame as _pg

        self.pg = _pg
        self.surface = None
        self.fonts: Dict[str, object] = {}
        self._screen_surface = None
        self._cached_mcu_frame_id: int = -1
        self._cached_mcu_surf = None
        self._chassis_bg_cache: Dict[str, object] = {}
        self._fs_press_t: Dict[int, float] = {}
        self._drag_last_step: int = 0
        self._drag_moved: bool = False
        self._auto_touch_release_at: float = 0.0
        self._auto_touch_xy: Tuple[int, int] = (0, 0)
        self._running = True

    def _start_comms(self) -> None:
        cfg = self._comms_config
        want_midi = bool(cfg.get("midi_bridge"))
        want_ble = bool(cfg.get("ble"))
        want_wifi = bool(cfg.get("wifi_remote"))
        if not (want_midi or want_ble or want_wifi):
            return
        try:
            from emu.comms.hotone_sysex import HotoneSysExEngine
            self._sysex_engine = HotoneSysExEngine(
                model=self.panel.model_id,
                get_state=self.get_remote_state,
                on_action=self.queue_remote_action,
            )
        except Exception as exc:
            print(f"[comms] SysEx init failed: {exc}")
            return

        use_live_usb = bool(
            self.mcu_backend is not None
            and hasattr(self.mcu_backend, "push_usb_midi")
            and hasattr(self.mcu_backend, "set_usb_connected")
            and getattr(self.mcu_backend.cfg, "usb_midi_rx_fn", 0)
        )
        if use_live_usb and (want_midi or want_ble):
            self.mcu_backend.set_usb_connected(True)
            def _on_mcu_usb_tx(raw: bytes) -> None:
                if self._midi_bridge is not None and self._midi_bridge.active:
                    self._midi_bridge.send_sysex(raw)
                if self._ble_bridge is not None and self._ble_bridge.active and self._ble_bridge.client_count > 0:
                    self._ble_bridge.send_sysex(raw)
            self.mcu_backend.set_usb_midi_tx_callback(_on_mcu_usb_tx)
            print("[comms] Live MP-380 USB-MIDI firmware bridge ENABLED")

        if want_midi:
            try:
                from emu.comms.midi_bridge import HotoneMidiBridge
                default_port = "Ampero II Stage" if self.panel.model_id == "mp380" else "Ampero II Stomp"
                self._midi_bridge = HotoneMidiBridge(
                    self._sysex_engine,
                    port_hint=str(cfg.get("midi_port") or default_port),
                    on_cc=lambda _ch, cc, val: self.queue_remote_action("midi_cc", {"cc": cc, "val": val}),
                    on_pc=lambda pc: self.queue_remote_action("set_preset", {"preset_idx": pc}),
                    on_raw_sysex=(self.mcu_backend.push_usb_midi if use_live_usb else None),
                )
                ok = self._midi_bridge.start()
                print(f"[comms] MIDI bridge: {'ACTIVE' if ok else 'idle'} ({self._midi_bridge.status})")
            except Exception as exc:
                print(f"[comms] MIDI bridge error: {exc}")

        if want_ble:
            try:
                from emu.comms.ble_bridge import HotoneBleBridge
                self._ble_bridge = HotoneBleBridge(self._sysex_engine, device_name=self.panel.display_name)
                ok, err = self._ble_bridge.start()
                print(f"[comms] BLE MIDI server: {'ADVERTISING' if ok else 'unavailable'} ({err or self._ble_bridge.status})")
            except Exception as exc:
                print(f"[comms] BLE bridge error: {exc}")

        if want_wifi:
            try:
                from emu.comms.wifi_remote import WifiRemoteServer
                port = int(cfg.get("wifi_port") or 8380)
                self._wifi_server = WifiRemoteServer(
                    get_state=self.get_remote_state,
                    on_action=self.queue_remote_action,
                    port=port,
                )
                ok, info = self._wifi_server.start()
                print(f"[comms] Wi-Fi Remote: {'LIVE @ ' + info if ok else 'FAILED (' + info + ')'}")
            except Exception as exc:
                print(f"[comms] Wi-Fi remote error: {exc}")

    def _stop_comms(self) -> None:
        if self.mcu_backend is not None and hasattr(self.mcu_backend, "set_usb_connected"):
            try:
                self.mcu_backend.set_usb_midi_tx_callback(None)
                self.mcu_backend.set_usb_connected(False)
            except Exception:
                pass
        for attr in ("_wifi_server", "_ble_bridge", "_midi_bridge"):
            obj = getattr(self, attr, None)
            if obj is not None:
                try:
                    obj.stop()
                except Exception:
                    pass
                setattr(self, attr, None)

    def queue_remote_action(self, action: str, args: Optional[Dict[str, Any]] = None) -> None:
        self._remote_q.put((str(action), dict(args or {})))

    def get_remote_state(self) -> Dict[str, Any]:
        pr = self.current_preset
        slots_out = []
        eng = getattr(self.dsp_backend, "engine", None)
        for i in range(12):
            if eng is not None:
                try:
                    si = eng.get_slot_info(i)
                    empty = (si["eff_id"] == 0xFFFFFFFF)
                    slots_out.append({
                        "slot": i,
                        "empty": empty,
                        "bypassed": bool(si["bypassed"]),
                        "backend": si["backend"],
                        "name": si["backend"].split(":")[-1][:14] if not empty else "—",
                    })
                    continue
                except Exception:
                    pass
            slots_out.append({"slot": i, "empty": True, "bypassed": True, "backend": "empty", "name": "—"})

        meters = {
            "in_peak": float(getattr(self.state, "in_peak_l", getattr(self.state, "in_level", 0.0))),
            "out_peak": float(getattr(self.state, "out_peak_l", getattr(self.state, "out_level", 0.0))),
        }
        tuner = {"note": self.state.tuner_note, "freq_hz": self.state.tuner_freq, "cents": self.state.tuner_cents, "confidence": 0.9 if self.state.tuner_freq > 20 else 0.0}
        if eng is not None:
            try:
                meters = eng.get_meters()
                tuner = eng.get_tuner()
            except Exception:
                pass
        return {
            "model": self.panel.model_id,
            "preset_idx": self.state.preset_idx,
            "preset_name": str(pr.get("name", "Preset")),
            "scene_idx": self.state.scene_idx,
            "scene_count": self.panel.scene_count,
            "bpm": 120.0,
            "master_vol": float(getattr(self.state, "master_vol", 1.0)),
            "test_di": bool(self.audio.test_di.enabled),
            "drums_on": bool(self.state.drums_on),
            "slots": slots_out,
            "meters": meters,
            "tuner": tuner,
        }

    def _drain_remote_actions(self) -> None:
        for _ in range(32):
            try:
                action, kw = self._remote_q.get_nowait()
            except Exception:
                break
            try:
                if action == "prev_preset":
                    self._apply_preset(self.state.preset_idx - 1, scene_idx=0)
                elif action == "next_preset":
                    self._apply_preset(self.state.preset_idx + 1, scene_idx=0)
                elif action == "set_preset":
                    self._apply_preset(int(kw.get("preset_idx", 0)), scene_idx=0)
                elif action == "set_scene":
                    self.set_scene(int(kw.get("scene_idx", 0)))
                elif action == "toggle_slot":
                    s = int(kw.get("slot", 0))
                    eng = getattr(self.dsp_backend, "engine", None)
                    if eng is not None:
                        cur = eng.get_slot_info(s)
                        eng.set_slot_bypass(s, not bool(cur["bypassed"]))
                elif action == "set_slot_bypass":
                    eng = getattr(self.dsp_backend, "engine", None)
                    if eng is not None:
                        eng.set_slot_bypass(int(kw.get("slot", 0)), bool(kw.get("bypassed", False)))
                elif action == "set_slot_param":
                    eng = getattr(self.dsp_backend, "engine", None)
                    if eng is not None:
                        eng.set_slot_param(int(kw.get("slot", 0)), int(kw.get("param", 0)), float(kw.get("value", 0.0)))
                elif action == "set_master":
                    v = max(0.0, min(1.5, float(kw.get("value", 1.0))))
                    self.state.master_vol = v
                    eng = getattr(self.dsp_backend, "engine", None)
                    if eng is not None:
                        eng.set_master_volume(v)
                elif action == "toggle_di":
                    self.audio.set_test_di(not self.audio.test_di.enabled)
                    self._toast("Test DI Riff: ON" if self.audio.test_di.enabled else "Test DI Riff: OFF")
                elif action == "toggle_drums":
                    self.state.drums_on = not self.state.drums_on
                    if self.dsp_backend is not None and hasattr(self.dsp_backend, "set_drums"):
                        self.dsp_backend.set_drums(self.state.drums_on)
                    self._toast(f"Drums: {'ON' if self.state.drums_on else 'OFF'}")
                elif action == "looper_tap":
                    self.state.looper_open = True
                    eng = getattr(self.dsp_backend, "engine", None)
                    if eng is not None:
                        ls = eng.get_looper_state()["state"]
                        nxt = 1 if ls == 0 else (2 if ls == 1 else (3 if ls == 2 else 0))
                        eng.set_looper(nxt)
            except Exception:
                pass

    def _init_knobs(self) -> None:
        # Verified firmware UI_PostEvent encoder IDs: K1=1, K2=2, K3=3, MAIN_ENC=4
        self.state.knobs = [
            KnobState("K1", 0.50, 0.0, enc_idx=1),
            KnobState("K2", 0.55, 0.0, enc_idx=2),
            KnobState("K3", 0.60, 0.0, enc_idx=3),
        ]

    def _load_model_assets(self, model_id: str) -> None:
        if model_id not in self._presets_cache:
            presets, catalog = load_model_data(model_id)
            self._presets_cache[model_id] = presets
            self._catalog_cache[model_id] = catalog

    @property
    def presets(self) -> List[dict]:
        return self._presets_cache.get(self.panel.model_id, [])

    @property
    def catalog(self) -> Dict[str, dict]:
        return self._catalog_cache.get(self.panel.model_id, {})

    @property
    def current_preset(self) -> dict:
        ps = self.presets
        if not ps:
            return _make_fallback_preset(self.panel.model_id)
        return ps[self.state.preset_idx % len(ps)]

    def init_pygame(self) -> None:
        pg = self.pg
        pg.init()
        pg.font.init()
        if not self.headless_smoke:
            fw_suffix = f" | {self.firmware_label}" if self.firmware_label else ""
            pg.display.set_caption(
                f"Hotone {self.panel.display_name} ({self.panel.model_code}){fw_suffix} — Emulator Host"
            )
        if self.headless_smoke:
            self.surface = pg.display.set_mode((WIN_W, WIN_H))
        else:
            try:
                self.surface = pg.display.set_mode((WIN_W, WIN_H), pg.DOUBLEBUF, vsync=1)
            except Exception:
                try:
                    self.surface = pg.display.set_mode((WIN_W, WIN_H), pg.DOUBLEBUF)
                except Exception:
                    self.surface = pg.display.set_mode((WIN_W, WIN_H))
        self._screen_surface = pg.Surface((LCD_WIDTH, LCD_HEIGHT))

        def mkfont(size: int, bold: bool = False, mono: bool = False):
            candidates = (
                ["Consolas", "Cascadia Mono", "Courier New", "DejaVu Sans Mono"]
                if mono
                else ["Segoe UI", "Inter", "Arial", "DejaVu Sans"]
            )
            return pg.font.SysFont(candidates, size, bold=bold)

        self.fonts = {
            "xs": mkfont(11),
            "xs_b": mkfont(11, bold=True),
            "sm": mkfont(13),
            "sm_b": mkfont(13, bold=True),
            "md": mkfont(15),
            "md_b": mkfont(15, bold=True),
            "lg_b": mkfont(20, bold=True),
            "xl_b": mkfont(26, bold=True),
            "tuner": mkfont(68, bold=True),
            "mono_xs": mkfont(11, mono=True),
            "mono_sm": mkfont(13, mono=True),
            "mono_md": mkfont(15, bold=True, mono=True),
        }

    # ------------------------------------------------------------------
    # Toast & Model / Preset / Scene Switching
    # ------------------------------------------------------------------
    def _toast(self, msg: str, dur: float = 2.0) -> None:
        self.state.status_toast = msg
        self.state.status_toast_until = time.monotonic() + dur

    def switch_model(self, model_id: str) -> None:
        target = model_id.strip().lower().replace("-", "")
        if target == self.panel.model_id:
            return
        self.panel = get_panel_map(target)
        self.bridge.set_model(self.panel)
        self.state.model_id = self.panel.model_id
        self.state.dropdown_open = False
        self.state.dropdown_scroll = 0
        self._init_knobs()
        self._load_model_assets(self.panel.model_id)
        self._apply_preset(0, scene_idx=0, notify_dsp=True)
        if self.on_model_switch is not None:
            try:
                new_mcu = self.on_model_switch(self.panel.model_id)
                if new_mcu is not None:
                    self.mcu_backend = new_mcu
                self._cached_mcu_frame_id = -1
                self._cached_mcu_surf = None
            except Exception:
                pass
        if not self.headless_smoke:
            self.pg.display.set_caption(
                f"Hotone {self.panel.display_name} ({self.panel.model_code}) — Emulator Host"
            )
        self._toast(f"Switched to {self.panel.display_name} ({self.panel.model_code})")

    def _apply_preset(self, preset_idx: int, scene_idx: int = 0, notify_dsp: bool = True) -> None:
        ps = self.presets
        if not ps:
            return
        self.state.preset_idx = preset_idx % len(ps)
        pr = ps[self.state.preset_idx]
        max_sc = max(1, min(self.panel.scene_count, len(pr.get("scenes", [])) or 1))
        self.state.scene_idx = max(0, min(max_sc - 1, scene_idx))
        self._load_scene_into_state(pr, self.state.scene_idx)

        # Pick a nice non-empty slot to highlight (prefer AMP, else first non-empty)
        slots = pr.get("slots", [])
        if self.state.selected_slot >= len(slots) or slots[self.state.selected_slot].get("empty", True):
            amp_idx = next((i for i, s in enumerate(slots) if s.get("category") in ("AMP", "PREAMP", "NAM")), None)
            first_idx = next((i for i, s in enumerate(slots) if not s.get("empty", True)), 0)
            self.state.selected_slot = amp_idx if amp_idx is not None else first_idx
        self._sync_quick_knobs_from_selected()

        if notify_dsp and self.dsp_backend is not None:
            for fn_name, arg in (("load_preset", pr), ("set_scene", self.state.scene_idx)):
                fn = getattr(self.dsp_backend, fn_name, None)
                if callable(fn):
                    try:
                        fn(arg)
                    except Exception:
                        pass

    def _load_scene_into_state(self, preset: dict, scene_idx: int) -> None:
        scenes = preset.get("scenes", [])
        if not scenes:
            self.state.slot_enabled = [not s.get("empty", True) for s in preset.get("slots", [])[:12]]
            self.state.slot_params = [[] for _ in range(12)]
            return
        sc = scenes[scene_idx % len(scenes)]
        self.state.bpm = int(sc.get("bpm") or 120)
        self.state.patch_volume = int(sc.get("patch_volume") or 70)
        sc_slots = sc.get("slots", [])
        enabled = [False] * 12
        params: List[List[float]] = [[] for _ in range(12)]
        for item in sc_slots:
            idx = int(item.get("slot", -1))
            if 0 <= idx < 12:
                enabled[idx] = bool(item.get("enabled", False))
                params[idx] = [float(v) if v is not None else 0.0 for v in (item.get("params") or [])]
        self.state.slot_enabled = enabled
        self.state.slot_params = params

    def set_scene(self, scene_idx: int) -> None:
        pr = self.current_preset
        max_sc = max(1, min(self.panel.scene_count, len(pr.get("scenes", [])) or self.panel.scene_count))
        self.state.scene_idx = scene_idx % max_sc
        self._load_scene_into_state(pr, self.state.scene_idx)
        self._sync_quick_knobs_from_selected()
        if self.dsp_backend is not None and hasattr(self.dsp_backend, "set_scene"):
            try:
                self.dsp_backend.set_scene(self.state.scene_idx)
            except Exception:
                pass
        self._toast(f"Scene {self.state.scene_idx + 1} active")

    def _slot_meta(self, slot_idx: int) -> dict:
        slots = self.current_preset.get("slots", [])
        if not (0 <= slot_idx < len(slots)):
            return {"empty": True, "category": None, "name": "Empty", "group_name": "", "params": []}
        s = slots[slot_idx]
        if s.get("empty", True):
            return {"empty": True, "category": None, "name": "Empty", "group_name": "", "params": []}
        eid = str(s.get("raw_effect_id") or "").lower()
        cat = str(s.get("category") or "FX")
        eff = self.catalog.get(eid)
        if s.get("ir_name"):
            name = str(s["ir_name"])
            group = eff["group_name"] if eff else "IR Cab"
            params = eff["params"] if eff else []
        elif eff:
            name = eff["name"]
            group = eff["group_name"]
            params = eff["params"]
        else:
            name = f"{cat} #{s.get('algorithm_id', 0)}"
            group = cat
            params = []
        return {
            "empty": False,
            "category": cat,
            "name": name,
            "group_name": group,
            "params": params,
            "raw_effect_id": eid,
        }

    def _sync_quick_knobs_from_selected(self) -> None:
        meta = self._slot_meta(self.state.selected_slot)
        vals = self.state.slot_params[self.state.selected_slot]
        pdefs = meta.get("params", [])
        for i in range(3):
            k = self.state.knobs[i]
            if i < len(vals):
                pmin = float(pdefs[i].get("min", 0.0)) if i < len(pdefs) else 0.0
                pmax = float(pdefs[i].get("max", 100.0)) if i < len(pdefs) else 100.0
                span = max(1e-6, pmax - pmin)
                k.value = max(0.0, min(1.0, (vals[i] - pmin) / span))
                k.label = str(pdefs[i].get("name", f"P{i+1}"))[:8].upper() if i < len(pdefs) else f"P{i+1}"
            else:
                k.label = f"K{i+1}"

    def _set_slot_param_norm(self, slot_idx: int, param_idx: int, norm_val: float) -> None:
        norm_val = max(0.0, min(1.0, norm_val))
        meta = self._slot_meta(slot_idx)
        pdefs = meta.get("params", [])
        pmin = float(pdefs[param_idx].get("min", 0.0)) if param_idx < len(pdefs) else 0.0
        pmax = float(pdefs[param_idx].get("max", 100.0)) if param_idx < len(pdefs) else 100.0
        real_val = pmin + norm_val * (pmax - pmin)
        plist = self.state.slot_params[slot_idx]
        while len(plist) <= param_idx:
            plist.append(0.0)
        plist[param_idx] = real_val
        if param_idx < 3:
            self.state.knobs[param_idx].value = norm_val
        if self.dsp_backend is not None and hasattr(self.dsp_backend, "set_param"):
            try:
                self.dsp_backend.set_param(slot_idx, param_idx, real_val)
            except Exception:
                pass

    def toggle_slot_bypass(self, slot_idx: int) -> None:
        meta = self._slot_meta(slot_idx)
        if meta["empty"]:
            return
        new_en = not self.state.slot_enabled[slot_idx]
        self.state.slot_enabled[slot_idx] = new_en
        if self.dsp_backend is not None and hasattr(self.dsp_backend, "set_slot_bypass"):
            try:
                self.dsp_backend.set_slot_bypass(slot_idx, new_en)
            except Exception:
                pass
        self._toast(f"Slot {slot_idx+1} ({meta['category']}): {'ON' if new_en else 'BYPASSED'}")

    def _tap_mcu_screen(self, x: int, y: int) -> None:
        if self.mcu_backend is not None and hasattr(self.mcu_backend, "set_touch"):
            try:
                self.mcu_backend.set_touch(int(x), int(y), True)
                self._auto_touch_xy = (int(x), int(y))
                self._auto_touch_release_at = time.monotonic() + 0.045
            except Exception:
                pass

    def trigger_footswitch(self, fs_num: int, pressed: bool, long_press: bool = False) -> None:
        if fs_num < 1 or fs_num > self.panel.footswitch_count:
            return
        self.state.fs_pressed[fs_num] = pressed
        label = f"FS{fs_num}"
        if pressed:
            self._fs_press_t[fs_num] = time.monotonic()
            self.bridge.set_button(self.mcu_backend, label, True)
            self.state.active_fs_flash[fs_num] = time.monotonic() + 0.25
        else:
            held = time.monotonic() - self._fs_press_t.pop(fs_num, time.monotonic())
            self.bridge.set_button(self.mcu_backend, label, False, long_press=(long_press or held >= 0.55))
            return

        # In procedural mode (or when MCU hasn't produced frames), provide direct musical actions
        if self._is_procedural_mode():
            if self.panel.model_id == "mp350":
                if fs_num in (1, 2, 3):
                    self.set_scene(fs_num - 1)
                elif fs_num == 4:
                    self.toggle_slot_bypass(self.state.selected_slot)
            else:
                if fs_num in (1, 2, 3, 4):
                    self.set_scene(fs_num - 1)
                elif fs_num == 5:
                    self._apply_preset(self.state.preset_idx - 1, scene_idx=0)
                    self._toast(f"Preset: {self.current_preset.get('name', '')}")
                elif fs_num == 6:
                    self._apply_preset(self.state.preset_idx + 1, scene_idx=0)
                    self._toast(f"Preset: {self.current_preset.get('name', '')}")
                elif fs_num == 7:
                    self.toggle_slot_bypass(self.state.selected_slot)
                elif fs_num == 8:
                    self._tap_tempo()

    def _tap_tempo(self) -> None:
        now = time.monotonic()
        self.state.tap_times = [t for t in self.state.tap_times if now - t < 2.2]
        self.state.tap_times.append(now)
        if len(self.state.tap_times) >= 2:
            diffs = [
                self.state.tap_times[i] - self.state.tap_times[i - 1]
                for i in range(1, len(self.state.tap_times))
            ]
            avg = sum(diffs) / len(diffs)
            if avg > 0.15:
                self.state.bpm = int(max(40, min(260, round(60.0 / avg))))
                self._toast(f"TAP TEMPO: {self.state.bpm} BPM")
        else:
            self._toast("TAP TEMPO...")

    def _nudge_knob(self, knob_idx: int, delta_norm: float, steps: Optional[int] = None) -> None:
        if not (0 <= knob_idx < len(self.state.knobs)):
            return
        if delta_norm == 0.0 and not steps:
            return
        k = self.state.knobs[knob_idx]
        k.value = max(0.0, min(1.0, k.value + delta_norm))
        k.angle = k.value * 270.0
        enc_steps = (1 if delta_norm > 0 else -1) if steps is None else int(steps)
        if enc_steps != 0:
            self.bridge.step_encoder(self.mcu_backend, k.enc_idx, enc_steps)
        if self._is_procedural_mode():
            meta = self._slot_meta(self.state.selected_slot)
            if not meta["empty"] and knob_idx < len(self.state.slot_params[self.state.selected_slot]):
                self._set_slot_param_norm(self.state.selected_slot, knob_idx, k.value)

    def _handle_mouse_wheel(self, pos, wheel_y: int) -> None:
        if wheel_y == 0:
            return
        mx, my = pos
        if self.state.dropdown_open:
            self.state.dropdown_scroll += -2 * wheel_y
            return
        shift = bool(self.pg.key.get_mods() & self.pg.KMOD_SHIFT)
        delta = (0.01 if shift else 0.04) * wheel_y
        for i, kr in self.rects.get("quick_knobs", []):
            if kr.collidepoint(mx, my):
                self._nudge_knob(i, delta, steps=wheel_y)
                return
        enc_r = self.rects.get("main_enc")
        if enc_r and enc_r.collidepoint(mx, my):
            self.state.main_enc_angle += 24.0 * wheel_y
            self.bridge.step_encoder(self.mcu_backend, 4, wheel_y)
            if self._is_procedural_mode():
                self._apply_preset(self.state.preset_idx - wheel_y, scene_idx=0)
            return

    def _is_procedural_mode(self) -> bool:
        if self.state.dsp_only or self.mcu_backend is None:
            return True
        try:
            stats = self.mcu_backend.get_stats()
            return int(stats.get("frames", 0)) <= 0
        except Exception:
            return True

    def _mcu_stats(self) -> dict:
        if self.mcu_backend is None:
            return {}
        try:
            return dict(self.mcu_backend.get_stats())
        except Exception:
            return {}

    def _looper_action(self, action: str) -> None:
        if action == "CLEAR":
            self.state.looper_mode = "IDLE"
            self.state.looper_pos = 0.0
            self.state.looper_len = 0.0
            self._toast("Looper cleared")
        elif action == "STOP":
            if self.state.looper_mode != "IDLE":
                self.state.looper_mode = "STOP"
        elif action == "REC":
            if self.state.looper_mode in ("IDLE", "STOP") and self.state.looper_len == 0.0:
                self.state.looper_mode = "REC"
                self.state.looper_pos = 0.0
            elif self.state.looper_mode == "REC":
                self.state.looper_len = max(0.5, self.state.looper_pos)
                self.state.looper_pos = 0.0
                self.state.looper_mode = "PLAY"
            elif self.state.looper_mode == "PLAY":
                self.state.looper_mode = "DUB"
            elif self.state.looper_mode == "DUB":
                self.state.looper_mode = "PLAY"
        elif action == "PLAY":
            if self.state.looper_len > 0.0:
                self.state.looper_mode = "PLAY"
            else:
                self.state.looper_mode = "REC"

    # ------------------------------------------------------------------
    # Geometry Calculation (MP-380 Stage vs MP-350 with EXP pedal)
    # ------------------------------------------------------------------
    def _chassis_layout(self) -> Tuple[object, object]:
        pg = self.pg
        chassis = pg.Rect(18, TOPBAR_H + STRIP_H + 8, WIN_W - 36, WIN_H - (TOPBAR_H + STRIP_H + 20))
        if self.panel.has_builtin_exp:
            # MP-350: shift screen left to fit built-in Expression Pedal on the right
            sx = chassis.x + 86
            sy = chassis.y + 42
        else:
            # MP-380: center screen with right-side encoder/button strip
            sx = chassis.x + 162
            sy = chassis.y + 42
        screen_rect = pg.Rect(sx, sy, LCD_WIDTH, LCD_HEIGHT)
        return chassis, screen_rect

    # ------------------------------------------------------------------
    # Drawing Helpers
    # ------------------------------------------------------------------
    def _txt(self, surf, text: str, font_key: str, color, pos, anchor: str = "topleft"):
        f = self.fonts[font_key]
        img = f.render(str(text), True, color)
        r = img.get_rect()
        setattr(r, anchor, pos)
        surf.blit(img, r)
        return r

    def _draw_button(
        self,
        surf,
        rect,
        label: str,
        active: bool = False,
        accent=BTN_ACTIVE,
        font_key: str = "sm_b",
        text_color=TEXT_PRIMARY,
        radius: int = 6,
        border_color=TOPBAR_BORDER,
    ):
        pg = self.pg
        mx, my = pg.mouse.get_pos() if not self.headless_smoke else (-1, -1)
        hover = rect.collidepoint(mx, my)
        bg = accent if active else (BTN_HOVER if hover else BTN_BG)
        pg.draw.rect(surf, bg, rect, border_radius=radius)
        pg.draw.rect(surf, accent if active else border_color, rect, width=1, border_radius=radius)
        self._txt(surf, label, font_key, text_color, rect.center, anchor="center")

    def _draw_knob_widget(self, surf, cx: int, cy: int, radius: int, norm: float, label: str, val_text: str, accent, highlight: bool = False):
        pg = self.pg
        # Outer LED arc track (270 deg from 135 deg to 405 deg)
        arc_r = radius + 6
        arc_rect = pg.Rect(cx - arc_r, cy - arc_r, arc_r * 2, arc_r * 2)
        start_a = math.radians(-225)
        total_sweep = math.radians(270)
        # Background track dots
        for step in range(17):
            t = step / 16.0
            ang = math.radians(135 + t * 270)
            px = cx + int(math.cos(ang) * arc_r)
            py = cy + int(math.sin(ang) * arc_r)
            col = accent if t <= norm + 0.01 else (48, 55, 68)
            pg.draw.circle(surf, col, (px, py), 2)

        # Shadow + metallic knob body
        pg.draw.circle(surf, (8, 10, 14), (cx + 2, cy + 3), radius)
        pg.draw.circle(surf, (58, 64, 76) if highlight else (42, 47, 57), (cx, cy), radius)
        pg.draw.circle(surf, (86, 94, 110), (cx, cy), radius, width=2)
        pg.draw.circle(surf, (26, 30, 38), (cx, cy), max(6, radius - 6))
        # Subtle knurl ticks
        for k in range(12):
            a = k * (math.pi / 6.0)
            x1 = cx + int(math.cos(a) * (radius - 5))
            y1 = cy + int(math.sin(a) * (radius - 5))
            x2 = cx + int(math.cos(a) * (radius - 2))
            y2 = cy + int(math.sin(a) * (radius - 2))
            pg.draw.line(surf, (108, 116, 132), (x1, y1), (x2, y2), 1)
        # Pointer line
        pang = math.radians(135 + norm * 270)
        px = cx + int(math.cos(pang) * (radius - 5))
        py = cy + int(math.sin(pang) * (radius - 5))
        pg.draw.line(surf, accent, (cx, cy), (px, py), 3)
        pg.draw.circle(surf, TEXT_PRIMARY, (cx, cy), 3)
        _ = (arc_rect, start_a, total_sweep)

        if label:
            self._txt(surf, label, "xs_b", TEXT_MUTED, (cx, cy + radius + 14), anchor="center")
        if val_text:
            self._txt(surf, val_text, "mono_xs", TEXT_PRIMARY, (cx, cy - radius - 14), anchor="center")

    def _draw_vu_meter(self, surf, rect, label: str, peak_l: float, peak_r: float):
        pg = self.pg
        self._txt(surf, label, "mono_xs", TEXT_MUTED, (rect.x, rect.y + 1), anchor="topleft")
        bar_x = rect.x + 28
        bar_w = rect.w - 30
        seg_count = 14
        seg_w = max(2, (bar_w - (seg_count - 1) * 2) // seg_count)
        for ch_idx, peak in enumerate((peak_l, peak_r)):
            by = rect.y + ch_idx * 10 + 1
            lit = int(round(max(0.0, min(1.0, peak)) * seg_count))
            for s in range(seg_count):
                sx = bar_x + s * (seg_w + 2)
                if s < lit:
                    if s >= seg_count - 2:
                        col = (242, 70, 74)
                    elif s >= seg_count - 5:
                        col = (244, 186, 48)
                    else:
                        col = (44, 214, 118)
                else:
                    col = (34, 40, 50)
                pg.draw.rect(surf, col, (sx, by, seg_w, 7), border_radius=1)

    # ------------------------------------------------------------------
    # Render: Top Control Bar & Status Strip
    # ------------------------------------------------------------------
    def _draw_topbar(self, surf, accent) -> None:
        pg = self.pg
        bar = pg.Rect(0, 0, WIN_W, TOPBAR_H)
        pg.draw.rect(surf, TOPBAR_BG, bar)
        pg.draw.line(surf, TOPBAR_BORDER, (0, TOPBAR_H - 1), (WIN_W, TOPBAR_H - 1), 1)

        # Model switcher toggle pill
        x = 12
        r_350 = pg.Rect(x, 14, 68, 34)
        r_380 = pg.Rect(x + 70, 14, 68, 34)
        self._draw_button(surf, r_350, "MP-350", active=(self.panel.model_id == "mp350"), accent=CHASSIS_MP350_ACCENT, font_key="xs_b", text_color=(16, 16, 20) if self.panel.model_id == "mp350" else TEXT_PRIMARY)
        self._draw_button(surf, r_380, "MP-380", active=(self.panel.model_id == "mp380"), accent=CHASSIS_MP380_ACCENT, font_key="xs_b", text_color=(10, 18, 22) if self.panel.model_id == "mp380" else TEXT_PRIMARY)
        self.rects["model_mp350"] = r_350
        self.rects["model_mp380"] = r_380
        x += 150

        # Preset prev / dropdown / next
        r_prev = pg.Rect(x, 14, 28, 34)
        r_drop = pg.Rect(x + 31, 14, 228, 34)
        r_next = pg.Rect(x + 262, 14, 28, 34)
        self._draw_button(surf, r_prev, "<", font_key="sm_b")
        self._draw_button(surf, r_next, ">", font_key="sm_b")
        pr = self.current_preset
        pname = str(pr.get("name", "Preset"))[:20]
        pnum = f"P{self.state.preset_idx:03d}"
        self._draw_button(surf, r_drop, f"{pnum}  {pname}  v", active=self.state.dropdown_open, accent=(46, 62, 86), font_key="sm_b")
        self.rects["preset_prev"] = r_prev
        self.rects["preset_drop"] = r_drop
        self.rects["preset_next"] = r_next
        x += 302

        # Scene buttons
        scene_rects = []
        for s in range(self.panel.scene_count):
            sr = pg.Rect(x + s * 30, 14, 27, 34)
            is_act = (s == self.state.scene_idx)
            sc_col = SCENE_COLORS[s % len(SCENE_COLORS)]
            self._draw_button(surf, sr, f"S{s+1}", active=is_act, accent=sc_col, font_key="xs_b", text_color=(12, 16, 20) if is_act else TEXT_PRIMARY)
            scene_rects.append((s, sr))
        self.rects["scenes"] = scene_rects
        x += self.panel.scene_count * 30 + 12

        # Test DI / Load IR / Load NAM
        r_di = pg.Rect(x, 14, 72, 34)
        r_ir = pg.Rect(x + 77, 14, 72, 34)
        r_nam = pg.Rect(x + 154, 14, 80, 34)
        di_on = self.audio.test_di.enabled
        self._draw_button(surf, r_di, "Test DI" if not di_on else "DI ON", active=di_on, accent=BTN_GREEN, font_key="xs_b")
        self._draw_button(surf, r_ir, "Load IR", active=(self.state.loaded_ir is not None), accent=(36, 152, 142), font_key="xs_b")
        self._draw_button(surf, r_nam, "Load NAM", active=(self.state.loaded_nam is not None), accent=(184, 62, 152), font_key="xs_b")
        self.rects["test_di"] = r_di
        self.rects["load_ir"] = r_ir
        self.rects["load_nam"] = r_nam
        x += 248

        # Stereo Input / Output VU meters
        il, ir, ol, or_ = self.audio.get_meters()
        if self.headless_smoke:
            # Show gentle static meter bars in smoke snapshot so meter UI is visually verifiable
            il, ir, ol, or_ = 0.52, 0.52, 0.68, 0.64
        self._draw_vu_meter(surf, pg.Rect(x, 20, 128, 22), "IN", il, ir)
        self._draw_vu_meter(surf, pg.Rect(x + 136, 20, 128, 22), "OUT", ol, or_)

        # Right-side Stats badge
        mcu_st = self._mcu_stats()
        fps_str = f"{self.state.fps:4.1f}" if self.state.fps > 0 else "60.0"
        if self.state.dsp_only or self.mcu_backend is None:
            mode_txt = "DSP-ONLY"
            mode_col = (242, 184, 66)
        else:
            mode_txt = f"MCU:{mcu_st.get('frames', 0)}f"
            mode_col = (56, 220, 134) if mcu_st.get("frames", 0) > 0 else (244, 178, 56)
        dsp_cmds = mcu_st.get("dsp_cmds", 0)
        stat_x = WIN_W - 14
        self._txt(surf, f"FPS {fps_str}  |  DSP {dsp_cmds}", "mono_xs", TEXT_MUTED, (stat_x, 21), anchor="midright")
        self._txt(surf, mode_txt, "mono_xs", mode_col, (stat_x, 39), anchor="midright")
        _ = accent

    def _draw_status_strip(self, surf, accent) -> None:
        pg = self.pg
        strip = pg.Rect(0, TOPBAR_H, WIN_W, STRIP_H)
        pg.draw.rect(surf, TUNER_STRIP_BG, strip)
        pg.draw.line(surf, TOPBAR_BORDER, (0, TOPBAR_H + STRIP_H - 1), (WIN_W, TOPBAR_H + STRIP_H - 1), 1)

        # Compact inline tuner strip on left
        self._txt(surf, "TUNER", "xs_b", TEXT_DIM, (16, strip.centery), anchor="midleft")
        self._txt(surf, f"{self.state.tuner_note}  {self.state.tuner_hz:5.1f} Hz", "mono_xs", accent, (68, strip.centery), anchor="midleft")
        bar_rect = pg.Rect(168, strip.centery - 5, 160, 10)
        pg.draw.rect(surf, (28, 33, 42), bar_rect, border_radius=4)
        pg.draw.line(surf, TEXT_MUTED, (bar_rect.centerx, bar_rect.y - 1), (bar_rect.centerx, bar_rect.bottom + 1), 1)
        cents_norm = max(-1.0, min(1.0, self.state.tuner_cents / 50.0))
        needle_x = bar_rect.centerx + int(cents_norm * (bar_rect.w // 2 - 4))
        ncol = (48, 224, 128) if abs(self.state.tuner_cents) < 5 else (244, 180, 52)
        pg.draw.rect(surf, ncol, (needle_x - 3, bar_rect.y + 1, 6, 8), border_radius=2)

        # Overlay quick-toggle chips
        cx = 348
        chips = [
            ("tuner", "[T] TUNER", self.state.tuner_open, (48, 200, 128)),
            ("looper", "[L] LOOPER", self.state.looper_open, (240, 88, 96)),
            ("drums", "[D] DRUMS", self.state.drums_on, (244, 168, 48)),
        ]
        for key, lbl, active, col in chips:
            r = pg.Rect(cx, strip.y + 4, 88, 22)
            self._draw_button(surf, r, lbl, active=active, accent=col, font_key="xs_b", text_color=(12, 16, 20) if active else TEXT_MUTED, radius=4)
            self.rects[f"chip_{key}"] = r
            cx += 94

        # Instant LIVE MCU / FAST UI toggle chip (keeps Behringer ASIO running continuously!)
        if self.mcu_backend is not None:
            is_live = not self.state.dsp_only
            ui_lbl = "[F] LIVE MCU" if is_live else "[F] FAST UI"
            ui_col = (56, 220, 134) if is_live else (242, 184, 66)
            r_ui = pg.Rect(cx, strip.y + 4, 104, 22)
            self._draw_button(surf, r_ui, ui_lbl, active=True, accent=ui_col, font_key="xs_b", text_color=(12, 16, 20), radius=4)
            self.rects["chip_ui_mode"] = r_ui
            cx += 110
        else:
            self.rects["chip_ui_mode"] = None

        # Audio device badge on far right (clickable to open ASIO Control Panel!)
        ar = self._txt(surf, f"AUDIO: {self.audio.device_label}", "mono_xs", (56, 224, 134) if self.audio.asio_active else TEXT_MUTED, (WIN_W - 14, strip.centery), anchor="midright")
        self.rects["audio_badge"] = ar.inflate(10, 8)
        right_edge = ar.x - 10
        if self.audio.asio_active:
            in_lbl = f"IN: {self.audio.asio_input_label}"
            r_in = pg.Rect(right_edge - 76, strip.y + 4, 72, 22)
            in_col = (56, 220, 134) if self.audio.asio_input_mode == 0 else (84, 180, 255)
            self._draw_button(surf, r_in, in_lbl, active=True, accent=in_col, font_key="xs_b", text_color=(12, 16, 20), radius=4)
            self.rects["chip_asio_in"] = r_in
            right_edge = r_in.x - 8
        else:
            self.rects["chip_asio_in"] = None

        # Center toast or shortcut legend (strictly bounded between chips and audio badge)
        gap_left = cx + 6
        gap_right = right_edge
        if gap_right - gap_left >= 80:
            now = time.monotonic()
            legend_cx = (gap_left + gap_right) // 2
            if self.state.status_toast and now < self.state.status_toast_until:
                self._txt(surf, self.state.status_toast, "xs_b", accent, (legend_cx, strip.centery), anchor="center")
            else:
                comms_parts = []
                if self._ble_bridge is not None and self._ble_bridge.active:
                    comms_parts.append("BLE:ON")
                if self._midi_bridge is not None and self._midi_bridge.active:
                    comms_parts.append("MIDI:ON")
                if self._wifi_server is not None and self._wifi_server.active:
                    comms_parts.append(self._wifi_server.url.replace("http://", "WiFi "))
                if comms_parts:
                    hint = "  |  ".join(comms_parts)
                    self._txt(surf, hint, "mono_xs", (84, 198, 255), (legend_cx, strip.centery), anchor="center")
                else:
                    hint = "[1-8] FS  [Q/W/E] Knobs  [F] UI  [Space] DI" if self.mcu_backend is not None else "[1-8] FS  [Q/W/E] Knobs  [↑/↓] Patch  [←/→] Scene  [Space] DI"
                    self._txt(surf, hint, "xs", TEXT_DIM, (legend_cx, strip.centery), anchor="center")

    # ------------------------------------------------------------------
    # Render: 800x480 Touchscreen Viewport
    # ------------------------------------------------------------------
    def _draw_screen(self, main_surf, screen_rect, accent) -> None:
        pg = self.pg
        # Bezel shadow & glass rim
        bezel = screen_rect.inflate(18, 18)
        pg.draw.rect(main_surf, (8, 9, 12), bezel.move(0, 3), border_radius=12)
        pg.draw.rect(main_surf, (18, 20, 25), bezel, border_radius=12)
        pg.draw.rect(main_surf, (66, 74, 88), bezel, width=2, border_radius=12)

        # Live MCU framebuffer path when attached and producing frames (cached per frame seq)
        live_mcu = False
        if not self._is_procedural_mode():
            try:
                cur_fid = int(self._mcu_stats().get("frames", 0))
                if cur_fid != self._cached_mcu_frame_id or self._cached_mcu_surf is None:
                    fb = self.mcu_backend.get_framebuffer_rgb()
                    if fb is not None and fb.shape == (LCD_HEIGHT, LCD_WIDTH, 3):
                        if fb.dtype == np.uint8 and fb.flags["C_CONTIGUOUS"]:
                            fb_u8 = fb
                        else:
                            fb_u8 = np.ascontiguousarray(fb, dtype=np.uint8)
                        try:
                            pg_img = pg.image.frombuffer(memoryview(fb_u8), (LCD_WIDTH, LCD_HEIGHT), "RGB")
                        except TypeError:
                            pg_img = pg.image.frombuffer(fb_u8.tobytes(), (LCD_WIDTH, LCD_HEIGHT), "RGB")
                        if self._cached_mcu_surf is None:
                            surf_tmp = pg.Surface((LCD_WIDTH, LCD_HEIGHT))
                            try:
                                self._cached_mcu_surf = surf_tmp.convert()
                            except Exception:
                                self._cached_mcu_surf = surf_tmp
                        self._cached_mcu_surf.blit(pg_img, (0, 0))
                        self._cached_mcu_frame_id = cur_fid
                if self._cached_mcu_surf is not None:
                    self._screen_surface.blit(self._cached_mcu_surf, (0, 0))
                    live_mcu = True
            except Exception:
                live_mcu = False

        if not live_mcu:
            self._draw_procedural_screen(self._screen_surface, accent)

        if self.state.tuner_open:
            self._draw_tuner_overlay(self._screen_surface, accent)
        elif self.state.looper_open:
            self._draw_looper_overlay(self._screen_surface)

        if self.state.touch_down:
            tx, ty = self.state.last_touch_xy
            pg.draw.circle(self._screen_surface, accent, (tx, ty), 14, width=2)
            pg.draw.circle(self._screen_surface, (255, 255, 255), (tx, ty), 3)

        main_surf.blit(self._screen_surface, screen_rect.topleft)

        # Tiny mode badge cleanly above the top bezel rim
        badge_txt = "LIVE MCU 800x480" if live_mcu else ("BOOTING MCU..." if (self.mcu_backend and not self.state.dsp_only) else "PROCEDURAL DSP UI 800x480")
        badge_col = (56, 224, 134) if live_mcu else (244, 178, 56)
        self._txt(main_surf, badge_txt, "mono_xs", badge_col, (bezel.right - 6, bezel.top - 12), anchor="midright")

    def _draw_procedural_screen(self, scr, accent) -> None:
        pg = self.pg
        scr.fill(SCREEN_BG)
        # Subtle radial-like top sheen
        pg.draw.rect(scr, (18, 24, 36), (0, 0, LCD_WIDTH, 60))
        pg.draw.line(scr, SCREEN_BORDER, (0, 60), (LCD_WIDTH, 60), 1)

        pr = self.current_preset
        sc_col = SCENE_COLORS[self.state.scene_idx % len(SCENE_COLORS)]

        # Patch index badge
        badge = pg.Rect(14, 10, 74, 40)
        pg.draw.rect(scr, accent, badge, border_radius=6)
        bank = int(pr.get("bank", self.state.preset_idx // 3))
        pinb = int(pr.get("patch_in_bank", self.state.preset_idx % 3))
        letter = chr(ord("A") + (pinb % 5))
        self._txt(scr, f"{bank:02d}-{letter}", "lg_b", (10, 14, 20), badge.center, anchor="center")

        # Preset name + subtitle
        pname = str(pr.get("name", "Preset"))
        self._txt(scr, pname, "xl_b", TEXT_PRIMARY, (102, 22), anchor="midleft")
        sub = f"{self.panel.display_name}  •  Slot {self.state.preset_idx + 1}/{len(self.presets)}"
        if self.state.loaded_ir:
            sub += f"  •  IR: {Path(self.state.loaded_ir).stem[:14]}"
        if self.state.loaded_nam:
            sub += f"  •  NAM: {Path(self.state.loaded_nam).stem[:14]}"
        self._txt(scr, sub, "xs", TEXT_MUTED, (103, 46), anchor="midleft")

        # Scene badge
        sc_rect = pg.Rect(520, 10, 96, 40)
        pg.draw.rect(scr, sc_col, sc_rect, border_radius=6)
        self._txt(scr, f"SCENE {self.state.scene_idx + 1}/{self.panel.scene_count}", "xs_b", (10, 14, 20), sc_rect.center, anchor="center")

        # BPM badge with beat pulse dot
        bpm_rect = pg.Rect(624, 10, 82, 40)
        pg.draw.rect(scr, SCREEN_CARD, bpm_rect, border_radius=6)
        pg.draw.rect(scr, SCREEN_BORDER, bpm_rect, width=1, border_radius=6)
        beat_phase = ((time.monotonic() - self.state.start_time) * (self.state.bpm / 60.0)) % 1.0
        dot_col = accent if beat_phase < 0.2 else (60, 70, 88)
        pg.draw.circle(scr, dot_col, (bpm_rect.x + 12, bpm_rect.centery), 4)
        self._txt(scr, f"{self.state.bpm}", "md_b", TEXT_PRIMARY, (bpm_rect.x + 48, bpm_rect.y + 15), anchor="center")
        self._txt(scr, "BPM", "xs", TEXT_MUTED, (bpm_rect.x + 48, bpm_rect.y + 30), anchor="center")

        # Patch Volume badge
        vol_rect = pg.Rect(714, 10, 72, 40)
        pg.draw.rect(scr, SCREEN_CARD, vol_rect, border_radius=6)
        pg.draw.rect(scr, SCREEN_BORDER, vol_rect, width=1, border_radius=6)
        self._txt(scr, "VOL", "xs", TEXT_MUTED, (vol_rect.centerx, vol_rect.y + 12), anchor="center")
        self._txt(scr, f"{self.state.patch_volume}", "md_b", TEXT_PRIMARY, (vol_rect.centerx, vol_rect.y + 28), anchor="center")

        # Dual Signal Chain (12 blocks: Chain A top row, Chain B bottom row)
        routing = pr.get("routing") or {}
        order = routing.get("slot_order_0x83_0x8e")
        if not isinstance(order, list) or len(order) != 12:
            order = list(range(12))

        chain_bg = pg.Rect(14, 72, 772, 206)
        pg.draw.rect(scr, SCREEN_PANEL, chain_bg, border_radius=10)
        pg.draw.rect(scr, SCREEN_BORDER, chain_bg, width=1, border_radius=10)

        self._txt(scr, "CHAIN A  (PRE / AMP / CAB)", "xs_b", TEXT_DIM, (28, 86), anchor="midleft")
        self._txt(scr, "CHAIN B  (MOD / DELAY / REVERB)", "xs_b", TEXT_DIM, (28, 190), anchor="midleft")

        slot_rects_local: List[Tuple[int, object]] = []
        block_w, block_h = 108, 66
        gap = 12
        start_x = 46

        for row in range(2):
            by = 98 if row == 0 else 202
            cy = by + block_h // 2
            # Signal bus line + IN/OUT pills
            pg.draw.line(scr, accent if row == 0 else (90, 128, 198), (22, cy), (776, cy), 3)
            pg.draw.circle(scr, accent if row == 0 else (90, 128, 198), (22, cy), 5)
            pg.draw.circle(scr, accent if row == 0 else (90, 128, 198), (776, cy), 5)

            for col in range(6):
                pos = row * 6 + col
                slot_idx = int(order[pos]) if 0 <= int(order[pos]) < 12 else pos
                bx = start_x + col * (block_w + gap)
                brect = pg.Rect(bx, by, block_w, block_h)
                slot_rects_local.append((slot_idx, brect))

                meta = self._slot_meta(slot_idx)
                is_sel = (slot_idx == self.state.selected_slot)
                is_en = self.state.slot_enabled[slot_idx]

                if meta["empty"]:
                    pg.draw.rect(scr, (18, 22, 31), brect, border_radius=8)
                    pg.draw.rect(scr, (42, 48, 62), brect, width=1, border_radius=8)
                    self._txt(scr, f"SLOT {slot_idx+1}", "xs", (66, 74, 90), brect.center, anchor="center")
                else:
                    cat = meta["category"] or "FX"
                    cat_col = CATEGORY_COLORS.get(cat, (128, 148, 178))
                    bg_col = (34, 42, 58) if is_en else (22, 26, 34)
                    hdr_col = cat_col if is_en else (56, 62, 74)
                    pg.draw.rect(scr, bg_col, brect, border_radius=8)
                    # Colored header strip
                    hdr = pg.Rect(brect.x, brect.y, brect.w, 22)
                    pg.draw.rect(scr, hdr_col, hdr, border_top_left_radius=8, border_top_right_radius=8)
                    self._txt(scr, cat, "xs_b", (10, 14, 18) if is_en else TEXT_MUTED, (hdr.x + 8, hdr.centery), anchor="midleft")
                    # Power LED dot
                    led_col = (240, 255, 244) if is_en else (88, 94, 108)
                    pg.draw.circle(scr, led_col, (hdr.right - 10, hdr.centery), 4)
                    # Effect name
                    nm = str(meta["name"])
                    if len(nm) > 13:
                        nm = nm[:12] + "…"
                    self._txt(scr, nm, "xs_b", TEXT_PRIMARY if is_en else TEXT_DIM, (brect.centerx, brect.y + 39), anchor="center")
                    state_txt = f"#{slot_idx+1}  ON" if is_en else f"#{slot_idx+1}  BYP"
                    self._txt(scr, state_txt, "mono_xs", cat_col if is_en else (92, 98, 112), (brect.centerx, brect.y + 55), anchor="center")
                    if is_sel:
                        pg.draw.rect(scr, (255, 255, 255), brect.inflate(4, 4), width=2, border_radius=9)
                    else:
                        pg.draw.rect(scr, cat_col if is_en else SCREEN_BORDER, brect, width=1, border_radius=8)

        # Inter-row flow arrow from right end of Chain A down to left of Chain B
        pg.draw.line(scr, (72, 92, 126), (776, 131), (776, 176), 2)
        pg.draw.line(scr, (72, 92, 126), (776, 176), (22, 176), 2)
        pg.draw.line(scr, (72, 92, 126), (22, 176), (22, 235), 2)

        self.rects["screen_slots"] = slot_rects_local

        # Bottom Slot Parameter Inspector
        insp = pg.Rect(14, 290, 772, 176)
        pg.draw.rect(scr, SCREEN_PANEL, insp, border_radius=10)
        pg.draw.rect(scr, SCREEN_BORDER, insp, width=1, border_radius=10)

        sel = self.state.selected_slot
        meta = self._slot_meta(sel)
        if meta["empty"]:
            self._txt(scr, f"Slot {sel+1} — Empty Effect Block", "lg_b", TEXT_MUTED, insp.center, anchor="center")
            self.rects["screen_bypass_btn"] = None
            self.rects["screen_params"] = []
            return

        cat = meta["category"] or "FX"
        cat_col = CATEGORY_COLORS.get(cat, accent)
        is_en = self.state.slot_enabled[sel]

        # Inspector Header
        pill = pg.Rect(insp.x + 14, insp.y + 12, 62, 26)
        pg.draw.rect(scr, cat_col, pill, border_radius=5)
        self._txt(scr, cat, "xs_b", (10, 14, 18), pill.center, anchor="center")
        self._txt(scr, f"{meta['name']}", "lg_b", TEXT_PRIMARY, (pill.right + 12, pill.centery), anchor="midleft")
        self._txt(scr, f"Group: {meta['group_name']}  •  Slot {sel+1}", "xs", TEXT_MUTED, (insp.right - 130, pill.centery), anchor="midright")

        byp_rect = pg.Rect(insp.right - 114, insp.y + 12, 98, 28)
        pg.draw.rect(scr, BTN_GREEN if is_en else (68, 74, 86), byp_rect, border_radius=6)
        self._txt(scr, "ACTIVE" if is_en else "BYPASSED", "xs_b", TEXT_PRIMARY, byp_rect.center, anchor="center")
        self.rects["screen_bypass_btn"] = byp_rect

        pg.draw.line(scr, SCREEN_BORDER, (insp.x + 14, insp.y + 48), (insp.right - 14, insp.y + 48), 1)

        # Up to 6 rotary parameter dials inside inspector
        vals = self.state.slot_params[sel]
        pdefs = meta.get("params", [])
        n_params = min(6, max(len(vals), len(pdefs)))
        param_rects = []
        if n_params == 0:
            self._txt(scr, "No editable parameters for this block.", "sm", TEXT_DIM, (insp.centerx, insp.y + 112), anchor="center")
        else:
            cell_w = (insp.w - 28) // max(1, n_params)
            for i in range(n_params):
                cx = insp.x + 14 + i * cell_w + cell_w // 2
                cy = insp.y + 112
                pdef = pdefs[i] if i < len(pdefs) else {}
                pmin = float(pdef.get("min", 0.0))
                pmax = float(pdef.get("max", 100.0))
                raw_v = vals[i] if i < len(vals) else float(pdef.get("default", 50.0))
                norm = max(0.0, min(1.0, (raw_v - pmin) / max(1e-6, pmax - pmin)))
                plbl = str(pdef.get("name", f"PARAM {i+1}"))[:10]
                vtxt = f"{raw_v:.0f}" if abs(pmax - pmin) >= 10 else f"{raw_v:.1f}"
                self._draw_knob_widget(scr, cx, cy, 24, norm, plbl, vtxt, cat_col, highlight=(i < 3))
                param_rects.append((i, pg.Rect(cx - 34, cy - 34, 68, 78)))
        self.rects["screen_params"] = param_rects

    def _draw_tuner_overlay(self, scr, accent) -> None:
        pg = self.pg
        ov = pg.Surface((LCD_WIDTH, LCD_HEIGHT), pg.SRCALPHA)
        ov.fill((8, 12, 18, 228))
        scr.blit(ov, (0, 0))

        self._txt(scr, "CHROMATIC TUNER", "md_b", TEXT_MUTED, (LCD_WIDTH // 2, 54), anchor="center")
        self._txt(scr, "A4 = 440 Hz  •  Press [T] or click close", "xs", TEXT_DIM, (LCD_WIDTH // 2, 78), anchor="center")

        note_col = (48, 228, 130) if abs(self.state.tuner_cents) < 5 else (248, 192, 56)
        self._txt(scr, self.state.tuner_note, "tuner", note_col, (LCD_WIDTH // 2, 200), anchor="center")
        self._txt(scr, f"{self.state.tuner_hz:6.2f} Hz   ({self.state.tuner_cents:+.1f} cents)", "mono_md", TEXT_PRIMARY, (LCD_WIDTH // 2, 266), anchor="center")

        # Strobe segmented bar
        seg_n = 25
        mid = seg_n // 2
        bw = 22
        gap = 6
        total_w = seg_n * bw + (seg_n - 1) * gap
        sx0 = (LCD_WIDTH - total_w) // 2
        sy = 318
        cents_idx = mid + int(round((self.state.tuner_cents / 50.0) * mid))
        cents_idx = max(0, min(seg_n - 1, cents_idx))
        for i in range(seg_n):
            r = pg.Rect(sx0 + i * (bw + gap), sy, bw, 44 if i == mid else 28)
            r.centery = sy + 22
            if i == cents_idx:
                col = (48, 232, 132) if abs(i - mid) <= 1 else ((248, 196, 52) if abs(i - mid) <= 5 else (244, 78, 82))
            elif i == mid:
                col = (56, 74, 88)
            else:
                col = (28, 34, 46)
            pg.draw.rect(scr, col, r, border_radius=4)

        self._txt(scr, "FLAT ♭", "sm_b", TEXT_MUTED, (sx0, sy + 64), anchor="topleft")
        self._txt(scr, "IN TUNE", "sm_b", (48, 228, 130), (LCD_WIDTH // 2, sy + 64), anchor="center")
        self._txt(scr, "SHARP ♯", "sm_b", TEXT_MUTED, (sx0 + total_w, sy + 64), anchor="topright")
        _ = accent

    def _draw_looper_overlay(self, scr) -> None:
        pg = self.pg
        ov = pg.Surface((LCD_WIDTH, LCD_HEIGHT), pg.SRCALPHA)
        ov.fill((10, 12, 18, 230))
        scr.blit(ov, (0, 0))

        self._txt(scr, "STEREO LOOPER  (60s MAX)", "md_b", TEXT_MUTED, (LCD_WIDTH // 2, 46), anchor="center")
        mode_col = {
            "IDLE": TEXT_MUTED,
            "REC": (244, 72, 76),
            "PLAY": (48, 220, 126),
            "DUB": (244, 172, 48),
            "STOP": (146, 158, 180),
        }.get(self.state.looper_mode, TEXT_MUTED)

        cx, cy, rad = LCD_WIDTH // 2, 200, 102
        pg.draw.circle(scr, (28, 34, 46), (cx, cy), rad, width=14)
        frac = (self.state.looper_pos / max(0.5, self.state.looper_len)) if self.state.looper_len > 0 else (self.state.looper_pos / 60.0)
        frac = max(0.0, min(1.0, frac))
        if frac > 0.01:
            arc_r = pg.Rect(cx - rad, cy - rad, rad * 2, rad * 2)
            pg.draw.arc(scr, mode_col, arc_r, math.pi / 2 - frac * 2 * math.pi, math.pi / 2, 14)

        self._txt(scr, self.state.looper_mode, "xl_b", mode_col, (cx, cy - 12), anchor="center")
        self._txt(scr, f"{self.state.looper_pos:04.1f}s / {max(0.0, self.state.looper_len):04.1f}s", "mono_md", TEXT_PRIMARY, (cx, cy + 24), anchor="center")

        btns = [("REC", (222, 68, 72)), ("PLAY", (42, 186, 108)), ("STOP", (72, 82, 102)), ("CLEAR", (130, 80, 48))]
        btn_rects = []
        bw, gap = 128, 22
        x0 = (LCD_WIDTH - (len(btns) * bw + (len(btns) - 1) * gap)) // 2
        for i, (lbl, col) in enumerate(btns):
            r = pg.Rect(x0 + i * (bw + gap), 354, bw, 56)
            pg.draw.rect(scr, col, r, border_radius=8)
            pg.draw.rect(scr, (235, 240, 248), r, width=1, border_radius=8)
            self._txt(scr, lbl, "md_b", TEXT_PRIMARY, r.center, anchor="center")
            btn_rects.append((lbl, r))
        self.rects["looper_btns"] = btn_rects

    # ------------------------------------------------------------------
    # Render: Hardware Chassis, Knobs, Footswitches, EXP Pedal
    # ------------------------------------------------------------------
    def _get_chassis_bg(self, chassis, accent):
        pg = self.pg
        mid = self.panel.model_id
        cached = self._chassis_bg_cache.get(mid)
        if cached is not None:
            return cached

        bg = pg.Surface((WIN_W, WIN_H))
        bg.fill(BG_STUDIO)
        base_col = CHASSIS_MP380 if mid == "mp380" else CHASSIS_MP350
        hi_col = CHASSIS_MP380_HI if mid == "mp380" else CHASSIS_MP350_HI

        # Drop shadow + rounded metallic body
        pg.draw.rect(bg, (6, 7, 10), chassis.move(0, 6), border_radius=20)
        pg.draw.rect(bg, base_col, chassis, border_radius=20)
        # Subtle horizontal brushed-aluminum texture lines (rendered once!)
        for ly in range(chassis.y + 18, chassis.bottom - 18, 5):
            pg.draw.line(bg, (base_col[0] + 4, base_col[1] + 4, base_col[2] + 5), (chassis.x + 20, ly), (chassis.right - 20, ly), 1)
        pg.draw.rect(bg, hi_col, chassis, width=2, border_radius=20)

        # Colored side trim rails
        pg.draw.rect(bg, accent, (chassis.x, chassis.y + 42, 6, chassis.h - 84), border_radius=3)
        pg.draw.rect(bg, accent, (chassis.right - 6, chassis.y + 42, 6, chassis.h - 84), border_radius=3)

        # Corner hex screws
        for sx, sy in (
            (chassis.x + 22, chassis.y + 22),
            (chassis.right - 22, chassis.y + 22),
            (chassis.x + 22, chassis.bottom - 22),
            (chassis.right - 22, chassis.bottom - 22),
        ):
            pg.draw.circle(bg, (16, 18, 22), (sx, sy), 6)
            pg.draw.circle(bg, (76, 82, 94), (sx, sy), 4)
            pg.draw.circle(bg, (24, 26, 30), (sx, sy), 2)

        # Branding silkscreen cleanly in chassis top header above the screen bezel
        brand_r = self._txt(bg, "HOTONE", "sm_b", accent, (chassis.x + 42, chassis.y + 18), anchor="midleft")
        self._txt(bg, f"{self.panel.display_name.upper()}  ({self.panel.model_code})", "xs_b", TEXT_MUTED, (brand_r.right + 12, chassis.y + 18), anchor="midleft")

        # MP-380 static Wireless ESP32-PICO Badge
        if self.panel.has_wireless:
            wx = chassis.x + 82
            wy = chassis.y + 120
            wrect = pg.Rect(wx - 44, wy, 88, 72)
            pg.draw.rect(bg, (18, 22, 28), wrect, border_radius=8)
            pg.draw.rect(bg, (52, 62, 78), wrect, width=1, border_radius=8)
            pg.draw.circle(bg, (46, 178, 255), (wx - 16, wy + 22), 5)
            self._txt(bg, "BT 5.0", "mono_xs", (164, 218, 255), (wx + 12, wy + 22), anchor="center")
            pg.draw.circle(bg, (58, 228, 134), (wx - 16, wy + 46), 5)
            self._txt(bg, "WI-FI", "mono_xs", (162, 240, 194), (wx + 12, wy + 46), anchor="center")
            self._txt(bg, "ESP32-PICO", "xs", TEXT_DIM, (wx, wy + 84), anchor="center")

        try:
            cached = bg.convert()
        except Exception:
            cached = bg
        self._chassis_bg_cache[mid] = cached
        return cached

    def _draw_chassis(self, surf, chassis, screen_rect, accent) -> None:
        pg = self.pg
        surf.blit(self._get_chassis_bg(chassis, accent), (0, 0))

        # MP-380 left-side dynamic quick knobs column
        if self.panel.has_wireless:
            k_rects = []
            for i, k in enumerate(self.state.knobs):
                kx = chassis.x + 82
                ky = chassis.y + 266 + i * 102
                self._draw_knob_widget(surf, kx, ky, 26, k.value, f"[{['Q','W','E'][i]}] {k.label}", f"{int(k.value*100)}", accent)
                k_rects.append((i, pg.Rect(kx - 36, ky - 36, 72, 82)))
            self.rects["quick_knobs"] = k_rects

        # Right-side of screen: Main Push-Encoder + Tactile Panel Buttons
        enc_x = screen_rect.right + (108 if not self.panel.has_builtin_exp else 66)
        enc_y = screen_rect.y + 92
        self._draw_knob_widget(surf, enc_x, enc_y, 34, (self.state.main_enc_angle % 360.0) / 360.0, "MENU / VALUE", "PUSH", accent, highlight=True)
        self.rects["main_enc"] = pg.Rect(enc_x - 42, enc_y - 42, 84, 92)

        panel_btn_labels = ["CHAIN", "DRUM", "MENU", "SAVE", "LOCK", "HOME"] if self.panel.model_id == "mp380" else ["CHAIN", "MENU", "SAVE", "LOCK"]
        pbtn_rects = []
        for i, lbl in enumerate(panel_btn_labels):
            bx = enc_x - 46
            by = enc_y + 72 + i * 44
            br = pg.Rect(bx, by, 92, 34)
            is_act = (lbl == "LOOPER" and self.state.looper_open) or self.state.btn_pressed.get(lbl, False)
            self._draw_button(surf, br, lbl, active=is_act, accent=accent if lbl != "LOOPER" else (228, 74, 82), font_key="xs_b")
            pbtn_rects.append((lbl, br))
        self.rects["panel_btns"] = pbtn_rects

        # MP-350: 3 Quick Knobs placed directly under screen on left-center + Built-in EXP Pedal on right
        if self.panel.has_builtin_exp:
            # Small horizontal strip of 3 quick knobs right below the screen
            k_rects = []
            for i, k in enumerate(self.state.knobs):
                kx = screen_rect.x + 210 + i * 190
                ky = screen_rect.bottom + 62
                self._draw_knob_widget(surf, kx, ky, 22, k.value, f"[{['Q','W','E'][i]}] {k.label}", f"{int(k.value*100)}", accent)
                k_rects.append((i, pg.Rect(kx - 36, ky - 34, 72, 74)))
            self.rects["quick_knobs"] = k_rects

            # Built-in Expression Pedal on the right side of the MP-350 chassis
            exp_x = chassis.right - 208
            exp_y = chassis.y + 44
            exp_w, exp_h = 166, chassis.h - 86
            exp_well = pg.Rect(exp_x, exp_y, exp_w, exp_h)
            pg.draw.rect(surf, (16, 17, 20), exp_well, border_radius=14)
            pg.draw.rect(surf, (66, 70, 82), exp_well, width=2, border_radius=14)
            self._txt(surf, "EXP 1", "xs_b", accent, (exp_well.centerx, exp_well.y + 18), anchor="center")
            self._txt(surf, f"{int(round(self.state.exp_pedal * 100))}%", "mono_md", TEXT_PRIMARY, (exp_well.centerx, exp_well.y + 38), anchor="center")

            # Treadle plate moving smoothly inside well
            tread_area = pg.Rect(exp_x + 18, exp_y + 58, exp_w - 36, exp_h - 86)
            pg.draw.rect(surf, (24, 26, 30), tread_area, border_radius=10)
            # Active fill indicator bar on side of treadle
            fill_h = int(tread_area.h * self.state.exp_pedal)
            pg.draw.rect(surf, accent, (tread_area.x - 9, tread_area.bottom - fill_h, 5, fill_h), border_radius=2)
            # Metallic ribbed pedal shoe centered at current position
            shoe_h = int(tread_area.h * 0.56)
            travel = tread_area.h - shoe_h
            shoe_y = tread_area.bottom - shoe_h - int(self.state.exp_pedal * travel)
            shoe = pg.Rect(tread_area.x + 4, shoe_y, tread_area.w - 8, shoe_h)
            pg.draw.rect(surf, (58, 62, 70), shoe, border_radius=10)
            pg.draw.rect(surf, (108, 114, 126), shoe, width=2, border_radius=10)
            # Rubber grip ribs
            for ry in range(shoe.y + 16, shoe.bottom - 14, 14):
                pg.draw.line(surf, (28, 30, 34), (shoe.x + 14, ry), (shoe.right - 14, ry), 5)
            self._txt(surf, "TOE SW", "xs", (242, 194, 72) if self.state.exp_pedal > 0.96 else TEXT_DIM, (exp_well.centerx, exp_well.bottom - 16), anchor="center")
            self.rects["exp_pedal"] = tread_area
            self.rects["exp_toe"] = pg.Rect(exp_well.x + 12, exp_well.bottom - 30, exp_well.w - 24, 26)
        else:
            self.rects["exp_pedal"] = None
            self.rects["exp_toe"] = None

        # Bottom Deck: Footswitches with Glowing LED Rings
        self._draw_footswitches(surf, chassis, screen_rect, accent)

    def _draw_footswitches(self, surf, chassis, screen_rect, accent) -> None:
        pg = self.pg
        now = time.monotonic()
        fs_rects = []

        if self.panel.model_id == "mp380":
            # 8 Footswitches: 2 rows x 4 cols (top row FS5..FS8, bottom row FS1..FS4)
            rows = [
                [5, 6, 7, 8],  # upper row
                [1, 2, 3, 4],  # lower row
            ]
            col_span = 760
            x0 = screen_rect.centerx - col_span // 2
            step_x = col_span // 3
            row_ys = [screen_rect.bottom + 50, screen_rect.bottom + 140]
            radius = 23
        else:
            # 4 Footswitches: 1 crisp row below quick knobs
            rows = [[1, 2, 3, 4]]
            col_span = 580
            x0 = screen_rect.centerx - col_span // 2
            step_x = col_span // 3
            row_ys = [screen_rect.bottom + 148]
            radius = 28

        for r_idx, row in enumerate(rows):
            cy = row_ys[r_idx]
            for c_idx, fs_num in enumerate(row):
                cx = x0 + c_idx * step_x
                spec = self.panel.get_footswitch(fs_num)
                role = spec.role if spec else f"FS{fs_num}"
                is_pressed = self.state.fs_pressed.get(fs_num, False)
                is_flashing = now < self.state.active_fs_flash.get(fs_num, 0.0)
                is_scene_lit = (fs_num - 1 == self.state.scene_idx) and (
                    (self.panel.model_id == "mp380" and fs_num in (1, 2, 3, 4))
                    or (self.panel.model_id == "mp350" and fs_num in (1, 2, 3))
                )

                ring_col = accent
                if is_scene_lit:
                    ring_col = SCENE_COLORS[(fs_num - 1) % len(SCENE_COLORS)]
                elif fs_num == 8:
                    ring_col = (242, 180, 48)
                elif fs_num == 7:
                    ring_col = (214, 96, 242)

                glow_on = is_pressed or is_flashing or is_scene_lit
                # Outer LED glow halo
                if glow_on:
                    pg.draw.circle(surf, (ring_col[0] // 2, ring_col[1] // 2, ring_col[2] // 2), (cx, cy), radius + 12)
                pg.draw.circle(surf, ring_col if glow_on else (52, 58, 70), (cx, cy), radius + 7, width=4)
                # Brushed steel collar & plunger cap
                pg.draw.circle(surf, (10, 12, 16), (cx, cy + 3), radius + 1)
                pg.draw.circle(surf, (148, 156, 170) if not is_pressed else (106, 114, 126), (cx, cy), radius)
                pg.draw.circle(surf, (216, 222, 232) if not is_pressed else (164, 172, 184), (cx, cy), radius - 4)
                pg.draw.circle(surf, (124, 130, 142), (cx - 2, cy - 2), radius - 10)
                self._txt(surf, f"{fs_num}", "xs_b", (18, 22, 28), (cx, cy), anchor="center")

                # Silkscreen label plate below switch
                self._txt(surf, f"FS{fs_num}  {role}", "xs_b", TEXT_PRIMARY if glow_on else TEXT_MUTED, (cx, cy + radius + 17), anchor="center")
                fs_rects.append((fs_num, pg.Rect(cx - radius - 10, cy - radius - 10, (radius + 10) * 2, (radius + 10) * 2 + 18)))

        self.rects["footswitches"] = fs_rects
        _ = chassis

    def _draw_preset_dropdown(self, surf) -> None:
        if not self.state.dropdown_open:
            self.rects["dropdown_rows"] = []
            return
        pg = self.pg
        anchor_r = self.rects.get("preset_drop")
        if anchor_r is None:
            return
        ps = self.presets
        row_h = 26
        visible = min(DROPDOWN_MAX_ROWS, len(ps))
        box = pg.Rect(anchor_r.x, anchor_r.bottom + 2, 310, visible * row_h + 8)
        pg.draw.rect(surf, (18, 22, 30), box, border_radius=8)
        pg.draw.rect(surf, (76, 88, 110), box, width=1, border_radius=8)

        max_scroll = max(0, len(ps) - visible)
        self.state.dropdown_scroll = max(0, min(max_scroll, self.state.dropdown_scroll))
        rows = []
        for i in range(visible):
            idx = self.state.dropdown_scroll + i
            pr = ps[idx]
            rr = pg.Rect(box.x + 4, box.y + 4 + i * row_h, box.w - 8, row_h - 1)
            is_cur = (idx == self.state.preset_idx)
            if is_cur:
                pg.draw.rect(surf, (42, 82, 112), rr, border_radius=4)
            else:
                mx, my = pg.mouse.get_pos() if not self.headless_smoke else (-1, -1)
                if rr.collidepoint(mx, my):
                    pg.draw.rect(surf, (34, 42, 56), rr, border_radius=4)
            nm = str(pr.get("name", "Preset"))[:26]
            self._txt(surf, f"P{idx:03d}  {nm}", "mono_xs", TEXT_PRIMARY if is_cur else TEXT_MUTED, (rr.x + 8, rr.centery), anchor="midleft")
            rows.append((idx, rr))
        self.rects["dropdown_rows"] = rows
        self.rects["dropdown_box"] = box

    # ------------------------------------------------------------------
    # Full Frame Render
    # ------------------------------------------------------------------
    def _toggle_ui_mode(self) -> None:
        if self.mcu_backend is None:
            return
        self.state.dsp_only = not self.state.dsp_only
        if self.state.dsp_only:
            self._toast("FAST 60 FPS UI (ASIO active)")
        else:
            self._cached_mcu_frame_id = -1
            self._toast("LIVE Firmware MCU Screen")

    def render_frame(self) -> None:
        pg = self.pg
        accent = CHASSIS_MP380_ACCENT if self.panel.model_id == "mp380" else CHASSIS_MP350_ACCENT
        chassis, screen_rect = self._chassis_layout()
        self.rects["screen"] = screen_rect

        # _draw_chassis blits the full pre-rendered studio+chassis background surface
        self._draw_chassis(self.surface, chassis, screen_rect, accent)
        self._draw_topbar(self.surface, accent)
        self._draw_status_strip(self.surface, accent)
        self._draw_screen(self.surface, screen_rect, accent)
        self._draw_preset_dropdown(self.surface)

        if not self.headless_smoke:
            pg.display.flip()
        self.state.frame_count += 1

    # ------------------------------------------------------------------
    # Input Event Handling
    # ------------------------------------------------------------------
    def _handle_key(self, event) -> None:
        pg = self.pg
        k = event.key
        shift = bool(event.mod & pg.KMOD_SHIFT)

        if k == pg.K_ESCAPE:
            if self.state.dropdown_open:
                self.state.dropdown_open = False
            elif self.state.tuner_open:
                self.state.tuner_open = False
            elif self.state.looper_open:
                self.state.looper_open = False
        elif k == pg.K_TAB:
            self.switch_model("mp350" if self.panel.model_id == "mp380" else "mp380")
        elif k == pg.K_SPACE:
            new_on = not self.audio.test_di.enabled
            self.audio.set_test_di(new_on)
            self._toast("Test DI Riff: ON" if new_on else "Test DI Riff: OFF")
        elif k == pg.K_t:
            self.state.tuner_open = not self.state.tuner_open
            if self.state.tuner_open:
                self.state.looper_open = False
        elif k == pg.K_l:
            self.state.looper_open = not self.state.looper_open
            if self.state.looper_open:
                self.state.tuner_open = False
        elif k == pg.K_d:
            self.state.drums_on = not self.state.drums_on
            if self.dsp_backend is not None and hasattr(self.dsp_backend, "set_drums"):
                try:
                    self.dsp_backend.set_drums(self.state.drums_on)
                except Exception:
                    pass
            self._toast(f"Drums: {'ON' if self.state.drums_on else 'OFF'}")
        elif k == pg.K_f:
            self._toggle_ui_mode()
        elif k == pg.K_UP:
            self._apply_preset(self.state.preset_idx - 1, scene_idx=0)
            self._toast(f"Preset: {self.current_preset.get('name', '')}")
        elif k == pg.K_DOWN:
            self._apply_preset(self.state.preset_idx + 1, scene_idx=0)
            self._toast(f"Preset: {self.current_preset.get('name', '')}")
        elif k == pg.K_LEFT:
            self.set_scene(self.state.scene_idx - 1)
        elif k == pg.K_RIGHT:
            self.set_scene(self.state.scene_idx + 1)
        elif k in (pg.K_1, pg.K_2, pg.K_3, pg.K_4, pg.K_5, pg.K_6, pg.K_7, pg.K_8):
            fs_num = k - pg.K_0
            self.trigger_footswitch(fs_num, True)
            self.trigger_footswitch(fs_num, False)
        elif k == pg.K_q:
            self._nudge_knob(0, -0.05 if shift else 0.05)
        elif k == pg.K_w:
            self._nudge_knob(1, -0.05 if shift else 0.05)
        elif k == pg.K_e:
            self._nudge_knob(2, -0.05 if shift else 0.05)

    def _handle_mouse_down(self, pos, button: int) -> None:
        mx, my = pos

        # Handle dropdown first (modal)
        if self.state.dropdown_open:
            if button in (4, 5):  # wheel
                self.state.dropdown_scroll += -2 if button == 4 else 2
                return
            for idx, rr in self.rects.get("dropdown_rows", []):
                if rr.collidepoint(mx, my):
                    self._apply_preset(idx, scene_idx=0)
                    self.state.dropdown_open = False
                    self._toast(f"Loaded P{idx:03d}: {self.current_preset.get('name', '')}")
                    return
            box = self.rects.get("dropdown_box")
            if box is None or not box.collidepoint(mx, my):
                self.state.dropdown_open = False
            # Fall through if clicking topbar drop button again won't re-open immediately
            drop_r = self.rects.get("preset_drop")
            if drop_r and drop_r.collidepoint(mx, my):
                return

        if button == 4 or button == 5:
            # Legacy Pygame 1 wheel fallback (Pygame 2 uses MOUSEWHEEL exclusively)
            if hasattr(self.pg, "MOUSEWHEEL"):
                return
            self._handle_mouse_wheel(pos, 1 if button == 4 else -1)
            return

        # Topbar controls
        if self.rects["model_mp350"].collidepoint(mx, my):
            self.switch_model("mp350")
            return
        if self.rects["model_mp380"].collidepoint(mx, my):
            self.switch_model("mp380")
            return
        if self.rects["preset_prev"].collidepoint(mx, my):
            self._apply_preset(self.state.preset_idx - 1, scene_idx=0)
            return
        if self.rects["preset_next"].collidepoint(mx, my):
            self._apply_preset(self.state.preset_idx + 1, scene_idx=0)
            return
        if self.rects["preset_drop"].collidepoint(mx, my):
            self.state.dropdown_open = not self.state.dropdown_open
            return
        for s_idx, sr in self.rects.get("scenes", []):
            if sr.collidepoint(mx, my):
                self.set_scene(s_idx)
                return
        if self.rects["test_di"].collidepoint(mx, my):
            self.audio.set_test_di(not self.audio.test_di.enabled)
            self._toast("Test DI Riff: ON" if self.audio.test_di.enabled else "Test DI Riff: OFF")
            return
        if self.rects["load_ir"].collidepoint(mx, my):
            path = _open_file_dialog("Load Cabinet IR (.wav)", [("WAV files", "*.wav"), ("All files", "*.*")])
            if path:
                self.state.loaded_ir = path
                if self.dsp_backend is not None and hasattr(self.dsp_backend, "load_ir"):
                    try:
                        self.dsp_backend.load_ir(path)
                    except Exception:
                        pass
                self._toast(f"Loaded IR: {Path(path).name}")
            return
        if self.rects["load_nam"].collidepoint(mx, my):
            path = _open_file_dialog("Load NAM Capture (.nam / .json)", [("NAM files", "*.nam *.json"), ("All files", "*.*")])
            if path:
                self.state.loaded_nam = path
                if self.dsp_backend is not None and hasattr(self.dsp_backend, "load_nam"):
                    try:
                        self.dsp_backend.load_nam(path)
                    except Exception:
                        pass
                self._toast(f"Loaded NAM: {Path(path).name}")
            return

        # Status strip chips
        if self.rects["chip_tuner"].collidepoint(mx, my):
            self.state.tuner_open = not self.state.tuner_open
            if self.state.tuner_open:
                self.state.looper_open = False
            return
        if self.rects["chip_looper"].collidepoint(mx, my):
            self.state.looper_open = not self.state.looper_open
            if self.state.looper_open:
                self.state.tuner_open = False
            return
        if self.rects["chip_drums"].collidepoint(mx, my):
            self.state.drums_on = not self.state.drums_on
            if self.dsp_backend is not None and hasattr(self.dsp_backend, "set_drums"):
                try:
                    self.dsp_backend.set_drums(self.state.drums_on)
                except Exception:
                    pass
            self._toast(f"Drums: {'ON' if self.state.drums_on else 'OFF'}")
            return
        ui_mode_r = self.rects.get("chip_ui_mode")
        if ui_mode_r and ui_mode_r.collidepoint(mx, my):
            self._toggle_ui_mode()
            return
        asio_in_r = self.rects.get("chip_asio_in")
        if asio_in_r and asio_in_r.collidepoint(mx, my):
            lbl = self.audio.cycle_asio_input_mode()
            self._toast(f"ASIO Input: {lbl}")
            return
        audio_r = self.rects.get("audio_badge")
        if audio_r and audio_r.collidepoint(mx, my):
            if self.audio.open_asio_control_panel():
                self._toast("Opened ASIO Control Panel")
            else:
                self._toast(f"Audio: {self.audio.device_label}")
            return

        # Touchscreen interaction
        scr_r = self.rects["screen"]
        if scr_r.collidepoint(mx, my):
            lx, ly = mx - scr_r.x, my - scr_r.y
            self.state.touch_down = True
            self.state.last_touch_xy = (lx, ly)
            if self.mcu_backend is not None and hasattr(self.mcu_backend, "set_touch"):
                try:
                    self.mcu_backend.set_touch(lx, ly, True)
                except Exception:
                    pass

            if self.state.looper_open:
                for lbl, br in self.rects.get("looper_btns", []):
                    if br.collidepoint(lx, ly):
                        self._looper_action(lbl)
                        return
                return
            if self.state.tuner_open:
                self.state.tuner_open = False
                return

            if self._is_procedural_mode():
                byp_r = self.rects.get("screen_bypass_btn")
                if byp_r and byp_r.collidepoint(lx, ly):
                    self.toggle_slot_bypass(self.state.selected_slot)
                    return
                for s_idx, sr in self.rects.get("screen_slots", []):
                    if sr.collidepoint(lx, ly):
                        now = time.monotonic()
                        if button == 3 or (self._last_slot_click[0] == s_idx and now - self._last_slot_click[1] < 0.35):
                            self.toggle_slot_bypass(s_idx)
                        self.state.selected_slot = s_idx
                        self._sync_quick_knobs_from_selected()
                        self._last_slot_click = (s_idx, now)
                        return
                for p_idx, pr_rect in self.rects.get("screen_params", []):
                    if pr_rect.collidepoint(lx, ly):
                        self._drag_kind = "screen_param"
                        self._drag_idx = p_idx
                        self._drag_start_y = my
                        self._drag_last_xy = (mx, my)
                        self._drag_step_accum = 0.0
                        meta = self._slot_meta(self.state.selected_slot)
                        pdefs = meta.get("params", [])
                        pmin = float(pdefs[p_idx].get("min", 0.0)) if p_idx < len(pdefs) else 0.0
                        pmax = float(pdefs[p_idx].get("max", 100.0)) if p_idx < len(pdefs) else 100.0
                        cur = self.state.slot_params[self.state.selected_slot][p_idx] if p_idx < len(self.state.slot_params[self.state.selected_slot]) else pmin
                        self._drag_start_val = (cur - pmin) / max(1e-6, pmax - pmin)
                        return
            return

        # Footswitches
        for fs_num, fr in self.rects.get("footswitches", []):
            if fr.collidepoint(mx, my):
                self.trigger_footswitch(fs_num, True)
                self._drag_kind = "fs"
                self._drag_idx = fs_num
                return

        # Quick Knobs
        for i, kr in self.rects.get("quick_knobs", []):
            if kr.collidepoint(mx, my):
                if button == 1:
                    self._drag_kind = "knob"
                    self._drag_idx = i
                    self._drag_start_y = my
                    self._drag_last_xy = (mx, my)
                    self._drag_step_accum = 0.0
                    self._drag_move_dist = 0
                    self._drag_start_val = self.state.knobs[i].value
                    self._drag_last_step = 0
                return

        # Main Encoder (drag rotates enc=4, short click presses id=13)
        enc_r = self.rects.get("main_enc")
        if enc_r and enc_r.collidepoint(mx, my):
            if button == 1:
                self._drag_kind = "main_enc"
                self._drag_start_y = my
                self._drag_last_xy = (mx, my)
                self._drag_step_accum = 0.0
                self._drag_move_dist = 0
                self._drag_start_val = self.state.main_enc_angle
                self._drag_last_step = 0
                self._drag_moved = False
            return

        # Panel Buttons (verified real firmware actions in LIVE MCU mode!)
        live_taps = {
            "CHAIN": (110, 40),
            "DRUM": (565, 40),
            "MENU": (625, 40),
            "SAVE": (690, 40),
            "HOME": (40, 40),
        }
        for lbl, br in self.rects.get("panel_btns", []):
            if br.collidepoint(mx, my):
                self.state.btn_pressed[lbl] = True
                if not self._is_procedural_mode():
                    if lbl == "LOCK":
                        self.bridge.set_button(self.mcu_backend, "BTN_LOCK", True)
                    elif lbl in live_taps:
                        tx, ty = live_taps[lbl]
                        self._tap_mcu_screen(tx, ty)
                else:
                    if lbl == "DRUM":
                        self.state.drums_on = not self.state.drums_on
                        if self.dsp_backend is not None and hasattr(self.dsp_backend, "set_drums"):
                            try:
                                self.dsp_backend.set_drums(self.state.drums_on)
                            except Exception:
                                pass
                        self._toast(f"Drums: {'ON' if self.state.drums_on else 'OFF'}")
                    elif lbl == "HOME":
                        self.state.tuner_open = False
                        self.state.looper_open = False
                    elif lbl == "SAVE":
                        self._toast("Preset saved (emulator buffer)")
                    elif lbl == "LOCK":
                        self.bridge.set_button(self.mcu_backend, "BTN_LOCK", True)
                return

        # MP-350 Expression Pedal TOE SW (EXP 1/2 toggle) & treadle
        toe_r = self.rects.get("exp_toe")
        if toe_r and toe_r.collidepoint(mx, my):
            self.bridge.set_button(self.mcu_backend, "BTN_EXP_TOE", True)
            self.bridge.set_button(self.mcu_backend, "BTN_EXP_TOE", False)
            self._toast("EXP 1/2 toggled")
            return
        exp_r = self.rects.get("exp_pedal")
        if exp_r and exp_r.collidepoint(mx, my):
            self._drag_kind = "exp"
            self._update_exp_from_y(my, exp_r)
            return

    def _update_exp_from_y(self, my: int, exp_r) -> None:
        norm = 1.0 - (my - exp_r.y) / max(1.0, float(exp_r.h))
        self.state.exp_pedal = max(0.0, min(1.0, norm))
        self.bridge.set_adc_normalized(self.mcu_backend, 1, self.state.exp_pedal)

    def _handle_mouse_motion(self, pos) -> None:
        mx, my = pos
        if self.state.touch_down:
            scr_r = self.rects["screen"]
            lx = max(0, min(LCD_WIDTH - 1, mx - scr_r.x))
            ly = max(0, min(LCD_HEIGHT - 1, my - scr_r.y))
            self.state.last_touch_xy = (lx, ly)
            if self.mcu_backend is not None and hasattr(self.mcu_backend, "set_touch"):
                try:
                    self.mcu_backend.set_touch(lx, ly, True)
                except Exception:
                    pass

        dx = mx - self._drag_last_xy[0]
        dy = my - self._drag_last_xy[1]
        self._drag_last_xy = (mx, my)
        shift = bool(self.pg.key.get_mods() & self.pg.KMOD_SHIFT)

        if self._drag_kind == "knob":
            self._drag_move_dist += abs(dx) + abs(dy)
            self._drag_step_accum += (dx - dy) / (24.0 if shift else 10.0)
            steps = int(self._drag_step_accum)
            if steps != 0:
                self._drag_step_accum -= steps
                self._nudge_knob(self._drag_idx, steps * 0.04, steps=steps)
        elif self._drag_kind == "screen_param":
            delta = (dx - dy) / (280.0 if shift else 130.0)
            self._drag_start_val = max(0.0, min(1.0, self._drag_start_val + delta))
            self._set_slot_param_norm(self.state.selected_slot, self._drag_idx, self._drag_start_val)
        elif self._drag_kind == "main_enc":
            self._drag_move_dist += abs(dx) + abs(dy)
            if self._drag_move_dist > 4:
                self._drag_moved = True
            self._drag_step_accum += (dx - dy) / (24.0 if shift else 12.0)
            steps = int(self._drag_step_accum)
            if steps != 0:
                self._drag_step_accum -= steps
                self._drag_moved = True
                self.state.main_enc_angle += steps * 24.0
                self.bridge.step_encoder(self.mcu_backend, 4, steps)
        elif self._drag_kind == "exp":
            exp_r = self.rects.get("exp_pedal")
            if exp_r:
                self._update_exp_from_y(my, exp_r)

    def _handle_mouse_up(self) -> None:
        if self.state.touch_down:
            self.state.touch_down = False
            lx, ly = self.state.last_touch_xy
            if self.mcu_backend is not None and hasattr(self.mcu_backend, "set_touch"):
                try:
                    self.mcu_backend.set_touch(lx, ly, False)
                except Exception:
                    pass
        if self._drag_kind == "fs":
            self.trigger_footswitch(self._drag_idx, False)
        elif self._drag_kind == "main_enc" and not self._drag_moved:
            self.bridge.set_button(self.mcu_backend, "ENC_PUSH", True)
            self.bridge.set_button(self.mcu_backend, "ENC_PUSH", False)
        for lbl in list(self.state.btn_pressed.keys()):
            if self.state.btn_pressed[lbl]:
                self.state.btn_pressed[lbl] = False
                if lbl == "LOCK":
                    self.bridge.set_button(self.mcu_backend, "BTN_LOCK", False)
        self._drag_kind = None
        self._drag_idx = -1
        self._drag_step_accum = 0.0
        self._drag_move_dist = 0
        self._drag_moved = False

    def _tick_sim(self, dt: float) -> None:
        if self._auto_touch_release_at > 0.0 and time.monotonic() >= self._auto_touch_release_at:
            self._auto_touch_release_at = 0.0
            if self.mcu_backend is not None and hasattr(self.mcu_backend, "set_touch"):
                try:
                    self.mcu_backend.set_touch(self._auto_touch_xy[0], self._auto_touch_xy[1], False)
                except Exception:
                    pass
        # Advance looper clock smoothly
        if self.state.looper_mode == "REC":
            self.state.looper_pos = min(60.0, self.state.looper_pos + dt)
        elif self.state.looper_mode in ("PLAY", "DUB") and self.state.looper_len > 0:
            self.state.looper_pos = (self.state.looper_pos + dt) % self.state.looper_len

        # Poll tuner from dsp_backend if available
        if self.dsp_backend is not None and hasattr(self.dsp_backend, "get_tuner"):
            try:
                t = self.dsp_backend.get_tuner()
                if t:
                    self.state.tuner_note = str(t.get("note", self.state.tuner_note))
                    self.state.tuner_hz = float(t.get("hz", self.state.tuner_hz))
                    self.state.tuner_cents = float(t.get("cents", self.state.tuner_cents))
            except Exception:
                pass
        elif self.audio.test_di.enabled:
            # Gentle live indicator sway when Test DI riff is playing
            self.state.tuner_cents = math.sin(time.monotonic() * 2.4) * 3.5

    # ------------------------------------------------------------------
    # Main Loop & Headless Smoke Test
    # ------------------------------------------------------------------
    def run(self, smoke_out: Optional[str] = None) -> int:
        pg = self.pg
        self.init_pygame()
        try:
            if self.headless_smoke:
                self.render_frame()
                out_path = Path(smoke_out) if smoke_out else (_REPO_ROOT / "emu" / f"ui_smoke_{self.panel.model_id}.png")
                out_path.parent.mkdir(parents=True, exist_ok=True)
                pg.image.save(self.surface, str(out_path))
                print(f"[ui-smoke] saved {out_path} ({WIN_W}x{WIN_H}, model={self.panel.model_id})")
                return 0

            clock = pg.time.Clock()
            last_t = time.monotonic()
            while self._running:
                now = time.monotonic()
                dt = max(0.0, min(0.1, now - last_t))
                last_t = now

                for event in pg.event.get():
                    if event.type == pg.QUIT:
                        self._running = False
                    elif event.type == pg.KEYDOWN:
                        self._handle_key(event)
                    elif event.type == pg.MOUSEBUTTONDOWN:
                        if not hasattr(pg, "MOUSEWHEEL") or event.button not in (4, 5):
                            self._handle_mouse_down(event.pos, event.button)
                    elif hasattr(pg, "MOUSEWHEEL") and event.type == pg.MOUSEWHEEL:
                        wy = -event.y if getattr(event, "flipped", False) else event.y
                        self._handle_mouse_wheel(pg.mouse.get_pos(), wy)
                    elif event.type == pg.MOUSEMOTION:
                        self._handle_mouse_motion(event.pos)
                    elif event.type == pg.MOUSEBUTTONUP:
                        if not hasattr(pg, "MOUSEWHEEL") or event.button not in (4, 5):
                            self._handle_mouse_up()

                self._drain_remote_actions()
                self._tick_sim(dt)
                self.render_frame()
                self.state.fps = clock.get_fps()
                clock.tick(60)
            return 0
        finally:
            self._stop_comms()
            self.audio.stop_recording()
            self.audio.stop()
            pg.quit()


# ---------------------------------------------------------------------------
# Public Entrypoint & CLI
# ---------------------------------------------------------------------------
def run_app(
    model: str = "mp380",
    mcu_backend=None,
    dsp_backend=None,
    dsp_only: bool = False,
    headless_smoke: bool = False,
    smoke_out: Optional[str] = None,
    on_model_switch=None,
    audio_mode: str = "auto",
    asio_driver: str = "",
    asio_input_mode: int = 0,
    wasapi_in: Optional[int] = None,
    wasapi_out: Optional[int] = None,
    sample_rate: int = 48000,
    block_size: int = 128,
    start_fast_ui: bool = False,
    initial_ir: Optional[str] = None,
    initial_nam: Optional[str] = None,
    initial_test_di: bool = False,
    firmware_label: Optional[str] = None,
    comms_config: Optional[Dict[str, Any]] = None,
) -> int:
    """Launch the interactive Ampero II / II Stage Pygame emulator UI host."""
    if headless_smoke:
        os.environ["SDL_VIDEODRIVER"] = "dummy"
        os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

    host = AmperoEmulatorHost(
        model=model,
        mcu_backend=mcu_backend,
        dsp_backend=dsp_backend,
        dsp_only=dsp_only,
        headless_smoke=headless_smoke,
        on_model_switch=on_model_switch,
        audio_mode=audio_mode,
        asio_driver=asio_driver,
        asio_input_mode=asio_input_mode,
        wasapi_in=wasapi_in,
        wasapi_out=wasapi_out,
        sample_rate=sample_rate,
        block_size=block_size,
        start_fast_ui=start_fast_ui,
        initial_ir=initial_ir,
        initial_nam=initial_nam,
        initial_test_di=initial_test_di,
        firmware_label=firmware_label,
        comms_config=comms_config,
    )
    return host.run(smoke_out=smoke_out)


def _parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Hotone Ampero II / II Stage Emulator UI Host")
    p.add_argument("--model", choices=("mp380", "mp350"), default="mp380", help="Hardware model to emulate")
    p.add_argument("--dsp-only", action="store_true", help="Render procedural Ampero II UI instead of MCU framebuffer")
    p.add_argument("--headless-smoke", action="store_true", help="Render 1 frame with SDL_VIDEODRIVER=dummy, save PNG, and exit")
    p.add_argument("--smoke-out", default=None, help="Output PNG path for --headless-smoke")
    return p.parse_args(argv)


if __name__ == "__main__":
    args = _parse_args()
    raise SystemExit(
        run_app(
            model=args.model,
            dsp_only=args.dsp_only,
            headless_smoke=args.headless_smoke,
            smoke_out=args.smoke_out,
        )
    )
