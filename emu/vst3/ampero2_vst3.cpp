/* Ampero II / II Stage — Native 64-bit Windows VST3 Plugin
 *
 * Wraps the exact zero-latency C++ DSP engine (ampero2_dsp):
 *   - Zero-latency hybrid IR convolver (3,728 SHARC+ IRs + 30 Celestion/acoustic WAVs)
 *   - 26 dubshift-sdk amps, drives, fuzz, mods, delays
 *   - NAM neural amp capture engine
 *   - Dynamics, 10-band GEQ, 4-band PEQ, FDN Stereo Reverb, Pitch Shifter
 *   - Built-in dark Win32 GDI double-buffered GUI (780 x 460)
 */

#include "vst3_minimal.h"
#include "dsp_api.h"

#include <windows.h>
#include <commdlg.h>

#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <mutex>
#include <string>
#include <vector>

using namespace Steinberg;
using namespace Steinberg::Vst;

/* Unique Class ID for Ampero II Stage VST3 */
static const TUID kAmperoIICID = AMPERO_VST3_UID(0x414D5032, 0x38305633, 0xA2B1C3D4, 0xE5F60718);

static HMODULE g_hModule = nullptr;

/* ============================================================================
 * Automated VST3 Parameter Definitions (24 total)
 * ============================================================================ */
enum ParamIds : ParamID {
    kParamInputGain   = 0,
    kParamMasterVol   = 1,
    kParamAmpModel    = 2,   /* 0=Highway Clean, 1=Chime 30, 2=Teatime 800, 3=Rift 51 */
    kParamAmpGain     = 3,
    kParamAmpBass     = 4,
    kParamAmpMid      = 5,
    kParamAmpTreble   = 6,
    kParamAmpPresence = 7,
    kParamAmpMaster   = 8,
    kParamDriveType   = 9,   /* 0=Mid Drive, 1=OpAmp, 2=Sustain Fuzz, 3=Sludge, 4=Titan */
    kParamDriveGain   = 10,
    kParamCabSelect   = 11,  /* 0..15 SHARC+ cabs */
    kParamCabLowCut   = 12,
    kParamCabHighCut  = 13,
    kParamGateThresh  = 14,
    kParamDelayMix    = 15,
    kParamDelayTime   = 16,
    kParamReverbMix   = 17,
    kParamReverbDecay = 18,
    kParamModMix      = 19,
    kParamSlotBypass0 = 20,  /* Gate */
    kParamSlotBypass1 = 21,  /* Drive */
    kParamSlotBypass2 = 22,  /* Mod */
    kParamSlotBypass3 = 23,  /* Delay+Reverb */
    kNumParams        = 24
};

struct ParamSpec {
    ParamID     id;
    const char* title;
    const char* shortTitle;
    const char* units;
    int32       stepCount;
    double      defVal;
};

static const ParamSpec kParamSpecs[kNumParams] = {
    { kParamInputGain,   "Input Gain",     "In",     "%",  0, 0.50 },
    { kParamMasterVol,   "Master Volume",  "Master", "%",  0, 0.72 },
    { kParamAmpModel,    "Amp Model",      "Amp",    "",   3, 0.67 },
    { kParamAmpGain,     "Amp Gain",       "Gain",   "%",  0, 0.58 },
    { kParamAmpBass,     "Amp Bass",       "Bass",   "%",  0, 0.52 },
    { kParamAmpMid,      "Amp Mid",        "Mid",    "%",  0, 0.58 },
    { kParamAmpTreble,   "Amp Treble",     "Treb",   "%",  0, 0.60 },
    { kParamAmpPresence, "Amp Presence",   "Pres",   "%",  0, 0.48 },
    { kParamAmpMaster,   "Amp Master",     "Power",  "%",  0, 0.62 },
    { kParamDriveType,   "Drive Model",    "DrvM",   "",   4, 0.00 },
    { kParamDriveGain,   "Drive Gain",     "Drive",  "%",  0, 0.42 },
    { kParamCabSelect,   "Cab IR Index",   "Cab",    "",  15, 0.20 },
    { kParamCabLowCut,   "Cab Low Cut",    "LoCut",  "Hz", 0, 0.15 },
    { kParamCabHighCut,  "Cab High Cut",   "HiCut",  "Hz", 0, 0.85 },
    { kParamGateThresh,  "Gate Threshold", "Gate",   "%",  0, 0.28 },
    { kParamDelayMix,    "Delay Mix",      "DlyMix", "%",  0, 0.22 },
    { kParamDelayTime,   "Delay Time",     "DlyTm",  "%",  0, 0.42 },
    { kParamReverbMix,   "Reverb Mix",     "RvbMix", "%",  0, 0.24 },
    { kParamReverbDecay, "Reverb Decay",   "Decay",  "%",  0, 0.50 },
    { kParamModMix,      "Mod Mix",        "Mod",    "%",  0, 0.35 },
    { kParamSlotBypass0, "Gate Bypass",    "BypGt",  "",   1, 0.00 },
    { kParamSlotBypass1, "Drive Bypass",   "BypDrv", "",   1, 0.00 },
    { kParamSlotBypass2, "Mod Bypass",     "BypMod", "",   1, 1.00 },
    { kParamSlotBypass3, "Ambience Bypass","BypAmb", "",   1, 0.00 },
};

static const char* kAmpNames[4] = { "Highway Clean", "Chime 30", "Teatime 800", "Rift 51" };
static const char* kDriveNames[5] = { "Mid Drive", "OpAmp Dist", "Sustain Fuzz", "Sludge Fuzz", "Titan Fuzz" };
static const uint32_t kAmpEffIds[4] = { 0x07000005u, 0x07000020u, 0x07000042u, 0x07000060u };

/* Built-in factory rigs for instant auditioning */
struct FactoryRig {
    const char* name;
    double params[kNumParams];
};

static const FactoryRig kFactoryRigs[6] = {
    { "Ampero To Stage",  { 0.50,0.72, 0.67,0.58,0.52,0.58,0.60,0.48,0.62, 0.00,0.42, 0.20,0.15,0.85, 0.28, 0.22,0.42, 0.24,0.50, 0.35, 0,0,1,0 } },
    { "Clean Studio",     { 0.55,0.80, 0.00,0.42,0.55,0.48,0.62,0.52,0.70, 0.00,0.20, 0.07,0.10,0.90, 0.18, 0.18,0.38, 0.34,0.58, 0.45, 0,1,0,0 } },
    { "Brit Chime AC",    { 0.52,0.76, 0.33,0.54,0.46,0.62,0.68,0.58,0.65, 0.00,0.35, 0.13,0.12,0.88, 0.22, 0.25,0.45, 0.28,0.52, 0.30, 0,1,1,0 } },
    { "Modern High Gain", { 0.52,0.68, 1.00,0.78,0.54,0.44,0.66,0.60,0.58, 0.00,0.58, 0.40,0.22,0.78, 0.42, 0.16,0.35, 0.18,0.40, 0.20, 0,0,1,0 } },
    { "Lead Solo Hall",   { 0.55,0.74, 0.67,0.72,0.50,0.68,0.64,0.56,0.68, 0.25,0.62, 0.27,0.16,0.82, 0.32, 0.34,0.52, 0.36,0.72, 0.30, 0,0,1,0 } },
    { "Fuzz Ambient",     { 0.50,0.70, 0.33,0.48,0.58,0.52,0.56,0.44,0.62, 0.50,0.72, 0.53,0.10,0.75, 0.20, 0.38,0.60, 0.46,0.80, 0.55, 1,0,0,0 } },
};

