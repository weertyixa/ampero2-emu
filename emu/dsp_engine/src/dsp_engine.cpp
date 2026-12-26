#include "dsp_api.h"
#include "dubshift_adapters.h"
#include "ir_convolver.h"
#include "nam_engine.h"
#include "extra_fx.h"

#include <algorithm>
#include <array>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <mutex>
#include <regex>
#include <string>
#include <vector>

#if defined(_M_X64) || defined(_M_IX86) || defined(__x86_64__) || defined(__i386__)
#  include <xmmintrin.h>
#  include <pmmintrin.h>
#  define AMPERO_HAS_SSE 1
#else
#  define AMPERO_HAS_SSE 0
#endif

namespace {

/* RAII FTZ/DAZ guard to eliminate x86 denormal stalls inside real-time DSP loops */
struct DenormalGuard {
#if AMPERO_HAS_SSE
    unsigned int prev_mxcsr;
    DenormalGuard() {
        prev_mxcsr = _mm_getcsr();
        _mm_setcsr(prev_mxcsr | 0x8040u); /* FTZ (bit 15) + DAZ (bit 6) */
    }
    ~DenormalGuard() {
        _mm_setcsr(prev_mxcsr);
    }
#else
    DenormalGuard() = default;
    ~DenormalGuard() = default;
#endif
};

static inline float sanitize_sample(float x, float clamp_lim = 4.0f) {
    if (!std::isfinite(x)) return 0.0f;
    if (x > clamp_lim) return clamp_lim;
    if (x < -clamp_lim) return -clamp_lim;
    return x;
}

static inline std::string join_path(const std::string& a, const std::string& b) {
    if (a.empty()) return b;
    char back = a.back();
    if (back == '/' || back == '\\') return a + b;
    return a + "/" + b;
}

static inline bool file_exists(const std::string& path) {
    std::ifstream ifs(path, std::ios::binary);
    return static_cast<bool>(ifs);
}

static inline void copy_cstr(char* dst, int dst_len, const std::string& src) {
    if (!dst || dst_len <= 0) return;
    size_t n = std::min(src.size(), static_cast<size_t>(dst_len - 1));
    if (n > 0) std::memcpy(dst, src.data(), n);
    dst[n] = '\0';
}

enum BackendType {
    BACKEND_EMPTY = 0,
    BACKEND_DUBSHIFT,
    BACKEND_IR,
    BACKEND_NAM,
    BACKEND_DYN,
    BACKEND_EQ10,
    BACKEND_PEQ4,
    BACKEND_DELAY,
    BACKEND_REVERB,
    BACKEND_PITCH,
    BACKEND_VOL
};

struct SlotState {
    uint32_t eff_id = 0xFFFFFFFFu;
    bool bypassed = true;
    int chain_id = 0; /* 0 = Chain A, 1 = Chain B */
    float params[AMPERO_MAX_PARAMS] = {};
    BackendType backend = BACKEND_EMPTY;
    std::string backend_name = "empty";

    /* Backends (kept owned per slot; only active one runs) */
    ds_instance_t* ds = nullptr;
    ampero::IRConvolver conv;
    ampero::NamEngine nam;
    ampero::DynamicsFX dyn;
    ampero::GraphicEQ10 eq10;
    ampero::ParametricEQ4 peq4;
    ampero::StereoDelay delay;
    ampero::StereoFDNReverb rev;
    ampero::PitchShifter pitch;
    ampero::VolumePanFX vol;

    /* IR/NAM metadata */
    int loaded_sharc_ir = -1;
    std::string loaded_file;

    SlotState() = default;
    ~SlotState() {
        if (ds) {
            ds_instance_destroy(ds);
            ds = nullptr;
        }
    }
    SlotState(const SlotState&) = delete;
    SlotState& operator=(const SlotState&) = delete;
};

static constexpr uint32_t kEmptyEffId = 0xFFFFFFFFu;

static inline bool is_valid_eff(uint32_t eff_id) {
    return eff_id != kEmptyEffId;
}

static inline int eff_cat(uint32_t eff_id) {
    return static_cast<int>((eff_id >> 24) & 0xFFu);
}

static inline int eff_alg(uint32_t eff_id) {
    return static_cast<int>(eff_id & 0x00FFFFFFu);
}

} /* anonymous namespace */

struct ampero_dsp {
    std::mutex mutex;
    float sample_rate = 48000.0f;
    std::string assets_dir;
    std::string extracted_irs_dir;
    std::string last_error;

    /* Extracted SHARC+ cabinet IR bank (float32 LE, ir_len floats per IR) */
    std::vector<float> sharc_ir_data;
    int sharc_ir_len = 384;
    int sharc_ir_count = 0;
    float sharc_ir_sr = 48000.0f;

    /* Extracted factory WAV IR paths mapped by effect_alg_id (60..89) */
    std::vector<std::pair<int, std::string>> factory_ir_wavs;

    /* Routing state */
    int route_mode = AMPERO_ROUTE_SERIES;
    int split_point = 6;
    float mix_a = 1.0f;
    float mix_b = 1.0f;
    float pan_a = 0.0f;
    float pan_b = 0.0f;
    float level_a = 1.0f;
    float level_b = 1.0f;
    int slot_order[AMPERO_NUM_SLOTS] = { 0,1,2,3,4,5,6,7,8,9,10,11 };

    /* Master / Global */
    float master_volume = 1.0f;
    float bpm = 120.0f;
    bool tuner_enabled = true;
    bool tuner_mute = false;

    /* Signal chain slots */
    SlotState slots[AMPERO_NUM_SLOTS];

    /* Global auxiliary engines */
    ampero::DrumMachine drums;
    ampero::StereoLooper looper;
    ampero::YinTuner tuner;

    /* Meters (smoothed RMS + decaying peak) */
    float in_rms_l = 0.0f, in_rms_r = 0.0f;
    float in_pk_l = 0.0f, in_pk_r = 0.0f;
    float out_rms_l = 0.0f, out_rms_r = 0.0f;
    float out_pk_l = 0.0f, out_pk_r = 0.0f;

    /* CPU load estimate (0.0 .. 1.0+) */
    float cpu_load = 0.0f;

    /* Pre-allocated scratch buffers for AMPERO_BLOCK_SIZE internal processing */
    float blk_l[AMPERO_BLOCK_SIZE] = {};
    float blk_r[AMPERO_BLOCK_SIZE] = {};
    float blk_a_l[AMPERO_BLOCK_SIZE] = {};
    float blk_a_r[AMPERO_BLOCK_SIZE] = {};
    float blk_b_l[AMPERO_BLOCK_SIZE] = {};
    float blk_b_r[AMPERO_BLOCK_SIZE] = {};
    float blk_in_l[AMPERO_BLOCK_SIZE] = {};
    float blk_in_r[AMPERO_BLOCK_SIZE] = {};
};

/* ============================================================================
 * Internal helpers
 * ============================================================================ */
static void load_sharc_assets(ampero_dsp_t* dsp) {
    if (!dsp || dsp->assets_dir.empty()) return;

    std::string manifest_path = join_path(dsp->assets_dir, "manifest.json");
    std::string cab_bin_path  = join_path(dsp->assets_dir, "sharc_cab_irs.bin");
    std::string drum_bin_path = join_path(dsp->assets_dir, "drum_kit.bin");

    /* Parse cab_irs metadata from manifest.json */
    dsp->sharc_ir_len = 384;
    dsp->sharc_ir_count = 0;
    dsp->sharc_ir_sr = 48000.0f;

    if (file_exists(manifest_path)) {
        std::ifstream mifs(manifest_path);
        std::string mtext((std::istreambuf_iterator<char>(mifs)), std::istreambuf_iterator<char>());

        std::smatch m;
        if (std::regex_search(mtext, m, std::regex(R"(\"ir_length_samples\"\s*:\s*(\d+))"))) {
            dsp->sharc_ir_len = std::max(1, std::stoi(m[1].str()));
        }
        if (std::regex_search(mtext, m, std::regex(R"(\"total_count\"\s*:\s*(\d+))"))) {
            dsp->sharc_ir_count = std::max(0, std::stoi(m[1].str()));
        }
        if (std::regex_search(mtext, m, std::regex(R"(\"sample_rate_hz\"\s*:\s*(\d+))"))) {
            dsp->sharc_ir_sr = static_cast<float>(std::max(8000, std::stoi(m[1].str())));
        }
    }

    if (file_exists(cab_bin_path)) {
        std::ifstream bifs(cab_bin_path, std::ios::binary | std::ios::ate);
        std::streamsize sz = bifs.tellg();
        bifs.seekg(0, std::ios::beg);
        if (sz > 0 && dsp->sharc_ir_len > 0) {
            size_t total_floats = static_cast<size_t>(sz / static_cast<std::streamsize>(sizeof(float)));
            dsp->sharc_ir_data.resize(total_floats);
            if (bifs.read(reinterpret_cast<char*>(dsp->sharc_ir_data.data()),
                          static_cast<std::streamsize>(total_floats * sizeof(float)))) {
                int count_from_file = static_cast<int>(total_floats / static_cast<size_t>(dsp->sharc_ir_len));
                if (dsp->sharc_ir_count <= 0 || dsp->sharc_ir_count > count_from_file) {
                    dsp->sharc_ir_count = count_from_file;
                }
            } else {
                dsp->sharc_ir_data.clear();
                dsp->sharc_ir_count = 0;
            }
        }
    }

    /* Load 13-sample drum kit */
    if (file_exists(drum_bin_path) && file_exists(manifest_path)) {
        dsp->drums.load_drum_kit(drum_bin_path, manifest_path);
    }

    /* Discover firmware/extracted_irs/ directory relative to assets_dir */
    const std::string candidates[] = {
        join_path(dsp->assets_dir, "../../../firmware/extracted_irs"),
        join_path(dsp->assets_dir, "../../firmware/extracted_irs"),
        join_path(dsp->assets_dir, "extracted_irs"),
        "firmware/extracted_irs"
    };
    dsp->factory_ir_wavs.clear();
    for (const auto& dir : candidates) {
        std::string ir_manifest = join_path(dir, "manifest.json");
        if (!file_exists(ir_manifest)) continue;
        dsp->extracted_irs_dir = dir;
        std::ifstream ifs(ir_manifest);
        std::string text((std::istreambuf_iterator<char>(ifs)), std::istreambuf_iterator<char>());
        std::regex re(R"(\"effect_alg_id\"\s*:\s*(\d+)[\s\S]*?\"filename\"\s*:\s*\"([^\"]+)\")");
        auto begin = std::sregex_iterator(text.begin(), text.end(), re);
        auto end = std::sregex_iterator();
        for (auto it = begin; it != end; ++it) {
            int alg_id = std::stoi((*it)[1].str());
            std::string fname = (*it)[2].str();
            std::string full = join_path(dir, fname);
            if (file_exists(full)) {
                dsp->factory_ir_wavs.emplace_back(alg_id, full);
            }
        }
        break;
    }
}

