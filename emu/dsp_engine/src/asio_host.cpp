#include "asio_host.h"

#ifdef _WIN32

#ifndef WIN32_LEAN_AND_MEAN
#  define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#  define NOMINMAX
#endif
#include <windows.h>
#include <objbase.h>

#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

/* ============================================================================
 * Minimal Self-Contained Steinberg ASIO 2.3 x64 COM ABI Definition
 * ============================================================================ */
#pragma pack(push, 4)

typedef long ASIOBool;
typedef long ASIOError;
typedef double ASIOSampleRate;
typedef long ASIOSampleType;

enum {
    ASE_OK               = 0,
    ASE_SUCCESS          = 0x3F4847A0,
    ASE_NotPresent       = -1000,
    ASE_HWMalfunction    = -999,
    ASE_InvalidParameter = -998,
    ASE_InvalidMode      = -997,
    ASE_SPNotAdvancing   = -996,
    ASE_NoClock          = -995,
    ASE_NoMemory         = -994
};

enum {
    ASIOSTInt16MSB   = 0,
    ASIOSTInt24MSB   = 1,
    ASIOSTInt32MSB   = 2,
    ASIOSTFloat32MSB = 3,
    ASIOSTFloat64MSB = 4,
    ASIOSTInt32MSB16 = 8,
    ASIOSTInt32MSB18 = 9,
    ASIOSTInt32MSB20 = 10,
    ASIOSTInt32MSB24 = 11,
    ASIOSTInt16LSB   = 16,
    ASIOSTInt24LSB   = 17,
    ASIOSTInt32LSB   = 18,
    ASIOSTFloat32LSB = 19,
    ASIOSTFloat64LSB = 20,
    ASIOSTInt32LSB16 = 24,
    ASIOSTInt32LSB18 = 25,
    ASIOSTInt32LSB20 = 26,
    ASIOSTInt32LSB24 = 27
};

struct ASIOSamples {
    unsigned long hi;
    unsigned long lo;
};

struct ASIOTimeStamp {
    unsigned long hi;
    unsigned long lo;
};

struct ASIOChannelInfo {
    long channel;
    ASIOBool isInput;
    ASIOBool isActive;
    long channelGroup;
    ASIOSampleType type;
    char name[32];
};

struct ASIOBufferInfo {
    ASIOBool isInput;
    long channelNum;
    void* buffers[2];
};

struct ASIOTimeInfo {
    double speed;
    ASIOTimeStamp systemTime;
    ASIOSampleRate sampleRate;
    unsigned long flags;
    char reserved[12];
};

struct ASIOTimeCode {
    double speed;
    ASIOSamples timeCodeSamples;
    unsigned long flags;
    char future[64];
};

struct ASIOTime {
    long reserved[4];
    ASIOTimeInfo timeInfo;
    ASIOTimeCode timeCode;
};

struct ASIOCallbacks {
    void (*bufferSwitch)(long doubleBufferIndex, ASIOBool directProcess);
    void (*sampleRateDidChange)(ASIOSampleRate sRate);
    long (*asioMessage)(long selector, long value, void* message, double* opt);
    ASIOTime* (*bufferSwitchTimeInfo)(ASIOTime* params, long doubleBufferIndex, ASIOBool directProcess);
};

/* IASIO inherits from IUnknown and uses __thiscall on x86 / standard x64 ABI */
struct IASIO : public IUnknown {
    virtual ASIOBool init(void* sysHandle) = 0;
    virtual void getDriverName(char* name) = 0;
    virtual long getDriverVersion() = 0;
    virtual void getErrorMessage(char* string) = 0;
    virtual ASIOError start() = 0;
    virtual ASIOError stop() = 0;
    virtual ASIOError getChannels(long* numInputChannels, long* numOutputChannels) = 0;
    virtual ASIOError getLatencies(long* inputLatency, long* outputLatency) = 0;
    virtual ASIOError getBufferSize(long* minSize, long* maxSize, long* preferredSize, long* granularity) = 0;
    virtual ASIOError canSampleRate(ASIOSampleRate sampleRate) = 0;
    virtual ASIOError getSampleRate(ASIOSampleRate* sampleRate) = 0;
    virtual ASIOError setSampleRate(ASIOSampleRate sampleRate) = 0;
    virtual ASIOError getClockSources(void* clocks, long* numSources) = 0;
    virtual ASIOError setClockSource(long reference) = 0;
    virtual ASIOError getSamplePosition(ASIOSamples* sPos, ASIOTimeStamp* tStamp) = 0;
    virtual ASIOError getChannelInfo(ASIOChannelInfo* info) = 0;
    virtual ASIOError createBuffers(ASIOBufferInfo* bufferInfos, long numChannels,
                                    long bufferSize, ASIOCallbacks* callbacks) = 0;
    virtual ASIOError disposeBuffers() = 0;
    virtual ASIOError controlPanel() = 0;
    virtual ASIOError future(long selector, void* opt) = 0;
    virtual ASIOError outputReady() = 0;
};