static std::string find_assets_dir() {
    char dll_path[MAX_PATH] = {};
    if (g_hModule) {
        GetModuleFileNameA(g_hModule, dll_path, MAX_PATH);
    }
    std::string p(dll_path);
    size_t slash = p.find_last_of("\\/");
    std::string dir = (slash != std::string::npos) ? p.substr(0, slash) : ".";
    const std::string candidates[] = {
        dir + "\\..\\Resources\\assets",
        dir + "\\..\\..\\..\\..\\dsp_engine\\assets",
        dir + "\\..\\..\\..\\dsp_engine\\assets",
        "C:\\Users\\warde\\.gemini\\antigravity\\scratch\\ampero2-emu\\emu\\dsp_engine\\assets",
    };
    for (const auto& c : candidates) {
        DWORD attr = GetFileAttributesA(c.c_str());
        if (attr != INVALID_FILE_ATTRIBUTES && (attr & FILE_ATTRIBUTE_DIRECTORY)) {
            return c;
        }
    }
    return "";
}

static std::string open_file_dialog(HWND owner, const char* title, const char* filter) {
    char buf[MAX_PATH] = {};
    OPENFILENAMEA ofn = {};
    ofn.lStructSize = sizeof(ofn);
    ofn.hwndOwner = owner;
    ofn.lpstrFilter = filter;
    ofn.lpstrFile = buf;
    ofn.nMaxFile = MAX_PATH;
    ofn.lpstrTitle = title;
    ofn.Flags = OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST | OFN_NOCHANGEDIR;
    if (GetOpenFileNameA(&ofn)) return std::string(buf);
    return "";
}

/* ============================================================================
 * Forward Declaration
 * ============================================================================ */
class AmperoIIPlugView;

/* ============================================================================
 * Main Single-Component VST3 Plugin (IComponent + IAudioProcessor + IEditController)
 * ============================================================================ */
class AmperoIIPlugin : public IComponent, public IAudioProcessor, public IEditController {
public:
    AmperoIIPlugin() {
        for (int i = 0; i < kNumParams; i++) {
            params_[i] = kParamSpecs[i].defVal;
        }
        std::string assets = find_assets_dir();
        dsp_ = ampero_dsp_create(48000.0f, assets.empty() ? nullptr : assets.c_str());
        setup_chain_defaults();
        apply_all_params();
    }

    ~AmperoIIPlugin() {
        if (dsp_) {
            ampero_dsp_destroy(dsp_);
            dsp_ = nullptr;
        }
    }

    /* FUnknown */
    tresult SMTG_STDMETHODCALLTYPE queryInterface(const TUID _iid, void** obj) override {
        if (!obj) return kInvalidArgument;
        *obj = nullptr;
        if (uid_equal(_iid, kIID_FUnknown) || uid_equal(_iid, kIID_IPluginBase) || uid_equal(_iid, kIID_IComponent)) {
            *obj = static_cast<IComponent*>(this);
        } else if (uid_equal(_iid, kIID_IAudioProcessor)) {
            *obj = static_cast<IAudioProcessor*>(this);
        } else if (uid_equal(_iid, kIID_IEditController)) {
            *obj = static_cast<IEditController*>(this);
        } else {
            return kNoInterface;
        }
        addRef();
        return kResultOk;
    }

    uint32 SMTG_STDMETHODCALLTYPE addRef() override {
        return ++refCount_;
    }

    uint32 SMTG_STDMETHODCALLTYPE release() override {
        uint32 r = --refCount_;
        if (r == 0) delete this;
        return r;
    }

    /* IPluginBase */
    tresult SMTG_STDMETHODCALLTYPE initialize(FUnknown*) override {
        return kResultOk;
    }

    tresult SMTG_STDMETHODCALLTYPE terminate() override {
        return kResultOk;
    }

    /* IComponent */
    tresult SMTG_STDMETHODCALLTYPE getControllerClassId(TUID classId) override {
        copy_uid(classId, kAmperoIICID);
        return kResultOk;
    }

    tresult SMTG_STDMETHODCALLTYPE setIoMode(IoMode) override { return kResultOk; }

    int32 SMTG_STDMETHODCALLTYPE getBusCount(MediaType type, BusDirection dir) override {
        if (type == kAudio && (dir == kInput || dir == kOutput)) return 1;
        return 0;
    }

    tresult SMTG_STDMETHODCALLTYPE getBusInfo(MediaType type, BusDirection dir, int32 index, BusInfo& bus) override {
        if (type != kAudio || index != 0) return kInvalidArgument;
        std::memset(&bus, 0, sizeof(bus));
        bus.mediaType = kAudio;
        bus.direction = dir;
        bus.channelCount = 2;
        copy_str16(bus.name, 128, dir == kInput ? "Stereo In" : "Stereo Out");
        bus.busType = kMain;
        bus.flags = BusInfo::kDefaultActive;
        return kResultOk;
    }

    tresult SMTG_STDMETHODCALLTYPE getRoutingInfo(RoutingInfo&, RoutingInfo&) override {
        return kNotImplemented;
    }

    tresult SMTG_STDMETHODCALLTYPE activateBus(MediaType, BusDirection, int32, TBool) override {
        return kResultOk;
    }

    tresult SMTG_STDMETHODCALLTYPE setActive(TBool state) override {
        if (state && dsp_) ampero_dsp_reset(dsp_);
        return kResultOk;
    }

    tresult SMTG_STDMETHODCALLTYPE setState(IBStream* state) override {
        if (!state) return kInvalidArgument;
        uint32 magic = 0;
        int32 rd = 0;
        if (state->read(&magic, 4, &rd) != kResultOk || rd != 4 || magic != 0x32504D41u) {
            return kResultFalse;
        }
        int32 rig = 0;
        state->read(&rig, 4, &rd);
        double tmp[kNumParams] = {};
        if (state->read(tmp, sizeof(tmp), &rd) == kResultOk && rd == sizeof(tmp)) {
            std::lock_guard<std::mutex> lk(paramMutex_);
            curRig_ = std::max(0, std::min(5, rig));
            for (int i = 0; i < kNumParams; i++) {
                params_[i] = std::max(0.0, std::min(1.0, tmp[i]));
            }
            apply_all_params();
            return kResultOk;
        }
        return kResultFalse;
    }

