"""ABI host verification test for the native 64-bit Windows VST3 plugin (AmperoII.vst3)."""

from __future__ import annotations

import ctypes
import sys
from pathlib import Path

import numpy as np

VST3_BIN = Path(__file__).resolve().parent / "build" / "Release" / "AmperoII.vst3" / "Contents" / "x86_64-win" / "AmperoII.vst3"


def _uid(l1: int, l2: int, l3: int, l4: int) -> bytes:
    return bytes([
        l1 & 0xFF, (l1 >> 8) & 0xFF, (l1 >> 16) & 0xFF, (l1 >> 24) & 0xFF,
        (l2 >> 16) & 0xFF, (l2 >> 24) & 0xFF, l2 & 0xFF, (l2 >> 8) & 0xFF,
        (l3 >> 24) & 0xFF, (l3 >> 16) & 0xFF, (l3 >> 8) & 0xFF, l3 & 0xFF,
        (l4 >> 24) & 0xFF, (l4 >> 16) & 0xFF, (l4 >> 8) & 0xFF, l4 & 0xFF,
    ])


IID_ICOMPONENT      = _uid(0xE831FF31, 0xF2D54301, 0x928EBBEE, 0x25697802)
IID_IAUDIOPROCESSOR = _uid(0x42043F99, 0xB7DA453C, 0xA569E79D, 0x9AAEC33D)
IID_IEDITCONTROLLER = _uid(0xDCD7BBE3, 0x7742448D, 0xA874AACC, 0x979C759E)


class PFactoryInfo(ctypes.Structure):
    _fields_ = [
        ("vendor", ctypes.c_char * 64),
        ("url", ctypes.c_char * 256),
        ("email", ctypes.c_char * 128),
        ("flags", ctypes.c_int32),
    ]


class PClassInfo(ctypes.Structure):
    _fields_ = [
        ("cid", ctypes.c_ubyte * 16),
        ("cardinality", ctypes.c_int32),
        ("category", ctypes.c_char * 32),
        ("name", ctypes.c_char * 64),
    ]


class ProcessSetup(ctypes.Structure):
    _fields_ = [
        ("processMode", ctypes.c_int32),
        ("symbolicSampleSize", ctypes.c_int32),
        ("maxSamplesPerBlock", ctypes.c_int32),
        ("sampleRate", ctypes.c_double),
    ]


class AudioBusBuffers(ctypes.Structure):
    _fields_ = [
        ("numChannels", ctypes.c_int32),
        ("silenceFlags", ctypes.c_uint64),
        ("channelBuffers32", ctypes.POINTER(ctypes.POINTER(ctypes.c_float))),
    ]


class ProcessData(ctypes.Structure):
    _fields_ = [
        ("processMode", ctypes.c_int32),
        ("symbolicSampleSize", ctypes.c_int32),
        ("numSamples", ctypes.c_int32),
        ("numInputs", ctypes.c_int32),
        ("numOutputs", ctypes.c_int32),
        ("inputs", ctypes.POINTER(AudioBusBuffers)),
        ("outputs", ctypes.POINTER(AudioBusBuffers)),
        ("inputParameterChanges", ctypes.c_void_p),
        ("outputParameterChanges", ctypes.c_void_p),
        ("inputEvents", ctypes.c_void_p),
        ("outputEvents", ctypes.c_void_p),
        ("processContext", ctypes.c_void_p),
    ]


def _vfn(obj_ptr: int, idx: int, restype, *argtypes):
    vtbl = ctypes.c_void_p.from_address(obj_ptr).value
    fn_addr = ctypes.c_void_p.from_address(vtbl + idx * ctypes.sizeof(ctypes.c_void_p)).value
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(fn_addr)