#pragma pack(pop)

/* ============================================================================
 * Helpers & Driver Registry Enumeration
 * ============================================================================ */
namespace {

struct AsioDriverEntry {
    std::string name;
    std::string clsid_str;
    CLSID clsid{};
};

static void copy_cstr(char* dst, int dst_len, const std::string& src) {
    if (!dst || dst_len <= 0) return;
    size_t n = std::min(src.size(), static_cast<size_t>(dst_len - 1));
    if (n > 0) std::memcpy(dst, src.data(), n);
    dst[n] = '\0';
}

static bool has_valid_x64_inproc(const std::string& clsid_str) {
    std::string key_path = "CLSID\\" + clsid_str + "\\InprocServer32";
    HKEY hKey = nullptr;
    if (RegOpenKeyExA(HKEY_CLASSES_ROOT, key_path.c_str(), 0, KEY_READ | KEY_WOW64_64KEY, &hKey) != ERROR_SUCCESS) {
        return false;
    }
    char dll_path[MAX_PATH] = {};
    DWORD sz = sizeof(dll_path);
    DWORD type = 0;
    LONG rc = RegQueryValueExA(hKey, nullptr, nullptr, &type, reinterpret_cast<LPBYTE>(dll_path), &sz);
    RegCloseKey(hKey);
    if (rc != ERROR_SUCCESS || dll_path[0] == '\0') return false;
    DWORD attr = GetFileAttributesA(dll_path);
    return (attr != INVALID_FILE_ATTRIBUTES) && !(attr & FILE_ATTRIBUTE_DIRECTORY);
}

static std::vector<AsioDriverEntry> enumerate_drivers() {
    std::vector<AsioDriverEntry> out;
    HKEY hAsio = nullptr;
    if (RegOpenKeyExA(HKEY_LOCAL_MACHINE, "SOFTWARE\\ASIO", 0, KEY_READ | KEY_WOW64_64KEY, &hAsio) != ERROR_SUCCESS) {
        return out;
    }
    char sub[256];
    for (DWORD i = 0; ; i++) {
        DWORD sub_len = sizeof(sub);
        if (RegEnumKeyExA(hAsio, i, sub, &sub_len, nullptr, nullptr, nullptr, nullptr) != ERROR_SUCCESS) {
            break;
        }
        HKEY hDrv = nullptr;
        if (RegOpenKeyExA(hAsio, sub, 0, KEY_READ | KEY_WOW64_64KEY, &hDrv) == ERROR_SUCCESS) {
            char clsid_buf[128] = {};
            DWORD cb = sizeof(clsid_buf);
            if (RegQueryValueExA(hDrv, "CLSID", nullptr, nullptr, reinterpret_cast<LPBYTE>(clsid_buf), &cb) == ERROR_SUCCESS) {
                wchar_t wclsid[128] = {};
                MultiByteToWideChar(CP_UTF8, 0, clsid_buf, -1, wclsid, 128);
                CLSID clsid{};
                if (SUCCEEDED(CLSIDFromString(wclsid, &clsid)) && has_valid_x64_inproc(clsid_buf)) {
                    AsioDriverEntry e;
                    e.name = sub;
                    e.clsid_str = clsid_buf;
                    e.clsid = clsid;
                    out.push_back(std::move(e));
                }
            }
            RegCloseKey(hDrv);
        }
    }
    RegCloseKey(hAsio);
    return out;
}

static float read_sample(const void* buf, int idx, ASIOSampleType type) {
    switch (type) {
        case ASIOSTInt16LSB: {
            const int16_t* p = reinterpret_cast<const int16_t*>(buf);
            return static_cast<float>(p[idx]) * (1.0f / 32768.0f);
        }
        case ASIOSTInt24LSB: {
            const uint8_t* p = reinterpret_cast<const uint8_t*>(buf) + idx * 3;
            int32_t v = (static_cast<int32_t>(p[0]) << 8)
                      | (static_cast<int32_t>(p[1]) << 16)
                      | (static_cast<int32_t>(p[2]) << 24);
            return static_cast<float>(v >> 8) * (1.0f / 8388608.0f);
        }
        case ASIOSTInt32LSB: {
            const int32_t* p = reinterpret_cast<const int32_t*>(buf);
            return static_cast<float>(static_cast<double>(p[idx]) * (1.0 / 2147483648.0));
        }
        case ASIOSTInt32LSB16: {
            const int32_t* p = reinterpret_cast<const int32_t*>(buf);
            return static_cast<float>(p[idx] & 0xFFFF) * (1.0f / 32768.0f);
        }
        case ASIOSTInt32LSB24: {
            const int32_t* p = reinterpret_cast<const int32_t*>(buf);
            int32_t v = (p[idx] << 8) >> 8;
            return static_cast<float>(v) * (1.0f / 8388608.0f);
        }
        case ASIOSTFloat32LSB: {
            const float* p = reinterpret_cast<const float*>(buf);
            return p[idx];
        }
        case ASIOSTFloat64LSB: {
            const double* p = reinterpret_cast<const double*>(buf);
            return static_cast<float>(p[idx]);
        }
        default:
            return 0.0f;
    }
}

static void write_sample(void* buf, int idx, float s, ASIOSampleType type) {
    if (!std::isfinite(s)) s = 0.0f;
    if (s > 1.0f) s = 1.0f;
    if (s < -1.0f) s = -1.0f;
    switch (type) {
        case ASIOSTInt16LSB: {
            int16_t* p = reinterpret_cast<int16_t*>(buf);
            int32_t v = static_cast<int32_t>(s * 32767.0f);
            p[idx] = static_cast<int16_t>(std::max(-32768, std::min(32767, v)));
            break;
        }
        case ASIOSTInt24LSB: {
            uint8_t* p = reinterpret_cast<uint8_t*>(buf) + idx * 3;
            int32_t v = static_cast<int32_t>(s * 8388607.0f);
            v = std::max(-8388608, std::min(8388607, v));
            p[0] = static_cast<uint8_t>(v & 0xFF);
            p[1] = static_cast<uint8_t>((v >> 8) & 0xFF);
            p[2] = static_cast<uint8_t>((v >> 16) & 0xFF);
            break;
        }
        case ASIOSTInt32LSB: {
            int32_t* p = reinterpret_cast<int32_t*>(buf);
            double v = static_cast<double>(s) * 2147483647.0;
            p[idx] = static_cast<int32_t>(std::max(-2147483648.0, std::min(2147483647.0, v)));
            break;
        }
        case ASIOSTInt32LSB16: {
            int32_t* p = reinterpret_cast<int32_t*>(buf);
            int32_t v = static_cast<int32_t>(s * 32767.0f);
            p[idx] = std::max(-32768, std::min(32767, v));
            break;
        }
        case ASIOSTInt32LSB24: {
            int32_t* p = reinterpret_cast<int32_t*>(buf);
            int32_t v = static_cast<int32_t>(s * 8388607.0f);
            p[idx] = std::max(-8388608, std::min(8388607, v));
            break;
        }
        case ASIOSTFloat32LSB: {
            float* p = reinterpret_cast<float*>(buf);
            p[idx] = s;
            break;
        }
        case ASIOSTFloat64LSB: {
            double* p = reinterpret_cast<double*>(buf);
            p[idx] = static_cast<double>(s);
            break;
        }
        default:
            break;
    }
}

/* ============================================================================
 * Singleton Native ASIO Host State (STA COM Thread + Hidden Window)
 * ============================================================================ */
enum {
    WM_ASIO_OPEN_CP = WM_APP + 101,
    WM_ASIO_STOP    = WM_APP + 102
};

struct AsioHostState {
    std::mutex api_mtx;
    std::thread worker;
    std::atomic<bool> running{false};
    std::atomic<bool> init_done{false};
    std::atomic<bool> init_ok{false};
    std::atomic<DWORD> thread_id{0};
    std::string init_error;