    tresult SMTG_STDMETHODCALLTYPE getState(IBStream* state) override {
        if (!state) return kInvalidArgument;
        uint32 magic = 0x32504D41u; /* 'AMP2' */
        int32 wr = 0;
        int32 rig = curRig_;
        double tmp[kNumParams] = {};
        {
            std::lock_guard<std::mutex> lk(paramMutex_);
            std::memcpy(tmp, params_, sizeof(tmp));
        }
        state->write(&magic, 4, &wr);
        state->write(&rig, 4, &wr);
        state->write(tmp, sizeof(tmp), &wr);
        return kResultOk;
    }

    /* IAudioProcessor */
    tresult SMTG_STDMETHODCALLTYPE setBusArrangements(SpeakerArrangement* inputs, int32 numIns,
                                                      SpeakerArrangement* outputs, int32 numOuts) override {
        if (numIns == 1 && numOuts == 1 &&
            (inputs[0] == kSpeakerStereo || inputs[0] == kSpeakerMono) &&
            outputs[0] == kSpeakerStereo) {
            return kResultOk;
        }
        return kResultFalse;
    }

    tresult SMTG_STDMETHODCALLTYPE getBusArrangement(BusDirection, int32 index, SpeakerArrangement& arr) override {
        if (index != 0) return kInvalidArgument;
        arr = kSpeakerStereo;
        return kResultOk;
    }

    tresult SMTG_STDMETHODCALLTYPE canProcessSampleSize(int32 symbolicSampleSize) override {
        return (symbolicSampleSize == kSample32) ? kResultTrue : kResultFalse;
    }

    uint32 SMTG_STDMETHODCALLTYPE getLatencySamples() override {
        return 0; /* True zero-latency hybrid IR convolution! */
    }

    tresult SMTG_STDMETHODCALLTYPE setupProcessing(ProcessSetup& setup) override {
        sampleRate_ = (setup.sampleRate > 8000.0) ? setup.sampleRate : 48000.0;
        if (dsp_) {
            ampero_dsp_set_sample_rate(dsp_, static_cast<float>(sampleRate_));
            ampero_dsp_reset(dsp_);
        }
        int maxBlk = std::max(64, std::min(setup.maxSamplesPerBlock, 16384));
        inBuf_.assign(static_cast<size_t>(maxBlk) * 2, 0.0f);
        outBuf_.assign(static_cast<size_t>(maxBlk) * 2, 0.0f);
        return kResultOk;
    }

    tresult SMTG_STDMETHODCALLTYPE setProcessing(TBool state) override {
        if (state && dsp_) ampero_dsp_reset(dsp_);
        return kResultOk;
    }

    tresult SMTG_STDMETHODCALLTYPE process(ProcessData& data) override {
        if (data.inputParameterChanges) {
            int32 cnt = data.inputParameterChanges->getParameterCount();
            bool dirty = false;
            for (int32 i = 0; i < cnt; i++) {
                IParamValueQueue* q = data.inputParameterChanges->getParameterData(i);
                if (!q) continue;
                int32 pc = q->getPointCount();
                if (pc <= 0) continue;
                int32 off = 0;
                ParamValue val = 0.0;
                if (q->getPoint(pc - 1, off, val) == kResultOk) {
                    ParamID pid = q->getParameterId();
                    if (pid < kNumParams) {
                        params_[pid] = std::max(0.0, std::min(1.0, val));
                        dirty = true;
                    }
                }
            }
            if (dirty) apply_all_params();
        }

        if (data.numSamples <= 0 || !data.inputs || !data.outputs || !dsp_) return kResultOk;
        const int32 n = data.numSamples;
        if (static_cast<int32>(inBuf_.size()) < n * 2) {
            inBuf_.resize(static_cast<size_t>(n) * 2);
            outBuf_.resize(static_cast<size_t>(n) * 2);
        }

        const int32 inCh  = data.inputs[0].numChannels;
        const int32 outCh = data.outputs[0].numChannels;
        if (outCh <= 0 || !data.outputs[0].channelBuffers32) return kResultOk;

        const float* inL = (inCh > 0 && data.inputs[0].channelBuffers32) ? data.inputs[0].channelBuffers32[0] : nullptr;
        const float* inR = (inCh > 1 && data.inputs[0].channelBuffers32) ? data.inputs[0].channelBuffers32[1] : inL;
        const float ig = static_cast<float>(params_[kParamInputGain] * 2.0); /* 0.50 = unity */

        for (int32 i = 0; i < n; i++) {
            inBuf_[i * 2]     = inL ? inL[i] * ig : 0.0f;
            inBuf_[i * 2 + 1] = inR ? inR[i] * ig : 0.0f;
        }

        ampero_dsp_process(dsp_, inBuf_.data(), outBuf_.data(), n);

        float* outL = data.outputs[0].channelBuffers32[0];
        float* outR = (outCh > 1) ? data.outputs[0].channelBuffers32[1] : nullptr;
        for (int32 i = 0; i < n; i++) {
            if (outL) outL[i] = outBuf_[i * 2];
            if (outR) outR[i] = outBuf_[i * 2 + 1];
        }
        return kResultOk;
    }

    uint32 SMTG_STDMETHODCALLTYPE getTailSamples() override {
        return static_cast<uint32>(sampleRate_ * 0.5);
    }

    /* IEditController */
    tresult SMTG_STDMETHODCALLTYPE setComponentState(IBStream* state) override { return setState(state); }

    int32 SMTG_STDMETHODCALLTYPE getParameterCount() override { return kNumParams; }

    tresult SMTG_STDMETHODCALLTYPE getParameterInfo(int32 paramIndex, ParameterInfo& info) override {
        if (paramIndex < 0 || paramIndex >= kNumParams) return kInvalidArgument;
        const ParamSpec& ps = kParamSpecs[paramIndex];
        std::memset(&info, 0, sizeof(info));
        info.id = ps.id;
        copy_str16(info.title, 128, ps.title);
        copy_str16(info.shortTitle, 128, ps.shortTitle);
        copy_str16(info.units, 128, ps.units);
        info.stepCount = ps.stepCount;
        info.defaultNormalizedValue = ps.defVal;
        info.unitId = 0;
        info.flags = ParameterInfo::kCanAutomate;
        return kResultOk;
    }

    tresult SMTG_STDMETHODCALLTYPE getParamStringByValue(ParamID id, ParamValue v, String128 str) override {
        char buf[64] = {};
        if (id == kParamAmpModel) {
            int idx = std::max(0, std::min(3, static_cast<int>(std::round(v * 3.0))));
            std::snprintf(buf, sizeof(buf), "%s", kAmpNames[idx]);
        } else if (id == kParamDriveType) {
            int idx = std::max(0, std::min(4, static_cast<int>(std::round(v * 4.0))));
            std::snprintf(buf, sizeof(buf), "%s", kDriveNames[idx]);
        } else if (id == kParamCabSelect) {
            int idx = std::max(0, std::min(15, static_cast<int>(std::round(v * 15.0))));
            std::snprintf(buf, sizeof(buf), "SHARC #%d", idx * 19);
        } else if (id == kParamCabLowCut) {
            std::snprintf(buf, sizeof(buf), "%.0f Hz", 20.0 + v * 280.0);
        } else if (id == kParamCabHighCut) {
            std::snprintf(buf, sizeof(buf), "%.0f Hz", 2500.0 + v * 15500.0);
        } else if (id >= kParamSlotBypass0) {
            std::snprintf(buf, sizeof(buf), "%s", v >= 0.5 ? "BYP" : "ON");
        } else {
            std::snprintf(buf, sizeof(buf), "%.0f%%", v * 100.0);
        }
        copy_str16(str, 128, buf);
        return kResultOk;
    }