static std::string find_factory_ir_wav(const ampero_dsp_t* dsp, int alg_id) {
    if (!dsp) return {};
    for (const auto& kv : dsp->factory_ir_wavs) {
        if (kv.first == alg_id) return kv.second;
    }
    return {};
}

static bool load_sharc_ir_into_slot(ampero_dsp_t* dsp, int ir_index, int slot_idx) {
    if (!dsp || slot_idx < 0 || slot_idx >= AMPERO_NUM_SLOTS) return false;
    if (dsp->sharc_ir_count <= 0 || dsp->sharc_ir_data.empty()) {
        dsp->last_error = "SHARC+ cab IR bank not loaded";
        return false;
    }
    int idx = ir_index % dsp->sharc_ir_count;
    if (idx < 0) idx += dsp->sharc_ir_count;
    size_t offset = static_cast<size_t>(idx) * static_cast<size_t>(dsp->sharc_ir_len);
    if (offset + static_cast<size_t>(dsp->sharc_ir_len) > dsp->sharc_ir_data.size()) {
        dsp->last_error = "SHARC+ cab IR index out of bounds";
        return false;
    }
    SlotState& s = dsp->slots[slot_idx];
    s.conv.set_sample_rate(dsp->sample_rate);
    bool ok = s.conv.load_ir(dsp->sharc_ir_data.data() + offset, dsp->sharc_ir_len, dsp->sharc_ir_sr);
    if (ok) {
        s.loaded_sharc_ir = idx;
        s.loaded_file.clear();
        if (s.backend == BACKEND_DUBSHIFT && s.ds) {
            ds_instance_destroy(s.ds);
            s.ds = nullptr;
        }
        s.backend = BACKEND_IR;
        char buf[64];
        std::snprintf(buf, sizeof(buf), "ir:sharc_cab[%d]", idx);
        s.backend_name = buf;
    }
    return ok;
}

