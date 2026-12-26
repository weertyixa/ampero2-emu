"""Real-time audio I/O host and built-in Karplus-Strong guitar DI test loop.

Provides:
  - KarplusStrongGuitarLoop: realistic plucked power-chord / pentatonic riff
    synthesizer in pure NumPy (runs at 48 kHz, seamless loop, zero external files).
  - WavPlayer / WavRecorder: optional WAV file DI playback & stereo output capture.
  - AudioHost: full-duplex `sounddevice` stream wrapper with automatic
    mono-guitar-to-stereo routing, configurable block size & device selection,
    and graceful fallback when no hardware audio device is available or headless.
"""

from __future__ import annotations

import threading
import wave
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np

try:
    import sounddevice as sd  # type: ignore
except Exception:  # pragma: no cover - optional runtime fallback
    sd = None


# ---------------------------------------------------------------------------
# Karplus-Strong synthetic guitar DI riff generator
# ---------------------------------------------------------------------------
def _karplus_strong_note(
    freq_hz: float,
    duration_s: float,
    sample_rate: int,
    rng: np.random.Generator,
    damping: float = 0.9965,
    brightness: float = 0.65,
    velocity: float = 0.85,
) -> np.ndarray:
    """Synthesize a single plucked electric-guitar DI string note."""
    n_samples = max(1, int(round(duration_s * sample_rate)))
    period = max(2, int(round(sample_rate / max(freq_hz, 30.0))))
    # Pick excitation: filtered noise burst shaped like a plectrum transient
    exc = rng.uniform(-1.0, 1.0, period).astype(np.float32)
    # One-pole low-pass shaping for warm DI pickup character
    alpha = float(np.clip(brightness, 0.15, 0.98))
    shaped = np.empty_like(exc)
    prev = 0.0
    for i in range(period):
        prev = alpha * exc[i] + (1.0 - alpha) * prev
        shaped[i] = prev
    # Subtle pick-position comb notch (neck/bridge pickup harmonic color)
    pick_off = max(1, int(period * 0.19))
    if pick_off < period:
        exc_comb = shaped.copy()
        exc_comb[pick_off:] -= 0.45 * shaped[:-pick_off]
        shaped = exc_comb
    shaped -= np.mean(shaped)
    peak = float(np.max(np.abs(shaped)))
    if peak > 1e-6:
        shaped *= (velocity / peak)

    # Vectorized block-by-block Karplus-Strong delay loop (fast in NumPy)
    out = np.zeros(n_samples, dtype=np.float32)
    buf = shaped.copy()
    pos = 0
    while pos < n_samples:
        chunk = min(period, n_samples - pos)
        out[pos : pos + chunk] = buf[:chunk]
        # Low-pass feedback filter across the whole period in one vector op
        nxt = np.empty_like(buf)
        nxt[:-1] = 0.5 * (buf[:-1] + buf[1:]) * damping
        nxt[-1] = 0.5 * (buf[-1] + buf[0]) * damping
        buf = nxt
        pos += chunk

    # Tiny fade-in/out to prevent clicks
    fi = min(24, n_samples)
    fo = min(int(0.018 * sample_rate), n_samples)
    if fi > 1:
        out[:fi] *= np.linspace(0.0, 1.0, fi, dtype=np.float32)
    if fo > 1:
        out[-fo:] *= np.linspace(1.0, 0.0, fo, dtype=np.float32)
    return out


