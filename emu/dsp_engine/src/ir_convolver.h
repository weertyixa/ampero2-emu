#ifndef AMPERO_IR_CONVOLVER_H
#define AMPERO_IR_CONVOLVER_H

#include <string>
#include <vector>

namespace ampero {

class IRConvolver {
public:
    IRConvolver();
    ~IRConvolver() = default;

    void set_sample_rate(float fs);
    void reset();

    /* Load mono float32 IR samples; resamples automatically if ir_sr != engine_sr.
     * Applies a short click-free crossfade from the previous IR. */
    bool load_ir(const float* samples, int num_samples, float ir_sr);

    /* Load PCM 16/24/32-bit int or 32-bit float WAV (mono or stereo; stereo averages to mono). */
    bool load_wav(const std::string& path, std::string& err_out);

    /* Set optional post-IR low-cut / high-cut / level (matching Ampero CAB/IR slots) */
    void set_tone(float low_cut_hz, float high_cut_hz, float gain_linear);

    bool is_loaded() const { return loaded_; }
    int  ir_length() const { return ir_len_; }

    /* Process stereo block in-place */
    void process(float* l, float* r, int n);

private:
    struct Complex {
        float re, im;
    };

    struct Biquad {
        float b0 = 1.0f, b1 = 0.0f, b2 = 0.0f, a1 = 0.0f, a2 = 0.0f;
        float z1 = 0.0f, z2 = 0.0f;
        void reset() { z1 = z2 = 0.0f; }
        void set_hpf(float hz, float fs);
        void set_lpf(float hz, float fs);
        inline float tick(float x) {
            float y = b0 * x + z1;
            z1 = b1 * x - a1 * y + z2;
            z2 = b2 * x - a2 * y;
            return y;
        }
    };

    struct ConvBank {
        bool valid = false;
        bool use_direct = true;
        int  ir_len = 0;

        /* Direct FIR path (for short SHARC+ IRs <= 512 taps, zero latency) */
        std::vector<float> fir_taps;
        std::vector<float> fir_hist_l;
        std::vector<float> fir_hist_r;
        int fir_pos = 0;

        /* Hybrid Zero-Latency Partitioned Convolution path (for IRs > 512 taps):
         *   Partition 0 (first kPartSize samples): direct time-domain FIR at 0 samples delay
         *   Partitions 1..num_parts-1: uniform partitioned FFT overlap-save aligned at offset B */
        int part_size  = 128;  /* B */
        int fft_size   = 256;  /* 2B */
        int num_parts  = 0;    /* total partitions incl. partition 0 */
        int tail_parts = 0;    /* num_parts - 1 FFT tail partitions */
        std::vector<float> head_taps;
        std::vector<float> head_hist_l;
        std::vector<float> head_hist_r;
        int head_pos = 0;
        std::vector<std::vector<Complex>> H_parts; /* [tail_parts][fft_size] for partitions 1..num_parts-1 */
        std::vector<std::vector<Complex>> fdl_l;   /* frequency delay line L [tail_parts][fft_size] */
        std::vector<std::vector<Complex>> fdl_r;   /* frequency delay line R [tail_parts][fft_size] */
        int fdl_pos = 0;
        std::vector<float> in_buf_l;  /* 2B rolling input */
        std::vector<float> in_buf_r;
        std::vector<float> out_buf_l; /* B tail output queue (aligned to next block) */
        std::vector<float> out_buf_r;
        int io_pos = 0;

        void clear_state();
        void prepare(const std::vector<float>& ir);
        void process_block(const float* in_l, const float* in_r, float* out_l, float* out_r, int n);
    };

    static void fft(Complex* data, int n, bool inverse);
    static std::vector<float> resample_linear_cubic(const float* src, int src_n, float src_sr, float dst_sr);

    float sample_rate_ = 48000.0f;
    bool  loaded_ = false;
    int   ir_len_ = 0;
    std::vector<float> raw_ir_;
    float raw_ir_sr_ = 48000.0f;

    ConvBank cur_;
    ConvBank prev_;
    int xfade_pos_ = 0;
    int xfade_len_ = 256;

    float low_cut_hz_ = 20.0f;
    float high_cut_hz_ = 20000.0f;
    float gain_ = 1.0f;
    Biquad hpf_l_, hpf_r_, lpf_l_, lpf_r_;

    std::vector<float> tmp_a_l_, tmp_a_r_, tmp_b_l_, tmp_b_r_;
};

} /* namespace ampero */

#endif /* AMPERO_IR_CONVOLVER_H */