    tresult SMTG_STDMETHODCALLTYPE getParamValueByString(ParamID, char16*, ParamValue&) override {
        return kNotImplemented;
    }

    ParamValue SMTG_STDMETHODCALLTYPE normalizedParamToPlain(ParamID, ParamValue v) override { return v; }
    ParamValue SMTG_STDMETHODCALLTYPE plainParamToNormalized(ParamID, ParamValue v) override { return v; }

    ParamValue SMTG_STDMETHODCALLTYPE getParamNormalized(ParamID id) override {
        if (id >= kNumParams) return 0.0;
        std::lock_guard<std::mutex> lk(paramMutex_);
        return params_[id];
    }

    tresult SMTG_STDMETHODCALLTYPE setParamNormalized(ParamID id, ParamValue value) override {
        if (id >= kNumParams) return kInvalidArgument;
        {
            std::lock_guard<std::mutex> lk(paramMutex_);
            params_[id] = std::max(0.0, std::min(1.0, value));
            apply_all_params();
        }
        return kResultOk;
    }

    tresult SMTG_STDMETHODCALLTYPE setComponentHandler(IComponentHandler* handler) override {
        handler_ = handler;
        return kResultOk;
    }

    IPlugView* SMTG_STDMETHODCALLTYPE createView(FIDString name) override;

    /* Helper API used by our embedded Win32 GUI */
    void gui_set_param(ParamID id, double norm) {
        norm = std::max(0.0, std::min(1.0, norm));
        if (handler_) {
            handler_->beginEdit(id);
            handler_->performEdit(id, norm);
            handler_->endEdit(id);
        }
        setParamNormalized(id, norm);
    }

    void gui_load_rig(int idx) {
        idx = ((idx % 6) + 6) % 6;
        curRig_ = idx;
        for (int i = 0; i < kNumParams; i++) {
            gui_set_param(static_cast<ParamID>(i), kFactoryRigs[idx].params[i]);
        }
    }

    int gui_cur_rig() const { return curRig_; }

    void gui_load_ir_wav(HWND hwnd) {
        std::string p = open_file_dialog(hwnd, "Load Cabinet IR (.wav)", "WAV Files (*.wav)\0*.wav\0All Files (*.*)\0*.*\0");
        if (!p.empty() && dsp_) {
            char err[256] = {};
            if (ampero_dsp_load_ir_wav(dsp_, p.c_str(), 4, err, sizeof(err))) {
                size_t sl = p.find_last_of("\\/");
                loadedIrName_ = (sl != std::string::npos) ? p.substr(sl + 1) : p;
                useCustomIr_ = true;
            }
        }
    }

    void gui_load_nam(HWND hwnd) {
        std::string p = open_file_dialog(hwnd, "Load NAM Capture (.nam)", "NAM Files (*.nam;*.json)\0*.nam;*.json\0All Files (*.*)\0*.*\0");
        if (!p.empty() && dsp_) {
            char err[256] = {};
            if (ampero_dsp_load_nam(dsp_, p.c_str(), 3, err, sizeof(err))) {
                size_t sl = p.find_last_of("\\/");
                loadedNamName_ = (sl != std::string::npos) ? p.substr(sl + 1) : p;
                useCustomNam_ = true;
            }
        }
    }

    void gui_get_meters(float& inPk, float& outPk) {
        inPk = outPk = 0.0f;
        if (!dsp_) return;
        float il, ir, ip1, ip2, ol, or_, op1, op2;
        ampero_dsp_get_meters(dsp_, &il, &ir, &ip1, &ip2, &ol, &or_, &op1, &op2);
        inPk = std::max(ip1, ip2);
        outPk = std::max(op1, op2);
    }

    std::string gui_status_text() const {
        if (useCustomNam_) return "NAM: " + loadedNamName_;
        if (useCustomIr_)  return "IR: " + loadedIrName_;
        return std::string("Rig: ") + kFactoryRigs[curRig_].name;
    }

private:
    void setup_chain_defaults() {
        if (!dsp_) return;
        int order[12] = { 0,1,2,3,4,5,6,7,8,9,10,11 };
        ampero_dsp_set_slot_order(dsp_, order, 12);
        ampero_dsp_set_routing(dsp_, AMPERO_ROUTE_SERIES, 6, 1, 1, 0, 0, 1, 1);
        ampero_dsp_set_slot_effect(dsp_, 0, 0x0000001Du); /* Noise Gate */
        ampero_dsp_set_slot_effect(dsp_, 1, 0x03000000u); /* Drive */
        ampero_dsp_set_slot_effect(dsp_, 2, 0x04000000u); /* Chorus/Mod */
        ampero_dsp_set_slot_effect(dsp_, 3, kAmpEffIds[2]); /* Teatime 800 */
        ampero_dsp_set_slot_effect(dsp_, 4, 0x09000003u); /* SHARC+ Cab */
        ampero_dsp_set_slot_effect(dsp_, 5, 0x0B000023u); /* TapeEcho */
        ampero_dsp_set_slot_effect(dsp_, 6, 0x0C000001u); /* Hall Reverb */
        for (int s = 7; s < 12; s++) {
            ampero_dsp_set_slot_effect(dsp_, s, 0xFFFFFFFFu);
            ampero_dsp_set_slot_bypass(dsp_, s, 1);
        }
    }