    IASIO* driver = nullptr;
    HWND hwnd = nullptr;
    ampero_dsp_t* dsp = nullptr;

    std::string active_name;
    double sample_rate = 48000.0;
    long buf_size = 128;
    long in_latency = 0;
    long out_latency = 0;
    long num_in_ch = 0;
    long num_out_ch = 0;
    long used_in_ch = 0;
    long used_out_ch = 0;
    bool supports_output_ready = false;

    std::vector<ASIOBufferInfo> buf_infos;
    std::vector<ASIOSampleType> in_types;
    std::vector<ASIOSampleType> out_types;
    std::vector<float> in_interleaved;
    std::vector<float> out_interleaved;

    std::atomic<int> input_mode{0}; /* 0=Auto, 1=IN1, 2=IN2, 3=Stereo */
    float auto_l_env = 0.0f;
    float auto_r_env = 0.0f;

    std::mutex di_mtx;
    std::atomic<bool> di_enabled{false};
    std::vector<float> di_buf;
    size_t di_pos = 0;

    std::atomic<float> pk_in_l{0.0f};
    std::atomic<float> pk_in_r{0.0f};
    std::atomic<float> pk_out_l{0.0f};
    std::atomic<float> pk_out_r{0.0f};
};

static AsioHostState g_asio;

static void update_atomic_peak(std::atomic<float>& dst, float v) {
    float cur = dst.load(std::memory_order_relaxed);
    float nxt = (v > cur) ? v : (cur * 0.88f);
    dst.store(nxt, std::memory_order_relaxed);
}

static void on_asio_buffer_switch(long db_idx, ASIOBool /*directProcess*/) {
    if (!g_asio.running.load(std::memory_order_relaxed) || !g_asio.dsp) return;

    const long n = g_asio.buf_size;
    const long n_in = g_asio.used_in_ch;
    const long n_out = g_asio.used_out_ch;
    float* in_dst = g_asio.in_interleaved.data();
    float* out_src = g_asio.out_interleaved.data();

    /* Check Test DI override */
    if (g_asio.di_enabled.load(std::memory_order_relaxed)) {
        std::unique_lock<std::mutex> lk(g_asio.di_mtx, std::try_to_lock);
        if (lk.owns_lock() && !g_asio.di_buf.empty()) {
            const size_t dlen = g_asio.di_buf.size();
            for (long i = 0; i < n; i++) {
                float s = g_asio.di_buf[g_asio.di_pos++];
                if (g_asio.di_pos >= dlen) g_asio.di_pos = 0;
                in_dst[i * 2] = s;
                in_dst[i * 2 + 1] = s;
            }
        } else {
            std::memset(in_dst, 0, static_cast<size_t>(n) * 2 * sizeof(float));
        }
    } else if (n_in >= 1) {
        const void* b0 = g_asio.buf_infos[0].buffers[db_idx];
        const ASIOSampleType t0 = g_asio.in_types[0];
        const void* b1 = (n_in >= 2) ? g_asio.buf_infos[1].buffers[db_idx] : nullptr;
        const ASIOSampleType t1 = (n_in >= 2) ? g_asio.in_types[1] : t0;
        const int mode = g_asio.input_mode.load(std::memory_order_relaxed);

        float max_l = 0.0f;
        float max_r = 0.0f;
        for (long i = 0; i < n; i++) {
            float l = read_sample(b0, i, t0);
            float r = b1 ? read_sample(b1, i, t1) : l;
            if (mode == 1) {          /* IN 1 Mono -> Stereo */
                r = l;
            } else if (mode == 2) {   /* IN 2 Mono -> Stereo */
                l = r;
            } else if (mode == 0) {   /* Auto: detect whichever channel has guitar signal */
                float al = std::fabs(l);
                float ar = std::fabs(r);
                if (al > max_l) max_l = al;
                if (ar > max_r) max_r = ar;
            }
            in_dst[i * 2] = l;
            in_dst[i * 2 + 1] = r;
        }
        if (mode == 0 && b1) {
            g_asio.auto_l_env = std::max(max_l, g_asio.auto_l_env * 0.995f);
            g_asio.auto_r_env = std::max(max_r, g_asio.auto_r_env * 0.995f);
            if (g_asio.auto_l_env >= 1e-4f && g_asio.auto_r_env < 1e-4f) {
                for (long i = 0; i < n; i++) {
                    in_dst[i * 2 + 1] = in_dst[i * 2];
                }
            } else if (g_asio.auto_r_env >= 1e-4f && g_asio.auto_l_env < 1e-4f) {
                for (long i = 0; i < n; i++) {
                    in_dst[i * 2] = in_dst[i * 2 + 1];
                }
            }
        }
    } else {
        std::memset(in_dst, 0, static_cast<size_t>(n) * 2 * sizeof(float));
    }

    /* Call native C++ Ampero II DSP directly (zero Python, zero GIL!) */
    ampero_dsp_process(g_asio.dsp, in_dst, out_src, static_cast<int>(n));

    /* Write ASIO output buffers & compute peak meters */
    float pil = 0.0f, pir = 0.0f, pol = 0.0f, por = 0.0f;
    void* ob0 = (n_out >= 1) ? g_asio.buf_infos[n_in].buffers[db_idx] : nullptr;
    void* ob1 = (n_out >= 2) ? g_asio.buf_infos[n_in + 1].buffers[db_idx] : nullptr;
    const ASIOSampleType ot0 = (n_out >= 1) ? g_asio.out_types[0] : ASIOSTInt16LSB;
    const ASIOSampleType ot1 = (n_out >= 2) ? g_asio.out_types[1] : ot0;

    for (long i = 0; i < n; i++) {
        float il = in_dst[i * 2];
        float ir = in_dst[i * 2 + 1];
        float ol = out_src[i * 2];
        float or_ = out_src[i * 2 + 1];
        if (ob0) write_sample(ob0, i, ol, ot0);
        if (ob1) write_sample(ob1, i, or_, ot1);
        pil = std::max(pil, std::fabs(il));
        pir = std::max(pir, std::fabs(ir));
        pol = std::max(pol, std::fabs(ol));
        por = std::max(por, std::fabs(or_));
    }
    update_atomic_peak(g_asio.pk_in_l, pil);
    update_atomic_peak(g_asio.pk_in_r, pir);
    update_atomic_peak(g_asio.pk_out_l, pol);
    update_atomic_peak(g_asio.pk_out_r, por);

    if (g_asio.supports_output_ready && g_asio.driver) {
        g_asio.driver->outputReady();
    }
}

static void on_asio_sr_changed(ASIOSampleRate sRate) {
    if (sRate > 8000.0 && g_asio.dsp) {
        g_asio.sample_rate = sRate;
        ampero_dsp_set_sample_rate(g_asio.dsp, static_cast<float>(sRate));
    }
}

static long on_asio_message(long selector, long value, void* /*message*/, double* /*opt*/) {
    switch (selector) {
        case 1: /* kAsioSelectorSupported */
            if (value == 2 || value == 3 || value == 4 || value == 7) return 1;
            return 0;
        case 2: /* kAsioEngineVersion */
            return 2;
        case 3: /* kAsioResetRequest */
            return 1;
        case 4: /* kAsioBufferSizeChange */
            return 0;
        case 7: /* kAsioSupportsTimeInfo */
            return 0;
        default:
            return 0;
    }
}

static ASIOTime* on_asio_buffer_switch_time(ASIOTime* params, long db_idx, ASIOBool directProcess) {
    on_asio_buffer_switch(db_idx, directProcess);
    return params;
}

static ASIOCallbacks g_callbacks = {
    on_asio_buffer_switch,
    on_asio_sr_changed,
    on_asio_message,
    on_asio_buffer_switch_time
};

static void asio_worker_main(ampero_dsp_t* dsp, std::string requested_name, int input_mode) {
    HRESULT hr = CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);
    const bool com_ok = SUCCEEDED(hr);
    g_asio.thread_id.store(GetCurrentThreadId());

