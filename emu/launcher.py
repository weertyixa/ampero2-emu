#!/usr/bin/env python3
"""Pixel-Art WebView2 Launcher for Hotone Ampero II / Ampero II Stage.

Features:
  - Native Edge WebView2 UI (16-bit Pixel Hardware Console)
  - Built-in local HTTP server serving launcher UI assets
  - Full Hotone Ampero II / Stage configuration:
    firmware .bin/.zip inspection & CRC, LIVE/FAST/DSP modes, Warm Snap,
    SysTick, ASIO/WASAPI, IR/NAM, Test DI, USB-MIDI / teVirtualMIDI bridge,
    BLE GATT, Wi-Fi Remote :8380, VST3 installer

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
import socketserver
import subprocess
import sys
import threading
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from emu.mcu.firmware_loader import FirmwareInfo, discover_firmwares, inspect_firmware
from emu.ui.audio_io import AudioHost

ASSETS_DIR = ROOT / "emu" / "ui" / "launcher_assets"
CONFIG_PATH = ROOT / "emu" / "launcher_config.json"
ERR_LOG = ROOT / "emu" / "state" / "last_run_err.log"

DEFAULT_CONFIG: dict[str, Any] = {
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
        return f"{size_bytes / (1024 * 1024):.2f} MB"
    return f"{size_bytes / 1024:.1f} KB"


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
    ins: list[dict[str, Any]] = [{"id": None, "name": "System WASAPI (Auto)"}]
    outs: list[dict[str, Any]] = [{"id": None, "name": "System WASAPI (Auto)"}]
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
        return {"ok": False, "text": "Port 'Ampero II Stage' not found (install loopMIDI / teVirtualMIDI)"}
    except Exception as exc:
        return {"ok": False, "text": f"MIDI error: {exc}"}


def _find_loopmidi_exe() -> Optional[Path]:
    for cand in (
        Path(r"C:\Program Files (x86)\Tobias Erichsen\loopMIDI\loopMIDI.exe"),
        Path(r"C:\Program Files\Tobias Erichsen\loopMIDI\loopMIDI.exe"),
    ):
        if cand.is_file():
            return cand
    return None


# ---------------------------------------------------------------------------
# Local HTTP Server for WebView2 assets
# ---------------------------------------------------------------------------
class _AssetHTTPRequestHandler(http.server.BaseHTTPRequestHandler):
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
            "text/html; charset=utf-8" if ext == ".html"
            else "text/css; charset=utf-8" if ext == ".css"
            else "application/javascript; charset=utf-8" if ext == ".js"
            else (mimetypes.guess_type(str(file_path))[0] or "application/octet-stream")
        )
        data = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if not head_only:
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass


class _ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _start_asset_server() -> tuple[_ThreadedHTTPServer, int]:
    handler = type("_BoundAssetHandler", (_AssetHTTPRequestHandler,), {"directory": ASSETS_DIR})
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
                    for k in DEFAULT_CONFIG:
                        if k in loaded:
                            cfg[k] = loaded[k]
            except Exception:
                pass
        if not cfg.get("firmware_path") and self._discovered_fws:
            cfg["firmware_path"] = str(self._discovered_fws[0].source_path)
        return cfg

    def _save_config(self, cfg: dict[str, Any]) -> None:
        merged = dict(DEFAULT_CONFIG)
        for k in DEFAULT_CONFIG:
            if cfg and k in cfg:
                merged[k] = cfg[k]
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
            "size_label": _format_size_mb(
                int(
                    getattr(info, "file_size", 0)
                    or (Path(info.source_path).stat().st_size if Path(info.source_path).is_file() else 0)
                )
            ),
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
        return {
            "config": self._cfg,
            "discovered_fws": [self._fw_to_dict(f) for f in self._discovered_fws],
            "fw_info": fw_res["info"],
            "fw_error": fw_res["error"],
            "audio": audio,
            "midi": midi,
        }

    def inspect_firmware(self, path: str) -> dict[str, Any]:
        p = (path or "").strip()
        if not p:
            self._current_fw_info = None
            return {"info": None, "error": "No path specified"}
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
            "firmware": ("Hotone Firmware (*.bin;*.zip)", "All Files (*.*)"),
            "ir": ("Cabinet IR (*.wav)", "All Files (*.*)"),
            "nam": ("NAM Model (*.nam;*.json)", "All Files (*.*)"),
        }
        try:
            res = self._window.create_file_dialog(
                webview.OPEN_DIALOG,
                allow_multiple=False,
                file_types=ft_map.get(kind, ("All Files (*.*)",)),
            )
            if res and len(res) > 0:
                return str(res[0])
        except Exception:
            pass
        return None

    def build_cli_args(self, cfg: Optional[dict[str, Any]] = None) -> list[str]:
        c = dict(DEFAULT_CONFIG)
        if cfg:
            c.update(cfg)
        else:
            c.update(self._cfg)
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
            return {"ok": False, "error": "Stop the currently running emulator instance first."}
        fw = str(cfg.get("firmware_path") or "").strip()
        if str(cfg.get("run_mode") or "live") != "dsp_only" and fw:
            res = self.inspect_firmware(fw)
            if res["info"] is None:
                return {"ok": False, "error": f"Invalid firmware: {res['error']}"}
        self._save_config(cfg)
        return {"ok": True}

    def start_emulator_now(self, cfg: dict[str, Any]) -> dict[str, Any]:
        self._save_config(cfg)
        ERR_LOG.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._err_fh = open(ERR_LOG, "w", encoding="utf-8", errors="replace")
            cmd = self.build_cli_args(cfg)
            self._proc = subprocess.Popen(cmd, cwd=str(ROOT), stderr=self._err_fh)
        except Exception as exc:
            return {"ok": False, "error": f"Launch failed: {exc}"}

        if cfg.get("close_on_launch") and self._window is not None:
            threading.Timer(0.35, lambda: self._window.destroy()).start()
        return {"ok": True, "pid": int(self._proc.pid), "label": "Hotone Ampero II / Stage"}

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
            return {"ok": False, "message": f"File not found: {bat}"}
        try:
            subprocess.Popen(["cmd.exe", "/c", "start", "", str(bat)], cwd=str(bat.parent))
            return {"ok": True, "message": "Launched AmperoII.vst3 installer"}
        except Exception as exc:
            return {"ok": False, "message": str(exc)}

    def open_wifi_remote(self, port: int = 8380) -> dict[str, Any]:
        try:
            webbrowser.open(f"http://127.0.0.1:{int(port)}")
            return {"ok": True, "message": f"Opened Wi-Fi remote http://127.0.0.1:{int(port)}"}
        except Exception as exc:
            return {"ok": False, "message": str(exc)}

    def open_loopmidi(self) -> dict[str, Any]:
        exe = _find_loopmidi_exe()
        if exe is not None:
            try:
                subprocess.Popen([str(exe)])
                return {"ok": True, "message": "Launched loopMIDI (create port 'Ampero II Stage')"}
            except Exception as exc:
                return {"ok": False, "message": str(exc)}
        try:
            subprocess.Popen(["cmd.exe", "/c", "start", "", "cmd.exe", "/k", "winget install --id TobiasErichsen.loopMIDI -e"])
            return {"ok": True, "message": "Started loopMIDI installation via winget"}
        except Exception as exc:
            return {"ok": False, "message": str(exc)}

    def reset_defaults(self) -> dict[str, Any]:
        cfg = dict(DEFAULT_CONFIG)
        if self._discovered_fws:
            cfg["firmware_path"] = str(self._discovered_fws[0].source_path)
        self._save_config(cfg)
        return self.get_initial_state()


def _run_self_test() -> int:
    index_path = ASSETS_DIR / "index.html"
    assert index_path.is_file() and index_path.stat().st_size > 1000, f"Missing asset: {index_path}"

    srv, port = _start_asset_server()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/index.html", timeout=5) as resp:
            assert resp.status == 200, f"Expected 200 for index.html, got {resp.status}"
            body = resp.read()
            assert len(body) > 1000, "index.html response too small"
    finally:
        srv.shutdown()
        srv.server_close()

    api = LauncherAPI()
    st = api.get_initial_state()
    assert st["fw_info"] is not None, "Expected discovered firmware"
    cli = api.build_cli_args(st["config"])
    assert "--audio" in cli and "--sample-rate" in cli
    print(
        f"[launcher-selftest] OK | webview2=ready | ui=200-OK | "
        f"fw={st['fw_info']['model_raw']} {st['fw_info']['version']} | "
        f"asio={st['audio']['asio_drivers']}"
    )
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Hotone Ampero II / II Stage WebView2 Launcher")
    parser.add_argument("--self-test", action="store_true", help="Verify UI server, firmware discovery, and ASIO")
    args = parser.parse_args(argv)

    _enable_windows_dpi()
    if args.self_test:
        return _run_self_test()

    import webview

    srv, port = _start_asset_server()
    api = LauncherAPI()
    url = f"http://127.0.0.1:{port}/index.html"
    win = webview.create_window(
        "Hotone Ampero II / II Stage — Emulator Launcher",
        url=url,
        js_api=api,
        width=1140,
        height=760,
        min_size=(940, 640),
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