static void apply_slot_params_internal(ampero_dsp_t* dsp, SlotState& s) {
    int cat = eff_cat(s.eff_id);
    int alg = eff_alg(s.eff_id);

    switch (s.backend) {
        case BACKEND_DUBSHIFT: {
            if (!s.ds) break;
            const ds_mod_info_t* info = ds_get_module_info(ds_instance_get_mod_id(s.ds));
            if (!info) break;
            const int n = std::min(static_cast<int>(info->nparam), AMPERO_MAX_PARAMS);
            const bool is_amp = (cat == 0x07 || cat == 0x08);
            for (int i = 0; i < n; i++) {
                float v = s.params[i];
                if (!std::isfinite(v)) continue;
                const ds_param_info_t& pr = info->params[i];
                /* Preserve module's musical default when param wasn't supplied (sentinel < 0) */
                if (v < -900.0f) {
                    ds_instance_set_param(s.ds, i, pr.def);
                    continue;
                }
                /* Unit FX_U_DB (3): Hotone 0..100 maps around 0 dB (50 -> 0 dB, never -9 dB!) */
                if (pr.unit == 3 && pr.lo < 0.0f && pr.hi > 0.0f) {
                    float db = (std::max(0.0f, std::min(100.0f, v)) - 50.0f) * 0.24f;
                    ds_instance_set_param(s.ds, i, std::max(pr.lo, std::min(pr.hi, db)));
                    continue;
                }
                float norm = std::max(0.0f, std::min(1.0f, v * 0.01f));
                /* Ensure amp Master/Volume stay in audible musical range */
                if (is_amp && std::strncmp(pr.name, "Master", 6) == 0 && norm < 0.35f) {
                    norm = 0.55f;
                }
                ds_instance_set_param_norm(s.ds, i, norm);
            }
            break;
        }
        case BACKEND_IR: {
            /* Factory CAB/IR slots: [0]=type, [1]=level/blend, [2]=volume(50=unity), [3]=low_cut_hz, [4]=high_cut_hz */
            float low_cut = 25.0f;
            float high_cut = 16000.0f;
            float gain = 1.0f;
            if (s.params[3] >= 18.0f && s.params[3] <= 20001.0f) {
                low_cut = std::max(20.0f, std::min(s.params[3], 8000.0f));
            }
            if (s.params[4] >= 100.0f && s.params[4] <= 20001.0f) {
                high_cut = std::max(500.0f, std::min(s.params[4], 20000.0f));
            }
            if (s.params[2] >= 0.0f && s.params[2] <= 100.0f) {
                gain = std::max(0.0f, std::min(s.params[2] / 50.0f, 2.0f));
            }
            /* Compensate slight attenuation of factory cab IRs */
            if (cat == 0x09) gain *= 1.0f;
            s.conv.set_tone(low_cut, high_cut, gain);
            break;
        }
        case BACKEND_DYN: {
            bool is_gate = (alg == 27 || alg == 28 || alg == 29 || (alg >= 20 && alg <= 35));
            bool is_lim  = (alg >= 15 && alg < 20);
            if (is_gate) {
                s.dyn.set_mode(ampero::DynamicsFX::NoiseGate);
                /* Map 0..100 to -85..-25 dB so normal guitar signals pass cleanly */
                float thresh = -85.0f + std::max(0.0f, std::min(s.params[0], 100.0f)) * 0.60f;
                float att = 0.5f + std::max(0.0f, std::min(s.params[1], 100.0f)) * 0.2f;
                float rel = 20.0f + std::max(0.0f, std::min(s.params[2], 100.0f)) * 3.0f;
                s.dyn.set_params(thresh, 10.0f, att, rel, 0.0f, 1.0f);
            } else if (is_lim) {
                s.dyn.set_mode(ampero::DynamicsFX::Limiter);
                float thresh = -24.0f + std::max(0.0f, std::min(s.params[0], 100.0f)) * 0.24f;
                float makeup = (std::max(0.0f, std::min(s.params[1], 100.0f)) - 50.0f) * 0.2f;
                s.dyn.set_params(thresh, 20.0f, 1.0f, 80.0f, makeup, 1.0f);
            } else {
                s.dyn.set_mode(ampero::DynamicsFX::Compressor);
                float thresh = -40.0f + std::max(0.0f, std::min(s.params[0], 100.0f)) * 0.30f;
                float ratio = 1.5f + std::max(0.0f, std::min(s.params[1], 100.0f)) * 0.08f;
                float makeup = (std::max(0.0f, std::min(s.params[2], 100.0f)) - 40.0f) * 0.12f;
                float mix = (s.params[3] > 0.0f && s.params[3] <= 100.0f) ? s.params[3] * 0.01f : 1.0f;
                s.dyn.set_params(thresh, ratio, 8.0f, 120.0f, makeup, mix);
            }
            break;
        }
        case BACKEND_EQ10: {
            for (int b = 0; b < 10; b++) {
                float db = std::isfinite(s.params[b]) ? std::max(-12.0f, std::min(s.params[b], 12.0f)) : 0.0f;
                s.eq10.set_band_db(b, db);
            }
            float lvl_db = 0.0f;
            if (std::isfinite(s.params[10]) && s.params[10] >= -12.0f && s.params[10] <= 12.0f) {
                lvl_db = s.params[10];
            }
            s.eq10.set_level_db(lvl_db);
            break;
        }
        case BACKEND_PEQ4: {
            /* Default musical 4-band frequencies; apply gain offsets from params[0..3] safely */
            static constexpr float kDefFreq[4] = { 120.0f, 500.0f, 2200.0f, 6500.0f };
            static constexpr float kDefQ[4]    = { 0.707f, 1.2f, 1.2f, 0.707f };
            for (int b = 0; b < 4; b++) {
                float db = 0.0f;
                if (std::isfinite(s.params[b])) {
                    if (std::fabs(s.params[b]) <= 15.0f) {
                        db = s.params[b];
                    } else if (s.params[b] >= 0.0f && s.params[b] <= 100.0f) {
                        db = (s.params[b] - 50.0f) * 0.24f;
                    }
                }
                s.peq4.set_band(b, kDefFreq[b], kDefQ[b], db);
            }
            s.peq4.set_level_db(0.0f);
            break;
        }
        case BACKEND_DELAY: {
            auto p_valid = [&](int idx) -> bool {
                return idx >= 0 && idx < AMPERO_MAX_PARAMS && std::isfinite(s.params[idx]) && s.params[idx] > -900.0f;
            };
            auto subdiv_to_beats = [](float v) -> float {
                static constexpr float kBeats[11] = {
                    0.25f, 0.3333333f, 0.5f, 0.6666667f, 0.75f,
                    1.0f, 1.3333333f, 1.5f, 2.0f, 3.0f, 4.0f
                };
                int idx = std::max(0, std::min(10, static_cast<int>(std::lround(v))));
                return kBeats[idx];
            };

            const float bpm_safe = dsp ? std::max(30.0f, std::min(dsp->bpm, 300.0f)) : 120.0f;
            const float beat_ms = 60000.0f / bpm_safe;

            float mix = p_valid(0) ? std::max(0.0f, std::min(s.params[0], 100.0f)) * 0.01f : 0.35f;
            float fb_l = p_valid(2) ? std::max(-100.0f, std::min(s.params[2], 100.0f)) * 0.01f : 0.35f;
            float fb_r = fb_l;
            float time_raw_l = p_valid(1) ? s.params[1] : 400.0f;
            float time_raw_r = time_raw_l;
            float time_r_ratio = 1.0f;
            float spread = 1.0f;
            float level = 1.0f;

            /* Mode-specific voicing defaults */
            float tone_hz = 10000.0f;
            float hp_hz = 40.0f;
            float mod_depth = 0.0f;
            float mod_rate_hz = 0.7f;
            if (alg == 0x1A || alg == 0x1B || alg == 0x1C || alg == 0x1D ||
                alg == 0x0D || alg == 0x0E || alg == 0x10 || alg == 0x11 || alg == 0x12 || alg == 0) {
                tone_hz = 2800.0f; hp_hz = 60.0f; mod_depth = 0.15f; mod_rate_hz = 0.6f;
            } else if (alg == 0x20 || alg == 0x21 || alg == 0x29 || alg == 3) {
                tone_hz = 3500.0f; hp_hz = 80.0f; mod_depth = 0.35f; mod_rate_hz = 0.75f;
            } else if (alg == 0x23 || alg == 1) {
                tone_hz = 6500.0f; hp_hz = 50.0f; mod_depth = 0.0f;
            } else if (alg == 0x24 || alg == 0x25 || alg == 0x26 || alg == 0x27 ||
                       alg == 0x2A || alg == 0x2E || alg == 0x32 || alg == 0x33 || alg == 0x34) {
                tone_hz = 6000.0f; hp_hz = 60.0f; mod_depth = 0.40f; mod_rate_hz = 0.9f;
            }

            int sync_l_idx = -1, sync_r_idx = -1, trail_idx = -1, level_idx = -1;
            int time_r_pct_idx = -1, spread_idx = -1, tone_idx = -1, mod_idx = -1, rate_idx = -1;
            bool dual_independent_r = false;

            switch (alg) {
                case 0x1A: case 0x1C: case 0x1E: case 0x28: /* Mono standard */
                    level_idx = 3; sync_l_idx = 4; trail_idx = 5;
                    break;
                case 0x1B: case 0x1D: case 0x1F: case 0x23: /* Stereo standard & Ping-Pong */
                    time_r_pct_idx = 3; spread_idx = 4; level_idx = 5; sync_l_idx = 6; trail_idx = 7;
                    break;
                case 0x35: case 0x0D: case 0x0E: case 0x10: case 0x11: case 0x12: /* 5-param */
                    sync_l_idx = 3; trail_idx = 4;
                    break;
                case 0x20: /* Tape M */
                    mod_idx = 3; level_idx = 7; sync_l_idx = 8; trail_idx = 9;
                    break;
                case 0x21: /* Tape S */
                    time_r_pct_idx = 3; spread_idx = 4; mod_idx = 5; level_idx = 9; sync_l_idx = 10; trail_idx = 11;
                    break;
                case 0x22: /* Dual Delay */
                    dual_independent_r = true;
                    if (p_valid(4)) time_raw_r = s.params[4];
                    if (p_valid(5)) fb_r = std::max(-100.0f, std::min(s.params[5], 100.0f)) * 0.01f;
                    if (p_valid(7)) hp_hz = std::max(40.0f, std::min(s.params[7], 1000.0f));
                    if (p_valid(8)) tone_hz = std::max(1000.0f, std::min(s.params[8], 16000.0f));
                    level_idx = 9; sync_l_idx = 10; sync_r_idx = 11; trail_idx = 12;
                    break;
                case 0x24: case 0x25: /* Sweep / Tremolo */
                    rate_idx = 3; mod_idx = 4; level_idx = 5; sync_l_idx = 6; trail_idx = 8;
                    break;
                case 0x26: case 0x27: /* Lo-Fi / Ring */
                    level_idx = 5; sync_l_idx = 6; trail_idx = 7;
                    break;
                case 0x29: /* Vintage Rack */
                    mod_idx = 3; tone_idx = 4; sync_l_idx = 5; trail_idx = 6;
                    break;
                case 0x2A: case 0x2E: /* Ambience 1/2 */
                    level_idx = 3; mod_idx = 4; tone_idx = 5; sync_l_idx = 6; trail_idx = 7;
                    break;
                case 0x2F: case 0x30: /* Infidelay 1/2 */
                    dual_independent_r = true;
                    level_idx = 1;
                    if (p_valid(3)) time_raw_l = s.params[3];
                    if (p_valid(6)) time_raw_r = s.params[6];
                    mod_idx = 15; tone_idx = 16; sync_l_idx = 17; sync_r_idx = 18; trail_idx = 21;
                    break;
                case 0x2C: /* 2290 Mod */
                    rate_idx = 3; mod_idx = 4; level_idx = 8; sync_l_idx = 9; trail_idx = 10;
                    break;
                case 0x2D: /* 2290 Ducker */
                    level_idx = 9; sync_l_idx = 10; trail_idx = 11;
                    break;
                case 0x31: /* Multitap Echo */
                    tone_idx = 3; mod_idx = 5; level_idx = 7; sync_l_idx = 8; trail_idx = 9;
                    break;
                case 0x32: /* Glitch Delay */
                    sync_l_idx = 5; trail_idx = 6;
                    break;
                case 0x33: /* Icy Delay */
                    tone_idx = 3; mod_idx = 4; level_idx = 10; sync_l_idx = 11; trail_idx = 12;
                    break;
                case 0x34: /* Bloodless Delay */
                    level_idx = 10; sync_l_idx = 11; trail_idx = 12;
                    break;
                default:
                    break;
            }

            if (time_r_pct_idx >= 0 && p_valid(time_r_pct_idx)) {
                time_r_ratio = std::max(0.05f, std::min(s.params[time_r_pct_idx], 200.0f)) * 0.01f;
            }
            if (spread_idx >= 0 && p_valid(spread_idx)) {
                spread = std::max(-1.0f, std::min(s.params[spread_idx] * 0.01f, 1.0f));
            }
            if (level_idx >= 0 && p_valid(level_idx)) {
                level = std::max(0.0f, std::min(s.params[level_idx] / 50.0f, 2.0f));
            }
            if (tone_idx >= 0 && p_valid(tone_idx)) {
                float tn = std::max(0.0f, std::min(s.params[tone_idx], 100.0f)) * 0.01f;
                tone_hz = 1000.0f + tn * 11000.0f;
            }
            if (mod_idx >= 0 && p_valid(mod_idx)) {
                mod_depth = std::max(0.0f, std::min(s.params[mod_idx], 100.0f)) * 0.01f;
            }
            if (rate_idx >= 0 && p_valid(rate_idx)) {
                mod_rate_hz = std::max(0.1f, std::min(s.params[rate_idx], 10.0f));
            }

            bool sync_l = (sync_l_idx >= 0 && p_valid(sync_l_idx) && s.params[sync_l_idx] >= 0.5f) ||
                          (time_raw_l >= 0.0f && time_raw_l < 20.0f);
            bool sync_r = dual_independent_r
                        ? ((sync_r_idx >= 0 && p_valid(sync_r_idx) && s.params[sync_r_idx] >= 0.5f) ||
                           (time_raw_r >= 0.0f && time_raw_r < 20.0f))
                        : sync_l;

            float beats_l = 1.0f;
            float beats_r = 1.0f;
            float time_l_ms = 400.0f;
            float time_r_ms = 400.0f;

            if (sync_l) {
                beats_l = subdiv_to_beats(time_raw_l);
                time_l_ms = std::max(20.0f, std::min(beat_ms * beats_l, 4000.0f));
            } else {
                time_l_ms = std::max(20.0f, std::min(time_raw_l, 4000.0f));
                beats_l = time_l_ms / beat_ms;
            }

            if (dual_independent_r) {
                if (sync_r) {
                    beats_r = subdiv_to_beats(time_raw_r);
                    time_r_ms = std::max(20.0f, std::min(beat_ms * beats_r, 4000.0f));
                } else {
                    time_r_ms = std::max(20.0f, std::min(time_raw_r, 4000.0f));
                    beats_r = time_r_ms / beat_ms;
                }
            } else {
                beats_r = beats_l * time_r_ratio;
                time_r_ms = std::max(20.0f, std::min(time_l_ms * time_r_ratio, 4000.0f));
            }

            bool trail = (trail_idx >= 0 && p_valid(trail_idx) && s.params[trail_idx] >= 0.5f);
            s.delay.set_params(mix, time_l_ms, time_r_ms, fb_l, fb_r,
                               tone_hz, hp_hz, mod_depth, mod_rate_hz,
                               spread, level, sync_l, beats_l, beats_r, trail);
            break;
        }
        case BACKEND_REVERB: {
            /* Hotone RVB typical order: [0]=mix, [1]=decay, [2]=damp/tone, [3]=predelay, [4]=level */
            float mix      = std::max(0.0f, std::min(s.params[0], 100.0f)) * 0.007f; /* 0..0.7 */
            float decay    = 0.15f + std::max(0.0f, std::min(s.params[1], 100.0f)) * 0.008f;
            float damp     = 0.15f + std::max(0.0f, std::min(s.params[2], 100.0f)) * 0.0065f;
            float predelay = std::max(0.0f, std::min(s.params[3], 100.0f)) * 0.8f; /* 0..80 ms */
            float tone_hz  = 1800.0f + std::max(0.0f, std::min(s.params[4], 100.0f)) * 90.0f;
            float shim     = (alg % 5 == 4) ? 0.35f : 0.0f;
            s.rev.set_params(decay, damp, predelay, tone_hz, mix, shim);
            break;
        }
        case BACKEND_PITCH: {
            float semi = std::isfinite(s.params[0]) ? s.params[0] : 0.0f;
            if (semi > 24.0f && semi <= 100.0f) semi = (semi - 50.0f) * 0.48f;
            semi = std::max(-24.0f, std::min(semi, 24.0f));
            float mix = (s.params[1] >= 0.0f && s.params[1] <= 100.0f) ? s.params[1] * 0.01f : 0.5f;
            float lvl = (s.params[2] > 0.0f && s.params[2] <= 100.0f) ? s.params[2] / 50.0f : 1.0f;
            s.pitch.set_params(semi, mix, std::min(lvl, 2.0f));
            break;
        }
        case BACKEND_VOL: {
            float v = std::isfinite(s.params[0]) ? s.params[0] : 100.0f;
            float gain = std::max(0.0f, std::min(v * 0.01f, 2.0f));
            float pan = 0.0f;
            if (std::isfinite(s.params[1]) && s.params[1] >= -100.0f && s.params[1] <= 100.0f) {
                if (s.params[1] != 0.0f && std::fabs(s.params[1]) <= 1.0f) {
                    pan = s.params[1];
                } else {
                    pan = (s.params[1] - 50.0f) * 0.02f;
                    if (s.params[1] < 0.0f) pan = s.params[1] * 0.01f;
                }
            }
            s.vol.set_params(gain, std::max(-1.0f, std::min(pan, 1.0f)));
            break;
        }
        default:
            break;
    }
    (void)dsp;
}