    void apply_all_params() {
        if (!dsp_) return;
        int ampIdx = std::max(0, std::min(3, static_cast<int>(std::round(params_[kParamAmpModel] * 3.0))));
        if (!useCustomNam_ && ampIdx != lastAmpIdx_) {
            ampero_dsp_set_slot_effect(dsp_, 3, kAmpEffIds[ampIdx]);
            lastAmpIdx_ = ampIdx;
        }
        int drvIdx = std::max(0, std::min(4, static_cast<int>(std::round(params_[kParamDriveType] * 4.0))));
        if (drvIdx != lastDrvIdx_) {
            ampero_dsp_set_slot_effect(dsp_, 1, 0x03000000u + static_cast<uint32_t>(drvIdx));
            lastDrvIdx_ = drvIdx;
        }
        int cabIdx = std::max(0, std::min(15, static_cast<int>(std::round(params_[kParamCabSelect] * 15.0))));
        if (!useCustomIr_ && cabIdx != lastCabIdx_) {
            ampero_dsp_load_sharc_cab_ir(dsp_, cabIdx * 19, 4);
            lastCabIdx_ = cabIdx;
        }

        /* Gate */
        ampero_dsp_set_slot_bypass(dsp_, 0, params_[kParamSlotBypass0] >= 0.5 ? 1 : 0);
        ampero_dsp_set_slot_param(dsp_, 0, 0, static_cast<float>(params_[kParamGateThresh] * 100.0));

        /* Drive */
        ampero_dsp_set_slot_bypass(dsp_, 1, params_[kParamSlotBypass1] >= 0.5 ? 1 : 0);
        ampero_dsp_set_slot_param(dsp_, 1, 0, static_cast<float>(params_[kParamDriveGain] * 100.0));

        /* Mod */
        ampero_dsp_set_slot_bypass(dsp_, 2, params_[kParamSlotBypass2] >= 0.5 ? 1 : 0);
        ampero_dsp_set_slot_param(dsp_, 2, 2, static_cast<float>(params_[kParamModMix] * 100.0));

        /* Amp */
        ampero_dsp_set_slot_bypass(dsp_, 3, 0);
        if (!useCustomNam_) {
            float ampP[8] = {
                static_cast<float>(params_[kParamAmpGain] * 100.0),
                static_cast<float>(params_[kParamAmpBass] * 100.0),
                static_cast<float>(params_[kParamAmpMid] * 100.0),
                static_cast<float>(params_[kParamAmpTreble] * 100.0),
                static_cast<float>(params_[kParamAmpPresence] * 100.0),
                50.0f,
                static_cast<float>(params_[kParamAmpMaster] * 100.0),
                50.0f,
            };
            ampero_dsp_set_slot_params(dsp_, 3, ampP, 8);
        }

        /* Cab */
        ampero_dsp_set_slot_bypass(dsp_, 4, 0);
        ampero_dsp_set_slot_param(dsp_, 4, 2, 50.0f);
        ampero_dsp_set_slot_param(dsp_, 4, 3, static_cast<float>(20.0 + params_[kParamCabLowCut] * 280.0));
        ampero_dsp_set_slot_param(dsp_, 4, 4, static_cast<float>(2500.0 + params_[kParamCabHighCut] * 15500.0));

        /* Delay + Reverb */
        int ambByp = params_[kParamSlotBypass3] >= 0.5 ? 1 : 0;
        ampero_dsp_set_slot_bypass(dsp_, 5, ambByp);
        ampero_dsp_set_slot_param(dsp_, 5, 0, static_cast<float>(params_[kParamDelayTime] * 100.0));
        ampero_dsp_set_slot_param(dsp_, 5, 4, static_cast<float>(params_[kParamDelayMix] * 55.0));

        ampero_dsp_set_slot_bypass(dsp_, 6, ambByp);
        ampero_dsp_set_slot_param(dsp_, 6, 0, static_cast<float>(params_[kParamReverbMix] * 100.0));
        ampero_dsp_set_slot_param(dsp_, 6, 1, static_cast<float>(params_[kParamReverbDecay] * 100.0));

        ampero_dsp_set_master_volume(dsp_, static_cast<float>(params_[kParamMasterVol] * 1.4));
    }

    std::atomic<uint32> refCount_{1};
    std::mutex paramMutex_;
    ampero_dsp_t* dsp_ = nullptr;
    IComponentHandler* handler_ = nullptr;
    double sampleRate_ = 48000.0;
    double params_[kNumParams] = {};
    int curRig_ = 0;
    int lastAmpIdx_ = 2;
    int lastDrvIdx_ = 0;
    int lastCabIdx_ = -1;
    bool useCustomIr_ = false;
    bool useCustomNam_ = false;
    std::string loadedIrName_;
    std::string loadedNamName_;
    std::vector<float> inBuf_;
    std::vector<float> outBuf_;
};

/* ============================================================================
 * Native Win32 Dark Studio GUI (IPlugView, 780 x 460)
 * ============================================================================ */
class AmperoIIPlugView : public IPlugView {
public:
    static constexpr int kW = 780;
    static constexpr int kH = 460;

    explicit AmperoIIPlugView(AmperoIIPlugin* plug) : plug_(plug) {
        plug_->addRef();
    }
    ~AmperoIIPlugView() {
        removed();
        if (plug_) plug_->release();
    }

    tresult SMTG_STDMETHODCALLTYPE queryInterface(const TUID _iid, void** obj) override {
        if (!obj) return kInvalidArgument;
        *obj = nullptr;
        if (uid_equal(_iid, kIID_FUnknown) || uid_equal(_iid, kIID_IPlugView)) {
            *obj = static_cast<IPlugView*>(this);
            addRef();
            return kResultOk;
        }
        return kNoInterface;
    }
    uint32 SMTG_STDMETHODCALLTYPE addRef() override { return ++refCount_; }
    uint32 SMTG_STDMETHODCALLTYPE release() override {
        uint32 r = --refCount_;
        if (r == 0) delete this;
        return r;
    }

    tresult SMTG_STDMETHODCALLTYPE isPlatformTypeSupported(FIDString type) override {
        return (type && std::strcmp(type, "HWND") == 0) ? kResultTrue : kResultFalse;
    }

    tresult SMTG_STDMETHODCALLTYPE attached(void* parent, FIDString type) override {
        if (isPlatformTypeSupported(type) != kResultTrue || !parent) return kResultFalse;
        register_class();
        hwnd_ = CreateWindowExA(
            0, "AmperoIIVST3View", "Ampero II Stage",
            WS_CHILD | WS_VISIBLE | WS_CLIPCHILDREN,
            0, 0, kW, kH,
            static_cast<HWND>(parent), nullptr, g_hModule, this
        );
        if (!hwnd_) return kResultFalse;
        SetTimer(hwnd_, 1, 33, nullptr);
        return kResultOk;
    }

    tresult SMTG_STDMETHODCALLTYPE removed() override {
        if (hwnd_) {
            KillTimer(hwnd_, 1);
            DestroyWindow(hwnd_);
            hwnd_ = nullptr;
        }
        return kResultOk;
    }

    tresult SMTG_STDMETHODCALLTYPE onWheel(float) override { return kResultFalse; }
    tresult SMTG_STDMETHODCALLTYPE onKeyDown(char16, int16, int16) override { return kResultFalse; }
    tresult SMTG_STDMETHODCALLTYPE onKeyUp(char16, int16, int16) override { return kResultFalse; }

    tresult SMTG_STDMETHODCALLTYPE getSize(ViewRect* size) override {
        if (!size) return kInvalidArgument;
        size->left = 0; size->top = 0; size->right = kW; size->bottom = kH;
        return kResultOk;
    }

