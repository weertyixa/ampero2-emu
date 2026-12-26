#include "ir_convolver.h"

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <fstream>

namespace ampero {

static constexpr float kPi = 3.14159265358979323846f;
static constexpr int   kDirectMaxTaps = 512;
static constexpr int   kPartSize = 128;
static constexpr int   kFftSize = 256;
static constexpr int   kMaxIrSamples = 65536;

void IRConvolver::Biquad::set_hpf(float hz, float fs)
{
    hz = std::max(10.0f, std::min(hz, fs * 0.45f));
    float w0 = 2.0f * kPi * hz / fs;
    float cw = std::cos(w0);
    float al = std::sin(w0) / (2.0f * 0.70710678f);
    float a0 = 1.0f + al;
    b0 = ((1.0f + cw) * 0.5f) / a0;
    b1 = (-(1.0f + cw)) / a0;
    b2 = b0;
    a1 = (-2.0f * cw) / a0;
    a2 = (1.0f - al) / a0;
}

void IRConvolver::Biquad::set_lpf(float hz, float fs)
{
    hz = std::max(100.0f, std::min(hz, fs * 0.48f));
    float w0 = 2.0f * kPi * hz / fs;
    float cw = std::cos(w0);
    float al = std::sin(w0) / (2.0f * 0.70710678f);
    float a0 = 1.0f + al;
    b0 = ((1.0f - cw) * 0.5f) / a0;
    b1 = (1.0f - cw) / a0;
    b2 = b0;
    a1 = (-2.0f * cw) / a0;
    a2 = (1.0f - al) / a0;
}

/* Iterative radix-2 Cooley-Tukey FFT */
void IRConvolver::fft(Complex* data, int n, bool inverse)
{
    /* Bit-reversal permutation */
    int j = 0;
    for (int i = 1; i < n; i++) {
        int bit = n >> 1;
        while (j & bit) {
            j ^= bit;
            bit >>= 1;
        }
        j ^= bit;
        if (i < j) {
            std::swap(data[i], data[j]);
        }
    }

    float sign = inverse ? 1.0f : -1.0f;
    for (int len = 2; len <= n; len <<= 1) {
        float ang = sign * 2.0f * kPi / static_cast<float>(len);
        float wlen_re = std::cos(ang);
        float wlen_im = std::sin(ang);
        int half = len >> 1;
        for (int i = 0; i < n; i += len) {
            float w_re = 1.0f;
            float w_im = 0.0f;
            for (int k = 0; k < half; k++) {
                Complex u = data[i + k];
                Complex v = data[i + k + half];
                float t_re = v.re * w_re - v.im * w_im;
                float t_im = v.re * w_im + v.im * w_re;
                data[i + k]        = { u.re + t_re, u.im + t_im };
                data[i + k + half] = { u.re - t_re, u.im - t_im };
                float next_re = w_re * wlen_re - w_im * wlen_im;
                w_im = w_re * wlen_im + w_im * wlen_re;
                w_re = next_re;
            }
        }
    }

    if (inverse) {
        float inv_n = 1.0f / static_cast<float>(n);
        for (int i = 0; i < n; i++) {
            data[i].re *= inv_n;
            data[i].im *= inv_n;
        }
    }
}

std::vector<float> IRConvolver::resample_linear_cubic(const float* src, int src_n, float src_sr, float dst_sr)
{
    if (src_n <= 0) return {};
    if (std::fabs(src_sr - dst_sr) < 1.0f) {
        return std::vector<float>(src, src + src_n);
    }
    double ratio = static_cast<double>(src_sr) / static_cast<double>(dst_sr);
    int dst_n = static_cast<int>(std::ceil(static_cast<double>(src_n) / ratio));
    dst_n = std::max(1, std::min(dst_n, kMaxIrSamples));
    std::vector<float> out(dst_n, 0.0f);

    auto at = [&](int idx) -> float {
        if (idx < 0 || idx >= src_n) return 0.0f;
        return src[idx];
    };

    for (int i = 0; i < dst_n; i++) {
        double pos = static_cast<double>(i) * ratio;
        int p = static_cast<int>(std::floor(pos));
        float t = static_cast<float>(pos - static_cast<double>(p));
        /* Catmull-Rom cubic interpolation */
        float y0 = at(p - 1);
        float y1 = at(p);
        float y2 = at(p + 1);
        float y3 = at(p + 2);
        float c0 = y1;
        float c1 = 0.5f * (y2 - y0);
        float c2 = y0 - 2.5f * y1 + 2.0f * y2 - 0.5f * y3;
        float c3 = 0.5f * (y3 - y0) + 1.5f * (y1 - y2);
        out[i] = ((c3 * t + c2) * t + c1) * t + c0;
    }
    return out;
}

void IRConvolver::ConvBank::clear_state()
{
    if (use_direct) {
        std::fill(fir_hist_l.begin(), fir_hist_l.end(), 0.0f);
        std::fill(fir_hist_r.begin(), fir_hist_r.end(), 0.0f);
        fir_pos = 0;
    } else {
        std::fill(head_hist_l.begin(), head_hist_l.end(), 0.0f);
        std::fill(head_hist_r.begin(), head_hist_r.end(), 0.0f);
        head_pos = 0;
        for (auto& v : fdl_l) std::fill(v.begin(), v.end(), Complex{0.0f, 0.0f});
        for (auto& v : fdl_r) std::fill(v.begin(), v.end(), Complex{0.0f, 0.0f});
        fdl_pos = 0;
        std::fill(in_buf_l.begin(), in_buf_l.end(), 0.0f);
        std::fill(in_buf_r.begin(), in_buf_r.end(), 0.0f);
        std::fill(out_buf_l.begin(), out_buf_l.end(), 0.0f);
        std::fill(out_buf_r.begin(), out_buf_r.end(), 0.0f);
        io_pos = 0;
    }
}

void IRConvolver::ConvBank::prepare(const std::vector<float>& ir)
{
    valid = false;
    ir_len = static_cast<int>(ir.size());
    if (ir_len <= 0) return;

    if (ir_len <= kDirectMaxTaps) {
        use_direct = true;
        fir_taps = ir;
        /* Pad to multiple of 4 for clean auto-vectorization */
        while (fir_taps.size() & 3u) fir_taps.push_back(0.0f);
        fir_hist_l.assign(fir_taps.size() * 2, 0.0f);
        fir_hist_r.assign(fir_taps.size() * 2, 0.0f);
        fir_pos = 0;
        valid = true;
        return;
    }

    use_direct = false;
    part_size = kPartSize;
    fft_size = kFftSize;
    num_parts = (ir_len + part_size - 1) / part_size;
    tail_parts = std::max(0, num_parts - 1);

    /* Partition 0: direct FIR head (0 samples latency!) */
    head_taps.assign(part_size, 0.0f);
    int head_n = std::min(part_size, ir_len);
    for (int k = 0; k < head_n; k++) {
        head_taps[k] = ir[k];
    }
    head_hist_l.assign(part_size * 2, 0.0f);
    head_hist_r.assign(part_size * 2, 0.0f);
    head_pos = 0;

    /* Partitions 1..num_parts-1: FFT overlap-save tail aligned at offset B */
    H_parts.assign(tail_parts, std::vector<Complex>(fft_size, {0.0f, 0.0f}));
    for (int tp = 0; tp < tail_parts; tp++) {
        int off = (tp + 1) * part_size;
        int copy_n = std::min(part_size, ir_len - off);
        for (int k = 0; k < copy_n; k++) {
            H_parts[tp][k].re = ir[off + k];
        }
        IRConvolver::fft(H_parts[tp].data(), fft_size, false);
    }

    fdl_l.assign(std::max(1, tail_parts), std::vector<Complex>(fft_size, {0.0f, 0.0f}));
    fdl_r.assign(std::max(1, tail_parts), std::vector<Complex>(fft_size, {0.0f, 0.0f}));
    fdl_pos = 0;
    in_buf_l.assign(fft_size, 0.0f);
    in_buf_r.assign(fft_size, 0.0f);
    out_buf_l.assign(part_size, 0.0f);
    out_buf_r.assign(part_size, 0.0f);
    io_pos = 0;
    valid = true;
}

void IRConvolver::ConvBank::process_block(const float* in_l, const float* in_r, float* out_l, float* out_r, int n)
{
    if (!valid) {
        std::memcpy(out_l, in_l, sizeof(float) * n);
        std::memcpy(out_r, in_r, sizeof(float) * n);
        return;
    }

    if (use_direct) {
        const int taps = static_cast<int>(fir_taps.size());
        const float* h = fir_taps.data();
        float* hl = fir_hist_l.data();
        float* hr = fir_hist_r.data();
        int wp = fir_pos;

        for (int i = 0; i < n; i++) {
            /* Double-buffered circular history avoids modulo inside inner dot product */
            hl[wp] = in_l[i];
            hl[wp + taps] = in_l[i];
            hr[wp] = in_r[i];
            hr[wp + taps] = in_r[i];

            const float* pl = hl + wp + taps;
            const float* pr = hr + wp + taps;
            float accl = 0.0f;
            float accr = 0.0f;
            for (int k = 0; k < taps; k++) {
                float hk = h[k];
                accl += hk * pl[-k];
                accr += hk * pr[-k];
            }
            out_l[i] = accl;
            out_r[i] = accr;
            wp++;
            if (wp >= taps) wp = 0;
        }
        fir_pos = wp;
        return;
    }

    /* Hybrid Zero-Latency Partitioned Convolution:
     *   Direct FIR for h[0..B-1] (0 samples latency) +
     *   FFT overlap-save tail for h[B..ir_len-1] aligned precisely to sample B. */
    const float* hh = head_taps.data();
    float* hhl = head_hist_l.data();
    float* hhr = head_hist_r.data();
    int hp = head_pos;

    for (int i = 0; i < n; i++) {
        const float xl = in_l[i];
        const float xr = in_r[i];

        /* 1) Direct head partition (h[0..part_size-1]) -> ZERO delay! */
        hhl[hp] = xl;
        hhl[hp + part_size] = xl;
        hhr[hp] = xr;
        hhr[hp + part_size] = xr;

        const float* pl = hhl + hp + part_size;
        const float* pr = hhr + hp + part_size;
        float accl = 0.0f;
        float accr = 0.0f;
        for (int k = 0; k < part_size; k++) {
            float hk = hh[k];
            accl += hk * pl[-k];
            accr += hk * pr[-k];
        }
        hp++;
        if (hp >= part_size) hp = 0;

        /* 2) Sum direct head + pre-computed aligned FFT tail sample */
        out_l[i] = accl + out_buf_l[io_pos];
        out_r[i] = accr + out_buf_r[io_pos];

        /* 3) Feed rolling 2B FFT overlap-save input buffer */
        in_buf_l[part_size + io_pos] = xl;
        in_buf_r[part_size + io_pos] = xr;
        io_pos++;

        if (io_pos >= part_size) {
            io_pos = 0;
            if (tail_parts > 0) {
                Complex spec_l[kFftSize];
                Complex spec_r[kFftSize];

                /* Pack time-domain frame for L and R (2B samples: [prev B, cur B]) */
                for (int k = 0; k < fft_size; k++) {
                    spec_l[k] = { in_buf_l[k], 0.0f };
                    spec_r[k] = { in_buf_r[k], 0.0f };
                }
                IRConvolver::fft(spec_l, fft_size, false);
                IRConvolver::fft(spec_r, fft_size, false);

                /* Push current block spectrum into FDL (fdl_pos holds block m-1 for next block m!) */
                fdl_pos--;
                if (fdl_pos < 0) fdl_pos = tail_parts - 1;
                std::memcpy(fdl_l[fdl_pos].data(), spec_l, sizeof(Complex) * fft_size);
                std::memcpy(fdl_r[fdl_pos].data(), spec_r, sizeof(Complex) * fft_size);

                /* Accumulate tail partitions tp=0..tail_parts-1 (H_parts[tp] == h[(tp+1)*B ..]) */
                Complex acc_l[kFftSize];
                Complex acc_r[kFftSize];
                std::memset(acc_l, 0, sizeof(acc_l));
                std::memset(acc_r, 0, sizeof(acc_r));

                for (int tp = 0; tp < tail_parts; tp++) {
                    int slot = fdl_pos + tp;
                    if (slot >= tail_parts) slot -= tail_parts;
                    const Complex* H  = H_parts[tp].data();
                    const Complex* XL = fdl_l[slot].data();
                    const Complex* XR = fdl_r[slot].data();
                    for (int k = 0; k < fft_size; k++) {
                        float hr = H[k].re;
                        float hi = H[k].im;
                        acc_l[k].re += XL[k].re * hr - XL[k].im * hi;
                        acc_l[k].im += XL[k].re * hi + XL[k].im * hr;
                        acc_r[k].re += XR[k].re * hr - XR[k].im * hi;
                        acc_r[k].im += XR[k].re * hi + XR[k].im * hr;
                    }
                }

                IRConvolver::fft(acc_l, fft_size, true);
                IRConvolver::fft(acc_r, fft_size, true);

                /* Keep second half (valid overlap-save linear convolution for next block m) */
                for (int k = 0; k < part_size; k++) {
                    out_buf_l[k] = acc_l[part_size + k].re;
                    out_buf_r[k] = acc_r[part_size + k].re;
                }
            }

            /* Shift input overlap buffer left by part_size */
            std::memmove(in_buf_l.data(), in_buf_l.data() + part_size, sizeof(float) * part_size);
            std::memmove(in_buf_r.data(), in_buf_r.data() + part_size, sizeof(float) * part_size);
        }
    }
    head_pos = hp;
}

IRConvolver::IRConvolver()
{
    set_tone(20.0f, 20000.0f, 1.0f);
}

void IRConvolver::set_sample_rate(float fs)
{
    if (fs < 8000.0f || fs > 192000.0f) return;
    if (std::fabs(fs - sample_rate_) < 0.5f) return;
    sample_rate_ = fs;
    set_tone(low_cut_hz_, high_cut_hz_, gain_);
    if (!raw_ir_.empty()) {
        std::vector<float> res = resample_linear_cubic(raw_ir_.data(), static_cast<int>(raw_ir_.size()),
                                                       raw_ir_sr_, sample_rate_);
        cur_.prepare(res);
        prev_.valid = false;
        xfade_pos_ = xfade_len_;
        ir_len_ = static_cast<int>(res.size());
    }
}

void IRConvolver::reset()
{
    cur_.clear_state();
    prev_.clear_state();
    xfade_pos_ = xfade_len_;
    hpf_l_.reset();
    hpf_r_.reset();
    lpf_l_.reset();
    lpf_r_.reset();
}

void IRConvolver::set_tone(float low_cut_hz, float high_cut_hz, float gain_linear)
{
    low_cut_hz_ = std::max(10.0f, std::min(low_cut_hz, 4000.0f));
    high_cut_hz_ = std::max(500.0f, std::min(high_cut_hz, sample_rate_ * 0.48f));
    gain_ = std::max(0.0f, std::min(gain_linear, 8.0f));
    hpf_l_.set_hpf(low_cut_hz_, sample_rate_);
    hpf_r_.set_hpf(low_cut_hz_, sample_rate_);
    lpf_l_.set_lpf(high_cut_hz_, sample_rate_);
    lpf_r_.set_lpf(high_cut_hz_, sample_rate_);
}

bool IRConvolver::load_ir(const float* samples, int num_samples, float ir_sr)
{
    if (!samples || num_samples <= 0) return false;
    int clamped_n = std::min(num_samples, kMaxIrSamples);
    if (ir_sr <= 1000.0f) ir_sr = sample_rate_;

    raw_ir_.assign(samples, samples + clamped_n);
    raw_ir_sr_ = ir_sr;
    for (float& s : raw_ir_) {
        if (!std::isfinite(s)) s = 0.0f;
    }

    std::vector<float> res = resample_linear_cubic(raw_ir_.data(), clamped_n, ir_sr, sample_rate_);
    if (res.empty()) return false;

    /* Energy-normalize overly hot IRs (some factory Celestion/acoustic WAVs hit +15..+23 dB!)
     * while leaving quiet/unit-energy IRs untouched. */
    double sum_sq = 0.0;
    for (float s : res) sum_sq += static_cast<double>(s) * static_cast<double>(s);
    float energy = static_cast<float>(std::sqrt(sum_sq));
    if (energy > 1.25f && std::isfinite(energy)) {
        float norm_g = 1.0f / energy;
        for (float& s : res) s *= norm_g;
    }

    /* Move current bank to prev for click-free crossfade */
    if (cur_.valid) {
        prev_ = std::move(cur_);
        cur_ = ConvBank{};
        cur_.prepare(res);
        xfade_pos_ = 0;
    } else {
        cur_.prepare(res);
        prev_.valid = false;
        xfade_pos_ = xfade_len_;
    }

    ir_len_ = static_cast<int>(res.size());
    loaded_ = cur_.valid;
    return loaded_;
}

bool IRConvolver::load_wav(const std::string& path, std::string& err_out)
{
    std::ifstream ifs(path, std::ios::binary);
    if (!ifs) {
        err_out = "Cannot open WAV file: " + path;
        return false;
    }
    ifs.seekg(0, std::ios::end);
    std::streamsize fsize = ifs.tellg();
    ifs.seekg(0, std::ios::beg);
    if (fsize < 44 || fsize > 64 * 1024 * 1024) {
        err_out = "Invalid WAV file size";
        return false;
    }
    std::vector<uint8_t> buf(static_cast<size_t>(fsize));
    if (!ifs.read(reinterpret_cast<char*>(buf.data()), fsize)) {
        err_out = "Failed to read WAV file";
        return false;
    }

    auto rd16 = [&](size_t o) -> uint16_t {
        return static_cast<uint16_t>(buf[o] | (buf[o + 1] << 8));
    };
    auto rd32 = [&](size_t o) -> uint32_t {
        return static_cast<uint32_t>(buf[o]) |
               (static_cast<uint32_t>(buf[o + 1]) << 8) |
               (static_cast<uint32_t>(buf[o + 2]) << 16) |
               (static_cast<uint32_t>(buf[o + 3]) << 24);
    };

    if (std::memcmp(buf.data(), "RIFF", 4) != 0 || std::memcmp(buf.data() + 8, "WAVE", 4) != 0) {
        err_out = "Not a valid RIFF/WAVE file";
        return false;
    }

    uint16_t audio_fmt = 0;
    uint16_t channels = 0;
    uint32_t sr = 0;
    uint16_t bits = 0;
    size_t data_off = 0;
    uint32_t data_size = 0;

    size_t pos = 12;
    while (pos + 8 <= buf.size()) {
        uint32_t chunk_id = rd32(pos);
        uint32_t chunk_sz = rd32(pos + 4);
        size_t body = pos + 8;
        if (body + chunk_sz > buf.size()) {
            chunk_sz = static_cast<uint32_t>(buf.size() - body);
        }
        if (std::memcmp(&chunk_id, "fmt ", 4) == 0 && chunk_sz >= 16) {
            audio_fmt = rd16(body);
            channels  = rd16(body + 2);
            sr        = rd32(body + 4);
            bits      = rd16(body + 14);
            if (audio_fmt == 0xFFFE && chunk_sz >= 40) {
                /* WAVE_FORMAT_EXTENSIBLE: subformat GUID first 2 bytes */
                audio_fmt = rd16(body + 24);
            }
        } else if (std::memcmp(&chunk_id, "data", 4) == 0) {
            data_off = body;
            data_size = chunk_sz;
        }
        pos = body + chunk_sz + (chunk_sz & 1u);
    }

    if (channels == 0 || sr == 0 || data_off == 0 || data_size == 0) {
        err_out = "Incomplete WAV header (missing fmt/data)";
        return false;
    }
    if (audio_fmt != 1 && audio_fmt != 3) {
        err_out = "Unsupported WAV format (only PCM int & IEEE float supported)";
        return false;
    }
    int bytes_per_sample = bits / 8;
    if (bytes_per_sample < 2 || bytes_per_sample > 4) {
        err_out = "Unsupported WAV bit depth";
        return false;
    }

    int frame_bytes = bytes_per_sample * channels;
    int num_frames = static_cast<int>(data_size / frame_bytes);
    num_frames = std::min(num_frames, kMaxIrSamples);
    if (num_frames <= 0) {
        err_out = "WAV contains no audio frames";
        return false;
    }

    std::vector<float> mono(num_frames, 0.0f);
    for (int i = 0; i < num_frames; i++) {
        float acc = 0.0f;
        for (int ch = 0; ch < channels; ch++) {
            size_t o = data_off + static_cast<size_t>(i * frame_bytes + ch * bytes_per_sample);
            float v = 0.0f;
            if (audio_fmt == 3 && bits == 32) {
                std::memcpy(&v, buf.data() + o, sizeof(float));
            } else if (audio_fmt == 1 && bits == 16) {
                int16_t s = static_cast<int16_t>(rd16(o));
                v = static_cast<float>(s) / 32768.0f;
            } else if (audio_fmt == 1 && bits == 24) {
                int32_t s = static_cast<int32_t>(buf[o] | (buf[o + 1] << 8) | (buf[o + 2] << 16));
                if (s & 0x800000) s |= 0xFF000000;
                v = static_cast<float>(s) / 8388608.0f;
            } else if (audio_fmt == 1 && bits == 32) {
                int32_t s = static_cast<int32_t>(rd32(o));
                v = static_cast<float>(static_cast<double>(s) / 2147483648.0);
            }
            acc += v;
        }
        mono[i] = acc / static_cast<float>(channels);
    }

    if (!load_ir(mono.data(), num_frames, static_cast<float>(sr))) {
        err_out = "Failed to build convolution bank from WAV";
        return false;
    }
    return true;
}

void IRConvolver::process(float* l, float* r, int n)
{
    if (!loaded_ || n <= 0) return;

    if (static_cast<int>(tmp_a_l_.size()) < n) {
        tmp_a_l_.resize(n);
        tmp_a_r_.resize(n);
        tmp_b_l_.resize(n);
        tmp_b_r_.resize(n);
    }

    cur_.process_block(l, r, tmp_a_l_.data(), tmp_a_r_.data(), n);

    if (prev_.valid && xfade_pos_ < xfade_len_) {
        prev_.process_block(l, r, tmp_b_l_.data(), tmp_b_r_.data(), n);
        for (int i = 0; i < n; i++) {
            float t = static_cast<float>(xfade_pos_) / static_cast<float>(xfade_len_);
            if (t > 1.0f) t = 1.0f;
            tmp_a_l_[i] = tmp_b_l_[i] * (1.0f - t) + tmp_a_l_[i] * t;
            tmp_a_r_[i] = tmp_b_r_[i] * (1.0f - t) + tmp_a_r_[i] * t;
            xfade_pos_++;
        }
        if (xfade_pos_ >= xfade_len_) {
            prev_.valid = false;
        }
    }

    bool do_hpf = (low_cut_hz_ > 25.0f);
    bool do_lpf = (high_cut_hz_ < sample_rate_ * 0.44f);
    for (int i = 0; i < n; i++) {
        float xl = tmp_a_l_[i];
        float xr = tmp_a_r_[i];
        if (do_hpf) {
            xl = hpf_l_.tick(xl);
            xr = hpf_r_.tick(xr);
        }
        if (do_lpf) {
            xl = lpf_l_.tick(xl);
            xr = lpf_r_.tick(xr);
        }
        xl *= gain_;
        xr *= gain_;
        l[i] = std::isfinite(xl) ? xl : 0.0f;
        r[i] = std::isfinite(xr) ? xr : 0.0f;
    }
}

} /* namespace ampero */