static void init_default_params_for_slot(SlotState& s) {
    std::fill(std::begin(s.params), std::end(s.params), 50.0f);
    switch (s.backend) {
        case BACKEND_DUBSHIFT:
            /* Use sentinel -1000 so omitted trailing params keep module's musical defaults (e.g. Vol = 0 dB) */
            std::fill(std::begin(s.params), std::end(s.params), -1000.0f);
            break;
        case BACKEND_IR:
            s.params[0] = 0.0f;
            s.params[1] = 50.0f;
            s.params[2] = 50.0f;     /* unity */
            s.params[3] = 25.0f;     /* low cut Hz */
            s.params[4] = 16000.0f;  /* high cut Hz */
            break;
        case BACKEND_EQ10:
        case BACKEND_PEQ4:
            std::fill(std::begin(s.params), std::end(s.params), 0.0f);
            break;
        case BACKEND_VOL:
            s.params[0] = 100.0f;
            s.params[1] = 50.0f;
            break;
        case BACKEND_DELAY:
            std::fill(std::begin(s.params), std::end(s.params), -1000.0f);
            s.params[0] = 35.0f;  /* Mix */
            s.params[1] = 400.0f; /* Time ms */
            s.params[2] = 35.0f;  /* Feedback */
            break;
        case BACKEND_REVERB:
            s.params[0] = 25.0f;  /* mix */
            s.params[1] = 55.0f;  /* decay */
            s.params[2] = 45.0f;  /* damp */
            s.params[3] = 20.0f;  /* predelay */
            s.params[4] = 65.0f;  /* tone */
            break;
        case BACKEND_PITCH:
            s.params[0] = 0.0f;
            s.params[1] = 50.0f;
            s.params[2] = 50.0f;
            break;
        case BACKEND_DYN:
            s.params[0] = 35.0f;
            s.params[1] = 30.0f;
            s.params[2] = 50.0f;
            s.params[3] = 100.0f;
            break;
        default:
            break;
    }
}

static void assign_dubshift_module(SlotState& s, int ds_mod_id) {
    if (s.ds) {
        ds_instance_destroy(s.ds);
        s.ds = nullptr;
    }
    s.ds = ds_instance_create(ds_mod_id);
    if (s.ds) {
        s.backend = BACKEND_DUBSHIFT;
        const ds_mod_info_t* info = ds_get_module_info(ds_mod_id);
        s.backend_name = std::string("dubshift:") + (info && info->name ? info->name : "unknown");
    } else {
        s.backend = BACKEND_EMPTY;
        s.backend_name = "empty";
    }
}

static void configure_slot_effect(ampero_dsp_t* dsp, int slot_idx, uint32_t eff_id) {
    SlotState& s = dsp->slots[slot_idx];
    if (s.ds) {
        ds_instance_destroy(s.ds);
        s.ds = nullptr;
    }
    s.eff_id = eff_id;
    s.loaded_sharc_ir = -1;
    s.loaded_file.clear();

    if (!is_valid_eff(eff_id)) {
        s.backend = BACKEND_EMPTY;
        s.backend_name = "empty";
        s.bypassed = true;
        return;
    }

    int cat = eff_cat(eff_id);
    int alg = eff_alg(eff_id);

    switch (cat) {
        case 0x00: { /* DYN: Comp / Limiter / Gate */
            s.backend = BACKEND_DYN;
            s.dyn.set_sample_rate(dsp->sample_rate);
            s.dyn.reset();
            if (alg == 27 || alg == 28 || alg == 29 || (alg >= 20 && alg <= 35)) {
                s.dyn.set_mode(ampero::DynamicsFX::NoiseGate);
                s.backend_name = "fx:gate";
            } else if (alg >= 15 && alg < 20) {
                s.dyn.set_mode(ampero::DynamicsFX::Limiter);
                s.backend_name = "fx:limiter";
            } else {
                s.dyn.set_mode(ampero::DynamicsFX::Compressor);
                s.backend_name = "fx:compressor";
            }
            break;
        }
        case 0x01: { /* FREQ / EQ / Filter / Pitch */
            if (alg == 67 || (alg >= 64 && alg <= 70)) {
                s.backend = BACKEND_EQ10;
                s.eq10.set_sample_rate(dsp->sample_rate);
                s.eq10.reset();
                s.backend_name = "fx:eq10";
            } else if (alg == 53 || (alg >= 50 && alg <= 63)) {
                s.backend = BACKEND_PEQ4;
                s.peq4.set_sample_rate(dsp->sample_rate);
                s.peq4.reset();
                s.backend_name = "fx:peq4";
            } else if (alg >= 40 && alg <= 49) {
                s.backend = BACKEND_PITCH;
                s.pitch.set_sample_rate(dsp->sample_rate);
                s.pitch.reset();
                s.backend_name = "fx:pitch";
            } else if (alg >= 10 && alg <= 24) {
                assign_dubshift_module(s, DS_MOD_AUTOWAH);
            } else if (alg >= 25 && alg <= 39) {
                assign_dubshift_module(s, DS_MOD_EQ_PEAK);
            } else {
                s.backend = BACKEND_PEQ4;
                s.peq4.set_sample_rate(dsp->sample_rate);
                s.peq4.reset();
                s.backend_name = "fx:peq4";
            }
            break;
        }
        case 0x02: { /* Synth */
            s.backend = BACKEND_PITCH;
            s.pitch.set_sample_rate(dsp->sample_rate);
            s.pitch.reset();
            s.backend_name = "fx:synth_pitch";
            break;
        }
        case 0x03: { /* DRV: Overdrive / Distortion / Fuzz */
            static constexpr int kDrvMods[5] = {
                DS_MOD_MID_DRIVE, DS_MOD_OPAMP_DIST, DS_MOD_SUSTAIN_FUZZ,
                DS_MOD_SLUDGE_FUZZ, DS_MOD_TITAN_FUZZ
            };
            assign_dubshift_module(s, kDrvMods[alg % 5]);
            break;
        }
        case 0x04: { /* MOD: Chorus / Flanger / Phaser / Vibe / Trem */
            static constexpr int kModMods[7] = {
                DS_MOD_CHORUS, DS_MOD_TRI_CHORUS, DS_MOD_FLANGER,
                DS_MOD_TZ_FLANGER, DS_MOD_PHASER, DS_MOD_VIBE, DS_MOD_TREM_SOFT
            };
            assign_dubshift_module(s, kModMods[alg % 7]);
            break;
        }
        case 0x05: { /* WAH */
            assign_dubshift_module(s, DS_MOD_AUTOWAH);
            break;
        }
        case 0x06: { /* VOL / Routing / FX Loop */
            s.backend = BACKEND_VOL;
            s.vol.reset();
            s.backend_name = "fx:vol";
            break;
        }
        case 0x07:   /* AMP */
        case 0x08: { /* PREAMP */
            int mod_id;
            if (alg < 24)      mod_id = DS_MOD_HIGHWAY_CLEAN;
            else if (alg < 48) mod_id = DS_MOD_CHIME_30;
            else if (alg < 80) mod_id = DS_MOD_TEATIME_800;
            else               mod_id = DS_MOD_RIFT_51;
            assign_dubshift_module(s, mod_id);
            break;
        }
        case 0x09: { /* CAB -> SHARC+ Cab IR bank (or dubshift cab fallback) */
            if (dsp->sharc_ir_count > 0) {
                int ir_idx = (alg * 19) % dsp->sharc_ir_count;
                if (load_sharc_ir_into_slot(dsp, ir_idx, slot_idx)) {
                    break;
                }
            }
            static constexpr int kCabMods[4] = {
                DS_MOD_CAB_1X12_OPEN, DS_MOD_CAB_2X12_CHIME,
                DS_MOD_CAB_4X12_MODERN, DS_MOD_CAB_4X12_VINTAGE
            };
            assign_dubshift_module(s, kCabMods[alg % 4]);
            break;
        }
        case 0x0A: { /* IR -> Factory WAV IRs (alg 60..89) or SHARC+ IR fallback */
            std::string wav = find_factory_ir_wav(dsp, alg);
            if (!wav.empty()) {
                std::string err;
                s.conv.set_sample_rate(dsp->sample_rate);
                if (s.conv.load_wav(wav, err)) {
                    s.backend = BACKEND_IR;
                    s.loaded_file = wav;
                    size_t slash = wav.find_last_of("/\\");
                    std::string base = (slash != std::string::npos) ? wav.substr(slash + 1) : wav;
                    s.backend_name = "ir:wav:" + base;
                    break;
                }
            }
            if (dsp->sharc_ir_count > 0 && load_sharc_ir_into_slot(dsp, alg, slot_idx)) {
                break;
            }
            assign_dubshift_module(s, DS_MOD_CAB_4X12_VINTAGE);
            break;
        }
        case 0x0B: { /* DLY -> Native StereoDelay with canonical Hotone alg mapping */
            s.backend = BACKEND_DELAY;
            s.delay.set_sample_rate(dsp->sample_rate);
            s.delay.reset();
            ampero::StereoDelay::Mode mode = ampero::StereoDelay::Digital;
            const char* dname = "fx:delay:digital";
            switch (alg) {
                case 0x1A: case 0x1B: case 0x1C: case 0x1D:
                case 0x0D: case 0x0E: case 0x10: case 0x11: case 0x12:
                case 0:
                    mode = ampero::StereoDelay::Analog;
                    dname = "fx:delay:analog";
                    break;
                case 0x23:
                case 1:
                    mode = ampero::StereoDelay::PingPong;
                    dname = "fx:delay:pingpong";
                    break;
                case 0x1E: case 0x1F: case 0x35:
                case 0x2C: case 0x2D: case 0x2F: case 0x30: case 0x31:
                case 2:
                    mode = ampero::StereoDelay::Digital;
                    dname = "fx:delay:digital";
                    break;
                case 0x20: case 0x21: case 0x29:
                case 3:
                    mode = ampero::StereoDelay::Tape;
                    dname = "fx:delay:tape";
                    break;
                case 0x22:
                    mode = ampero::StereoDelay::Dual;
                    dname = "fx:delay:dual";
                    break;
                case 0x28:
                    mode = ampero::StereoDelay::Reverse;
                    dname = "fx:delay:reverse";
                    break;
                case 0x24: case 0x25: case 0x26: case 0x27:
                case 0x2A: case 0x2E: case 0x32: case 0x33: case 0x34:
                    mode = ampero::StereoDelay::Modulated;
                    dname = "fx:delay:mod";
                    break;
                default:
                    mode = ampero::StereoDelay::Digital;
                    dname = "fx:delay:digital";
                    break;
            }
            s.delay.set_mode(mode);
            s.backend_name = dname;
            break;
        }
        case 0x0C: { /* RVB */
            s.backend = BACKEND_REVERB;
            s.rev.set_sample_rate(dsp->sample_rate);
            s.rev.reset();
            static constexpr ampero::StereoFDNReverb::Mode kModes[5] = {
                ampero::StereoFDNReverb::Room,
                ampero::StereoFDNReverb::Hall,
                ampero::StereoFDNReverb::Plate,
                ampero::StereoFDNReverb::Spring,
                ampero::StereoFDNReverb::Shimmer
            };
            static constexpr const char* kNames[5] = {
                "fx:reverb:room", "fx:reverb:hall", "fx:reverb:plate",
                "fx:reverb:spring", "fx:reverb:shimmer"
            };
            int m = alg % 5;
            s.rev.set_mode(kModes[m]);
            s.backend_name = kNames[m];
            break;
        }
        case 0x0D: { /* Special */
            assign_dubshift_module(s, DS_MOD_VIBE);
            break;
        }
        case 0x0E: { /* Vocal */
            assign_dubshift_module(s, DS_MOD_EQ_PEAK);
            break;
        }
        case 0x0F: { /* ToneCatch */
            assign_dubshift_module(s, DS_MOD_TEATIME_800);
            s.backend_name = "catch:teatime_fallback";
            break;
        }
        case 0x10: { /* NAM */
            s.backend = BACKEND_NAM;
            s.nam.reset();
            s.backend_name = s.nam.is_loaded() ? ("nam:" + s.nam.architecture_name()) : "nam:unloaded";
            break;
        }
        default:
            s.backend = BACKEND_EMPTY;
            s.backend_name = "empty";
            break;
    }

    init_default_params_for_slot(s);
    apply_slot_params_internal(dsp, s);
}