    tresult SMTG_STDMETHODCALLTYPE onSize(ViewRect* newSize) override {
        if (hwnd_ && newSize) {
            MoveWindow(hwnd_, 0, 0, newSize->right - newSize->left, newSize->bottom - newSize->top, TRUE);
        }
        return kResultOk;
    }
    tresult SMTG_STDMETHODCALLTYPE onFocus(TBool) override { return kResultOk; }
    tresult SMTG_STDMETHODCALLTYPE setFrame(IPlugFrame*) override { return kResultOk; }
    tresult SMTG_STDMETHODCALLTYPE canResize() override { return kResultFalse; }
    tresult SMTG_STDMETHODCALLTYPE checkSizeConstraint(ViewRect* r) override { return getSize(r); }

private:
    struct KnobDef { ParamID id; const char* label; int cx, cy; };
    static constexpr int kNumKnobs = 12;
    const KnobDef knobs_[kNumKnobs] = {
        { kParamAmpGain,     "GAIN",   92,  218 },
        { kParamAmpBass,     "BASS",   192, 218 },
        { kParamAmpMid,      "MID",    292, 218 },
        { kParamAmpTreble,   "TREBLE", 392, 218 },
        { kParamAmpPresence, "PRES",   492, 218 },
        { kParamAmpMaster,   "POWER",  592, 218 },
        { kParamMasterVol,   "MASTER", 692, 218 },
        { kParamGateThresh,  "GATE",   92,  352 },
        { kParamDriveGain,   "DRIVE",  192, 352 },
        { kParamModMix,      "MOD",    292, 352 },
        { kParamDelayMix,    "DELAY",  392, 352 },
        { kParamReverbMix,   "REVERB", 492, 352 },
    };

    static void register_class() {
        static bool done = false;
        if (done) return;
        WNDCLASSEXA wc = {};
        wc.cbSize = sizeof(wc);
        wc.lpfnWndProc = wnd_proc;
        wc.hInstance = g_hModule;
        wc.hCursor = LoadCursor(nullptr, IDC_ARROW);
        wc.lpszClassName = "AmperoIIVST3View";
        RegisterClassExA(&wc);
        done = true;
    }

