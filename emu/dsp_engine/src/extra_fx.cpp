#include "extra_fx.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <regex>

namespace ampero {

static constexpr float kPi = 3.14159265358979323846f;

/* ============================================================================
 * SimpleBiquad
 * ============================================================================ */
void SimpleBiquad::set_peak(float hz, float q, float db, float fs)
{
    hz = std::max(15.0f, std::min(hz, fs * 0.46f));
    q  = std::max(0.1f, std::min(q, 20.0f));
    db = std::max(-24.0f, std::min(db, 24.0f));
    float A  = std::pow(10.0f, db / 40.0f);
    float w0 = 2.0f * kPi * hz / fs;
    float cw = std::cos(w0);
    float al = std::sin(w0) / (2.0f * q);
    float a0 = 1.0f + al / A;
    b0 = (1.0f + al * A) / a0;
    b1 = (-2.0f * cw) / a0;
    b2 = (1.0f - al * A) / a0;
    a1 = (-2.0f * cw) / a0;
    a2 = (1.0f - al / A) / a0;
}

void SimpleBiquad::set_lowshelf(float hz, float q, float db, float fs)
{
    hz = std::max(15.0f, std::min(hz, fs * 0.46f));
    q  = std::max(0.1f, std::min(q, 10.0f));
    db = std::max(-24.0f, std::min(db, 24.0f));
    float A  = std::pow(10.0f, db / 40.0f);
    float w0 = 2.0f * kPi * hz / fs;
    float cw = std::cos(w0);
    float al = std::sin(w0) / (2.0f * q);
    float s  = 2.0f * std::sqrt(A) * al;
    float a0 = (A + 1.0f) + (A - 1.0f) * cw + s;
    b0 = (A * ((A + 1.0f) - (A - 1.0f) * cw + s)) / a0;
    b1 = (2.0f * A * ((A - 1.0f) - (A + 1.0f) * cw)) / a0;
    b2 = (A * ((A + 1.0f) - (A - 1.0f) * cw - s)) / a0;
    a1 = (-2.0f * ((A - 1.0f) + (A + 1.0f) * cw)) / a0;
    a2 = ((A + 1.0f) + (A - 1.0f) * cw - s) / a0;
}

void SimpleBiquad::set_highshelf(float hz, float q, float db, float fs)
{
    hz = std::max(15.0f, std::min(hz, fs * 0.46f));
    q  = std::max(0.1f, std::min(q, 10.0f));
    db = std::max(-24.0f, std::min(db, 24.0f));
    float A  = std::pow(10.0f, db / 40.0f);
    float w0 = 2.0f * kPi * hz / fs;
    float cw = std::cos(w0);
    float al = std::sin(w0) / (2.0f * q);
    float s  = 2.0f * std::sqrt(A) * al;
    float a0 = (A + 1.0f) - (A - 1.0f) * cw + s;
    b0 = (A * ((A + 1.0f) + (A - 1.0f) * cw + s)) / a0;
    b1 = (-2.0f * A * ((A - 1.0f) + (A + 1.0f) * cw)) / a0;
    b2 = (A * ((A + 1.0f) + (A - 1.0f) * cw - s)) / a0;
    a1 = (2.0f * ((A - 1.0f) - (A + 1.0f) * cw)) / a0;
    a2 = ((A + 1.0f) - (A - 1.0f) * cw - s) / a0;
}

void SimpleBiquad::set_lpf(float hz, float q, float fs)
{
    hz = std::max(20.0f, std::min(hz, fs * 0.46f));
    q  = std::max(0.1f, std::min(q, 20.0f));
    float w0 = 2.0f * kPi * hz / fs;
    float cw = std::cos(w0);
    float al = std::sin(w0) / (2.0f * q);
    float a0 = 1.0f + al;
    b0 = ((1.0f - cw) * 0.5f) / a0;
    b1 = (1.0f - cw) / a0;
    b2 = b0;
    a1 = (-2.0f * cw) / a0;
    a2 = (1.0f - al) / a0;
}

void SimpleBiquad::set_hpf(float hz, float q, float fs)
{
    hz = std::max(10.0f, std::min(hz, fs * 0.45f));
    q  = std::max(0.1f, std::min(q, 20.0f));
    float w0 = 2.0f * kPi * hz / fs;
    float cw = std::cos(w0);
    float al = std::sin(w0) / (2.0f * q);
    float a0 = 1.0f + al;
    b0 = ((1.0f + cw) * 0.5f) / a0;
    b1 = (-(1.0f + cw)) / a0;
    b2 = b0;
    a1 = (-2.0f * cw) / a0;
    a2 = (1.0f - al) / a0;
}

/* ============================================================================
 * DynamicsFX
 * ============================================================================ */
void DynamicsFX::set_sample_rate(float fs)
{
    fs_ = std::max(8000.0f, fs);
    set_params(thresh_db_, ratio_, attack_ms_, release_ms_, 20.0f * std::log10(std::max(makeup_lin_, 1e-6f)), mix_);
}

void DynamicsFX::reset()
{
    env_ = 0.0f;
    gain_s_ = 1.0f;
}

void DynamicsFX::set_params(float thresh_db, float ratio, float attack_ms, float release_ms,
                            float makeup_db, float mix_01)
{
    thresh_db_  = std::max(-80.0f, std::min(thresh_db, 0.0f));
    ratio_      = std::max(1.0f, std::min(ratio, 40.0f));
    attack_ms_  = std::max(0.1f, std::min(attack_ms, 500.0f));
    release_ms_ = std::max(5.0f, std::min(release_ms, 2000.0f));
    makeup_lin_ = std::pow(10.0f, std::max(-24.0f, std::min(makeup_db, 24.0f)) / 20.0f);
    mix_        = std::max(0.0f, std::min(mix_01, 1.0f));
    att_coeff_  = 1.0f - std::exp(-1000.0f / (fs_ * attack_ms_));
    rel_coeff_  = 1.0f - std::exp(-1000.0f / (fs_ * release_ms_));
}

void DynamicsFX::process(float* l, float* r, int n)
{
    for (int i = 0; i < n; i++) {
        float xl = l[i];
        float xr = r[i];
        float det = std::max(std::fabs(xl), std::fabs(xr));
        float coeff = det > env_ ? att_coeff_ : rel_coeff_;
        env_ += coeff * (det - env_);
        if (env_ < 1e-12f) env_ = 0.0f;

        float env_db = env_ > 1e-7f ? 20.0f * std::log10(env_) : -140.0f;
        float target_g = 1.0f;

        if (mode_ == Compressor) {
            if (env_db > thresh_db_) {
                float over = env_db - thresh_db_;
                float gr_db = over * (1.0f - 1.0f / ratio_);
                target_g = std::pow(10.0f, -gr_db / 20.0f);
            }
            target_g *= makeup_lin_;
        } else if (mode_ == Limiter) {
            if (env_db > thresh_db_) {
                float gr_db = env_db - thresh_db_;
                target_g = std::pow(10.0f, -gr_db / 20.0f);
            }
            target_g *= makeup_lin_;
        } else { /* NoiseGate */
            float target_db = 0.0f;
            if (env_db < thresh_db_) {
                float under = thresh_db_ - env_db;
                target_db = -std::min(72.0f, under * 4.0f);
            }
            target_g = std::pow(10.0f, target_db / 20.0f);
        }

        float gs_c = target_g < gain_s_ ? att_coeff_ : rel_coeff_;
        gain_s_ += gs_c * (target_g - gain_s_);

        float wl = xl * gain_s_;
        float wr = xr * gain_s_;
        l[i] = xl * (1.0f - mix_) + wl * mix_;
        r[i] = xr * (1.0f - mix_) + wr * mix_;
    }
}

/* ============================================================================
 * GraphicEQ10
 * ============================================================================ */
static constexpr float kIso10Freqs[10] = {
    31.25f, 62.5f, 125.0f, 250.0f, 500.0f, 1000.0f, 2000.0f, 4000.0f, 8000.0f, 16000.0f
};

GraphicEQ10::GraphicEQ10()
{
    for (int i = 0; i < 10; i++) update_band(i);
}

void GraphicEQ10::set_sample_rate(float fs)
{
    fs_ = std::max(8000.0f, fs);
    for (int i = 0; i < 10; i++) update_band(i);
}

void GraphicEQ10::reset()
{
    for (int i = 0; i < 10; i++) { fl_[i].reset(); fr_[i].reset(); }
}

void GraphicEQ10::update_band(int b)
{
    if (b < 0 || b >= 10) return;
    if (b == 0) {
        fl_[b].set_lowshelf(kIso10Freqs[b], 0.707f, gains_db_[b], fs_);
        fr_[b].set_lowshelf(kIso10Freqs[b], 0.707f, gains_db_[b], fs_);
    } else if (b == 9) {
        fl_[b].set_highshelf(kIso10Freqs[b], 0.707f, gains_db_[b], fs_);
        fr_[b].set_highshelf(kIso10Freqs[b], 0.707f, gains_db_[b], fs_);
    } else {
        fl_[b].set_peak(kIso10Freqs[b], 1.414f, gains_db_[b], fs_);
        fr_[b].set_peak(kIso10Freqs[b], 1.414f, gains_db_[b], fs_);
    }
}

void GraphicEQ10::set_band_db(int band, float db)
{
    if (band < 0 || band >= 10) return;
    db = std::max(-15.0f, std::min(db, 15.0f));
    if (std::fabs(db - gains_db_[band]) > 1e-4f) {
        gains_db_[band] = db;
        update_band(band);
    }
}

void GraphicEQ10::set_level_db(float db)
{
    level_lin_ = std::pow(10.0f, std::max(-24.0f, std::min(db, 24.0f)) / 20.0f);
}

void GraphicEQ10::process(float* l, float* r, int n)
{
    for (int i = 0; i < n; i++) {
        float xl = l[i];
        float xr = r[i];
        for (int b = 0; b < 10; b++) {
            if (std::fabs(gains_db_[b]) > 0.05f) {
                xl = fl_[b].tick(xl);
                xr = fr_[b].tick(xr);
            }
        }
        l[i] = xl * level_lin_;
        r[i] = xr * level_lin_;
    }
}

/* ============================================================================
 * ParametricEQ4
 * ============================================================================ */
ParametricEQ4::ParametricEQ4()
{
    for (int i = 0; i < 4; i++) update_band(i);
}

void ParametricEQ4::set_sample_rate(float fs)
{
    fs_ = std::max(8000.0f, fs);
    for (int i = 0; i < 4; i++) update_band(i);
}

void ParametricEQ4::reset()
{
    for (int i = 0; i < 4; i++) { fl_[i].reset(); fr_[i].reset(); }
}

void ParametricEQ4::update_band(int b)
{
    if (b < 0 || b >= 4) return;
    if (b == 0) {
        fl_[b].set_lowshelf(freq_[b], q_[b], db_[b], fs_);
        fr_[b].set_lowshelf(freq_[b], q_[b], db_[b], fs_);
    } else if (b == 3) {
        fl_[b].set_highshelf(freq_[b], q_[b], db_[b], fs_);
        fr_[b].set_highshelf(freq_[b], q_[b], db_[b], fs_);
    } else {
        fl_[b].set_peak(freq_[b], q_[b], db_[b], fs_);
        fr_[b].set_peak(freq_[b], q_[b], db_[b], fs_);
    }
}

void ParametricEQ4::set_band(int band, float hz, float q, float db)
{
    if (band < 0 || band >= 4) return;
    freq_[band] = std::max(20.0f, std::min(hz, fs_ * 0.45f));
    q_[band]    = std::max(0.2f, std::min(q, 12.0f));
    db_[band]   = std::max(-18.0f, std::min(db, 18.0f));
    update_band(band);
}

void ParametricEQ4::set_level_db(float db)
{
    level_lin_ = std::pow(10.0f, std::max(-24.0f, std::min(db, 24.0f)) / 20.0f);
}

void ParametricEQ4::process(float* l, float* r, int n)
{
    for (int i = 0; i < n; i++) {
        float xl = l[i];
        float xr = r[i];
        for (int b = 0; b < 4; b++) {
            if (std::fabs(db_[b]) > 0.05f) {
                xl = fl_[b].tick(xl);
                xr = fr_[b].tick(xr);
            }
        }
        l[i] = xl * level_lin_;
        r[i] = xr * level_lin_;
    }
}

/* ============================================================================
 * StereoFDNReverb (8-line Householder FDN + Shimmer)
 * ============================================================================ */
static constexpr int kBaseDelays[8] = { 1051, 1327, 1609, 1877, 2143, 2437, 2749, 3083 };

StereoFDNReverb::StereoFDNReverb()
{
    set_sample_rate(48000.0f);
    set_mode(Hall);
}

void StereoFDNReverb::set_sample_rate(float fs)
{
    fs_ = std::max(8000.0f, fs);
    float scale = fs_ / 48000.0f;
    float mode_scale = 1.0f;
    switch (mode_) {
        case Room:    mode_scale = 0.62f; break;
        case Hall:    mode_scale = 1.15f; break;
        case Plate:   mode_scale = 0.85f; break;
        case Spring:  mode_scale = 0.45f; break;
        case Shimmer: mode_scale = 1.25f; break;
    }
    for (int i = 0; i < kNumLines; i++) {
        int len = std::max(128, static_cast<int>(kBaseDelays[i] * scale * mode_scale) | 1);
        if (len != line_len_[i]) {
            line_len_[i] = len;
            lines_[i].assign(len, 0.0f);
            line_pos_[i] = 0;
            lp_state_[i] = 0.0f;
            hp_state_[i] = 0.0f;
        }
    }
    int pre_max = static_cast<int>(fs_ * 0.25f) + 8;
    pre_l_.assign(pre_max, 0.0f);
    pre_r_.assign(pre_max, 0.0f);
    pre_pos_ = 0;
    shim_buf_.assign(std::max(1024, static_cast<int>(fs_ * 0.08f)), 0.0f);
    shim_w_ = 0;
    shim_ph_ = 0.0f;
    set_params(decay_, damping_, predelay_ms_, tone_hz_, mix_, shimmer_);
}

void StereoFDNReverb::reset()
{
    for (int i = 0; i < kNumLines; i++) {
        std::fill(lines_[i].begin(), lines_[i].end(), 0.0f);
        line_pos_[i] = 0;
        lp_state_[i] = 0.0f;
        hp_state_[i] = 0.0f;
    }
    std::fill(pre_l_.begin(), pre_l_.end(), 0.0f);
    std::fill(pre_r_.begin(), pre_r_.end(), 0.0f);
    std::fill(shim_buf_.begin(), shim_buf_.end(), 0.0f);
    pre_pos_ = 0;
    shim_w_ = 0;
    shim_ph_ = 0.0f;
}

void StereoFDNReverb::set_mode(Mode m)
{
    if (m != mode_) {
        mode_ = m;
        set_sample_rate(fs_);
    }
}

void StereoFDNReverb::set_params(float decay_01, float damping_01, float predelay_ms,
                                 float tone_hz, float mix_01, float shimmer_01)
{
    decay_       = std::max(0.05f, std::min(decay_01, 0.99f));
    damping_     = std::max(0.0f, std::min(damping_01, 0.95f));
    predelay_ms_ = std::max(0.0f, std::min(predelay_ms, 200.0f));
    tone_hz_     = std::max(500.0f, std::min(tone_hz, fs_ * 0.45f));
    mix_         = std::max(0.0f, std::min(mix_01, 1.0f));
    shimmer_     = (mode_ == Shimmer) ? std::max(0.0f, std::min(shimmer_01, 0.85f)) : 0.0f;

    pre_delay_samps_ = std::min(static_cast<int>(pre_l_.size()) - 2,
                                std::max(1, static_cast<int>(predelay_ms_ * fs_ * 0.001f)));
    fb_gain_ = 0.45f + 0.51f * decay_;
    damp_coeff_ = 1.0f - std::exp(-2.0f * kPi * tone_hz_ / fs_);
    damp_coeff_ = std::max(0.05f, std::min(damp_coeff_ * (1.0f - 0.65f * damping_), 0.98f));
    hp_coeff_ = 1.0f - std::exp(-2.0f * kPi * 120.0f / fs_);
}

void StereoFDNReverb::process(float* l, float* r, int n)
{
    const int pre_sz = static_cast<int>(pre_l_.size());
    const int shim_sz = static_cast<int>(shim_buf_.size());
    constexpr float kNorm = 0.35355339f; /* 1 / sqrt(8) */

    for (int i = 0; i < n; i++) {
        float xl = l[i];
        float xr = r[i];

        /* Pre-delay */
        pre_l_[pre_pos_] = xl;
        pre_r_[pre_pos_] = xr;
        int rp = pre_pos_ - pre_delay_samps_;
        if (rp < 0) rp += pre_sz;
        float pl = pre_l_[rp];
        float pr = pre_r_[rp];
        pre_pos_++;
        if (pre_pos_ >= pre_sz) pre_pos_ = 0;

        float in_m = 0.5f * (pl + pr);
        float y[kNumLines];
        float sum = 0.0f;
        for (int k = 0; k < kNumLines; k++) {
            float s = lines_[k][line_pos_[k]];
            /* Damping lowpass + 120 Hz rumble highpass */
            lp_state_[k] += damp_coeff_ * (s - lp_state_[k]);
            hp_state_[k] += hp_coeff_ * (lp_state_[k] - hp_state_[k]);
            if (std::fabs(lp_state_[k]) < 1e-20f) lp_state_[k] = 0.0f;
            if (std::fabs(hp_state_[k]) < 1e-20f) hp_state_[k] = 0.0f;
            y[k] = lp_state_[k] - hp_state_[k];
            sum += y[k];
        }

        /* Optional octave-up shimmer fed back into FDN */
        float shim_out = 0.0f;
        if (shimmer_ > 0.001f && shim_sz > 128) {
            shim_buf_[shim_w_] = sum * kNorm * 0.5f;
            float p0 = shim_ph_;
            float p1 = p0 + 0.5f;
            if (p1 >= 1.0f) p1 -= 1.0f;
            float d0 = (1.0f - p0) * (shim_sz - 4) * 0.5f + 2.0f;
            float d1 = (1.0f - p1) * (shim_sz - 4) * 0.5f + 2.0f;
            auto read_lin = [&](float d) -> float {
                int di = static_cast<int>(d);
                float f = d - static_cast<float>(di);
                int i0 = shim_w_ - di; if (i0 < 0) i0 += shim_sz;
                int i1 = i0 - 1;       if (i1 < 0) i1 += shim_sz;
                return shim_buf_[i0] + f * (shim_buf_[i1] - shim_buf_[i0]);
            };
            float w0 = 0.5f - 0.5f * std::cos(2.0f * kPi * p0);
            float w1 = 0.5f - 0.5f * std::cos(2.0f * kPi * p1);
            shim_out = (w0 * read_lin(d0) + w1 * read_lin(d1)) * shimmer_;
            shim_ph_ += 1.0f / (fs_ * 0.04f); /* +1 octave grain sweep */
            if (shim_ph_ >= 1.0f) shim_ph_ -= 1.0f;
            shim_w_++;
            if (shim_w_ >= shim_sz) shim_w_ = 0;
        }

        /* Householder orthogonal feedback matrix: H*y = y - (2/N)*sum(y) */
        float h_sub = sum * (2.0f / static_cast<float>(kNumLines));
        for (int k = 0; k < kNumLines; k++) {
            float inj = ((k & 1) ? pr : pl) * 0.35f + in_m * 0.15f + shim_out * 0.35f;
            float fb = (y[k] - h_sub) * fb_gain_;
            /* Gentle soft-limit prevents runaway even at decay=0.99 */
            float v = std::tanh((fb + inj) * 0.7f) * 1.42857f;
            lines_[k][line_pos_[k]] = std::isfinite(v) ? v : 0.0f;
            line_pos_[k]++;
            if (line_pos_[k] >= line_len_[k]) line_pos_[k] = 0;
        }

        float wet_l = (y[0] + y[2] + y[4] - y[6]) * 0.5f;
        float wet_r = (y[1] + y[3] - y[5] + y[7]) * 0.5f;
        l[i] = xl * (1.0f - mix_) + wet_l * mix_;
        r[i] = xr * (1.0f - mix_) + wet_r * mix_;
    }
}

/* ============================================================================
 * StereoDelay (4.05 s stereo, 7 modes, smooth glide, BPM sync, bypass trails)
 * ============================================================================ */
static inline float dly_softclip(float x, float lim)
{
    if (!std::isfinite(x)) return 0.0f;
    float t = std::max(-3.0f, std::min(x / lim, 3.0f));
    float t2 = t * t;
    return lim * (t * (27.0f + t2)) / (27.0f + 9.0f * t2);
}

StereoDelay::StereoDelay()
{
    set_sample_rate(48000.0f);
}

void StereoDelay::set_sample_rate(float fs)
{
    fs_ = std::max(8000.0f, std::min(fs, 192000.0f));
    buf_sz_ = std::max(4096, static_cast<int>(std::ceil(fs_ * kMaxSeconds)) + 64);
    buf_l_.assign(static_cast<size_t>(buf_sz_), 0.0f);
    buf_r_.assign(static_cast<size_t>(buf_sz_), 0.0f);
    w_ = 0;
    lp_l_ = lp_r_ = hp_l_ = hp_r_ = 0.0f;
    mod_ph_ = 0.0f;
    rev_ph_ = 0.0f;
    delay_init_ = false;
}

void StereoDelay::reset()
{
    std::fill(buf_l_.begin(), buf_l_.end(), 0.0f);
    std::fill(buf_r_.begin(), buf_r_.end(), 0.0f);
    w_ = 0;
    lp_l_ = lp_r_ = hp_l_ = hp_r_ = 0.0f;
    mod_ph_ = 0.0f;
    rev_ph_ = 0.0f;
    cur_mix_ = target_mix_;
    cur_fb_l_ = target_fb_l_;
    cur_fb_r_ = target_fb_r_;
    cur_level_ = target_level_;
    delay_init_ = false;
}

void StereoDelay::set_mode(Mode m)
{
    mode_ = m;
}

void StereoDelay::set_params(float mix_01, float time_l_ms, float time_r_ms,
                             float fb_l, float fb_r, float tone_hz, float hp_hz,
                             float mod_depth_01, float mod_rate_hz,
                             float spread_neg1_pos1, float level_lin,
                             bool sync, float sync_beats_l, float sync_beats_r,
                             bool trail)
{
    target_mix_   = std::max(0.0f, std::min(std::isfinite(mix_01) ? mix_01 : 0.35f, 1.0f));
    time_l_ms_    = std::max(20.0f, std::min(std::isfinite(time_l_ms) ? time_l_ms : 400.0f, 4000.0f));
    time_r_ms_    = std::max(20.0f, std::min(std::isfinite(time_r_ms) ? time_r_ms : time_l_ms_, 4000.0f));
    target_fb_l_  = std::max(-0.95f, std::min(std::isfinite(fb_l) ? fb_l : 0.35f, 0.95f));
    target_fb_r_  = std::max(-0.95f, std::min(std::isfinite(fb_r) ? fb_r : target_fb_l_, 0.95f));
    tone_hz_      = std::max(300.0f, std::min(std::isfinite(tone_hz) ? tone_hz : 8000.0f, fs_ * 0.45f));
    hp_hz_        = std::max(10.0f, std::min(std::isfinite(hp_hz) ? hp_hz : 40.0f, 2000.0f));
    mod_depth_    = std::max(0.0f, std::min(std::isfinite(mod_depth_01) ? mod_depth_01 : 0.0f, 1.0f));
    mod_rate_hz_  = std::max(0.05f, std::min(std::isfinite(mod_rate_hz) ? mod_rate_hz : 0.7f, 12.0f));
    spread_       = std::max(-1.0f, std::min(std::isfinite(spread_neg1_pos1) ? spread_neg1_pos1 : 1.0f, 1.0f));
    target_level_ = std::max(0.0f, std::min(std::isfinite(level_lin) ? level_lin : 1.0f, 2.0f));
    sync_         = sync;
    sync_beats_l_ = std::max(0.0625f, std::min(std::isfinite(sync_beats_l) ? sync_beats_l : 1.0f, 8.0f));
    sync_beats_r_ = std::max(0.0625f, std::min(std::isfinite(sync_beats_r) ? sync_beats_r : sync_beats_l_, 8.0f));
    trail_        = trail;
}

float StereoDelay::read_interp(const std::vector<float>& buf, float delay_samps) const
{
    const float max_d = static_cast<float>(buf_sz_ - 4);
    float d = std::max(1.0f, std::min(delay_samps, max_d));
    float rp = static_cast<float>(w_) - d;
    if (rp < 0.0f) rp += static_cast<float>(buf_sz_);
    int i0 = static_cast<int>(rp);
    if (i0 >= buf_sz_) i0 -= buf_sz_;
    int i1 = i0 + 1;
    if (i1 >= buf_sz_) i1 = 0;
    float frac = rp - static_cast<float>(i0);
    return buf[static_cast<size_t>(i0)] + frac * (buf[static_cast<size_t>(i1)] - buf[static_cast<size_t>(i0)]);
}

void StereoDelay::process(float* l, float* r, int n, float spb, bool bypassed)
{
    if (n <= 0 || buf_sz_ <= 64) return;
    if (bypassed && !trail_) return;

    const float max_d = static_cast<float>(buf_sz_ - 256);
    const float tgt_l = std::max(64.0f, std::min(
        (sync_ && spb > 0.0f) ? (spb * sync_beats_l_) : (time_l_ms_ * fs_ * 0.001f),
        max_d));
    const float tgt_r = std::max(64.0f, std::min(
        (sync_ && spb > 0.0f) ? (spb * sync_beats_r_) : (time_r_ms_ * fs_ * 0.001f),
        max_d));

    if (!delay_init_) {
        cur_delay_l_ = tgt_l;
        cur_delay_r_ = tgt_r;
        cur_mix_ = target_mix_;
        cur_fb_l_ = target_fb_l_;
        cur_fb_r_ = target_fb_r_;
        cur_level_ = target_level_;
        delay_init_ = true;
    }

    const float lpc = 1.0f - std::exp(-2.0f * kPi * tone_hz_ / fs_);
    const float hpc = 1.0f - std::exp(-2.0f * kPi * hp_hz_ / fs_);
    const float d_coeff = 1.0f - std::exp(-1.0f / (fs_ * 0.012f)); /* ~12 ms smooth glide */
    const float p_coeff = 1.0f - std::exp(-1.0f / (fs_ * 0.005f)); /* ~5 ms param smoothing */
    const float mod_inc = mod_rate_hz_ / fs_;
    const float mod_amp_samps = mod_depth_ * (fs_ * 0.0025f); /* up to +-2.5 ms */

    const float sp_same  = 0.5f * (1.0f + spread_);
    const float sp_cross = 0.5f * (1.0f - spread_);

    for (int i = 0; i < n; i++) {
        cur_delay_l_ += d_coeff * (tgt_l - cur_delay_l_);
        cur_delay_r_ += d_coeff * (tgt_r - cur_delay_r_);
        cur_mix_     += p_coeff * (target_mix_ - cur_mix_);
        cur_fb_l_    += p_coeff * (target_fb_l_ - cur_fb_l_);
        cur_fb_r_    += p_coeff * (target_fb_r_ - cur_fb_r_);
        cur_level_   += p_coeff * (target_level_ - cur_level_);

        /* Guitar-pedal Mix law: 0..50% adds wet on top of unity dry; 50..100% fades dry out */
        float dry_g = (cur_mix_ <= 0.5f) ? 1.0f : (1.0f - cur_mix_) * 2.0f;
        float wet_g = (cur_mix_ <= 0.5f) ? (cur_mix_ * 2.0f) : 1.0f;

        float lfo = 0.0f;
        if (mod_amp_samps > 0.001f) {
            mod_ph_ += mod_inc;
            if (mod_ph_ >= 1.0f) mod_ph_ -= 1.0f;
            lfo = std::sin(2.0f * kPi * mod_ph_) * mod_amp_samps;
        }

        const float xl = l[i];
        const float xr = r[i];
        const float in_l = bypassed ? 0.0f : xl;
        const float in_r = bypassed ? 0.0f : xr;

        float yl = 0.0f;
        float yr = 0.0f;

        if (mode_ == Reverse) {
            const float win = std::max(256.0f, std::min(cur_delay_l_, max_d * 0.48f));
            float p0 = rev_ph_;
            float p1 = p0 + 0.5f;
            if (p1 >= 1.0f) p1 -= 1.0f;
            /* Delay grows at 2x write speed -> read head moves backwards at 1x speed */
            float d0 = 2.0f + p0 * 2.0f * win;
            float d1 = 2.0f + p1 * 2.0f * win;
            float w0 = 0.5f - 0.5f * std::cos(2.0f * kPi * p0);
            float w1 = 0.5f - 0.5f * std::cos(2.0f * kPi * p1);
            yl = w0 * read_interp(buf_l_, d0) + w1 * read_interp(buf_l_, d1);
            yr = w0 * read_interp(buf_r_, d0) + w1 * read_interp(buf_r_, d1);
            rev_ph_ += 1.0f / win;
            if (rev_ph_ >= 1.0f) rev_ph_ -= 1.0f;
        } else {
            yl = read_interp(buf_l_, cur_delay_l_ + lfo);
            yr = read_interp(buf_r_, cur_delay_r_ - lfo);
        }

        /* Feedback tone filters (1-pole LPF + 1-pole HPF) with denormal guard */
        lp_l_ += lpc * (yl - lp_l_);
        hp_l_ += hpc * (lp_l_ - hp_l_);
        if (std::fabs(lp_l_) < 1e-20f) lp_l_ = 0.0f;
        if (std::fabs(hp_l_) < 1e-20f) hp_l_ = 0.0f;
        float fl = lp_l_ - hp_l_;

        lp_r_ += lpc * (yr - lp_r_);
        hp_r_ += hpc * (lp_r_ - hp_r_);
        if (std::fabs(lp_r_) < 1e-20f) lp_r_ = 0.0f;
        if (std::fabs(hp_r_) < 1e-20f) hp_r_ = 0.0f;
        float fr = lp_r_ - hp_r_;

        if (mode_ == PingPong) {
            const float mono_in = 0.5f * (in_l + in_r);
            const float lim = 1.5f;
            buf_l_[static_cast<size_t>(w_)] = dly_softclip(mono_in + cur_fb_l_ * fr, lim);
            buf_r_[static_cast<size_t>(w_)] = dly_softclip(cur_fb_r_ * fl, lim);
        } else {
            const float lim = (mode_ == Tape) ? 1.35f : (mode_ == Analog ? 1.5f : 2.0f);
            buf_l_[static_cast<size_t>(w_)] = dly_softclip(in_l + cur_fb_l_ * fl, lim);
            buf_r_[static_cast<size_t>(w_)] = dly_softclip(in_r + cur_fb_r_ * fr, lim);
        }

        w_++;
        if (w_ >= buf_sz_) w_ = 0;

        float wl = yl;
        float wr = yr;
        if (mode_ == PingPong || mode_ == Dual || spread_ != 1.0f) {
            wl = sp_same * yl + sp_cross * yr;
            wr = sp_same * yr + sp_cross * yl;
        }

        if (bypassed) {
            /* Trail active: preserve full dry signal, add decaying echo tail */
            l[i] = xl + wet_g * cur_level_ * wl;
            r[i] = xr + wet_g * cur_level_ * wr;
        } else {
            l[i] = dry_g * xl + wet_g * cur_level_ * wl;
            r[i] = dry_g * xr + wet_g * cur_level_ * wr;
        }
    }
}

/* ============================================================================
 * PitchShifter (dual-grain Hann-windowed)
 * ============================================================================ */
PitchShifter::PitchShifter()
{
    set_sample_rate(48000.0f);
}

void PitchShifter::set_sample_rate(float fs)
{
    fs_ = std::max(8000.0f, fs);
    int sz = std::max(1024, static_cast<int>(fs_ * 0.08f));
    buf_l_.assign(sz, 0.0f);
    buf_r_.assign(sz, 0.0f);
    w_ = 0;
    ph_ = 0.0f;
}

void PitchShifter::reset()
{
    std::fill(buf_l_.begin(), buf_l_.end(), 0.0f);
    std::fill(buf_r_.begin(), buf_r_.end(), 0.0f);
    w_ = 0;
    ph_ = 0.0f;
}

void PitchShifter::set_params(float semitones, float mix_01, float level_lin)
{
    semitones_ = std::max(-24.0f, std::min(semitones, 24.0f));
    mix_ = std::max(0.0f, std::min(mix_01, 1.0f));
    level_ = std::max(0.0f, std::min(level_lin, 4.0f));
}

void PitchShifter::process(float* l, float* r, int n)
{
    const int sz = static_cast<int>(buf_l_.size());
    float ratio = std::pow(2.0f, semitones_ / 12.0f);
    float dph = (1.0f - ratio) / (static_cast<float>(sz) * 0.5f);

    for (int i = 0; i < n; i++) {
        buf_l_[w_] = l[i];
        buf_r_[w_] = r[i];

        float p0 = ph_;
        float p1 = p0 + 0.5f;
        if (p1 >= 1.0f) p1 -= 1.0f;
        float d0 = p0 * (sz * 0.5f) + 2.0f;
        float d1 = p1 * (sz * 0.5f) + 2.0f;

        auto rd = [&](const std::vector<float>& b, float d) -> float {
            int di = static_cast<int>(d);
            float f = d - static_cast<float>(di);
            int i0 = w_ - di; if (i0 < 0) i0 += sz;
            int i1 = i0 - 1;  if (i1 < 0) i1 += sz;
            return b[i0] + f * (b[i1] - b[i0]);
        };

        float w0 = 0.5f - 0.5f * std::cos(2.0f * kPi * p0);
        float w1 = 0.5f - 0.5f * std::cos(2.0f * kPi * p1);
        float wl = w0 * rd(buf_l_, d0) + w1 * rd(buf_l_, d1);
        float wr = w0 * rd(buf_r_, d0) + w1 * rd(buf_r_, d1);

        l[i] = (l[i] * (1.0f - mix_) + wl * mix_) * level_;
        r[i] = (r[i] * (1.0f - mix_) + wr * mix_) * level_;

        ph_ += dph;
        while (ph_ >= 1.0f) ph_ -= 1.0f;
        while (ph_ < 0.0f)  ph_ += 1.0f;
        w_++;
        if (w_ >= sz) w_ = 0;
    }
}

/* ============================================================================
 * VolumePanFX
 * ============================================================================ */
void VolumePanFX::process(float* l, float* r, int n)
{
    float p = std::max(-1.0f, std::min(pan_, 1.0f));
    float gl = std::cos((p + 1.0f) * 0.25f * kPi);
    float gr = std::sin((p + 1.0f) * 0.25f * kPi);
    /* Scale so pan=0 gives unity (1.0, 1.0) */
    gl *= 1.41421356f;
    gr *= 1.41421356f;
    for (int i = 0; i < n; i++) {
        cur_gain_ += 0.02f * (target_gain_ - cur_gain_);
        l[i] *= cur_gain_ * gl;
        r[i] *= cur_gain_ * gr;
    }
}

/* ============================================================================
 * StereoLooper (60 seconds stereo)
 * ============================================================================ */
StereoLooper::StereoLooper()
{
    max_frames_ = static_cast<int>(fs_ * kMaxSeconds);
}

void StereoLooper::set_sample_rate(float fs)
{
    fs_ = std::max(8000.0f, fs);
    max_frames_ = static_cast<int>(fs_ * kMaxSeconds);
    if (!buf_l_.empty()) {
        buf_l_.assign(max_frames_, 0.0f);
        buf_r_.assign(max_frames_, 0.0f);
        undo_l_.clear();
        undo_r_.clear();
        has_undo_ = false;
        loop_len_ = 0;
        play_pos_ = 0;
        state_ = Stopped;
    }
}

void StereoLooper::ensure_allocated()
{
    if (buf_l_.empty()) {
        buf_l_.assign(max_frames_, 0.0f);
        buf_r_.assign(max_frames_, 0.0f);
    }
}

void StereoLooper::set_action(int action, float level)
{
    level_ = std::max(0.0f, std::min(level, 2.0f));
    switch (action) {
        case 0: /* STOP */
            state_ = Stopped;
            break;
        case 1: /* RECORD */
            ensure_allocated();
            std::fill(buf_l_.begin(), buf_l_.end(), 0.0f);
            std::fill(buf_r_.begin(), buf_r_.end(), 0.0f);
            loop_len_ = 0;
            play_pos_ = 0;
            has_undo_ = false;
            state_ = Recording;
            break;
        case 2: /* PLAY */
            if (loop_len_ > 0) {
                if (state_ == Stopped) play_pos_ = 0;
                state_ = Playing;
            } else {
                state_ = Stopped;
            }
            break;
        case 3: /* OVERDUB */
            if (loop_len_ > 0) {
                ensure_allocated();
                undo_l_.assign(buf_l_.begin(), buf_l_.begin() + loop_len_);
                undo_r_.assign(buf_r_.begin(), buf_r_.begin() + loop_len_);
                has_undo_ = true;
                state_ = Overdubbing;
            } else {
                set_action(1, level);
            }
            break;
        case 4: /* CLEAR */
            if (!buf_l_.empty()) {
                std::fill(buf_l_.begin(), buf_l_.end(), 0.0f);
                std::fill(buf_r_.begin(), buf_r_.end(), 0.0f);
            }
            undo_l_.clear();
            undo_r_.clear();
            has_undo_ = false;
            loop_len_ = 0;
            play_pos_ = 0;
            state_ = Stopped;
            break;
        case 5: /* UNDO */
            if (has_undo_ && static_cast<int>(undo_l_.size()) == loop_len_) {
                std::copy(undo_l_.begin(), undo_l_.end(), buf_l_.begin());
                std::copy(undo_r_.begin(), undo_r_.end(), buf_r_.begin());
                has_undo_ = false;
            }
            break;
        default:
            break;
    }
}

void StereoLooper::process(const float* in_l, const float* in_r, float* out_l, float* out_r, int n)
{
    if (state_ == Stopped || buf_l_.empty()) return;

    for (int i = 0; i < n; i++) {
        if (state_ == Recording) {
            if (play_pos_ < max_frames_) {
                buf_l_[play_pos_] = in_l[i];
                buf_r_[play_pos_] = in_r[i];
                play_pos_++;
                loop_len_ = play_pos_;
            } else {
                play_pos_ = 0;
                state_ = Playing;
            }
        } else if (state_ == Playing) {
            if (loop_len_ <= 0) break;
            out_l[i] += buf_l_[play_pos_] * level_;
            out_r[i] += buf_r_[play_pos_] * level_;
            play_pos_++;
            if (play_pos_ >= loop_len_) play_pos_ = 0;
        } else if (state_ == Overdubbing) {
            if (loop_len_ <= 0) break;
            float bl = buf_l_[play_pos_];
            float br = buf_r_[play_pos_];
            buf_l_[play_pos_] = std::max(-2.0f, std::min(2.0f, bl + in_l[i]));
            buf_r_[play_pos_] = std::max(-2.0f, std::min(2.0f, br + in_r[i]));
            out_l[i] += bl * level_;
            out_r[i] += br * level_;
            play_pos_++;
            if (play_pos_ >= loop_len_) play_pos_ = 0;
        }
    }
}

/* ============================================================================
 * DrumMachine (13 Core 1 PCM samples, 8 built-in 16-step patterns)
 * ============================================================================ */
struct DrumPattern {
    /* Bitmask for each of 13 drum voices (bit s = step s, 0..15) */
    uint16_t steps[13];
};

/* Voices: 0=kick, 1=low_tom, 2=snare_1, 3=hh_closed, 4=mid_tom, 5=rim, 6=clap,
 *         7=hh_open, 8=ride, 9=crash, 10=shaker, 11=floor_tom, 12=hh_pedal */
static constexpr DrumPattern kPatterns[8] = {
    /* 0: Classic Rock */
    {{ 0x0501, 0x0000, 0x1010, 0x5555, 0x0000, 0x0000, 0x0000, 0x8000, 0x0000, 0x0001, 0x0000, 0x0000, 0x0000 }},
    /* 1: Hard Rock / Driving 8ths */
    {{ 0x2505, 0x0000, 0x1010, 0xFFFF, 0x0000, 0x0000, 0x0000, 0x4000, 0x0000, 0x0001, 0x0000, 0x0000, 0x0000 }},
    /* 2: Blues Shuffle */
    {{ 0x1111, 0x0000, 0x4040, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0xDADA, 0x0000, 0x0000, 0x0000, 0x1010 }},
    /* 3: Metal Double-Kick */
    {{ 0xAAAA | 0x5555, 0x0000, 0x1010, 0x0000, 0x0000, 0x0000, 0x0000, 0x5555, 0x0000, 0x0101, 0x0000, 0x0000, 0x0000 }},
    /* 4: Funk Groove */
    {{ 0x2409, 0x0000, 0x1090, 0xBDBD, 0x0000, 0x0204, 0x1010, 0x4200, 0x0000, 0x0000, 0xFFFF, 0x0000, 0x0000 }},
    /* 5: Jazz Swing */
    {{ 0x0101, 0x0000, 0x0000, 0x0000, 0x0000, 0x4020, 0x0000, 0x0000, 0x5D5D, 0x0000, 0x0000, 0x0000, 0x1010 }},
    /* 6: Pop Four-on-the-Floor */
    {{ 0x1111, 0x0000, 0x1010, 0x5555, 0x0000, 0x0000, 0x1010, 0x0000, 0x0000, 0x0000, 0xAAAA, 0x0000, 0x0000 }},
    /* 7: Tom Ballad */
    {{ 0x0201, 0x0400, 0x0010, 0x5555, 0x2000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x0000, 0x8000, 0x0000 }},
};

DrumMachine::DrumMachine()
{
    reset();
}

void DrumMachine::set_sample_rate(float fs)
{
    fs_ = std::max(8000.0f, fs);
}

void DrumMachine::reset()
{
    for (auto& v : voices_) v.active = false;
    step_phase_ = 0.0;
    cur_step_ = 0;
}

bool DrumMachine::load_drum_kit(const std::string& bin_path, const std::string& manifest_path)
{
    std::ifstream mifs(manifest_path);
    std::ifstream bifs(bin_path, std::ios::binary);
    if (!mifs || !bifs) return false;

    std::string mtext((std::istreambuf_iterator<char>(mifs)), std::istreambuf_iterator<char>());
    bifs.seekg(0, std::ios::end);
    std::streamsize bsz = bifs.tellg();
    bifs.seekg(0, std::ios::beg);
    if (bsz <= 0) return false;

    std::vector<int16_t> raw(static_cast<size_t>(bsz / 2));
    if (!bifs.read(reinterpret_cast<char*>(raw.data()), static_cast<std::streamsize>(raw.size() * 2))) {
        return false;
    }

    /* Extract offset_samples & length_samples entries from manifest.json */
    std::regex re(R"(\{\s*\"index\"\s*:\s*(\d+)[\s\S]*?\"offset_samples\"\s*:\s*(\d+)\s*,\s*\"length_samples\"\s*:\s*(\d+))");
    samples_.clear();
    static constexpr float kPans[13] = {
        0.0f, -0.35f, -0.1f, 0.35f, 0.0f, -0.2f, 0.2f, 0.45f, 0.55f, -0.55f, 0.4f, 0.35f, 0.25f
    };
    static constexpr float kGains[13] = {
        0.95f, 0.65f, 0.80f, 0.42f, 0.62f, 0.55f, 0.60f, 0.50f, 0.40f, 0.38f, 0.35f, 0.68f, 0.40f
    };

    auto begin = std::sregex_iterator(mtext.begin(), mtext.end(), re);
    auto end = std::sregex_iterator();
    for (auto it = begin; it != end; ++it) {
        int idx = std::stoi((*it)[1].str());
        size_t off = static_cast<size_t>(std::stoull((*it)[2].str()));
        size_t len = static_cast<size_t>(std::stoull((*it)[3].str()));
        if (off + len > raw.size()) continue;
        Sample s;
        s.pcm.resize(len);
        for (size_t k = 0; k < len; k++) {
            s.pcm[k] = static_cast<float>(raw[off + k]) / 32768.0f;
        }
        s.pan = (idx >= 0 && idx < 13) ? kPans[idx] : 0.0f;
        s.gain = (idx >= 0 && idx < 13) ? kGains[idx] : 0.6f;
        samples_.push_back(std::move(s));
    }
    kit_sr_ = 48000.0f;
    return !samples_.empty();
}

void DrumMachine::set_state(bool playing, int pattern, float bpm, float level)
{
    bool was_playing = playing_;
    playing_ = playing;
    pattern_ = ((pattern % 8) + 8) % 8;
    bpm_ = std::max(40.0f, std::min(bpm, 260.0f));
    level_ = std::max(0.0f, std::min(level, 2.0f));
    if (playing_ && !was_playing) {
        step_phase_ = 0.0;
        cur_step_ = 0;
        /* Trigger step 0 immediately for tight start */
        if (!samples_.empty()) {
            const DrumPattern& pat = kPatterns[pattern_];
            for (int v = 0; v < 13 && v < static_cast<int>(samples_.size()); v++) {
                if (pat.steps[v] & 1u) {
                    for (auto& voice : voices_) {
                        if (!voice.active) {
                            voice.sample_idx = v;
                            voice.pos = 0.0f;
                            voice.vel = 0.9f;
                            voice.active = true;
                            break;
                        }
                    }
                }
            }
            cur_step_ = 1;
        }
    }
}

void DrumMachine::process_add(float* out_l, float* out_r, int n)
{
    if (samples_.empty() || (!playing_ && level_ <= 0.0001f)) return;

    const double samples_per_step = static_cast<double>(fs_) * 60.0 / (static_cast<double>(bpm_) * 4.0);
    const float pitch_ratio = kit_sr_ / fs_;
    const DrumPattern& pat = kPatterns[pattern_];

    for (int i = 0; i < n; i++) {
        if (playing_) {
            step_phase_ += 1.0;
            if (step_phase_ >= samples_per_step) {
                step_phase_ -= samples_per_step;
                uint16_t mask = static_cast<uint16_t>(1u << cur_step_);
                for (int v = 0; v < 13 && v < static_cast<int>(samples_.size()); v++) {
                    if (pat.steps[v] & mask) {
                        /* Choke open hi-hat when closed/pedal hits */
                        if (v == 3 || v == 12) {
                            for (auto& vc : voices_) {
                                if (vc.active && vc.sample_idx == 7) vc.active = false;
                            }
                        }
                        for (auto& vc : voices_) {
                            if (!vc.active) {
                                vc.sample_idx = v;
                                vc.pos = 0.0f;
                                vc.vel = (cur_step_ % 4 == 0) ? 1.0f : 0.78f;
                                vc.active = true;
                                break;
                            }
                        }
                    }
                }
                cur_step_ = (cur_step_ + 1) & 15;
            }
        }

        float ml = 0.0f;
        float mr = 0.0f;
        for (auto& vc : voices_) {
            if (!vc.active) continue;
            const Sample& s = samples_[vc.sample_idx];
            int idx = static_cast<int>(vc.pos);
            if (idx + 1 >= static_cast<int>(s.pcm.size())) {
                vc.active = false;
                continue;
            }
            float f = vc.pos - static_cast<float>(idx);
            float smp = (s.pcm[idx] + f * (s.pcm[idx + 1] - s.pcm[idx])) * vc.vel * s.gain;
            float gl = 0.7071f * (1.0f - s.pan * 0.6f);
            float gr = 0.7071f * (1.0f + s.pan * 0.6f);
            ml += smp * gl;
            mr += smp * gr;
            vc.pos += pitch_ratio;
        }
        out_l[i] += ml * level_;
        out_r[i] += mr * level_;
    }
}

/* ============================================================================
 * YinTuner
 * ============================================================================ */
YinTuner::YinTuner()
{
    reset();
}

void YinTuner::set_sample_rate(float fs)
{
    fs_ = std::max(8000.0f, fs);
}

void YinTuner::reset()
{
    std::memset(ring_, 0, sizeof(ring_));
    wp_ = 0;
    samples_since_update_ = 0;
    freq_hz_ = 0.0f;
    cents_ = 0.0f;
    confidence_ = 0.0f;
    std::strcpy(note_name_, "--");
}

void YinTuner::feed(const float* in_l, const float* in_r, int n)
{
    for (int i = 0; i < n; i++) {
        ring_[wp_] = 0.5f * (in_l[i] + in_r[i]);
        wp_ = (wp_ + 1) & (kBufSize - 1);
    }
    samples_since_update_ += n;
    if (samples_since_update_ >= 1024) {
        samples_since_update_ = 0;
        compute();
    }
}

void YinTuner::compute()
{
    float win[kWinSize];
    int start = (wp_ - kWinSize + kBufSize) & (kBufSize - 1);
    float energy = 0.0f;
    for (int i = 0; i < kWinSize; i++) {
        float s = ring_[(start + i) & (kBufSize - 1)];
        win[i] = s;
        energy += s * s;
    }
    if (energy < 1e-4f * kWinSize) {
        confidence_ = 0.0f;
        return;
    }

    const int tau_min = std::max(2, static_cast<int>(fs_ / 1200.0f));
    const int tau_max = std::min(kWinSize / 2 - 2, static_cast<int>(fs_ / 40.0f));
    std::vector<float> diff(tau_max + 2, 0.0f);
    std::vector<float> cmnd(tau_max + 2, 1.0f);

    const int half = kWinSize / 2;
    for (int tau = 1; tau <= tau_max + 1; tau++) {
        float d = 0.0f;
        for (int i = 0; i < half; i++) {
            float delta = win[i] - win[i + tau];
            d += delta * delta;
        }
        diff[tau] = d;
    }

    float running = 0.0f;
    for (int tau = 1; tau <= tau_max + 1; tau++) {
        running += diff[tau];
        cmnd[tau] = running > 1e-12f ? (diff[tau] * static_cast<float>(tau) / running) : 1.0f;
    }

    constexpr float kThreshold = 0.15f;
    int best_tau = -1;
    for (int tau = tau_min; tau <= tau_max; tau++) {
        if (cmnd[tau] < kThreshold) {
            while (tau + 1 <= tau_max && cmnd[tau + 1] < cmnd[tau]) {
                tau++;
            }
            best_tau = tau;
            break;
        }
    }
    if (best_tau < 0) {
        float min_v = 1e9f;
        for (int tau = tau_min; tau <= tau_max; tau++) {
            if (cmnd[tau] < min_v) {
                min_v = cmnd[tau];
                best_tau = tau;
            }
        }
        if (min_v > 0.35f) {
            confidence_ = 0.0f;
            return;
        }
    }

    /* Parabolic interpolation for sub-sample accuracy (< ±0.5 cent!) */
    float s0 = cmnd[best_tau - 1];
    float s1 = cmnd[best_tau];
    float s2 = cmnd[best_tau + 1];
    float denom = 2.0f * (2.0f * s1 - s2 - s0);
    float better_tau = static_cast<float>(best_tau);
    if (std::fabs(denom) > 1e-12f) {
        better_tau += (s2 - s0) / denom;
    }
    if (better_tau <= 1.0f) return;

    float hz = fs_ / better_tau;
    float midi = 69.0f + 12.0f * std::log2(hz / 440.0f);
    int nearest = static_cast<int>(std::lround(midi));
    float cents = (midi - static_cast<float>(nearest)) * 100.0f;

    static const char* kNotes[12] = { "C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B" };
    int note_idx = ((nearest % 12) + 12) % 12;
    int octave = (nearest / 12) - 1;
    std::snprintf(note_name_, sizeof(note_name_), "%s%d", kNotes[note_idx], octave);

    freq_hz_ = hz;
    cents_ = cents;
    confidence_ = std::max(0.0f, std::min(1.0f, 1.0f - s1));
}

} /* namespace ampero */