static void process_slot(ampero_dsp_t* dsp, SlotState& s, float* l, float* r, int n, float spb) {
    if (s.backend == BACKEND_EMPTY) return;
    if (s.bypassed && s.backend != BACKEND_DELAY) return;

    switch (s.backend) {
        case BACKEND_DUBSHIFT:
            if (s.ds) {
                ds_instance_process(s.ds, l, r, n, spb);
                /* Clean output makeup gain for Dubshift amps (compensates passive tone stack loss) */
                const int cat = eff_cat(s.eff_id);
                if (cat == 0x07 || cat == 0x08) {
                    const int mid = ds_instance_get_mod_id(s.ds);
                    const float makeup = (mid == DS_MOD_HIGHWAY_CLEAN) ? 2.8f
                                       : (mid == DS_MOD_CHIME_30)      ? 2.2f
                                       : (mid == DS_MOD_TEATIME_800)   ? 1.9f
                                                                       : 1.7f;
                    for (int i = 0; i < n; i++) {
                        l[i] *= makeup;
                        r[i] *= makeup;
                    }
                }
            }
            break;
        case BACKEND_IR:
            if (s.conv.is_loaded()) s.conv.process(l, r, n);
            break;
        case BACKEND_NAM:
            if (s.nam.is_loaded()) s.nam.process(l, r, n);
            break;
        case BACKEND_DYN:
            s.dyn.process(l, r, n);
            break;
        case BACKEND_EQ10:
            s.eq10.process(l, r, n);
            break;
        case BACKEND_PEQ4:
            s.peq4.process(l, r, n);
            break;
        case BACKEND_DELAY:
            s.delay.process(l, r, n, spb, s.bypassed);
            break;
        case BACKEND_REVERB:
            s.rev.process(l, r, n);
            break;
        case BACKEND_PITCH:
            s.pitch.process(l, r, n);
            break;
        case BACKEND_VOL:
            s.vol.process(l, r, n);
            break;
        default:
            break;
    }

    /* Guard against inter-slot NaN/Inf explosions */
    for (int i = 0; i < n; i++) {
        l[i] = sanitize_sample(l[i], 8.0f);
        r[i] = sanitize_sample(r[i], 8.0f);
    }
}

static int resolve_target_slot(ampero_dsp_t* dsp, int slot_idx, int preferred_cat) {
    if (slot_idx >= 0 && slot_idx < AMPERO_NUM_SLOTS) return slot_idx;
    for (int i = 0; i < AMPERO_NUM_SLOTS; i++) {
        if (is_valid_eff(dsp->slots[i].eff_id) && eff_cat(dsp->slots[i].eff_id) == preferred_cat) {
            return i;
        }
    }
    if (preferred_cat == 0x0A || preferred_cat == 0x09) {
        for (int i = 0; i < AMPERO_NUM_SLOTS; i++) {
            if (dsp->slots[i].backend == BACKEND_IR) return i;
        }
        return 4;
    }
    if (preferred_cat == 0x10) {
        for (int i = 0; i < AMPERO_NUM_SLOTS; i++) {
            if (dsp->slots[i].backend == BACKEND_NAM) return i;
        }
        return 3;
    }
    return 0;
}

static inline void pan_gains(float pan, float& gl, float& gr) {
    float p = std::max(-1.0f, std::min(pan, 1.0f));
    constexpr float kQuarterPi = 0.7853981633974483f;
    gl = std::cos((p + 1.0f) * kQuarterPi) * 1.41421356f;
    gr = std::sin((p + 1.0f) * kQuarterPi) * 1.41421356f;
}

/* ============================================================================
 * Public C API
 * ============================================================================ */
