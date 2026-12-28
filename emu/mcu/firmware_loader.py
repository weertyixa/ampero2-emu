"""Universal Hotone HTFW firmware (.bin / .zip / unpacked dir) inspector & loader.

Supports:
  - Official Hotone `.bin` HTFW firmware containers (MP-380, MP-350, MP-300, etc.)
  - Official `.zip` firmware update archives containing a `.bin` HTFW image
  - Already-unpacked firmware directories (`header.bin` + `sec_00.bin`)

Reuses `tools/htfw_unpack.py` for CRC-16/MODBUS verification and LZO1X unpacking,
splits `sec_00.bin` into ITCM Part 1 + SDRAM Part 2, and resolves MCU hook addresses
either from verified built-in `MODEL_CONFIGS` or via Thumb-2 byte-mask signatures.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import struct
import sys
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

_THIS_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _THIS_DIR.parents[1]
_TOOLS_DIR = _REPO_ROOT / "tools"
_DEFAULT_FW_ROOT = _REPO_ROOT / "firmware"

if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

from htfw_unpack import crc16_modbus_fast, unpack_firmware  # type: ignore

SEC00_MAGIC = (0x55555555, 0xAAAAAAAA, 0xA5A5A5A5)
SEC00_HDR_SIZE = 0x1C


@dataclass
class FirmwareInfo:
    source_path: Path
    model_raw: str
    model_id: str  # "mp380" | "mp350"
    version: str
    file_size: int
    section_count: int
    crc_ok: bool
    crc_detail: str
    sha256_short: str
    fw_dir: Optional[Path] = None
    has_warm_snap: bool = False
    is_builtin_verified: bool = False
    supported: bool = True
    note: str = ""

    def display_label(self) -> str:
        tag = "warm-snap" if self.has_warm_snap else ("unpacked" if self.fw_dir else ".bin")
        crc = "CRC OK" if self.crc_ok else "CRC ERR"
        return f"{self.model_raw} {self.version}  [{tag}, {crc}] — {self.source_path.name}"


def _normalize_model(model_raw: str) -> tuple[str, bool, str]:
    up = model_raw.upper().strip()
    if "380" in up:
        return "mp380", True, ""
    if "350" in up:
        return "mp350", True, ""
    if "300" in up:
        return "mp350", True, "MP-300 (Stomp) mapped to MP-350 hardware profile (experimental)"
    return "mp350", False, f"Unknown model '{model_raw}', defaulting to MP-350 profile"


def _parse_htfw_header(blob: bytes) -> dict:
    if len(blob) < 0x38 or blob[:4] != b"HTFW":
        raise ValueError("File is not a Hotone HTFW firmware image (missing 'HTFW' signature)")
    file_crc_be = struct.unpack_from(">H", blob, 4)[0]
    file_crc_le = struct.unpack_from("<H", blob, 4)[0]
    calc_crc = crc16_modbus_fast(blob[6:])
    model_raw = blob[12:28].rstrip(b"\x00").decode("ascii", "replace").strip()
    ver_prefix = chr(blob[28]) if 32 <= blob[28] < 127 else "V"
    v_maj, v_min, v_pat = blob[29], blob[30], blob[31]
    version = f"{ver_prefix}{v_maj}.{v_min}.{v_pat}"
    _u20, _u21, n_sec = struct.unpack_from("<BBH", blob, 32)
    toc_end = 0x38 + n_sec * 16
    if calc_crc == file_crc_be:
        crc_ok, crc_detail = True, f"OK (BE 0x{calc_crc:04X})"
    elif calc_crc == file_crc_le:
        crc_ok, crc_detail = True, f"OK (LE 0x{calc_crc:04X})"
    else:
        crc_ok = False
        crc_detail = f"MISMATCH (BE=0x{file_crc_be:04X}, calc=0x{calc_crc:04X})"
    return {
        "model_raw": model_raw,
        "version": version,
        "n_sec": n_sec,
        "toc_end": toc_end,
        "header_bytes": blob[: min(toc_end, len(blob))],
        "crc_ok": crc_ok,
        "crc_detail": crc_detail,
    }


def _find_matching_fw_dir(header_bytes: bytes, fw_root: Path = _DEFAULT_FW_ROOT, sha8: str = "", crc_ok: bool = True) -> tuple[Optional[Path], bool]:
    """Check built-in & cached unpacked directories whose header.bin matches exactly.

    When `crc_ok` is False (custom/modded firmwares such as Dubshift that keep stock
    HTFW header bytes), only match a cached `custom_*_<sha8>` folder so we never
    collide with the stock unpacked directory.
    """
    if not fw_root.is_dir():
        return None, False
    if not crc_ok and sha8:
        for d in sorted(fw_root.iterdir()):
            if d.is_dir() and d.name.startswith("custom_") and d.name.endswith(f"_{sha8}") and (d / "sec_00.bin").is_file():
                return d, False
        return None, False
    # Check built-in verified dirs first
    candidates = sorted(
        (d for d in fw_root.iterdir() if d.is_dir() and (d / "header.bin").is_file() and (d / "sec_00.bin").is_file()),
        key=lambda d: (0 if not d.name.startswith("custom_") else 1, d.name),
    )
    for d in candidates:
        try:
            if (d / "header.bin").read_bytes() == header_bytes:
                is_builtin = d.name in ("mp380_v1.7.0", "mp350_v1.4.0")
                return d, is_builtin
        except OSError:
            continue
    return None, False


def _read_htfw_from_zip(zip_path: Path) -> tuple[bytes, str]:
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir() or not info.filename.lower().endswith(".bin"):
                continue
            with zf.open(info, "r") as f:
                magic = f.read(4)
                if magic == b"HTFW":
                    rest = f.read()
                    return magic + rest, info.filename
    raise ValueError(f"No .bin file with HTFW header found in archive '{zip_path.name}'")


def inspect_firmware(path: str | Path, fw_root: Path = _DEFAULT_FW_ROOT) -> FirmwareInfo:
    """Quickly inspect a `.bin`, `.zip`, or unpacked firmware directory."""
    p = Path(path).expanduser()
    if not p.exists():
        raise FileNotFoundError(f"Path not found: {p}")

    if p.is_dir():
        hdr_path = p / "header.bin"
        sec00 = p / "sec_00.bin"
        if not hdr_path.is_file() or not sec00.is_file():
            raise ValueError(f"Directory '{p}' is missing header.bin and sec_00.bin")
        hdr = hdr_path.read_bytes()
        if hdr[:4] != b"HTFW":
            raise ValueError(f"Invalid header.bin in '{p}'")
        model_raw = hdr[12:28].rstrip(b"\x00").decode("ascii", "replace").strip()
        ver_prefix = chr(hdr[28]) if 32 <= hdr[28] < 127 else "V"
        version = f"{ver_prefix}{hdr[29]}.{hdr[30]}.{hdr[31]}"
        _u20, _u21, n_sec = struct.unpack_from("<BBH", hdr, 32)
        model_id, supported, note = _normalize_model(model_raw)
        sha8 = hashlib.sha256(hdr).hexdigest()[:8]
        total_sz = sum(f.stat().st_size for f in p.glob("sec_*.bin") if f.is_file())
        is_builtin = p.name in ("mp380_v1.7.0", "mp350_v1.4.0")
        return FirmwareInfo(
            source_path=p,
            model_raw=model_raw,
            model_id=model_id,
            version=version,
            file_size=total_sz,
            section_count=n_sec,
            crc_ok=True,
            crc_detail="OK (unpacked)",
            sha256_short=sha8,
            fw_dir=p,
            has_warm_snap=(p / "warm_boot.snap").is_file(),
            is_builtin_verified=is_builtin,
            supported=supported,
            note=note,
        )

    suffix = p.suffix.lower()
    if suffix == ".zip":
        blob, inner_name = _read_htfw_from_zip(p)
        extra_note = f"From archive: {Path(inner_name).name}"
    else:
        blob = p.read_bytes()
        extra_note = ""

    parsed = _parse_htfw_header(blob)
    sha8 = hashlib.sha256(blob).hexdigest()[:8]
    model_id, supported, note = _normalize_model(parsed["model_raw"])
    if extra_note:
        note = f"{extra_note}; {note}" if note else extra_note

    matched_dir, is_builtin = _find_matching_fw_dir(
        parsed["header_bytes"], fw_root=fw_root, sha8=sha8, crc_ok=bool(parsed["crc_ok"])
    )
    return FirmwareInfo(
        source_path=p,
        model_raw=parsed["model_raw"],
        model_id=model_id,
        version=parsed["version"],
        file_size=len(blob),
        section_count=parsed["n_sec"],
        crc_ok=parsed["crc_ok"],
        crc_detail=parsed["crc_detail"],
        sha256_short=sha8,
        fw_dir=matched_dir,
        has_warm_snap=bool(matched_dir and (matched_dir / "warm_boot.snap").is_file()),
        is_builtin_verified=is_builtin,
        supported=supported,
        note=note,
    )


def split_sec00(sec00_path: Path, out_split_dir: Path) -> tuple[Path, Path]:
    """Split Hotone MIMXRT1052 `sec_00.bin` into ITCM Part 1 and SDRAM Part 2."""
    data = sec00_path.read_bytes()
    if len(data) < SEC00_HDR_SIZE:
        raise ValueError(f"{sec00_path}: file too small ({len(data)} B)")
    h0, h1, h2, h3, m0, m1, m2 = struct.unpack_from("<7I", data, 0)
    if (m0, m1, m2) != SEC00_MAGIC:
        raise ValueError(f"{sec00_path}: invalid section signature ({hex(m0)}, {hex(m1)}, {hex(m2)})")
    if h2 != h0 + h1:
        raise ValueError(f"{sec00_path}: offset mismatch h2=0x{h2:X} != h0+h1=0x{h0 + h1:X}")
    payload_end = SEC00_HDR_SIZE + h1 + h3
    if payload_end > len(data):
        raise ValueError(f"{sec00_path}: data exceeds file bounds")

    out_split_dir.mkdir(parents=True, exist_ok=True)
    part1_path = out_split_dir / "part1_itcm_00000000.bin"
    part2_path = out_split_dir / "part2_sdram_load_80000000.bin"
    part1_path.write_bytes(data[SEC00_HDR_SIZE : SEC00_HDR_SIZE + h1])
    part2_path.write_bytes(data[SEC00_HDR_SIZE + h1 : payload_end])
    return part1_path, part2_path


def _find_masked(data: bytes, pattern_hex: str) -> list[int]:
    """Search `data` for a byte pattern where '??' acts as a wildcard byte."""
    tokens = pattern_hex.split()
    pat = bytes(0 if t == "??" else int(t, 16) for t in tokens)
    mask = bytes(0 if t == "??" else 0xFF for t in tokens)
    # Build regex for fast C-level search
    regex_parts = []
    for m, b in zip(mask, pat):
        if m == 0:
            regex_parts.append(b".")
        else:
            regex_parts.append(re.escape(bytes([b])))
    rx = re.compile(b"".join(regex_parts), re.DOTALL)
    return [m.start() for m in rx.finditer(data) if (m.start() & 1) == 0]


def scan_hook_addresses(part1: bytes) -> dict[str, Optional[int]]:
    """Dynamically locate hooked MIMXRT1052 firmware functions via Thumb-2 signatures."""
    vt = struct.unpack_from("<176I", part1, 0)
    out: dict[str, Optional[int]] = {
        "systick_handler": vt[15] & ~1,
        "lcdif_handler": vt[16 + 42] & ~1,
    }

    # Exact unique prologues
    def first_or_none(hits: list[int]) -> Optional[int]:
        return hits[0] if hits else None

    out["flexspi_page_write"] = first_or_none(_find_masked(part1, "70 b5 84 b0 06 46 0d 46 14 46 29 46"))
    out["lpi2c_xfer"] = first_or_none(_find_masked(part1, "2d e9 f0 43 85 b0 07 46 0c 46 00 22"))
    out["flexspi_read"] = first_or_none(_find_masked(part1, "10 b5 0b 46 01 46 04 48 ?? f0 ?? ??"))

    dsp_rx_hits = _find_masked(part1, "10 b5 ff f7 ?? ?? 08 b1 00 20 10 bd")
    if dsp_rx_hits:
        out["dsp_rx"] = dsp_rx_hits[0]
        out["dsp_tx"] = dsp_rx_hits[0] - 4
    else:
        out["dsp_rx"] = None
        out["dsp_tx"] = None

    app_hits = _find_masked(
        part1,
        "10 b5 ?? f0 ?? ?? bd e8 10 40 ?? f0 ?? ?? 70 b5 ?? f0 ?? ?? ?? f7 ?? ?? ?? f7",
    )
    out["app_process"] = first_or_none(app_hits)
    out["app_init"] = (out["app_process"] + 0x0E) if out["app_process"] is not None else None

    # Distinguish flexspi_erase vs flexspi_read_id by their literal pool pointer:
    # flexspi_erase & flexspi_read_id both start with `10 b5 01 46 03 48 ?? f0 ?? ?? 08 b1`
    # and appear in firmware order: erase first, read_id second.
    erase_id_hits = _find_masked(part1, "10 b5 01 46 03 48 ?? f0 ?? ?? 08 b1")
    if len(erase_id_hits) >= 2:
        out["flexspi_erase"] = erase_id_hits[0]
        out["flexspi_read_id"] = erase_id_hits[1]
    elif len(erase_id_hits) == 1:
        out["flexspi_erase"] = erase_id_hits[0]
        out["flexspi_read_id"] = None
    else:
        out["flexspi_erase"] = None
        out["flexspi_read_id"] = None

    # Match ARMCC bulk memory accelerators & ui_post_event from verified MP-350 signatures
    mp350_p1_path = _DEFAULT_FW_ROOT / "mp350_v1.4.0" / "mcu_split" / "part1_itcm_00000000.bin"
    if mp350_p1_path.is_file():
        from .rt1052_emu import MODEL_CONFIGS
        ref_p1 = mp350_p1_path.read_bytes()
        c350 = MODEL_CONFIGS["mp350"]
        for name in (
            "aeabi_memcpy", "aeabi_memmove", "aeabi_memcpy4",
            "c_memset", "aeabi_memset", "aeabi_memclr", "aeabi_memclr4",
            "ui_post_event",
        ):
            ref_addr = getattr(c350, name, None)
            if not ref_addr or ref_addr + 12 > len(ref_p1):
                continue
            sig = ref_p1[ref_addr : ref_addr + 12]
            hits = [m.start() for m in re.finditer(re.escape(sig), part1) if (m.start() & 1) == 0]
            if not hits:
                sig8 = ref_p1[ref_addr : ref_addr + 8]
                hits = [m.start() for m in re.finditer(re.escape(sig8), part1) if (m.start() & 1) == 0]
            out[name] = hits[0] if hits else None

    return out


def resolve_model_addrs(fw_dir: Path, model_id: str):
    """Return verified `ModelAddrs` for `fw_dir`, falling back to Thumb signature scanning."""
    from .rt1052_emu import MODEL_CONFIGS, ModelAddrs

    part1_path = fw_dir / "mcu_split" / "part1_itcm_00000000.bin"
    if not part1_path.is_file():
        sec00 = fw_dir / "sec_00.bin"
        if not sec00.is_file():
            raise FileNotFoundError(f"Missing sec_00.bin in '{fw_dir}'")
        split_sec00(sec00, fw_dir / "mcu_split")

    part1 = part1_path.read_bytes()

    # 1) Fast exact verification against built-in MODEL_CONFIGS
    base_cfg = MODEL_CONFIGS.get(model_id)
    if base_cfg is not None:
        lpi2c_sig = bytes.fromhex("2de9f04385b007460c460022")
        page_sig = bytes.fromhex("70b584b006460d4614462946")
        if (
            base_cfg.lpi2c_xfer + len(lpi2c_sig) <= len(part1)
            and part1[base_cfg.lpi2c_xfer : base_cfg.lpi2c_xfer + len(lpi2c_sig)] == lpi2c_sig
            and base_cfg.flexspi_page_write + len(page_sig) <= len(part1)
            and part1[base_cfg.flexspi_page_write : base_cfg.flexspi_page_write + len(page_sig)] == page_sig
        ):
            return ModelAddrs(**{**asdict(base_cfg), "fw_subdir": str(fw_dir)})

    # 2) Cached scanned addresses (invalidate if legacy cache is missing aeabi_memcpy)
    addrs_cache = fw_dir / "addrs.json"
    if addrs_cache.is_file():
        try:
            data = json.loads(addrs_cache.read_text(encoding="utf-8"))
            if data.get("aeabi_memcpy") is not None:
                return ModelAddrs(**data)
        except Exception:
            pass

    # 3) Dynamic Thumb-2 signature resolution for new/custom firmware versions
    found = scan_hook_addresses(part1)
    required = ("app_process", "flexspi_read", "flexspi_erase", "flexspi_page_write", "flexspi_read_id", "dsp_tx", "dsp_rx", "lpi2c_xfer")
    missing = [k for k in required if found.get(k) is None]
    if missing:
        raise ValueError(
            f"Failed to auto-detect hook addresses ({', '.join(missing)}) for '{fw_dir.name}'. "
            "Check firmware version compatibility."
        )

    cfg = ModelAddrs(
        fw_subdir=str(fw_dir),
        app_process=int(found["app_process"]),
        app_init=int(found["app_init"]),
        systick_handler=int(found["systick_handler"]),
        lcdif_handler=int(found["lcdif_handler"]),
        flexspi_read=int(found["flexspi_read"]),
        flexspi_erase=int(found["flexspi_erase"]),
        flexspi_page_write=int(found["flexspi_page_write"]),
        flexspi_read_id=int(found["flexspi_read_id"]),
        dsp_tx=int(found["dsp_tx"]),
        dsp_rx=int(found["dsp_rx"]),
        lpi2c_xfer=int(found["lpi2c_xfer"]),
        aeabi_memcpy=int(found["aeabi_memcpy"]) if found.get("aeabi_memcpy") is not None else None,
        aeabi_memmove=int(found["aeabi_memmove"]) if found.get("aeabi_memmove") is not None else None,
        aeabi_memcpy4=int(found["aeabi_memcpy4"]) if found.get("aeabi_memcpy4") is not None else None,
        c_memset=int(found["c_memset"]) if found.get("c_memset") is not None else None,
        aeabi_memset=int(found["aeabi_memset"]) if found.get("aeabi_memset") is not None else None,
        aeabi_memclr=int(found["aeabi_memclr"]) if found.get("aeabi_memclr") is not None else None,
        aeabi_memclr4=int(found["aeabi_memclr4"]) if found.get("aeabi_memclr4") is not None else None,
        ui_post_event=int(found["ui_post_event"]) if found.get("ui_post_event") is not None else None,
    )
    try:
        addrs_cache.write_text(json.dumps(asdict(cfg), indent=2), encoding="utf-8")
    except OSError:
        pass
    return cfg


def prepare_firmware(
    path: str | Path,
    model_override: Optional[str] = None,
    fw_root: Path = _DEFAULT_FW_ROOT,
) -> tuple[Path, str, FirmwareInfo, object]:
    """Inspect, unpack (if needed), split `sec_00.bin`, and resolve MCU hook addresses."""
    info = inspect_firmware(path, fw_root=fw_root)
    effective_model = model_override.lower().strip() if model_override else info.model_id
    if effective_model not in ("mp350", "mp380"):
        effective_model = info.model_id

    if info.fw_dir is not None and (info.fw_dir / "sec_00.bin").is_file():
        fw_dir = info.fw_dir
        if not (fw_dir / "mcu_split" / "part1_itcm_00000000.bin").is_file():
            split_sec00(fw_dir / "sec_00.bin", fw_dir / "mcu_split")
        addrs = resolve_model_addrs(fw_dir, effective_model)
        return fw_dir, effective_model, info, addrs

    # Need to unpack a custom .bin or .zip into firmware/custom_<model>_<ver>_<sha8>/
    safe_model = re.sub(r"[^a-zA-Z0-9_-]", "", info.model_raw.lower()) or effective_model
    safe_ver = re.sub(r"[^a-zA-Z0-9._-]", "", info.version.lower()) or "custom"
    fw_dir = fw_root / f"custom_{safe_model}_{safe_ver}_{info.sha256_short}"
    fw_dir.mkdir(parents=True, exist_ok=True)

    src_path = info.source_path
    tmp_bin: Optional[Path] = None
    try:
        if src_path.suffix.lower() == ".zip":
            blob, _inner = _read_htfw_from_zip(src_path)
            tmp_bin = fw_dir / "_extracted_input.bin"
            tmp_bin.write_bytes(blob)
            unpack_src = tmp_bin
        else:
            unpack_src = src_path

        rc = unpack_firmware(str(unpack_src), str(fw_dir))
        if rc != 0:
            raise RuntimeError(f"HTFW firmware unpack failed (code {rc})")
    finally:
        if tmp_bin is not None and tmp_bin.exists():
            try:
                tmp_bin.unlink()
            except OSError:
                pass

    split_sec00(fw_dir / "sec_00.bin", fw_dir / "mcu_split")
    addrs = resolve_model_addrs(fw_dir, effective_model)
    info.fw_dir = fw_dir
    info.has_warm_snap = (fw_dir / "warm_boot.snap").is_file()
    return fw_dir, effective_model, info, addrs


def discover_firmwares(fw_root: Path = _DEFAULT_FW_ROOT) -> list[FirmwareInfo]:
    """Discover built-in, raw, and cached custom firmwares inside `firmware/`."""
    if not fw_root.is_dir():
        return []

    found: list[FirmwareInfo] = []
    seen_dirs: set[str] = set()
    seen_shas: set[str] = set()

    # 1) Prefer raw .bin files so user sees the real .bin paths (automatically linked to warm_boot.snap!)
    raw_dir = fw_root / "raw"
    if raw_dir.is_dir():
        for p in sorted(raw_dir.glob("*.bin")):
            try:
                info = inspect_firmware(p, fw_root=fw_root)
                found.append(info)
                seen_shas.add(info.sha256_short)
                if info.fw_dir is not None:
                    seen_dirs.add(str(info.fw_dir.resolve()))
            except Exception:
                continue

    # 2) Any unpacked directories not already represented by raw/*.bin
    for d in sorted(fw_root.iterdir()):
        if not d.is_dir() or d.name in ("raw", "extracted_irs"):
            continue
        if str(d.resolve()) in seen_dirs:
            continue
        if (d / "header.bin").is_file() and (d / "sec_00.bin").is_file():
            try:
                info = inspect_firmware(d, fw_root=fw_root)
                if info.sha256_short not in seen_shas:
                    found.append(info)
            except Exception:
                continue

    # Sort: MP-380 verified first, MP-350 verified next, then others
    def _sort_key(fi: FirmwareInfo):
        m_rank = 0 if fi.model_id == "mp380" else (1 if fi.model_id == "mp350" else 2)
        if "300" in fi.model_raw:
            m_rank = 2
        return (0 if fi.has_warm_snap else 1, m_rank, fi.source_path.name.lower())

    found.sort(key=_sort_key)
    return found
