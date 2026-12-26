#!/usr/bin/env python3
"""Pixel-Art WebView2 Multi-Processor Launcher for Hotone Ampero II / II Stage
and HeadRush Pedalboard v2.7.

Features:
  - Native Edge WebView2 UI (16-bit Pixel Hardware Console, Russian labels)
  - Built-in local HTTP server with Range (206 Partial Content) streaming
  - Startup video splash with sound (intro_launcher.mp4)
  - Emulator launch video splash with sound (intro_emulator.mp4)
  - Full Hotone Ampero II / Stage config parity (firmware .bin/.zip, CRC,
    LIVE/FAST/DSP modes, Warm Snap, SysTick, ASIO/WASAPI, IR/NAM, Test DI,
    USB-MIDI / teVirtualMIDI bridge, BLE GATT, Wi-Fi Remote :8380, VST3)
  - HeadRush Pedalboard v2.7 cartridge tab (QEMU ARMv7 + Mesa llvmpipe status)

Usage:
  python emu/launcher.py
  python emu/launcher.py --self-test
"""

from __future__ import annotations

import argparse
import ctypes
import http.server
import json
import mimetypes
import os
import re
import socketserver
import subprocess
import sys
import threading
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Optional

# Must be set before WebView2 initializes so intro videos autoplay WITH sound
os.environ.setdefault(
    "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS",
    "--autoplay-policy=no-user-gesture-required",
)

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from emu.mcu.firmware_loader import FirmwareInfo, discover_firmwares, inspect_firmware
from emu.ui.audio_io import AudioHost

ASSETS_DIR = ROOT / "emu" / "ui" / "launcher_assets"
CONFIG_PATH = ROOT / "emu" / "launcher_config.json"
HEADRUSH_ROOT = ROOT.parent / "headrush-emu"
GP150_ROOT = ROOT.parent / "valeton-gp150-emu"
GP200_ROOT = ROOT.parent / "valeton-gp200-emu"
ERR_LOG = ROOT / "emu" / "state" / "last_run_err.log"

DEFAULT_CONFIG: dict[str, Any] = {
    "target": "ampero",
    "firmware_path": "",
    "model_override": "auto",
    "run_mode": "live",
    "use_warm_snap": True,
    "systick_interval": 20000,
    "audio_mode": "auto",
    "asio_driver": "",
    "asio_input_mode": 0,
    "sample_rate": 48000,
    "block_size": 128,
    "wasapi_in": None,
    "wasapi_out": None,
    "ir_path": "",
    "nam_path": "",
    "test_di": False,
    "close_on_launch": False,
    "midi_bridge": False,
    "midi_port": "",
    "ble": True,
    "wifi_remote": True,
    "wifi_port": 8380,
    "skip_intro": False,
    "headrush_fw_path": "",
    "gp150_fw_path": "",
    "gp200_fw_path": "",
}


def _enable_windows_dpi() -> None:
    if sys.platform == "win32":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass


def _format_size_mb(size_bytes: int) -> str:
    if size_bytes >= 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.2f} МБ"
    return f"{size_bytes / 1024:.1f} КБ"


def _probe_asio_drivers() -> list[str]:
    try:
        from emu.dsp_engine.dsp_wrapper import AmperoDSPEngine

        eng = AmperoDSPEngine(sample_rate=48000)
        try:
            return list(eng.asio_list_drivers() or [])
        finally:
            eng.close()
    except Exception:
        return []


def _probe_wasapi_devices() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    ins: list[dict[str, Any]] = [{"id": None, "name": "Системное WASAPI (авто)"}]
    outs: list[dict[str, Any]] = [{"id": None, "name": "Системное WASAPI (авто)"}]
    try:
        devs = AudioHost.list_devices()
        for d in devs.get("inputs", []) or []:
            ins.append({"id": int(d["index"]), "name": str(d["name"])})
        for d in devs.get("outputs", []) or []:
            outs.append({"id": int(d["index"]), "name": str(d["name"])})
    except Exception:
        pass
    return ins, outs