extern "C" {

AMPERO_API ampero_dsp_t* ampero_dsp_create(float sample_rate, const char* assets_dir) {
    auto* dsp = new ampero_dsp();
    float fs = std::isfinite(sample_rate) ? std::max(8000.0f, std::min(sample_rate, 192000.0f)) : 48000.0f;
    dsp->sample_rate = fs;
    ds_set_global_sample_rate(fs);

    if (assets_dir && assets_dir[0] != '\0') {
        dsp->assets_dir = assets_dir;
    }

    for (int i = 0; i < AMPERO_NUM_SLOTS; i++) {
        dsp->slots[i].chain_id = (i < dsp->split_point) ? 0 : 1;
        dsp->slots[i].conv.set_sample_rate(fs);
        dsp->slots[i].dyn.set_sample_rate(fs);
        dsp->slots[i].eq10.set_sample_rate(fs);
        dsp->slots[i].peq4.set_sample_rate(fs);
        dsp->slots[i].delay.set_sample_rate(fs);
        dsp->slots[i].rev.set_sample_rate(fs);
        dsp->slots[i].pitch.set_sample_rate(fs);
    }

    dsp->drums.set_sample_rate(fs);
    dsp->looper.set_sample_rate(fs);
    dsp->tuner.set_sample_rate(fs);

    load_sharc_assets(dsp);
    return dsp;
}

AMPERO_API void ampero_dsp_destroy(ampero_dsp_t* dsp) {
    delete dsp;
}

AMPERO_API void ampero_dsp_reset(ampero_dsp_t* dsp) {
    if (!dsp) return;
    std::lock_guard<std::mutex> lock(dsp->mutex);
    for (int i = 0; i < AMPERO_NUM_SLOTS; i++) {
        SlotState& s = dsp->slots[i];
        if (s.ds) ds_instance_reset(s.ds);
        s.conv.reset();
        s.nam.reset();
        s.dyn.reset();
        s.eq10.reset();
        s.peq4.reset();
        s.delay.reset();
        s.rev.reset();
        s.pitch.reset();
        s.vol.reset();
    }
    dsp->drums.reset();
    dsp->tuner.reset();
    dsp->in_rms_l = dsp->in_rms_r = dsp->in_pk_l = dsp->in_pk_r = 0.0f;
    dsp->out_rms_l = dsp->out_rms_r = dsp->out_pk_l = dsp->out_pk_r = 0.0f;
    dsp->cpu_load = 0.0f;
}

AMPERO_API void ampero_dsp_set_sample_rate(ampero_dsp_t* dsp, float sample_rate) {
    if (!dsp || !std::isfinite(sample_rate)) return;
    std::lock_guard<std::mutex> lock(dsp->mutex);
    float fs = std::max(8000.0f, std::min(sample_rate, 192000.0f));
    dsp->sample_rate = fs;
    ds_set_global_sample_rate(fs);
    for (int i = 0; i < AMPERO_NUM_SLOTS; i++) {
        SlotState& s = dsp->slots[i];
        s.conv.set_sample_rate(fs);
        s.dyn.set_sample_rate(fs);
        s.eq10.set_sample_rate(fs);
        s.peq4.set_sample_rate(fs);
        s.delay.set_sample_rate(fs);
        s.rev.set_sample_rate(fs);
        s.pitch.set_sample_rate(fs);
        if (s.ds) {
            int mod_id = ds_instance_get_mod_id(s.ds);
            ds_instance_destroy(s.ds);
            s.ds = ds_instance_create(mod_id);
        }
        apply_slot_params_internal(dsp, s);
    }
    dsp->drums.set_sample_rate(fs);
    dsp->looper.set_sample_rate(fs);
    dsp->tuner.set_sample_rate(fs);
}

AMPERO_API void ampero_dsp_process(ampero_dsp_t* dsp,
                                   const float* in_interleaved,
                                   float* out_interleaved,
                                   int num_frames) {
    if (!dsp || !out_interleaved || num_frames <= 0) return;

    auto t0 = std::chrono::steady_clock::now();
    DenormalGuard ftz_daz;
    std::lock_guard<std::mutex> lock(dsp->mutex);

    const float spb = (60.0f * dsp->sample_rate) / std::max(30.0f, std::min(dsp->bpm, 300.0f));

    double sum_in_l = 0.0, sum_in_r = 0.0;
    double sum_out_l = 0.0, sum_out_r = 0.0;
    float pk_in_l = 0.0f, pk_in_r = 0.0f;
    float pk_out_l = 0.0f, pk_out_r = 0.0f;

    float pan_al, pan_ar, pan_bl, pan_br;
    pan_gains(dsp->pan_a, pan_al, pan_ar);
    pan_gains(dsp->pan_b, pan_bl, pan_br);

    int done = 0;
    while (done < num_frames) {
        int n = std::min(AMPERO_BLOCK_SIZE, num_frames - done);

        for (int i = 0; i < n; i++) {
            float il = 0.0f, ir = 0.0f;
            if (in_interleaved) {
                il = sanitize_sample(in_interleaved[(done + i) * 2], 4.0f);
                ir = sanitize_sample(in_interleaved[(done + i) * 2 + 1], 4.0f);
            }
            dsp->blk_in_l[i] = il;
            dsp->blk_in_r[i] = ir;
            dsp->blk_l[i] = il;
            dsp->blk_r[i] = ir;

            sum_in_l += static_cast<double>(il) * static_cast<double>(il);
            sum_in_r += static_cast<double>(ir) * static_cast<double>(ir);
            pk_in_l = std::max(pk_in_l, std::fabs(il));
            pk_in_r = std::max(pk_in_r, std::fabs(ir));
        }

        if (dsp->tuner_enabled) {
            dsp->tuner.feed(dsp->blk_in_l, dsp->blk_in_r, n);
        }

        /* Process dual signal chain according to routing mode */
        if (dsp->tuner_mute) {
            std::memset(dsp->blk_l, 0, static_cast<size_t>(n) * sizeof(float));
            std::memset(dsp->blk_r, 0, static_cast<size_t>(n) * sizeof(float));
        } else if (dsp->route_mode == AMPERO_ROUTE_SERIES) {
            for (int ord = 0; ord < AMPERO_NUM_SLOTS; ord++) {
                int idx = dsp->slot_order[ord];
                if (idx < 0 || idx >= AMPERO_NUM_SLOTS) continue;
                process_slot(dsp, dsp->slots[idx], dsp->blk_l, dsp->blk_r, n, spb);
            }
        } else if (dsp->route_mode == AMPERO_ROUTE_PARALLEL_AB) {
            /* Parallel A and B from input, then sum with mix/pan/level */
            std::memcpy(dsp->blk_a_l, dsp->blk_l, static_cast<size_t>(n) * sizeof(float));
            std::memcpy(dsp->blk_a_r, dsp->blk_r, static_cast<size_t>(n) * sizeof(float));
            std::memcpy(dsp->blk_b_l, dsp->blk_l, static_cast<size_t>(n) * sizeof(float));
            std::memcpy(dsp->blk_b_r, dsp->blk_r, static_cast<size_t>(n) * sizeof(float));
            for (int ord = 0; ord < AMPERO_NUM_SLOTS; ord++) {
                int idx = dsp->slot_order[ord];
                if (idx < 0 || idx >= AMPERO_NUM_SLOTS) continue;
                if (dsp->slots[idx].chain_id == 0) {
                    process_slot(dsp, dsp->slots[idx], dsp->blk_a_l, dsp->blk_a_r, n, spb);
                } else {
                    process_slot(dsp, dsp->slots[idx], dsp->blk_b_l, dsp->blk_b_r, n, spb);
                }
            }
            float ga_l = dsp->mix_a * dsp->level_a * pan_al;
            float ga_r = dsp->mix_a * dsp->level_a * pan_ar;
            float gb_l = dsp->mix_b * dsp->level_b * pan_bl;
            float gb_r = dsp->mix_b * dsp->level_b * pan_br;
            for (int i = 0; i < n; i++) {
                dsp->blk_l[i] = dsp->blk_a_l[i] * ga_l + dsp->blk_b_l[i] * gb_l;
                dsp->blk_r[i] = dsp->blk_a_r[i] * ga_r + dsp->blk_b_r[i] * gb_r;
            }
        } else if (dsp->route_mode == AMPERO_ROUTE_SPLIT_A_B) {
            /* Pre-split series (ord < split_point), then parallel A / B */
            int split = std::max(0, std::min(dsp->split_point, AMPERO_NUM_SLOTS));
            for (int ord = 0; ord < split; ord++) {
                int idx = dsp->slot_order[ord];
                if (idx < 0 || idx >= AMPERO_NUM_SLOTS) continue;
                process_slot(dsp, dsp->slots[idx], dsp->blk_l, dsp->blk_r, n, spb);
            }
            std::memcpy(dsp->blk_a_l, dsp->blk_l, static_cast<size_t>(n) * sizeof(float));
            std::memcpy(dsp->blk_a_r, dsp->blk_r, static_cast<size_t>(n) * sizeof(float));
            std::memcpy(dsp->blk_b_l, dsp->blk_l, static_cast<size_t>(n) * sizeof(float));
            std::memcpy(dsp->blk_b_r, dsp->blk_r, static_cast<size_t>(n) * sizeof(float));
            for (int ord = split; ord < AMPERO_NUM_SLOTS; ord++) {
                int idx = dsp->slot_order[ord];
                if (idx < 0 || idx >= AMPERO_NUM_SLOTS) continue;
                if (dsp->slots[idx].chain_id == 0) {
                    process_slot(dsp, dsp->slots[idx], dsp->blk_a_l, dsp->blk_a_r, n, spb);
                } else {
                    process_slot(dsp, dsp->slots[idx], dsp->blk_b_l, dsp->blk_b_r, n, spb);
                }
            }
            float ga_l = dsp->mix_a * dsp->level_a * pan_al;
            float ga_r = dsp->mix_a * dsp->level_a * pan_ar;
            float gb_l = dsp->mix_b * dsp->level_b * pan_bl;
            float gb_r = dsp->mix_b * dsp->level_b * pan_br;
            for (int i = 0; i < n; i++) {
                dsp->blk_l[i] = dsp->blk_a_l[i] * ga_l + dsp->blk_b_l[i] * gb_l;
                dsp->blk_r[i] = dsp->blk_a_r[i] * ga_r + dsp->blk_b_r[i] * gb_r;
            }
        } else { /* AMPERO_ROUTE_MIX: parallel A / B into post-mix tail */
            int split = std::max(0, std::min(dsp->split_point, AMPERO_NUM_SLOTS));
            std::memcpy(dsp->blk_a_l, dsp->blk_l, static_cast<size_t>(n) * sizeof(float));
            std::memcpy(dsp->blk_a_r, dsp->blk_r, static_cast<size_t>(n) * sizeof(float));
            std::memcpy(dsp->blk_b_l, dsp->blk_l, static_cast<size_t>(n) * sizeof(float));
            std::memcpy(dsp->blk_b_r, dsp->blk_r, static_cast<size_t>(n) * sizeof(float));
            for (int ord = 0; ord < split; ord++) {
                int idx = dsp->slot_order[ord];
                if (idx < 0 || idx >= AMPERO_NUM_SLOTS) continue;
                if (dsp->slots[idx].chain_id == 0) {
                    process_slot(dsp, dsp->slots[idx], dsp->blk_a_l, dsp->blk_a_r, n, spb);
                } else {
                    process_slot(dsp, dsp->slots[idx], dsp->blk_b_l, dsp->blk_b_r, n, spb);
                }
            }
            float ga_l = dsp->mix_a * dsp->level_a * pan_al;
            float ga_r = dsp->mix_a * dsp->level_a * pan_ar;
            float gb_l = dsp->mix_b * dsp->level_b * pan_bl;
            float gb_r = dsp->mix_b * dsp->level_b * pan_br;
            for (int i = 0; i < n; i++) {
                dsp->blk_l[i] = dsp->blk_a_l[i] * ga_l + dsp->blk_b_l[i] * gb_l;
                dsp->blk_r[i] = dsp->blk_a_r[i] * ga_r + dsp->blk_b_r[i] * gb_r;
            }
            for (int ord = split; ord < AMPERO_NUM_SLOTS; ord++) {
                int idx = dsp->slot_order[ord];
                if (idx < 0 || idx >= AMPERO_NUM_SLOTS) continue;
                process_slot(dsp, dsp->slots[idx], dsp->blk_l, dsp->blk_r, n, spb);
            }
        }

        /* Mix Stereo Looper (records processed signal, adds playback) */
        std::memcpy(dsp->blk_a_l, dsp->blk_l, static_cast<size_t>(n) * sizeof(float));
        std::memcpy(dsp->blk_a_r, dsp->blk_r, static_cast<size_t>(n) * sizeof(float));
        dsp->looper.process(dsp->blk_a_l, dsp->blk_a_r, dsp->blk_l, dsp->blk_r, n);

        /* Add 13-sample Drum Machine output */
        dsp->drums.process_add(dsp->blk_l, dsp->blk_r, n);

        /* Master volume + soft-knee output limiter (keeps hot presets <= 0.98 without harsh clipping) */
        const float mv = dsp->master_volume;
        auto soft_limit = [](float x) -> float {
            x = sanitize_sample(x, 8.0f);
            float ax = std::fabs(x);
            if (ax <= 0.80f) return x;
            float s = (x >= 0.0f) ? 1.0f : -1.0f;
            return s * (0.80f + 0.18f * std::tanh((ax - 0.80f) * 3.5f));
        };
        for (int i = 0; i < n; i++) {
            float ol = soft_limit(dsp->blk_l[i] * mv);
            float or_ = soft_limit(dsp->blk_r[i] * mv);
            out_interleaved[(done + i) * 2]     = ol;
            out_interleaved[(done + i) * 2 + 1] = or_;
            sum_out_l += static_cast<double>(ol) * static_cast<double>(ol);
            sum_out_r += static_cast<double>(or_) * static_cast<double>(or_);
            pk_out_l = std::max(pk_out_l, std::fabs(ol));
            pk_out_r = std::max(pk_out_r, std::fabs(or_));
        }

        done += n;
    }

    const double inv_n = 1.0 / static_cast<double>(num_frames);
    float rms_in_l = static_cast<float>(std::sqrt(sum_in_l * inv_n));
    float rms_in_r = static_cast<float>(std::sqrt(sum_in_r * inv_n));
    float rms_out_l = static_cast<float>(std::sqrt(sum_out_l * inv_n));
    float rms_out_r = static_cast<float>(std::sqrt(sum_out_r * inv_n));

    dsp->in_rms_l = dsp->in_rms_l * 0.5f + rms_in_l * 0.5f;
    dsp->in_rms_r = dsp->in_rms_r * 0.5f + rms_in_r * 0.5f;
    dsp->out_rms_l = dsp->out_rms_l * 0.5f + rms_out_l * 0.5f;
    dsp->out_rms_r = dsp->out_rms_r * 0.5f + rms_out_r * 0.5f;

    dsp->in_pk_l = std::max(pk_in_l, dsp->in_pk_l * 0.90f);
    dsp->in_pk_r = std::max(pk_in_r, dsp->in_pk_r * 0.90f);
    dsp->out_pk_l = std::max(pk_out_l, dsp->out_pk_l * 0.90f);
    dsp->out_pk_r = std::max(pk_out_r, dsp->out_pk_r * 0.90f);

    auto t1 = std::chrono::steady_clock::now();
    double elapsed_sec = std::chrono::duration<double>(t1 - t0).count();
    double budget_sec = static_cast<double>(num_frames) / static_cast<double>(dsp->sample_rate);
    if (budget_sec > 0.0) {
        float inst_load = static_cast<float>(elapsed_sec / budget_sec);
        dsp->cpu_load = (dsp->cpu_load <= 0.0f) ? inst_load : (dsp->cpu_load * 0.85f + inst_load * 0.15f);
    }
}

AMPERO_API void ampero_dsp_set_routing(ampero_dsp_t* dsp,
                                       int mode,
                                       int split_point,
                                       float mix_a,
                                       float mix_b,
                                       float pan_a,
                                       float pan_b,
                                       float level_a,
                                       float level_b) {
    if (!dsp) return;
    std::lock_guard<std::mutex> lock(dsp->mutex);
    dsp->route_mode = std::max(0, std::min(mode, 3));
    dsp->split_point = std::max(0, std::min(split_point, AMPERO_NUM_SLOTS));
    if (std::isfinite(mix_a))   dsp->mix_a = std::max(0.0f, std::min(mix_a, 2.0f));
    if (std::isfinite(mix_b))   dsp->mix_b = std::max(0.0f, std::min(mix_b, 2.0f));
    if (std::isfinite(pan_a))   dsp->pan_a = std::max(-1.0f, std::min(pan_a, 1.0f));
    if (std::isfinite(pan_b))   dsp->pan_b = std::max(-1.0f, std::min(pan_b, 1.0f));
    if (std::isfinite(level_a)) dsp->level_a = std::max(0.0f, std::min(level_a, 2.0f));
    if (std::isfinite(level_b)) dsp->level_b = std::max(0.0f, std::min(level_b, 2.0f));
}

AMPERO_API void ampero_dsp_set_slot_order(ampero_dsp_t* dsp, const int* order, int count) {
    if (!dsp || !order || count <= 0) return;
    std::lock_guard<std::mutex> lock(dsp->mutex);
    int seen[AMPERO_NUM_SLOTS] = {};
    int out_pos = 0;
    for (int i = 0; i < count && out_pos < AMPERO_NUM_SLOTS; i++) {
        int s = order[i];
        if (s >= 0 && s < AMPERO_NUM_SLOTS && !seen[s]) {
            dsp->slot_order[out_pos++] = s;
            seen[s] = 1;
        }
    }
    for (int s = 0; s < AMPERO_NUM_SLOTS && out_pos < AMPERO_NUM_SLOTS; s++) {
        if (!seen[s]) dsp->slot_order[out_pos++] = s;
    }
}

AMPERO_API void ampero_dsp_set_slot_chain(ampero_dsp_t* dsp, int slot_idx, int chain_id) {
    if (!dsp || slot_idx < 0 || slot_idx >= AMPERO_NUM_SLOTS) return;
    std::lock_guard<std::mutex> lock(dsp->mutex);
    dsp->slots[slot_idx].chain_id = (chain_id != 0) ? 1 : 0;
}

AMPERO_API void ampero_dsp_set_slot_effect(ampero_dsp_t* dsp, int slot_idx, uint32_t eff_id) {
    if (!dsp || slot_idx < 0 || slot_idx >= AMPERO_NUM_SLOTS) return;
    std::lock_guard<std::mutex> lock(dsp->mutex);
    configure_slot_effect(dsp, slot_idx, eff_id);
}

AMPERO_API void ampero_dsp_set_slot_bypass(ampero_dsp_t* dsp, int slot_idx, int bypassed) {
    if (!dsp || slot_idx < 0 || slot_idx >= AMPERO_NUM_SLOTS) return;
    std::lock_guard<std::mutex> lock(dsp->mutex);
    dsp->slots[slot_idx].bypassed = (bypassed != 0);
}

AMPERO_API void ampero_dsp_set_slot_param(ampero_dsp_t* dsp, int slot_idx, int param_idx, float value) {
    if (!dsp || slot_idx < 0 || slot_idx >= AMPERO_NUM_SLOTS) return;
    if (param_idx < 0 || param_idx >= AMPERO_MAX_PARAMS || !std::isfinite(value)) return;
    std::lock_guard<std::mutex> lock(dsp->mutex);
    dsp->slots[slot_idx].params[param_idx] = value;
    apply_slot_params_internal(dsp, dsp->slots[slot_idx]);
}

AMPERO_API void ampero_dsp_set_slot_params(ampero_dsp_t* dsp, int slot_idx, const float* values, int count) {
    if (!dsp || !values || slot_idx < 0 || slot_idx >= AMPERO_NUM_SLOTS || count <= 0) return;
    std::lock_guard<std::mutex> lock(dsp->mutex);
    int n = std::min(count, AMPERO_MAX_PARAMS);
    for (int i = 0; i < n; i++) {
        if (std::isfinite(values[i])) {
            dsp->slots[slot_idx].params[i] = values[i];
        }
    }
    apply_slot_params_internal(dsp, dsp->slots[slot_idx]);
}

AMPERO_API void ampero_dsp_set_master_volume(ampero_dsp_t* dsp, float vol) {
    if (!dsp || !std::isfinite(vol)) return;
    std::lock_guard<std::mutex> lock(dsp->mutex);
    dsp->master_volume = std::max(0.0f, std::min(vol, 2.0f));
}

AMPERO_API void ampero_dsp_set_bpm(ampero_dsp_t* dsp, float bpm) {
    if (!dsp || !std::isfinite(bpm)) return;
    std::lock_guard<std::mutex> lock(dsp->mutex);
    dsp->bpm = std::max(30.0f, std::min(bpm, 300.0f));
}

AMPERO_API void ampero_dsp_set_tuner_enabled(ampero_dsp_t* dsp, int enabled) {
    if (!dsp) return;
    std::lock_guard<std::mutex> lock(dsp->mutex);
    dsp->tuner_enabled = (enabled != 0);
}

AMPERO_API void ampero_dsp_set_tuner_mute(ampero_dsp_t* dsp, int mute) {
    if (!dsp) return;
    std::lock_guard<std::mutex> lock(dsp->mutex);
    dsp->tuner_mute = (mute != 0);
}

AMPERO_API int ampero_dsp_load_sharc_cab_ir(ampero_dsp_t* dsp, int ir_index, int slot_idx) {
    if (!dsp) return 0;
    std::lock_guard<std::mutex> lock(dsp->mutex);
    int target = resolve_target_slot(dsp, slot_idx, 0x09);
    bool ok = load_sharc_ir_into_slot(dsp, ir_index, target);
    if (ok) {
        dsp->slots[target].bypassed = false;
        apply_slot_params_internal(dsp, dsp->slots[target]);
    }
    return ok ? 1 : 0;
}

AMPERO_API int ampero_dsp_load_ir_wav(ampero_dsp_t* dsp, const char* path, int slot_idx,
                                      char* err_buf, int err_buf_len) {
    if (!dsp || !path || path[0] == '\0') {
        copy_cstr(err_buf, err_buf_len, "Empty IR path");
        return 0;
    }
    std::lock_guard<std::mutex> lock(dsp->mutex);
    int target = resolve_target_slot(dsp, slot_idx, 0x0A);
    SlotState& s = dsp->slots[target];
    std::string err;
    s.conv.set_sample_rate(dsp->sample_rate);
    bool ok = s.conv.load_wav(path, err);
    if (!ok) {
        dsp->last_error = err;
        copy_cstr(err_buf, err_buf_len, err);
        return 0;
    }
    if (s.ds) {
        ds_instance_destroy(s.ds);
        s.ds = nullptr;
    }
    s.backend = BACKEND_IR;
    s.loaded_file = path;
    s.loaded_sharc_ir = -1;
    std::string p(path);
    size_t slash = p.find_last_of("/\\");
    std::string base = (slash != std::string::npos) ? p.substr(slash + 1) : p;
    s.backend_name = "ir:wav:" + base;
    s.bypassed = false;
    apply_slot_params_internal(dsp, s);
    copy_cstr(err_buf, err_buf_len, "");
    return 1;
}

AMPERO_API int ampero_dsp_load_ir_samples(ampero_dsp_t* dsp, const float* samples,
                                          int num_samples, float ir_sr, int slot_idx) {
    if (!dsp || !samples || num_samples <= 0) return 0;
    std::lock_guard<std::mutex> lock(dsp->mutex);
    int target = resolve_target_slot(dsp, slot_idx, 0x0A);
    SlotState& s = dsp->slots[target];
    s.conv.set_sample_rate(dsp->sample_rate);
    bool ok = s.conv.load_ir(samples, num_samples, ir_sr > 0.0f ? ir_sr : dsp->sample_rate);
    if (!ok) {
        dsp->last_error = "Failed to load IR samples";
        return 0;
    }
    if (s.ds) {
        ds_instance_destroy(s.ds);
        s.ds = nullptr;
    }
    s.backend = BACKEND_IR;
    s.loaded_sharc_ir = -1;
    s.loaded_file.clear();
    s.backend_name = "ir:custom_samples";
    s.bypassed = false;
    apply_slot_params_internal(dsp, s);
    return 1;
}

AMPERO_API int ampero_dsp_load_nam(ampero_dsp_t* dsp, const char* path, int slot_idx,
                                   char* err_buf, int err_buf_len) {
    if (!dsp || !path || path[0] == '\0') {
        copy_cstr(err_buf, err_buf_len, "Empty NAM path");
        return 0;
    }
    std::lock_guard<std::mutex> lock(dsp->mutex);
    int target = resolve_target_slot(dsp, slot_idx, 0x10);
    SlotState& s = dsp->slots[target];
    std::string err;
    bool ok = s.nam.load_file(path, err);
    if (!ok) {
        dsp->last_error = err;
        copy_cstr(err_buf, err_buf_len, err);
        return 0;
    }
    if (s.ds) {
        ds_instance_destroy(s.ds);
        s.ds = nullptr;
    }
    s.backend = BACKEND_NAM;
    s.loaded_file = path;
    s.backend_name = "nam:" + s.nam.architecture_name();
    s.bypassed = false;
    copy_cstr(err_buf, err_buf_len, "");
    return 1;
}

AMPERO_API int ampero_dsp_get_sharc_ir_count(ampero_dsp_t* dsp) {
    return dsp ? dsp->sharc_ir_count : 0;
}

AMPERO_API int ampero_dsp_get_drum_sample_count(ampero_dsp_t* dsp) {
    return dsp ? dsp->drums.sample_count() : 0;
}

AMPERO_API void ampero_dsp_set_drum(ampero_dsp_t* dsp, int playing, int pattern, float bpm, float level) {
    if (!dsp) return;
    std::lock_guard<std::mutex> lock(dsp->mutex);
    float b = std::isfinite(bpm) ? std::max(30.0f, std::min(bpm, 300.0f)) : dsp->bpm;
    float lvl = std::isfinite(level) ? std::max(0.0f, std::min(level, 2.0f)) : 0.7f;
    dsp->bpm = b;
    dsp->drums.set_state(playing != 0, pattern, b, lvl);
}

AMPERO_API void ampero_dsp_set_looper(ampero_dsp_t* dsp, int action, float level) {
    if (!dsp) return;
    std::lock_guard<std::mutex> lock(dsp->mutex);
    float lvl = std::isfinite(level) ? std::max(0.0f, std::min(level, 2.0f)) : 0.8f;
    dsp->looper.set_action(action, lvl);
}

AMPERO_API void ampero_dsp_get_looper_state(ampero_dsp_t* dsp, int* state,
                                            float* loop_len_sec, float* pos_sec) {
    if (!dsp) return;
    std::lock_guard<std::mutex> lock(dsp->mutex);
    if (state)        *state = dsp->looper.state();
    if (loop_len_sec) *loop_len_sec = dsp->looper.loop_length_sec();
    if (pos_sec)      *pos_sec = dsp->looper.position_sec();
}

AMPERO_API void ampero_dsp_get_meters(ampero_dsp_t* dsp,
                                      float* in_rms_l, float* in_rms_r,
                                      float* in_pk_l, float* in_pk_r,
                                      float* out_rms_l, float* out_rms_r,
                                      float* out_pk_l, float* out_pk_r) {
    if (!dsp) return;
    if (in_rms_l)  *in_rms_l  = dsp->in_rms_l;
    if (in_rms_r)  *in_rms_r  = dsp->in_rms_r;
    if (in_pk_l)   *in_pk_l   = dsp->in_pk_l;
    if (in_pk_r)   *in_pk_r   = dsp->in_pk_r;
    if (out_rms_l) *out_rms_l = dsp->out_rms_l;
    if (out_rms_r) *out_rms_r = dsp->out_rms_r;
    if (out_pk_l)  *out_pk_l  = dsp->out_pk_l;
    if (out_pk_r)  *out_pk_r  = dsp->out_pk_r;
}

AMPERO_API void ampero_dsp_get_tuner(ampero_dsp_t* dsp,
                                     float* freq_hz, char* note_buf, int note_buf_len,
                                     float* cents, float* confidence) {
    if (!dsp) return;
    std::lock_guard<std::mutex> lock(dsp->mutex);
    dsp->tuner.compute();
    if (freq_hz)    *freq_hz = dsp->tuner.freq_hz();
    if (cents)      *cents = dsp->tuner.cents();
    if (confidence) *confidence = dsp->tuner.confidence();
    copy_cstr(note_buf, note_buf_len, dsp->tuner.note_name());
}

AMPERO_API float ampero_dsp_get_cpu_load(ampero_dsp_t* dsp) {
    return dsp ? dsp->cpu_load : 0.0f;
}

AMPERO_API int ampero_dsp_get_dubshift_module_count(void) {
    return ds_get_module_count();
}

AMPERO_API int ampero_dsp_get_dubshift_module_name(int idx, char* name_buf, int name_len,
                                                   char* tag_buf, int tag_len,
                                                   int* cat_out, int* nparam_out) {
    const ds_mod_info_t* info = ds_get_module_info(idx);
    if (!info) return 0;
    copy_cstr(name_buf, name_len, info->name ? info->name : "");
    copy_cstr(tag_buf, tag_len, info->tag ? info->tag : "");
    if (cat_out)    *cat_out = static_cast<int>(info->cat);
    if (nparam_out) *nparam_out = static_cast<int>(info->nparam);
    return 1;
}

AMPERO_API void ampero_dsp_get_slot_info(ampero_dsp_t* dsp, int slot_idx,
                                         uint32_t* eff_id, int* bypassed,
                                         char* backend_buf, int backend_len) {
    if (!dsp || slot_idx < 0 || slot_idx >= AMPERO_NUM_SLOTS) return;
    std::lock_guard<std::mutex> lock(dsp->mutex);
    const SlotState& s = dsp->slots[slot_idx];
    if (eff_id)   *eff_id = s.eff_id;
    if (bypassed) *bypassed = s.bypassed ? 1 : 0;
    copy_cstr(backend_buf, backend_len, s.backend_name);
}

AMPERO_API const char* ampero_dsp_get_last_error(ampero_dsp_t* dsp) {
    if (!dsp) return "null dsp handle";
    return dsp->last_error.c_str();
}

} /* extern "C" */