    static LRESULT CALLBACK wnd_proc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
        auto* self = reinterpret_cast<AmperoIIPlugView*>(GetWindowLongPtrA(hwnd, GWLP_USERDATA));
        if (msg == WM_NCCREATE) {
            auto* cs = reinterpret_cast<CREATESTRUCTA*>(lp);
            self = static_cast<AmperoIIPlugView*>(cs->lpCreateParams);
            SetWindowLongPtrA(hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(self));
        }
        if (self) return self->handle_msg(hwnd, msg, wp, lp);
        return DefWindowProcA(hwnd, msg, wp, lp);
    }

    LRESULT handle_msg(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
        switch (msg) {
            case WM_TIMER:
                InvalidateRect(hwnd, nullptr, FALSE);
                return 0;
            case WM_PAINT: {
                PAINTSTRUCT ps;
                HDC hdc = BeginPaint(hwnd, &ps);
                paint(hdc);
                EndPaint(hwnd, &ps);
                return 0;
            }
            case WM_LBUTTONDOWN: {
                int x = static_cast<short>(LOWORD(lp));
                int y = static_cast<short>(HIWORD(lp));
                on_click(hwnd, x, y);
                return 0;
            }
            case WM_MOUSEMOVE: {
                if (dragIdx_ >= 0 && (wp & MK_LBUTTON)) {
                    int y = static_cast<short>(HIWORD(lp));
                    double dv = (dragStartY_ - y) / 130.0;
                    plug_->gui_set_param(knobs_[dragIdx_].id, dragStartVal_ + dv);
                    InvalidateRect(hwnd, nullptr, FALSE);
                }
                return 0;
            }
            case WM_LBUTTONUP:
                if (dragIdx_ >= 0) {
                    dragIdx_ = -1;
                    ReleaseCapture();
                }
                return 0;
        }
        return DefWindowProcA(hwnd, msg, wp, lp);
    }

    void on_click(HWND hwnd, int x, int y) {
        /* Topbar rig buttons */
        if (y >= 16 && y <= 46) {
            if (x >= 470 && x <= 506) { plug_->gui_load_rig(plug_->gui_cur_rig() - 1); return; }
            if (x >= 512 && x <= 548) { plug_->gui_load_rig(plug_->gui_cur_rig() + 1); return; }
            if (x >= 560 && x <= 658) { plug_->gui_load_ir_wav(hwnd); return; }
            if (x >= 666 && x <= 764) { plug_->gui_load_nam(hwnd); return; }
        }
        /* Amp selector pills */
        if (y >= 78 && y <= 108) {
            for (int i = 0; i < 4; i++) {
                int bx = 24 + i * 134;
                if (x >= bx && x <= bx + 124) {
                    plug_->gui_set_param(kParamAmpModel, i / 3.0);
                    return;
                }
            }
            if (x >= 578 && x <= 758) {
                int cur = static_cast<int>(std::round(plug_->getParamNormalized(kParamCabSelect) * 15.0));
                plug_->gui_set_param(kParamCabSelect, ((cur + 1) % 16) / 15.0);
                return;
            }
        }
        /* Bypass toggles */
        if (y >= 398 && y <= 426) {
            const ParamID bp[4] = { kParamSlotBypass0, kParamSlotBypass1, kParamSlotBypass2, kParamSlotBypass3 };
            for (int i = 0; i < 4; i++) {
                int bx = 56 + i * 124;
                if (x >= bx && x <= bx + 110) {
                    double cur = plug_->getParamNormalized(bp[i]);
                    plug_->gui_set_param(bp[i], cur >= 0.5 ? 0.0 : 1.0);
                    return;
                }
            }
        }
        /* Knobs */
        for (int i = 0; i < kNumKnobs; i++) {
            int dx = x - knobs_[i].cx;
            int dy = y - knobs_[i].cy;
            if (dx * dx + dy * dy <= 34 * 34) {
                dragIdx_ = i;
                dragStartY_ = y;
                dragStartVal_ = plug_->getParamNormalized(knobs_[i].id);
                SetCapture(hwnd);
                return;
            }
        }
    }

    static void fill_round(HDC hdc, int x, int y, int w, int h, int r, COLORREF fill, COLORREF border) {
        HBRUSH hb = CreateSolidBrush(fill);
        HPEN hp = CreatePen(PS_SOLID, 1, border);
        HGDIOBJ ob = SelectObject(hdc, hb);
        HGDIOBJ op = SelectObject(hdc, hp);
        RoundRect(hdc, x, y, x + w, y + h, r, r);
        SelectObject(hdc, ob);
        SelectObject(hdc, op);
        DeleteObject(hb);
        DeleteObject(hp);
    }

    void paint(HDC hdc) {
        HDC mem = CreateCompatibleDC(hdc);
        HBITMAP bmp = CreateCompatibleBitmap(hdc, kW, kH);
        HGDIOBJ oldBmp = SelectObject(mem, bmp);

        RECT bg = { 0, 0, kW, kH };
        HBRUSH hbg = CreateSolidBrush(RGB(14, 17, 22));
        FillRect(mem, &bg, hbg);
        DeleteObject(hbg);

        SetBkMode(mem, TRANSPARENT);
        HFONT fTitle = CreateFontA(20, 0, 0, 0, FW_BOLD, FALSE, FALSE, FALSE, DEFAULT_CHARSET, 0, 0, CLEARTYPE_QUALITY, 0, "Segoe UI");
        HFONT fBold  = CreateFontA(13, 0, 0, 0, FW_BOLD, FALSE, FALSE, FALSE, DEFAULT_CHARSET, 0, 0, CLEARTYPE_QUALITY, 0, "Segoe UI");
        HFONT fSmall = CreateFontA(11, 0, 0, 0, FW_SEMIBOLD, FALSE, FALSE, FALSE, DEFAULT_CHARSET, 0, 0, CLEARTYPE_QUALITY, 0, "Segoe UI");

        /* Header bar */
        fill_round(mem, 12, 10, kW - 24, 48, 8, RGB(22, 26, 34), RGB(48, 56, 70));
        SelectObject(mem, fTitle);
        SetTextColor(mem, RGB(56, 220, 134));
        TextOutA(mem, 26, 20, "AMPERO II STAGE", 15);
        SelectObject(mem, fSmall);
        SetTextColor(mem, RGB(150, 165, 185));
        std::string st = plug_->gui_status_text() + "  |  0.0 ms latency";
        TextOutA(mem, 205, 27, st.c_str(), static_cast<int>(st.size()));

        SelectObject(mem, fBold);
        fill_round(mem, 470, 18, 36, 30, 6, RGB(36, 42, 54), RGB(72, 86, 108));
        fill_round(mem, 512, 18, 36, 30, 6, RGB(36, 42, 54), RGB(72, 86, 108));
        SetTextColor(mem, RGB(230, 238, 248));
        TextOutA(mem, 483, 25, "<", 1);
        TextOutA(mem, 525, 25, ">", 1);
        fill_round(mem, 560, 18, 98, 30, 6, RGB(26, 56, 78), RGB(68, 162, 235));
        TextOutA(mem, 578, 25, "Load IR...", 10);
        fill_round(mem, 666, 18, 98, 30, 6, RGB(58, 38, 72), RGB(178, 118, 238));
        TextOutA(mem, 678, 25, "Load NAM...", 11);

        /* Amp selector pills + Cab IR button */
        int ampIdx = std::max(0, std::min(3, static_cast<int>(std::round(plug_->getParamNormalized(kParamAmpModel) * 3.0))));
        for (int i = 0; i < 4; i++) {
            bool act = (i == ampIdx);
            fill_round(mem, 24 + i * 134, 78, 124, 30, 6,
                       act ? RGB(42, 166, 106) : RGB(26, 30, 40),
                       act ? RGB(92, 242, 164) : RGB(58, 66, 82));
            SetTextColor(mem, act ? RGB(10, 16, 14) : RGB(195, 206, 222));
            TextOutA(mem, 36 + i * 134, 86, kAmpNames[i], static_cast<int>(std::strlen(kAmpNames[i])));
        }
        int cabIdx = std::max(0, std::min(15, static_cast<int>(std::round(plug_->getParamNormalized(kParamCabSelect) * 15.0))));
        char cabLbl[48];
        std::snprintf(cabLbl, sizeof(cabLbl), "CAB: SHARC #%d  (click)", cabIdx * 19);
        fill_round(mem, 578, 78, 180, 30, 6, RGB(34, 42, 54), RGB(242, 184, 66));
        SetTextColor(mem, RGB(248, 208, 112));
        TextOutA(mem, 594, 86, cabLbl, static_cast<int>(std::strlen(cabLbl)));

        /* Amp section frame & FX section frame */
        fill_round(mem, 16, 124, kW - 32, 148, 10, RGB(20, 24, 32), RGB(44, 52, 66));
        fill_round(mem, 16, 286, kW - 32, 154, 10, RGB(20, 24, 32), RGB(44, 52, 66));
        SelectObject(mem, fSmall);
        SetTextColor(mem, RGB(120, 138, 162));
        TextOutA(mem, 30, 132, "AMP / TONE STACK / MASTER", 25);
        TextOutA(mem, 30, 294, "GATE / DRIVE / MOD / DELAY / REVERB", 35);

        /* Draw 12 rotary knobs */
        for (int i = 0; i < kNumKnobs; i++) {
            double v = plug_->getParamNormalized(knobs_[i].id);
            draw_knob(mem, knobs_[i].cx, knobs_[i].cy, knobs_[i].label, v, i < 7 ? RGB(56, 220, 134) : RGB(84, 178, 255), fSmall, fBold);
        }

        /* Bypass toggle buttons */
        const char* bpLbl[4] = { "GATE", "DRIVE", "MOD", "DLY / RVB" };
        const ParamID bpId[4] = { kParamSlotBypass0, kParamSlotBypass1, kParamSlotBypass2, kParamSlotBypass3 };
        SelectObject(mem, fBold);
        for (int i = 0; i < 4; i++) {
            bool on = plug_->getParamNormalized(bpId[i]) < 0.5;
            fill_round(mem, 56 + i * 124, 398, 110, 28, 6,
                       on ? RGB(38, 138, 92) : RGB(30, 34, 42),
                       on ? RGB(72, 232, 152) : RGB(62, 70, 84));
            SetTextColor(mem, on ? RGB(238, 252, 246) : RGB(130, 140, 158));
            char btxt[32];
            std::snprintf(btxt, sizeof(btxt), "%s: %s", bpLbl[i], on ? "ON" : "OFF");
            TextOutA(mem, 68 + i * 124, 405, btxt, static_cast<int>(std::strlen(btxt)));
        }

        /* Live IN / OUT vertical peak meters */
        float inPk = 0.0f, outPk = 0.0f;
        plug_->gui_get_meters(inPk, outPk);
        draw_meter(mem, 620, 306, 26, 116, inPk, "IN", fSmall);
        draw_meter(mem, 672, 306, 26, 116, outPk, "OUT", fSmall);

        BitBlt(hdc, 0, 0, kW, kH, mem, 0, 0, SRCCOPY);
        DeleteObject(fTitle); DeleteObject(fBold); DeleteObject(fSmall);
        SelectObject(mem, oldBmp);
        DeleteObject(bmp);
        DeleteDC(mem);
    }

    static void draw_knob(HDC hdc, int cx, int cy, const char* lbl, double v, COLORREF accent, HFONT fSmall, HFONT fBold) {
        HBRUSH hRing = CreateSolidBrush(RGB(12, 14, 18));
        HPEN pRing = CreatePen(PS_SOLID, 2, RGB(58, 68, 84));
        SelectObject(hdc, hRing); SelectObject(hdc, pRing);
        Ellipse(hdc, cx - 28, cy - 28, cx + 28, cy + 28);
        DeleteObject(hRing); DeleteObject(pRing);

        HBRUSH hCap = CreateSolidBrush(RGB(34, 40, 50));
        HPEN pCap = CreatePen(PS_SOLID, 1, accent);
        SelectObject(hdc, hCap); SelectObject(hdc, pCap);
        Ellipse(hdc, cx - 21, cy - 21, cx + 21, cy + 21);
        DeleteObject(hCap); DeleteObject(pCap);

        double ang = (-225.0 + v * 270.0) * 3.14159265358979 / 180.0;
        int ix = cx + static_cast<int>(std::cos(ang) * 18.0);
        int iy = cy + static_cast<int>(std::sin(ang) * 18.0);
        HPEN pInd = CreatePen(PS_SOLID, 3, accent);
        SelectObject(hdc, pInd);
        MoveToEx(hdc, cx, cy, nullptr);
        LineTo(hdc, ix, iy);
        DeleteObject(pInd);

        SelectObject(hdc, fBold);
        SetTextColor(hdc, RGB(222, 232, 245));
        RECT lr = { cx - 42, cy - 48, cx + 42, cy - 30 };
        DrawTextA(hdc, lbl, -1, &lr, DT_CENTER | DT_SINGLELINE);

        SelectObject(hdc, fSmall);
        SetTextColor(hdc, accent);
        char vt[16];
        std::snprintf(vt, sizeof(vt), "%.0f", v * 100.0);
        RECT vr = { cx - 32, cy + 30, cx + 32, cy + 46 };
        DrawTextA(hdc, vt, -1, &vr, DT_CENTER | DT_SINGLELINE);
    }

    static void draw_meter(HDC hdc, int x, int y, int w, int h, float pk, const char* lbl, HFONT fSmall) {
        fill_round(hdc, x, y, w, h, 4, RGB(10, 12, 16), RGB(50, 58, 72));
        float clamped = std::max(0.0f, std::min(1.0f, pk));
        int fillH = static_cast<int>(clamped * (h - 6));
        if (fillH > 0) {
            COLORREF col = clamped > 0.88f ? RGB(242, 78, 78) : (clamped > 0.65f ? RGB(242, 188, 66) : RGB(56, 224, 134));
            RECT fr = { x + 3, y + h - 3 - fillH, x + w - 3, y + h - 3 };
            HBRUSH hb = CreateSolidBrush(col);
            FillRect(hdc, &fr, hb);
            DeleteObject(hb);
        }
        SelectObject(hdc, fSmall);
        SetTextColor(hdc, RGB(165, 178, 196));
        RECT lr = { x - 8, y + h + 2, x + w + 8, y + h + 18 };
        DrawTextA(hdc, lbl, -1, &lr, DT_CENTER | DT_SINGLELINE);
    }

    std::atomic<uint32> refCount_{1};
    AmperoIIPlugin* plug_ = nullptr;
    HWND hwnd_ = nullptr;
    int dragIdx_ = -1;
    int dragStartY_ = 0;
    double dragStartVal_ = 0.0;
};