class KarplusStrongGuitarLoop:
    """Seamless stereo (dual-mono DI) guitar riff loop at 120 BPM.

    Bar 1-2: Driving E5 - G5 - A5 - C5/D5 rock power chords (with palm-muted chugs).
    Bar 3-4: E minor pentatonic melodic lick with ringing sustained notes.
    """

    def __init__(self, sample_rate: int = 48000, bpm: float = 120.0):
        self.sample_rate = int(sample_rate)
        self.bpm = float(bpm)
        self._mono_buf = self._render_riff()
        self._pos = 0
        self.enabled = False

    def _midi_to_hz(self, midi_note: float) -> float:
        return 440.0 * (2.0 ** ((midi_note - 69.0) / 12.0))

    def _render_riff(self) -> np.ndarray:
        sr = self.sample_rate
        beat = 60.0 / self.bpm  # 0.5s at 120 BPM
        total_beats = 16.0  # 4 bars in 4/4 = 8.0 seconds
        total_samples = int(round(total_beats * beat * sr))
        mix = np.zeros(total_samples, dtype=np.float32)
        rng = np.random.default_rng(350380)

        def add_note(start_beat: float, dur_beat: float, midi: float, vel: float = 0.75, damp: float = 0.9968, bright: float = 0.62) -> None:
            s0 = int(round(start_beat * beat * sr))
            if s0 >= total_samples:
                return
            note = _karplus_strong_note(
                self._midi_to_hz(midi),
                dur_beat * beat,
                sr,
                rng,
                damping=damp,
                brightness=bright,
                velocity=vel,
            )
            s1 = min(total_samples, s0 + len(note))
            mix[s0:s1] += note[: s1 - s0]

        def add_power_chord(start_beat: float, dur_beat: float, root_midi: float, vel: float = 0.45, mute: bool = False) -> None:
            damp = 0.986 if mute else 0.9970
            bright = 0.50 if mute else 0.68
            # Slight downward strum delay (4-6 ms per string)
            strum = 0.010
            add_note(start_beat, dur_beat, root_midi, vel=vel, damp=damp, bright=bright)
            add_note(start_beat + strum, dur_beat, root_midi + 7, vel=vel * 0.88, damp=damp, bright=bright)
            add_note(start_beat + 2 * strum, dur_beat, root_midi + 12, vel=vel * 0.70, damp=damp, bright=bright)

        # Bar 1: E5 chugs + accented E5 chord
        add_power_chord(0.0, 1.0, 40, vel=0.46, mute=False)
        add_power_chord(1.0, 0.5, 40, vel=0.34, mute=True)
        add_power_chord(1.5, 0.5, 40, vel=0.36, mute=True)
        add_power_chord(2.0, 1.0, 43, vel=0.44, mute=False)  # G5
        add_power_chord(3.0, 1.0, 45, vel=0.48, mute=False)  # A5

        # Bar 2: E5 -> C5 -> D5 -> B4/E5
        add_power_chord(4.0, 0.5, 40, vel=0.36, mute=True)
        add_power_chord(4.5, 0.5, 40, vel=0.36, mute=True)
        add_power_chord(5.0, 1.0, 48, vel=0.46, mute=False)  # C5
        add_power_chord(6.0, 1.0, 50, vel=0.48, mute=False)  # D5
        add_power_chord(7.0, 1.0, 40, vel=0.42, mute=False)  # E5

        # Bar 3: E minor pentatonic melodic lead riff (clear single notes for delay/reverb!)
        lick = [
            (8.0, 0.5, 52, 0.72),   # E3
            (8.5, 0.5, 55, 0.72),   # G3
            (9.0, 0.5, 57, 0.76),   # A3
            (9.5, 0.5, 59, 0.78),   # B3
            (10.0, 1.0, 62, 0.80),  # D4
            (11.0, 1.0, 64, 0.84),  # E4
            # Bar 4: Descending resolve
            (12.0, 0.5, 67, 0.82),  # G4
            (12.5, 0.5, 64, 0.76),  # E4
            (13.0, 0.5, 62, 0.74),  # D4
            (13.5, 0.5, 59, 0.72),  # B3
            (14.0, 0.75, 57, 0.74), # A3
            (14.75, 0.5, 55, 0.68), # G3
            (15.25, 1.1, 52, 0.78), # E3 ring into loop
        ]
        for sb, db, midi, vel in lick:
            add_note(sb, db, midi, vel=vel, damp=0.9978, bright=0.72)

        # Normalize to healthy guitar DI peak (-4.5 dBFS ~ 0.60)
        peak = float(np.max(np.abs(mix)))
        if peak > 1e-6:
            mix *= (0.60 / peak)
        return mix

    def next_block(self, frames: int) -> np.ndarray:
        """Return a (frames, 2) float32 stereo block."""
        n = len(self._mono_buf)
        if n == 0 or frames <= 0:
            return np.zeros((max(0, frames), 2), dtype=np.float32)
        out = np.empty(frames, dtype=np.float32)
        written = 0
        pos = self._pos
        while written < frames:
            take = min(frames - written, n - pos)
            out[written : written + take] = self._mono_buf[pos : pos + take]
            written += take
            pos = (pos + take) % n
        self._pos = pos
        return np.column_stack((out, out))

    def reset(self) -> None:
        self._pos = 0