    auto fail = [&](const std::string& msg) {
        g_asio.init_error = msg;
        g_asio.init_ok.store(false);
        g_asio.init_done.store(true);
        if (g_asio.driver) {
            g_asio.driver->Release();
            g_asio.driver = nullptr;
        }
        if (g_asio.hwnd) {
            DestroyWindow(g_asio.hwnd);
            g_asio.hwnd = nullptr;
        }
        if (com_ok) CoUninitialize();
    };

    auto drivers = enumerate_drivers();
    if (drivers.empty()) {
        fail("No 64-bit ASIO drivers installed");
        return;
    }

    int chosen = -1;
    if (!requested_name.empty()) {
        for (size_t i = 0; i < drivers.size(); i++) {
            if (_stricmp(drivers[i].name.c_str(), requested_name.c_str()) == 0 ||
                drivers[i].name.find(requested_name) != std::string::npos) {
                chosen = static_cast<int>(i);
                break;
            }
        }
    }
    if (chosen < 0) {
        /* Prefer Behringer if present, otherwise first valid x64 driver */
        for (size_t i = 0; i < drivers.size(); i++) {
            std::string lo = drivers[i].name;
            std::transform(lo.begin(), lo.end(), lo.begin(), ::tolower);
            if (lo.find("behringer") != std::string::npos) {
                chosen = static_cast<int>(i);
                break;
            }
        }
        if (chosen < 0) chosen = 0;
    }