IPlugView* SMTG_STDMETHODCALLTYPE AmperoIIPlugin::createView(FIDString name) {
    if (name && std::strcmp(name, "editor") == 0) {
        return new AmperoIIPlugView(this);
    }
    return nullptr;
}

/* ============================================================================
 * VST3 Plugin Factory & Entry Points
 * ============================================================================ */
class AmperoIIFactory : public IPluginFactory2 {
public:
    tresult SMTG_STDMETHODCALLTYPE queryInterface(const TUID _iid, void** obj) override {
        if (!obj) return kInvalidArgument;
        *obj = nullptr;
        if (uid_equal(_iid, kIID_FUnknown) || uid_equal(_iid, kIID_IPluginFactory) || uid_equal(_iid, kIID_IPluginFactory2)) {
            *obj = static_cast<IPluginFactory2*>(this);
            addRef();
            return kResultOk;
        }
        return kNoInterface;
    }
    uint32 SMTG_STDMETHODCALLTYPE addRef() override { return 1; }
    uint32 SMTG_STDMETHODCALLTYPE release() override { return 1; }

    tresult SMTG_STDMETHODCALLTYPE getFactoryInfo(PFactoryInfo* info) override {
        if (!info) return kInvalidArgument;
        std::memset(info, 0, sizeof(*info));
        copy_str8(info->vendor, PFactoryInfo::kNameSize, "Hotone Ampero II Emulator");
        copy_str8(info->url, PFactoryInfo::kURLSize, "https://github.com/ampero2-emu");
        copy_str8(info->email, PFactoryInfo::kEmailSize, "support@ampero2.local");
        info->flags = kUnicode;
        return kResultOk;
    }

    int32 SMTG_STDMETHODCALLTYPE countClasses() override { return 1; }

    tresult SMTG_STDMETHODCALLTYPE getClassInfo(int32 index, PClassInfo* info) override {
        if (index != 0 || !info) return kInvalidArgument;
        std::memset(info, 0, sizeof(*info));
        copy_uid(info->cid, kAmperoIICID);
        info->cardinality = kManyInstances;
        copy_str8(info->category, PClassInfo::kCategorySize, kVstAudioEffectClass);
        copy_str8(info->name, PClassInfo::kNameSize, "Ampero II Stage");
        return kResultOk;
    }

    tresult SMTG_STDMETHODCALLTYPE createInstance(FIDString cid, FIDString _iid, void** obj) override {
        if (!cid || !_iid || !obj) return kInvalidArgument;
        *obj = nullptr;
        if (!uid_equal(reinterpret_cast<const int8_t*>(cid), kAmperoIICID)) return kNoInterface;
        auto* plug = new AmperoIIPlugin();
        tresult res = plug->queryInterface(reinterpret_cast<const int8_t*>(_iid), obj);
        plug->release();
        return res;
    }

    tresult SMTG_STDMETHODCALLTYPE getClassInfo2(int32 index, PClassInfo2* info) override {
        if (index != 0 || !info) return kInvalidArgument;
        std::memset(info, 0, sizeof(*info));
        copy_uid(info->cid, kAmperoIICID);
        info->cardinality = kManyInstances;
        copy_str8(info->category, PClassInfo2::kCategorySize, kVstAudioEffectClass);
        copy_str8(info->name, PClassInfo2::kNameSize, "Ampero II Stage");
        info->classFlags = 0;
        copy_str8(info->subCategories, PClassInfo2::kSubCategoriesSize, "Fx|Distortion|Guitar");
        copy_str8(info->vendor, PClassInfo2::kVendorSize, "Hotone Ampero II Emulator");
        copy_str8(info->version, PClassInfo2::kVersionSize, "1.7.0");
        copy_str8(info->sdkVersion, PClassInfo2::kVersionSize, kVstVersionString);
        return kResultOk;
    }
};

static AmperoIIFactory g_factory;

extern "C" {

PLUGIN_API bool SMTG_STDMETHODCALLTYPE InitDll() { return true; }
PLUGIN_API bool SMTG_STDMETHODCALLTYPE ExitDll() { return true; }

PLUGIN_API IPluginFactory* SMTG_STDMETHODCALLTYPE GetPluginFactory() {
    return &g_factory;
}

} /* extern "C" */

BOOL APIENTRY DllMain(HMODULE hModule, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) {
        g_hModule = hModule;
        DisableThreadLibraryCalls(hModule);
    }
    return TRUE;
}