# ---------------------------------------------------------------------------
# WAV Playback & Recording Helpers
# ---------------------------------------------------------------------------
class WavPlayer:
    """Simple looping WAV file reader (16/24/32-bit PCM -> float32 stereo)."""

    def __init__(self, path: str | Path, target_sr: int = 48000):
        self.path = Path(path)
        self.sample_rate = target_sr
        self.data = self._load_wav(self.path, target_sr)
        self._pos = 0

    @staticmethod
    def _load_wav(path: Path, target_sr: int) -> np.ndarray:
        with wave.open(str(path), "rb") as wf:
            ch = wf.getnchannels()
            sw = wf.getsampwidth()
            sr = wf.getframerate()
            raw = wf.readframes(wf.getnframes())
        if sw == 2:
            arr = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        elif sw == 3:
            b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3)
            v = (b[:, 0].astype(np.int32) | (b[:, 1].astype(np.int32) << 8) | (b[:, 2].astype(np.int32) << 16))
            v = np.where(v & 0x800000, v - 0x1000000, v)
            arr = v.astype(np.float32) / 8388608.0
        elif sw == 4:
            arr = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
        else:
            arr = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
        arr = arr.reshape(-1, ch)
        if ch == 1:
            stereo = np.column_stack((arr[:, 0], arr[:, 0]))
        else:
            stereo = arr[:, :2].copy()
        if sr != target_sr and len(stereo) > 1:
            ratio = target_sr / float(sr)
            new_len = max(1, int(round(len(stereo) * ratio)))
            x_old = np.linspace(0.0, 1.0, len(stereo), endpoint=False)
            x_new = np.linspace(0.0, 1.0, new_len, endpoint=False)
            l = np.interp(x_new, x_old, stereo[:, 0]).astype(np.float32)
            r = np.interp(x_new, x_old, stereo[:, 1]).astype(np.float32)
            stereo = np.column_stack((l, r))
        return stereo

    def next_block(self, frames: int) -> np.ndarray:
        n = len(self.data)
        if n == 0 or frames <= 0:
            return np.zeros((max(0, frames), 2), dtype=np.float32)
        out = np.empty((frames, 2), dtype=np.float32)
        written = 0
        pos = self._pos
        while written < frames:
            take = min(frames - written, n - pos)
            out[written : written + take] = self.data[pos : pos + take]
            written += take
            pos = (pos + take) % n
        self._pos = pos
        return out