    const AsioDriverEntry& entry = drivers[chosen];
    g_asio.active_name = entry.name;
    g_asio.dsp = dsp;
    g_asio.input_mode.store(input_mode);

    /* Hidden window for ASIO COM init & Control Panel */
    g_asio.hwnd = CreateWindowExA(0, "STATIC", "Ampero2ASIO", 0, 0, 0, 0, 0, HWND_MESSAGE, nullptr, GetModuleHandleA(nullptr), nullptr);

    IASIO* drv = nullptr;
    hr = CoCreateInstance(entry.clsid, nullptr, CLSCTX_INPROC_SERVER, entry.clsid, reinterpret_cast<void**>(&drv));
    if (FAILED(hr) || !drv) {
        char buf[128];
        std::snprintf(buf, sizeof(buf), "CoCreateInstance(%s) failed: HRESULT 0x%08lX", entry.name.c_str(), static_cast<unsigned long>(hr));
        fail(buf);
        return;
    }
    g_asio.driver = drv;

    if (!drv->init(g_asio.hwnd)) {
        char emsg[256] = {};
        drv->getErrorMessage(emsg);
        fail(std::string("ASIO init failed (") + entry.name + "): " + (emsg[0] ? emsg : "device not connected or busy"));
        return;
    }

    long in_ch = 0, out_ch = 0;
    if (drv->getChannels(&in_ch, &out_ch) != ASE_OK || out_ch < 1) {
        fail("ASIO getChannels failed or no output channels");
        return;
    }
    g_asio.num_in_ch = in_ch;
    g_asio.num_out_ch = out_ch;
    g_asio.used_in_ch = std::min(2L, in_ch);
    g_asio.used_out_ch = std::min(2L, out_ch);