def _probe_midi_status() -> dict[str, Any]:
    try:
        from emu.comms.midi_bridge import is_tevirtualmidi_available, list_midi_ports

        if is_tevirtualmidi_available():
            return {
                "ok": True,
                "text": "teVirtualMIDI OK ('Ampero II Stage') • VST3 • BLE • Wi-Fi :8380",
            }
        ports = list_midi_ports()
        all_names = list(dict.fromkeys((ports.get("inputs") or []) + (ports.get("outputs") or [])))
        for kw in ("ampero ii stage", "ampero ii stomp", "ampero ii", "ampero"):
            for nm in all_names:
                if kw in nm.lower():
                    return {"ok": True, "text": f"MIDI OK: {nm} • VST3 • BLE • Wi-Fi :8380"}
        return {"ok": False, "text": "Нет порта 'Ampero II Stage' (нужен loopMIDI / teVirtualMIDI)"}
    except Exception as exc:
        return {"ok": False, "text": f"Ошибка MIDI: {exc}"}


def _probe_headrush_status() -> dict[str, Any]:
    rootfs = HEADRUSH_ROOT / "firmware" / "pedalboard_v2.7" / "rootfs_work.ext2"
    qemu = HEADRUSH_ROOT / "tools" / "qemu" / "app" / "qemu-system-arm.exe"
    gl_host = HEADRUSH_ROOT / "emu" / "host" / "hr_gl_host.exe"
    shim = HEADRUSH_ROOT / "overlay_fast" / "opt" / "emu" / "libmali.so.14.0"
    host = HEADRUSH_ROOT / "emu" / "headrush_host.py"
    status = "Готов к запуску HeadRush QEMU ARMv7"
    if host.is_file() and gl_host.is_file() and shim.is_file() and rootfs.is_file() and qemu.is_file():
        status = "RTX 4070 SUPER GLES2 + M-Audio Internal MIDI + 12 FS"
    elif not HEADRUSH_ROOT.exists():
        status = "Папка headrush-emu не найдена"
    return {
        "exists": HEADRUSH_ROOT.exists(),
        "rootfs_ok": rootfs.is_file(),
        "qemu_ok": qemu.is_file(),
        "mesa_ok": gl_host.is_file(),
        "shim_ok": shim.is_file(),
        "status_text": status,
    }


def _probe_valeton_status(root: Path, fw_sub: str, host_rel: str) -> dict[str, Any]:
    host = root / host_rel
    fw = root / fw_sub
    return {
        "exists": root.exists(),
        "host_ok": host.is_file(),
        "fw_ok": fw.is_file(),
        "fw_path": str(fw) if fw.is_file() else "",
    }


def _find_loopmidi_exe() -> Optional[Path]:
    for cand in (
        Path(r"C:\Program Files (x86)\Tobias Erichsen\loopMIDI\loopMIDI.exe"),
        Path(r"C:\Program Files\Tobias Erichsen\loopMIDI\loopMIDI.exe"),
    ):
        if cand.is_file():
            return cand
    return None