class WavRecorder:
    """Writes processed float32 stereo audio blocks to a 16-bit PCM WAV file."""

    def __init__(self, path: str | Path, sample_rate: int = 48000):
        self.path = Path(path)
        self.sample_rate = int(sample_rate)
        self._wf = wave.open(str(self.path), "wb")
        self._wf.setnchannels(2)
        self._wf.setsampwidth(2)
        self._wf.setframerate(self.sample_rate)
        self._lock = threading.Lock()
        self.frames_written = 0
        self._closed = False

    def write(self, stereo_f32: np.ndarray) -> None:
        if self._closed:
            return
        pcm = (np.clip(stereo_f32, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
        with self._lock:
            if not self._closed:
                self._wf.writeframes(pcm)
                self.frames_written += stereo_f32.shape[0]

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                self._wf.close()


# ---------------------------------------------------------------------------
# Full-Duplex Audio Host Wrapper
# ---------------------------------------------------------------------------
class AudioHost:
    """Manages full-duplex sounddevice I/O, Test DI loop, meters, and DSP callback."""

    def __init__(
        self,
        sample_rate: int = 48000,
        block_size: int = 128,
        input_device: Optional[int] = None,
        output_device: Optional[int] = None,
        mono_input_channel: int = 0,
        dsp_process_fn: Optional[Callable[[np.ndarray], np.ndarray]] = None,
        asio_engine=None,
        audio_mode: str = "auto",
        asio_driver: str = "",
        asio_input_mode: int = 0,
    ):
        self.sample_rate = int(sample_rate)
        self.block_size = int(block_size)
        self.input_device = input_device
        self.output_device = output_device
        self.mono_input_channel = int(mono_input_channel)
        self.dsp_process_fn = dsp_process_fn
        self.asio_engine = asio_engine
        self.audio_mode = audio_mode.lower()  # "auto" | "asio" | "wasapi" | "none"
        self.asio_driver = str(asio_driver or "")
        self.asio_input_mode = int(asio_input_mode)
        self.asio_active = False

        self.test_di = KarplusStrongGuitarLoop(sample_rate=self.sample_rate)
        self.wav_player: Optional[WavPlayer] = None
        self.wav_recorder: Optional[WavRecorder] = None

        self._stream = None
        self._running = False
        self._headless_fallback = False
        self._error: Optional[str] = None
        self._meters_lock = threading.Lock()
        self.in_peak_l = 0.0
        self.in_peak_r = 0.0
        self.out_peak_l = 0.0
        self.out_peak_r = 0.0
        self.device_label = "No Audio"

    @property
    def running(self) -> bool:
        return self._running

    @property
    def error(self) -> Optional[str]:
        return self._error

    @property
    def is_fallback(self) -> bool:
        return self._headless_fallback

    @staticmethod
    def list_devices() -> List[Dict]:
        """Return available sounddevice audio devices (empty list if unavailable)."""
        if sd is None:
            return []
        try:
            devs = sd.query_devices()
            out = []
            for idx, d in enumerate(devs):
                out.append(
                    {
                        "index": idx,
                        "name": str(d.get("name", f"Device {idx}")),
                        "max_input_channels": int(d.get("max_input_channels", 0)),
                        "max_output_channels": int(d.get("max_output_channels", 0)),
                        "default_samplerate": float(d.get("default_samplerate", 48000.0)),
                    }
                )
            return out
        except Exception:
            return []

    def _refresh_device_label(self) -> None:
        if sd is None:
            self.device_label = "No sounddevice"
            return
        try:
            out_idx = self.output_device
            if out_idx is None:
                default = sd.default.device
                out_idx = int(default[1]) if isinstance(default, (list, tuple)) else int(default)
            if out_idx is not None and out_idx >= 0:
                info = sd.query_devices(out_idx)
                name = str(info.get("name", f"Out {out_idx}"))
                self.device_label = name[:26]
                return
        except Exception:
            pass
        self.device_label = "Fallback (Mute)"

    def _find_wasapi_defaults(self) -> Tuple[Optional[int], Optional[int]]:
        """Prefer Windows WASAPI low-latency default input/output devices."""
        if sd is None:
            return None, None
        try:
            for api in sd.query_hostapis():
                if "WASAPI" in str(api.get("name", "")).upper():
                    in_dev = int(api.get("default_input_device", -1))
                    out_dev = int(api.get("default_output_device", -1))
                    return (in_dev if in_dev >= 0 else None, out_dev if out_dev >= 0 else None)
        except Exception:
            pass
        return None, None

    def _update_stream_label(self, api_name: str, out_idx: Optional[int]) -> None:
        lat_ms = 0.0
        try:
            if self._stream is not None:
                lat = self._stream.latency
                lat_val = float(lat[1]) if isinstance(lat, (list, tuple)) else float(lat)
                lat_ms = lat_val * 1000.0
        except Exception:
            pass
        name = "Audio"
        try:
            if out_idx is not None and out_idx >= 0:
                name = str(sd.query_devices(out_idx).get("name", f"Out {out_idx}"))[:14]
        except Exception:
            pass
        self.device_label = f"{api_name} {lat_ms:.1f}ms | {name}" if lat_ms > 0 else f"{api_name} | {name}"

    def start(self, headless: bool = False) -> bool:
        """Start low-latency audio stream: native C++ ASIO (Behringer) first, then WASAPI fallback."""
        self.stop()
        self._error = None
        if headless:
            self._headless_fallback = True
            self.device_label = "Headless"
            return False
        if self.audio_mode == "none":
            self._headless_fallback = True
            self.device_label = "Muted"
            return False

        # 1) Try native 64-bit C++ ASIO first (zero Python callback, zero GIL!)
        if self.asio_engine is not None and self.audio_mode in ("auto", "asio"):
            try:
                drivers = self.asio_engine.asio_list_drivers() if hasattr(self.asio_engine, "asio_list_drivers") else []
                if drivers:
                    ok, err = self.asio_engine.asio_start(self.asio_driver, self.asio_input_mode)
                    if ok:
                        self.asio_active = True
                        self._running = True
                        self._headless_fallback = False
                        info = self.asio_engine.asio_get_info() or {}
                        rt_ms = float(info.get("rt_latency_ms", 0.0))
                        bs = int(info.get("buffer_size", 0))
                        nm = str(info.get("name", "ASIO"))[:12]
                        self.device_label = f"ASIO {bs}s {rt_ms:.1f}ms | {nm}"
                        print(f"[audio] Native ASIO active: {info.get('name')} @ {info.get('sample_rate', 0):.0f} Hz, buf={bs}, RT={rt_ms:.2f} ms")
                        if self.test_di.enabled:
                            self.asio_engine.asio_set_test_di(True, self.test_di._mono_buf)
                        return True
                    else:
                        self._error = err
                        if self.audio_mode == "asio":
                            print(f"[audio] ASIO start failed ({err}).")
                            self._headless_fallback = True
                            self.device_label = "ASIO ERR"
                            return False
                        print(f"[audio] ASIO start failed ({err}), falling back to WASAPI...")
                elif self.audio_mode == "asio":
                    self._error = "No ASIO drivers found"
                    self._headless_fallback = True
                    self.device_label = "No ASIO"
                    return False
            except Exception as exc:
                self._error = str(exc)
                if self.audio_mode == "asio":
                    self._headless_fallback = True
                    self.device_label = "ASIO ERR"
                    return False

        if sd is None:
            self._headless_fallback = True
            self.device_label = "No Audio"
            return False

        # Candidate device pairs: try WASAPI first when user hasn't picked explicit devices
        candidates: List[Tuple[str, Optional[int], Optional[int], str]] = []
        if self.input_device is None and self.output_device is None:
            wi, wo = self._find_wasapi_defaults()
            if wo is not None:
                if wi is not None:
                    candidates.append(("WASAPI", wi, wo, "low"))
                candidates.append(("WASAPI", None, wo, "low"))
        candidates.append(("SYS", self.input_device, self.output_device, "low"))
        candidates.append(("SYS", None, self.output_device, "low"))

        last_err = None
        for api_name, in_idx, out_idx, lat_mode in candidates:
            try:
                use_duplex = False
                in_ch = 1
                if in_idx is not None and in_idx >= 0:
                    try:
                        info = sd.query_devices(in_idx)
                        max_in = int(info.get("max_input_channels", 0))
                        if max_in >= 1:
                            use_duplex = True
                            in_ch = min(2, max_in)
                    except Exception:
                        use_duplex = False

                if use_duplex:
                    self._stream = sd.Stream(
                        samplerate=self.sample_rate,
                        blocksize=self.block_size,
                        device=(in_idx, out_idx),
                        channels=(in_ch, 2),
                        dtype="float32",
                        latency=lat_mode,
                        callback=self._duplex_callback,
                    )
                else:
                    self._stream = sd.OutputStream(
                        samplerate=self.sample_rate,
                        blocksize=self.block_size,
                        device=out_idx,
                        channels=2,
                        dtype="float32",
                        latency=lat_mode,
                        callback=self._output_callback,
                    )
                self._stream.start()
                self._running = True
                self._headless_fallback = False
                self._update_stream_label(api_name, out_idx)
                return True
            except Exception as exc:
                last_err = exc
                if self._stream is not None:
                    try:
                        self._stream.close()
                    except Exception:
                        pass
                    self._stream = None

        self._error = str(last_err)
        self._running = False
        self._headless_fallback = True
        self.device_label = "No Audio"
        return False

    def stop(self) -> None:
        if self.asio_active and self.asio_engine is not None:
            try:
                self.asio_engine.asio_stop()
            except Exception:
                pass
            self.asio_active = False
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        self._running = False

    def open_asio_control_panel(self) -> bool:
        if self.asio_active and self.asio_engine is not None and hasattr(self.asio_engine, "asio_open_control_panel"):
            return bool(self.asio_engine.asio_open_control_panel())
        return False

    ASIO_INPUT_LABELS = ("AUTO", "CH1", "CH2", "ST")

    @property
    def asio_input_label(self) -> str:
        idx = int(self.asio_input_mode) % 4
        return self.ASIO_INPUT_LABELS[idx]

    def cycle_asio_input_mode(self) -> str:
        self.asio_input_mode = (int(self.asio_input_mode) + 1) % 4
        if self.asio_engine is not None and hasattr(self.asio_engine, "asio_set_input_mode"):
            try:
                self.asio_engine.asio_set_input_mode(self.asio_input_mode)
            except Exception:
                pass
        return self.asio_input_label

    def cycle_output_device(self) -> Optional[str]:
        """Cycle through available output devices and restart the stream."""
        outs = [d for d in self.list_devices() if d["max_output_channels"] >= 2]
        if not outs:
            return None
        cur_idx = -1
        for i, d in enumerate(outs):
            if d["index"] == self.output_device:
                cur_idx = i
                break
        nxt = outs[(cur_idx + 1) % len(outs)]
        self.output_device = nxt["index"]
        self.start(headless=False)
        return nxt["name"]

    def load_wav_input(self, path: Optional[str | Path]) -> None:
        self.wav_player = WavPlayer(path, self.sample_rate) if path else None

    def start_recording(self, path: str | Path) -> None:
        self.stop_recording()
        self.wav_recorder = WavRecorder(path, self.sample_rate)

    def stop_recording(self) -> None:
        if self.wav_recorder is not None:
            self.wav_recorder.close()
            self.wav_recorder = None

    def set_test_di(self, enabled: bool) -> None:
        self.test_di.enabled = bool(enabled)
        if enabled:
            self.test_di.reset()
        if self.asio_active and self.asio_engine is not None and hasattr(self.asio_engine, "asio_set_test_di"):
            try:
                self.asio_engine.asio_set_test_di(bool(enabled), self.test_di._mono_buf if enabled else None)
            except Exception:
                pass

    def get_meters(self) -> Tuple[float, float, float, float]:
        if self.asio_active and self.asio_engine is not None and hasattr(self.asio_engine, "asio_get_meters"):
            try:
                return self.asio_engine.asio_get_meters()
            except Exception:
                pass
        with self._meters_lock:
            return self.in_peak_l, self.in_peak_r, self.out_peak_l, self.out_peak_r

    def _update_meters(self, in_buf: np.ndarray, out_buf: np.ndarray) -> None:
        il = float(np.max(np.abs(in_buf[:, 0]))) if in_buf.size else 0.0
        ir = float(np.max(np.abs(in_buf[:, 1]))) if in_buf.size else 0.0
        ol = float(np.max(np.abs(out_buf[:, 0]))) if out_buf.size else 0.0
        or_ = float(np.max(np.abs(out_buf[:, 1]))) if out_buf.size else 0.0
        with self._meters_lock:
            # Fast attack, smooth decay
            self.in_peak_l = max(il, self.in_peak_l * 0.85)
            self.in_peak_r = max(ir, self.in_peak_r * 0.85)
            self.out_peak_l = max(ol, self.out_peak_l * 0.85)
            self.out_peak_r = max(or_, self.out_peak_r * 0.85)

    def _process_block(self, in_stereo: np.ndarray) -> np.ndarray:
        if self.test_di.enabled:
            in_stereo = self.test_di.next_block(in_stereo.shape[0])
        elif self.wav_player is not None:
            in_stereo = self.wav_player.next_block(in_stereo.shape[0])

        out_stereo = in_stereo
        if self.dsp_process_fn is not None:
            try:
                proc = self.dsp_process_fn(in_stereo)
                if proc is not None and proc.shape == in_stereo.shape:
                    out_stereo = np.asarray(proc, dtype=np.float32)
            except Exception:
                out_stereo = in_stereo

        out_stereo = np.clip(out_stereo, -1.0, 1.0)
        if self.wav_recorder is not None:
            self.wav_recorder.write(out_stereo)
        self._update_meters(in_stereo, out_stereo)
        return out_stereo

    def _duplex_callback(self, indata, outdata, frames, time_info, status) -> None:
        if indata.shape[1] == 1:
            mono = indata[:, 0]
            in_stereo = np.column_stack((mono, mono)).astype(np.float32, copy=False)
        else:
            ch = min(self.mono_input_channel, indata.shape[1] - 1)
            # Route mono guitar input to stereo automatically when R channel is silent
            if float(np.max(np.abs(indata[:, 1]))) < 1e-5:
                mono = indata[:, ch]
                in_stereo = np.column_stack((mono, mono)).astype(np.float32, copy=False)
            else:
                in_stereo = indata[:, :2].astype(np.float32, copy=False)
        outdata[:] = self._process_block(in_stereo)

    def _output_callback(self, outdata, frames, time_info, status) -> None:
        in_stereo = np.zeros((frames, 2), dtype=np.float32)
        outdata[:] = self._process_block(in_stereo)