    long min_sz = 0, max_sz = 0, pref_sz = 128, gran = 0;
    if (drv->getBufferSize(&min_sz, &max_sz, &pref_sz, &gran) != ASE_OK || pref_sz <= 0) {
        fail("ASIO getBufferSize failed");
        return;
    }
    g_asio.buf_size = pref_sz;

    /* Negotiate sample rate: prefer 48000, else keep current, else 44100 */
    ASIOSampleRate cur_sr = 0.0;
    drv->getSampleRate(&cur_sr);
    if (cur_sr != 48000.0 && drv->canSampleRate(48000.0) == ASE_OK) {
        if (drv->setSampleRate(48000.0) == ASE_OK) {
            cur_sr = 48000.0;
        }
    }
    if (cur_sr < 8000.0) {
        if (drv->canSampleRate(44100.0) == ASE_OK && drv->setSampleRate(44100.0) == ASE_OK) {
            cur_sr = 44100.0;
        } else {
            cur_sr = 48000.0;
        }
    }
    g_asio.sample_rate = cur_sr;
    if (dsp) {
        ampero_dsp_set_sample_rate(dsp, static_cast<float>(cur_sr));
    }

    const long total_ch = g_asio.used_in_ch + g_asio.used_out_ch;
    g_asio.buf_infos.assign(total_ch, ASIOBufferInfo{});
    g_asio.in_types.assign(g_asio.used_in_ch, ASIOSTInt16LSB);
    g_asio.out_types.assign(g_asio.used_out_ch, ASIOSTInt16LSB);