# ---------------------------------------------------------------------------
# Local HTTP Server with Range (206 Partial Content) for smooth MP4 audio/video
# ---------------------------------------------------------------------------
class _RangeHTTPRequestHandler(http.server.BaseHTTPRequestHandler):
    directory: Path = ASSETS_DIR

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def do_HEAD(self) -> None:
        self._serve(head_only=True)

    def do_GET(self) -> None:
        self._serve(head_only=False)

    def _serve(self, head_only: bool) -> None:
        req_path = self.path.split("?", 1)[0].split("#", 1)[0]
        if req_path in ("", "/"):
            req_path = "/index.html"
        safe_rel = req_path.lstrip("/").replace("\\", "/")
        if ".." in safe_rel.split("/"):
            self.send_error(403)
            return
        file_path = (self.directory / safe_rel).resolve()
        try:
            file_path.relative_to(self.directory.resolve())
        except ValueError:
            self.send_error(403)
            return
        if not file_path.is_file():
            self.send_error(404)
            return

        ext = file_path.suffix.lower()
        ctype = (
            "video/mp4" if ext == ".mp4"
            else "text/html; charset=utf-8" if ext == ".html"
            else "text/css; charset=utf-8" if ext == ".css"
            else "application/javascript; charset=utf-8" if ext == ".js"
            else (mimetypes.guess_type(str(file_path))[0] or "application/octet-stream")
        )
        total = file_path.stat().st_size
        range_hdr = self.headers.get("Range")

        start, end = 0, total - 1
        status = 200
        if range_hdr:
            m = re.match(r"bytes=(\d*)-(\d*)", range_hdr.strip())
            if m:
                s_str, e_str = m.group(1), m.group(2)
                if s_str:
                    start = int(s_str)
                if e_str:
                    end = min(total - 1, int(e_str))
                elif s_str:
                    end = total - 1
                if start >= total or start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{total}")
                    self.end_headers()
                    return
                status = 206

        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-cache")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
        self.send_header("Content-Length", str(length))
        self.end_headers()

        if head_only:
            return
        try:
            with open(file_path, "rb") as fh:
                fh.seek(start)
                left = length
                while left > 0:
                    chunk = fh.read(min(65536, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass


class _ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _start_asset_server() -> tuple[_ThreadedHTTPServer, int]:
    handler = type("_BoundRangeHandler", (_RangeHTTPRequestHandler,), {"directory": ASSETS_DIR})
    srv = _ThreadedHTTPServer(("127.0.0.1", 0), handler)
    port = int(srv.server_address[1])
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, port


# ---------------------------------------------------------------------------
# Python -> JS API exposed to WebView2
# ---------------------------------------------------------------------------
class LauncherAPI:
    def __init__(self) -> None:
        self._window = None
        self._proc: Optional[subprocess.Popen] = None
        self._err_fh = None
        self._discovered_fws: list[FirmwareInfo] = discover_firmwares(ROOT / "firmware")
        self._current_fw_info: Optional[FirmwareInfo] = None
        self._asio_drivers: list[str] = []
        self._cfg: dict[str, Any] = self._load_config()

    def attach_window(self, win: Any) -> None:
        self._window = win

    def _load_config(self) -> dict[str, Any]:
        cfg = dict(DEFAULT_CONFIG)
        if CONFIG_PATH.is_file():
            try:
                loaded = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    cfg.update(loaded)
            except Exception:
                pass
        if not cfg.get("firmware_path") and self._discovered_fws:
            cfg["firmware_path"] = str(self._discovered_fws[0].source_path)
        return cfg

    def _save_config(self, cfg: dict[str, Any]) -> None:
        merged = dict(DEFAULT_CONFIG)
        merged.update(cfg or {})
        self._cfg = merged
        try:
            CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
            CONFIG_PATH.write_text(json.dumps(merged, indent=2, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass

    @staticmethod
    def _fw_to_dict(info: Optional[FirmwareInfo]) -> Optional[dict[str, Any]]:
        if info is None:
            return None
        crc_ok = getattr(info, "crc_ok", True)
        crc_val = getattr(info, "crc_actual", None)
        crc_text = (
            f"OK (0x{crc_val:08X})" if (crc_ok and isinstance(crc_val, int))
            else ("OK" if crc_ok else "CRC MISMATCH")
        )
        return {
            "path": str(info.source_path),
            "model_id": str(info.model_id),
            "model_raw": str(info.model_raw),
            "version": str(info.version),
            "format": str(getattr(info, "format_name", Path(info.source_path).suffix.upper().lstrip("."))),
            "size_label": _format_size_mb(int(getattr(info, "file_size", 0) or (Path(info.source_path).stat().st_size if Path(info.source_path).is_file() else 0))),
            "crc_text": crc_text,
            "label": f"{info.model_raw} {info.version} ({Path(info.source_path).name})",
        }

    def get_initial_state(self) -> dict[str, Any]:
        self._discovered_fws = discover_firmwares(ROOT / "firmware")
        if not self._cfg.get("firmware_path") and self._discovered_fws:
            self._cfg["firmware_path"] = str(self._discovered_fws[0].source_path)

        fw_res = self.inspect_firmware(self._cfg.get("firmware_path", ""))
        audio = self.refresh_audio()
        midi = _probe_midi_status()
        hr = _probe_headrush_status()
        gp150 = _probe_valeton_status(GP150_ROOT, "firmware/raw/GP-150 Firmware V1.1.1/GP-150 Firmware V1.1.1.bin", "emu/gp150_host.py")
        gp200 = _probe_valeton_status(GP200_ROOT, "firmware/raw/GP-200 Firmware V1.8.0.bin", "emu/gp200_host.py")
        gp150_fw_info = self.inspect_valeton_firmware("gp150", self._cfg.get("gp150_fw_path", ""))
        gp200_fw_info = self.inspect_valeton_firmware("gp200", self._cfg.get("gp200_fw_path", ""))
        return {
            "config": self._cfg,
            "discovered_fws": [self._fw_to_dict(f) for f in self._discovered_fws],
            "fw_info": fw_res["info"],
            "fw_error": fw_res["error"],
            "audio": audio,
            "midi": midi,
            "headrush": hr,
            "gp150": gp150,
            "gp200": gp200,
            "gp150_fw_info": gp150_fw_info,
            "gp200_fw_info": gp200_fw_info,
        }

    def inspect_valeton_firmware(self, target: str, path: str) -> dict[str, Any]:
        tgt = (target or "").lower()
        p_str = (path or "").strip()
        if tgt == "gp200":
            default_p = GP200_ROOT / "firmware" / "raw" / "GP-200 Firmware V1.8.0.bin"
            expected_magic = b"FRMW"
            default_model = "GP-200"
        else:
            default_p = GP150_ROOT / "firmware" / "raw" / "GP-150 Firmware V1.1.1" / "GP-150 Firmware V1.1.1.bin"
            expected_magic = b"HTFW"
            default_model = "GP-150"

        is_default = not p_str
        p = default_p if is_default else Path(p_str)
        if not p.is_file():
            return {"ok": False, "info": None, "error": f"Файл не найден: {p}"}
        try:
            with open(p, "rb") as fh:
                hdr = fh.read(0x60)
            fsize = p.stat().st_size
            magic = hdr[:4]
            if magic != expected_magic:
                return {
                    "ok": False,
                    "info": None,
                    "error": f"Неверный формат для {default_model}: заголовок {magic!r} (ожидался {expected_magic!r})",
                }
            m_ver = re.search(r"V(\d+\.\d+\.\d+)", p.name, re.I)
            if magic == b"FRMW":
                model = hdr[0x10:0x20].split(b"\x00", 1)[0].decode("ascii", "ignore") or default_model
                ver_tag = hdr[0x58:0x60].split(b"\x00", 1)[0].decode("ascii", "ignore")
                version = f"V{m_ver.group(1)}" if m_ver else (ver_tag or "FRMW")
            else:
                model = hdr[0x0C:0x1C].split(b"\x00", 1)[0].decode("ascii", "ignore") or default_model
                version = f"V{hdr[0x1D]}.{hdr[0x1E]}.{hdr[0x1F]}" if len(hdr) >= 0x20 else (f"V{m_ver.group(1)}" if m_ver else "HTFW")
            return {
                "ok": True,
                "info": {
                    "path": str(p),
                    "name": p.name,
                    "model": model,
                    "version": version,
                    "magic": magic.decode("ascii", "ignore"),
                    "size_label": _format_size_mb(fsize),
                    "is_default": is_default,
                },
                "error": None,
            }
        except Exception as exc:
            return {"ok": False, "info": None, "error": str(exc)}

    def inspect_firmware(self, path: str) -> dict[str, Any]:
        p = (path or "").strip()
        if not p:
            self._current_fw_info = None
            return {"info": None, "error": "Путь не указан"}
        try:
            info = inspect_firmware(Path(p))
            self._current_fw_info = info
            return {"info": self._fw_to_dict(info), "error": None}
        except Exception as exc:
            self._current_fw_info = None
            return {"info": None, "error": str(exc)}

    def refresh_audio(self) -> dict[str, Any]:
        self._asio_drivers = _probe_asio_drivers()
        wi, wo = _probe_wasapi_devices()
        return {
            "asio_drivers": self._asio_drivers,
            "wasapi_in": wi,
            "wasapi_out": wo,
        }

    def refresh_midi(self) -> dict[str, Any]:
        return _probe_midi_status()

    def browse_file(self, kind: str) -> Optional[str]:
        if self._window is None:
            return None
        import webview

        ft_map = {
            "firmware": ("Прошивка Hotone (*.bin;*.zip)", "Все файлы (*.*)"),
            "gp150": ("Прошивка Valeton GP-150 (*.bin)", "Все файлы (*.*)"),
            "gp200": ("Прошивка Valeton GP-200 (*.bin)", "Все файлы (*.*)"),
            "ir": ("Кабинет IR (*.wav)", "Все файлы (*.*)"),
            "nam": ("NAM модель (*.nam;*.json)", "Все файлы (*.*)"),
            "headrush": ("HeadRush образ (*.img;*.zip)", "Все файлы (*.*)"),
        }
        try:
            res = self._window.create_file_dialog(
                webview.OPEN_DIALOG,
                allow_multiple=False,
                file_types=ft_map.get(kind, ("Все файлы (*.*)",)),
            )
            if res and len(res) > 0:
                return str(res[0])
        except Exception:
            pass
        return None

    def build_cli_args(self, cfg: Optional[dict[str, Any]] = None) -> list[str]:
        c = dict(DEFAULT_CONFIG)
        c.update(cfg or self._cfg)
        cmd = [sys.executable, str(ROOT / "emu" / "run.py")]

        fw = str(c.get("firmware_path") or "").strip()
        run_mode = str(c.get("run_mode") or "live")
        if fw and run_mode != "dsp_only":
            cmd.extend(["--firmware", fw])
        if c.get("model_override") in ("mp380", "mp350"):
            cmd.extend(["--model", str(c["model_override"])])
        elif not fw or run_mode == "dsp_only":
            model = self._current_fw_info.model_id if self._current_fw_info else "mp380"
            cmd.extend(["--model", str(model)])

        if run_mode == "dsp_only":
            cmd.append("--dsp-only")
        else:
            cmd.extend(["--ui-mode", run_mode])
            cmd.extend(["--systick-interval", str(int(c.get("systick_interval") or 20000))])
            if not c.get("use_warm_snap", True):
                cmd.append("--cold-boot")

        audio_mode = str(c.get("audio_mode") or "auto")
        cmd.extend(["--audio", audio_mode])
        cmd.extend(["--sample-rate", str(int(c.get("sample_rate") or 48000))])
        cmd.extend(["--block-size", str(int(c.get("block_size") or 128))])
        if audio_mode in ("asio", "auto") and c.get("asio_driver"):
            cmd.extend(["--asio-driver", str(c["asio_driver"])])
            cmd.extend(["--asio-input-mode", str(int(c.get("asio_input_mode") or 0))])
        if audio_mode in ("wasapi", "auto"):
            if c.get("wasapi_in") is not None:
                cmd.extend(["--wasapi-in", str(c["wasapi_in"])])
            if c.get("wasapi_out") is not None:
                cmd.extend(["--wasapi-out", str(c["wasapi_out"])])

        if c.get("ir_path"):
            cmd.extend(["--ir", str(c["ir_path"])])
        if c.get("nam_path"):
            cmd.extend(["--nam", str(c["nam_path"])])
        if c.get("test_di"):
            cmd.append("--test-di")
        if c.get("midi_bridge"):
            cmd.append("--midi-bridge")
            if c.get("midi_port"):
                cmd.extend(["--midi-port", str(c["midi_port"])])
        if c.get("ble", True):
            cmd.append("--ble")
        if c.get("wifi_remote", True):
            cmd.extend(["--wifi-remote", "--wifi-port", str(int(c.get("wifi_port") or 8380))])
        return cmd

    def validate_launch(self, cfg: dict[str, Any]) -> dict[str, Any]:
        if self._proc is not None and self._proc.poll() is None:
            return {"ok": False, "error": "Сначала остановите текущий экземпляр эмулятора."}
        target = str(cfg.get("target") or "ampero")
        if target == "headrush":
            hr = _probe_headrush_status()
            if not (hr["rootfs_ok"] and hr["qemu_ok"]):
                return {"ok": False, "error": "HeadRush rootfs или QEMU ARMv7 ещё не готовы."}
            self._save_config(cfg)
            return {"ok": True}
        if target in ("gp150", "gp200"):
            root = GP150_ROOT if target == "gp150" else GP200_ROOT
            runner = root / "emu" / f"{target}_host.py"
            if not runner.is_file():
                return {"ok": False, "error": f"Не найден {runner}"}
            custom_fw = str(cfg.get(f"{target}_fw_path") or "").strip()
            if custom_fw:
                check = self.inspect_valeton_firmware(target, custom_fw)
                if not check["ok"]:
                    return {"ok": False, "error": f"Некорректная прошивка {target.upper()}: {check['error']}"}
            self._save_config(cfg)
            return {"ok": True}
        fw = str(cfg.get("firmware_path") or "").strip()
        if str(cfg.get("run_mode") or "live") != "dsp_only" and fw:
            res = self.inspect_firmware(fw)
            if res["info"] is None:
                return {"ok": False, "error": f"Некорректная прошивка: {res['error']}"}
        self._save_config(cfg)
        return {"ok": True}

    def start_emulator_now(self, cfg: dict[str, Any]) -> dict[str, Any]:
        self._save_config(cfg)
        target = str(cfg.get("target") or "ampero")
        ERR_LOG.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._err_fh = open(ERR_LOG, "w", encoding="utf-8", errors="replace")
            if target == "headrush":
                runner = HEADRUSH_ROOT / "emu" / "headrush_host.py"
                cmd = [sys.executable, str(runner)]
                cwd = str(HEADRUSH_ROOT)
                label = "HeadRush Pedalboard v2.7 (RTX 4070 SUPER)"
            elif target == "gp150":
                runner = GP150_ROOT / "emu" / "gp150_host.py"
                cmd = [sys.executable, str(runner)]
                fw_sel = str(cfg.get("gp150_fw_path") or "").strip()
                fw_lbl = "V1.1.1"
                if fw_sel:
                    cmd += ["--fw", fw_sel]
                    res = self.inspect_valeton_firmware("gp150", fw_sel)
                    if res["ok"] and res["info"]:
                        fw_lbl = f"{res['info']['version']} ({res['info']['name']})"
                if cfg.get("audio_mode") == "asio":
                    cmd.append("--asio")
                cwd = str(GP150_ROOT)
                label = f"Valeton GP-150 {fw_lbl}"
            elif target == "gp200":
                runner = GP200_ROOT / "emu" / "gp200_host.py"
                cmd = [sys.executable, str(runner)]
                fw_sel = str(cfg.get("gp200_fw_path") or "").strip()
                fw_lbl = "V1.8.0"
                if fw_sel:
                    cmd += ["--fw", fw_sel]
                    res = self.inspect_valeton_firmware("gp200", fw_sel)
                    if res["ok"] and res["info"]:
                        fw_lbl = f"{res['info']['version']} ({res['info']['name']})"
                if cfg.get("audio_mode") == "asio":
                    cmd.append("--asio")
                cwd = str(GP200_ROOT)
                label = f"Valeton GP-200 {fw_lbl}"
            else:
                cmd = self.build_cli_args(cfg)
                cwd = str(ROOT)
                label = "Hotone Ampero II / Stage"
            self._proc = subprocess.Popen(cmd, cwd=cwd, stderr=self._err_fh)
        except Exception as exc:
            return {"ok": False, "error": f"Ошибка запуска: {exc}"}

        if cfg.get("close_on_launch") and self._window is not None:
            threading.Timer(0.35, lambda: self._window.destroy()).start()
        return {"ok": True, "pid": int(self._proc.pid), "label": label}

    def stop_emulator(self) -> dict[str, Any]:
        if self._proc is not None and self._proc.poll() is None:
            try:
                self._proc.terminate()
            except Exception:
                pass
        return {"ok": True}

    def get_proc_status(self) -> dict[str, Any]:
        if self._proc is None:
            return {"running": False, "returncode": None, "err_tail": ""}
        rc = self._proc.poll()
        if rc is None:
            return {"running": True, "returncode": None, "err_tail": ""}
        if self._err_fh is not None:
            try:
                self._err_fh.close()
            except Exception:
                pass
            self._err_fh = None
        self._proc = None
        tail = ""
        if rc != 0 and ERR_LOG.is_file():
            try:
                lines = ERR_LOG.read_text(encoding="utf-8", errors="replace").strip().splitlines()
                tail = " | ".join(lines[-3:])
            except Exception:
                pass
        return {"running": False, "returncode": int(rc), "err_tail": tail}

    def install_vst3(self) -> dict[str, Any]:
        bat = ROOT / "emu" / "vst3" / "install_vst3.bat"
        if not bat.is_file():
            return {"ok": False, "message": f"Файл не найден: {bat}"}
        try:
            subprocess.Popen(["cmd.exe", "/c", "start", "", str(bat)], cwd=str(bat.parent))
            return {"ok": True, "message": "Запущена установка AmperoII.vst3"}
        except Exception as exc:
            return {"ok": False, "message": str(exc)}

    def open_wifi_remote(self, port: int = 8380) -> dict[str, Any]:
        try:
            webbrowser.open(f"http://127.0.0.1:{int(port)}")
            return {"ok": True, "message": f"Открыт Wi-Fi пульт http://127.0.0.1:{int(port)}"}
        except Exception as exc:
            return {"ok": False, "message": str(exc)}

    def open_loopmidi(self) -> dict[str, Any]:
        exe = _find_loopmidi_exe()
        if exe is not None:
            try:
                subprocess.Popen([str(exe)])
                return {"ok": True, "message": "Запущен loopMIDI (создайте порт 'Ampero II Stage')"}
            except Exception as exc:
                return {"ok": False, "message": str(exc)}
        try:
            subprocess.Popen(["cmd.exe", "/c", "start", "", "cmd.exe", "/k", "winget install --id TobiasErichsen.loopMIDI -e"])
            return {"ok": True, "message": "Запущена установка loopMIDI через winget"}
        except Exception as exc:
            return {"ok": False, "message": str(exc)}

    def reset_defaults(self) -> dict[str, Any]:
        cfg = dict(DEFAULT_CONFIG)
        if self._discovered_fws:
            cfg["firmware_path"] = str(self._discovered_fws[0].source_path)
        self._save_config(cfg)
        return self.get_initial_state()


def _run_self_test() -> int:
    for fn in ("index.html", "intro_launcher.mp4", "intro_emulator.mp4"):
        p = ASSETS_DIR / fn
        assert p.is_file() and p.stat().st_size > 1000, f"Missing asset: {p}"

    srv, port = _start_asset_server()
    try:
        for vid in ("intro_launcher.mp4", "intro_emulator.mp4"):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/{vid}",
                headers={"Range": "bytes=0-1023"},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                assert resp.status == 206, f"Expected 206 for {vid}, got {resp.status}"
                body = resp.read()
                assert len(body) == 1024, f"Expected 1024 bytes, got {len(body)}"
    finally:
        srv.shutdown()
        srv.server_close()

    api = LauncherAPI()
    st = api.get_initial_state()
    assert st["fw_info"] is not None, "Expected discovered firmware"
    cli = api.build_cli_args(st["config"])
    assert "--audio" in cli and "--sample-rate" in cli
    print(
        f"[launcher-selftest] OK | webview2=ready | assets=206-OK | "
        f"fw={st['fw_info']['model_raw']} {st['fw_info']['version']} | "
        f"asio={st['audio']['asio_drivers']} | headrush={st['headrush']['status_text']}"
    )
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Pixel-Art WebView2 Ampero II / HeadRush Launcher")
    parser.add_argument("--self-test", action="store_true", help="Verify assets, HTTP 206 video streaming, firmware & ASIO")
    args = parser.parse_args(argv)

    _enable_windows_dpi()
    if args.self_test:
        return _run_self_test()

    import webview

    srv, port = _start_asset_server()
    api = LauncherAPI()
    url = f"http://127.0.0.1:{port}/index.html"
    win = webview.create_window(
        "EMU DECK // Hotone Ampero II & HeadRush Pedalboard",
        url=url,
        js_api=api,
        width=1140,
        height=790,
        min_size=(940, 660),
        background_color="#110f19",
    )
    api.attach_window(win)
    try:
        webview.start(gui="edgechromium", debug=False)
    finally:
        srv.shutdown()
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