def main() -> int:
    assert VST3_BIN.is_file(), f"Missing VST3 binary: {VST3_BIN}"
    dll = ctypes.WinDLL(str(VST3_BIN))
    dll.InitDll.restype = ctypes.c_bool
    assert dll.InitDll(), "InitDll failed"

    dll.GetPluginFactory.restype = ctypes.c_void_p
    fac = dll.GetPluginFactory()
    assert fac, "GetPluginFactory returned NULL"

    info = PFactoryInfo()
    assert _vfn(fac, 3, ctypes.c_int32, ctypes.POINTER(PFactoryInfo))(fac, ctypes.byref(info)) == 0
    count = _vfn(fac, 4, ctypes.c_int32)(fac)
    assert count >= 1, f"Expected >= 1 class, got {count}"

    ci = PClassInfo()
    assert _vfn(fac, 5, ctypes.c_int32, ctypes.c_int32, ctypes.POINTER(PClassInfo))(fac, 0, ctypes.byref(ci)) == 0
    print(f"[VST3] Vendor={info.vendor.decode()}  Class={ci.name.decode()}  Category={ci.category.decode()}")

    cid_bytes = bytes(ci.cid)
    comp = ctypes.c_void_p()
    res = _vfn(fac, 6, ctypes.c_int32, ctypes.c_char_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p))(
        fac, cid_bytes, IID_ICOMPONENT, ctypes.byref(comp)
    )
    assert res == 0 and comp.value, f"createInstance(IComponent) failed: {res}"

    # Initialize
    assert _vfn(comp.value, 3, ctypes.c_int32, ctypes.c_void_p)(comp.value, None) == 0

    # Query IAudioProcessor
    proc = ctypes.c_void_p()
    assert _vfn(comp.value, 0, ctypes.c_int32, ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p))(
        comp.value, IID_IAUDIOPROCESSOR, ctypes.byref(proc)
    ) == 0

    # Query IEditController
    ctrl = ctypes.c_void_p()
    assert _vfn(comp.value, 0, ctypes.c_int32, ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p))(
        comp.value, IID_IEDITCONTROLLER, ctypes.byref(ctrl)
    ) == 0

    nparams = _vfn(ctrl.value, 8, ctypes.c_int32)(ctrl.value)
    assert nparams == 24, f"Expected 24 params, got {nparams}"

    # Setup processing @ 48 kHz
    latency = _vfn(proc.value, 6, ctypes.c_uint32)(proc.value)
    assert latency == 0, f"Expected 0 latency samples, got {latency}"

    setup = ProcessSetup(processMode=0, symbolicSampleSize=0, maxSamplesPerBlock=512, sampleRate=48000.0)
    assert _vfn(proc.value, 7, ctypes.c_int32, ctypes.POINTER(ProcessSetup))(proc.value, ctypes.byref(setup)) == 0
    assert _vfn(comp.value, 11, ctypes.c_int32, ctypes.c_uint8)(comp.value, 1) == 0  # setActive(1)
    assert _vfn(proc.value, 8, ctypes.c_int32, ctypes.c_uint8)(proc.value, 1) == 0   # setProcessing(1)

    # Process 512 samples of 220 Hz sine wave
    n = 512
    t = np.arange(n, dtype=np.float32) / 48000.0
    in_l = (np.sin(2.0 * np.pi * 220.0 * t) * 0.25).astype(np.float32)
    in_r = in_l.copy()
    out_l = np.zeros(n, dtype=np.float32)
    out_r = np.zeros(n, dtype=np.float32)

    in_ptrs = (ctypes.POINTER(ctypes.c_float) * 2)(in_l.ctypes.data_as(ctypes.POINTER(ctypes.c_float)), in_r.ctypes.data_as(ctypes.POINTER(ctypes.c_float)))
    out_ptrs = (ctypes.POINTER(ctypes.c_float) * 2)(out_l.ctypes.data_as(ctypes.POINTER(ctypes.c_float)), out_r.ctypes.data_as(ctypes.POINTER(ctypes.c_float)))

    bus_in = AudioBusBuffers(numChannels=2, silenceFlags=0, channelBuffers32=in_ptrs)
    bus_out = AudioBusBuffers(numChannels=2, silenceFlags=0, channelBuffers32=out_ptrs)
    pd = ProcessData(
        processMode=0, symbolicSampleSize=0, numSamples=n,
        numInputs=1, numOutputs=1,
        inputs=ctypes.pointer(bus_in), outputs=ctypes.pointer(bus_out),
    )
    assert _vfn(proc.value, 9, ctypes.c_int32, ctypes.POINTER(ProcessData))(proc.value, ctypes.byref(pd)) == 0
    in_rms = float(np.sqrt(np.mean(in_l ** 2)))
    out_rms = float(np.sqrt(np.mean(out_l ** 2)))
    out_pk = float(np.max(np.abs(out_l)))
    print(f"[VST3] Params={nparams}  Latency={latency} samples  in_rms={in_rms:.4f} -> out_rms={out_rms:.4f} (pk={out_pk:.4f})")
    assert out_rms > 0.05, f"VST3 output too quiet: {out_rms}"
    assert np.all(np.isfinite(out_l)) and out_pk <= 1.0, f"VST3 output clipped/NaN: {out_pk}"

    # Release interfaces
    _vfn(ctrl.value, 2, ctypes.c_uint32)(ctrl.value)
    _vfn(proc.value, 2, ctypes.c_uint32)(proc.value)
    _vfn(comp.value, 4, ctypes.c_int32)(comp.value)  # terminate
    _vfn(comp.value, 2, ctypes.c_uint32)(comp.value)
    print("[VST3] ALL VST3 ABI TESTS PASSED!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