    for (long c = 0; c < g_asio.used_in_ch; c++) {
        g_asio.buf_infos[c].isInput = 1;
        g_asio.buf_infos[c].channelNum = c;
    }
    for (long c = 0; c < g_asio.used_out_ch; c++) {
        g_asio.buf_infos[g_asio.used_in_ch + c].isInput = 0;
        g_asio.buf_infos[g_asio.used_in_ch + c].channelNum = c;
    }

    ASIOError err = drv->createBuffers(g_asio.buf_infos.data(), total_ch, g_asio.buf_size, &g_callbacks);
    if (err != ASE_OK) {
        char buf[128];
        std::snprintf(buf, sizeof(buf), "ASIO createBuffers failed: %ld", err);
        fail(buf);
        return;
    }

    for (long c = 0; c < g_asio.used_in_ch; c++) {
        ASIOChannelInfo ci{};
        ci.channel = c;
        ci.isInput = 1;
        if (drv->getChannelInfo(&ci) == ASE_OK) g_asio.in_types[c] = ci.type;
    }
    for (long c = 0; c < g_asio.used_out_ch; c++) {
        ASIOChannelInfo ci{};
        ci.channel = c;
        ci.isInput = 0;
        if (drv->getChannelInfo(&ci) == ASE_OK) g_asio.out_types[c] = ci.type;
    }

    long ilat = 0, olat = 0;
    drv->getLatencies(&ilat, &olat);
    g_asio.in_latency = ilat;
    g_asio.out_latency = olat;
    g_asio.supports_output_ready = (drv->outputReady() == ASE_OK);

    g_asio.in_interleaved.assign(static_cast<size_t>(g_asio.buf_size) * 2, 0.0f);
    g_asio.out_interleaved.assign(static_cast<size_t>(g_asio.buf_size) * 2, 0.0f);

    g_asio.running.store(true);
    err = drv->start();
    if (err != ASE_OK) {
        g_asio.running.store(false);
        drv->disposeBuffers();
        char buf[128];
        std::snprintf(buf, sizeof(buf), "ASIO start failed: %ld", err);
        fail(buf);
        return;
    }

    g_asio.init_error.clear();
    g_asio.init_ok.store(true);
    g_asio.init_done.store(true);

    /* Win32 STA message pump (handles control panel & clean shutdown) */
    MSG msg;
    while (GetMessageA(&msg, nullptr, 0, 0) > 0) {
        if (msg.message == WM_ASIO_OPEN_CP) {
            if (g_asio.driver) g_asio.driver->controlPanel();
        } else if (msg.message == WM_ASIO_STOP) {
            break;
        } else {
            TranslateMessage(&msg);
            DispatchMessageA(&msg);
        }
    }

    g_asio.running.store(false);
    if (g_asio.driver) {
        g_asio.driver->stop();
        g_asio.driver->disposeBuffers();
        g_asio.driver->Release();
        g_asio.driver = nullptr;
    }
    if (g_asio.hwnd) {
        DestroyWindow(g_asio.hwnd);
        g_asio.hwnd = nullptr;
    }
    g_asio.thread_id.store(0);
    if (com_ok) CoUninitialize();
}

} /* anonymous namespace */

extern "C" {

AMPERO_API int ampero_asio_get_driver_count(void) {
    return static_cast<int>(enumerate_drivers().size());
}

AMPERO_API int ampero_asio_get_driver_name(int idx, char* buf, int buf_len) {
    auto drvs = enumerate_drivers();
    if (idx < 0 || idx >= static_cast<int>(drvs.size())) return 0;
    copy_cstr(buf, buf_len, drvs[idx].name);
    return 1;
}

AMPERO_API int ampero_asio_start(ampero_dsp_t* dsp, const char* driver_name,
                                 int input_mode, char* err_buf, int err_len) {
    std::lock_guard<std::mutex> lk(g_asio.api_mtx);
    if (g_asio.worker.joinable()) {
        DWORD tid = g_asio.thread_id.load();
        if (tid) PostThreadMessageA(tid, WM_ASIO_STOP, 0, 0);
        g_asio.worker.join();
    }
    g_asio.init_done.store(false);
    g_asio.init_ok.store(false);
    g_asio.init_error.clear();

    std::string req = driver_name ? driver_name : "";
    g_asio.worker = std::thread(asio_worker_main, dsp, req, input_mode);

    while (!g_asio.init_done.load()) {
        Sleep(5);
    }
    if (!g_asio.init_ok.load()) {
        if (g_asio.worker.joinable()) g_asio.worker.join();
        copy_cstr(err_buf, err_len, g_asio.init_error);
        return 0;
    }
    copy_cstr(err_buf, err_len, "");
    return 1;
}

AMPERO_API void ampero_asio_stop(void) {
    std::lock_guard<std::mutex> lk(g_asio.api_mtx);
    if (g_asio.worker.joinable()) {
        DWORD tid = g_asio.thread_id.load();
        if (tid) {
            PostThreadMessageA(tid, WM_ASIO_STOP, 0, 0);
        } else {
            g_asio.running.store(false);
        }
        g_asio.worker.join();
    }
}

AMPERO_API int ampero_asio_is_running(void) {
    return g_asio.running.load() ? 1 : 0;
}

AMPERO_API int ampero_asio_open_control_panel(void) {
    DWORD tid = g_asio.thread_id.load();
    if (!g_asio.running.load() || !tid) return 0;
    return PostThreadMessageA(tid, WM_ASIO_OPEN_CP, 0, 0) ? 1 : 0;
}

AMPERO_API int ampero_asio_get_info(char* name_buf, int name_len,
                                    double* sr_out, int* buf_size_out,
                                    int* in_lat_out, int* out_lat_out,
                                    int* in_ch_out, int* out_ch_out) {
    if (!g_asio.running.load()) return 0;
    copy_cstr(name_buf, name_len, g_asio.active_name);
    if (sr_out)       *sr_out = g_asio.sample_rate;
    if (buf_size_out) *buf_size_out = static_cast<int>(g_asio.buf_size);
    if (in_lat_out)   *in_lat_out = static_cast<int>(g_asio.in_latency);
    if (out_lat_out)  *out_lat_out = static_cast<int>(g_asio.out_latency);
    if (in_ch_out)    *in_ch_out = static_cast<int>(g_asio.num_in_ch);
    if (out_ch_out)   *out_ch_out = static_cast<int>(g_asio.num_out_ch);
    return 1;
}

AMPERO_API void ampero_asio_set_input_mode(int mode) {
    g_asio.input_mode.store(std::max(0, std::min(3, mode)));
}

AMPERO_API void ampero_asio_set_test_di(int enabled, const float* mono_buf, int num_samples) {
    std::lock_guard<std::mutex> lk(g_asio.di_mtx);
    if (enabled && mono_buf && num_samples > 0) {
        g_asio.di_buf.assign(mono_buf, mono_buf + num_samples);
        g_asio.di_pos = 0;
        g_asio.di_enabled.store(true);
    } else {
        g_asio.di_enabled.store(false);
    }
}

AMPERO_API void ampero_asio_get_meters(float* in_l, float* in_r, float* out_l, float* out_r) {
    if (in_l)  *in_l  = g_asio.pk_in_l.load(std::memory_order_relaxed);
    if (in_r)  *in_r  = g_asio.pk_in_r.load(std::memory_order_relaxed);
    if (out_l) *out_l = g_asio.pk_out_l.load(std::memory_order_relaxed);
    if (out_r) *out_r = g_asio.pk_out_r.load(std::memory_order_relaxed);
}

} /* extern "C" */

#else /* !_WIN32 */

extern "C" {
AMPERO_API int  ampero_asio_get_driver_count(void) { return 0; }
AMPERO_API int  ampero_asio_get_driver_name(int, char*, int) { return 0; }
AMPERO_API int  ampero_asio_start(ampero_dsp_t*, const char*, int, char* err_buf, int err_len) {
    if (err_buf && err_len > 0) err_buf[0] = '\0';
    return 0;
}
AMPERO_API void ampero_asio_stop(void) {}
AMPERO_API int  ampero_asio_is_running(void) { return 0; }
AMPERO_API int  ampero_asio_open_control_panel(void) { return 0; }
AMPERO_API int  ampero_asio_get_info(char*, int, double*, int*, int*, int*, int*, int*) { return 0; }
AMPERO_API void ampero_asio_set_input_mode(int) {}
AMPERO_API void ampero_asio_set_test_di(int, const float*, int) {}
AMPERO_API void ampero_asio_get_meters(float*, float*, float*, float*) {}
}

#endif
