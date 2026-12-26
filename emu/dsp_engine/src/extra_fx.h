#ifndef AMPERO_EXTRA_FX_H
#define AMPERO_EXTRA_FX_H

#include <cmath>
#include <cstdint>
#include <string>
#include <vector>

namespace ampero {

/* Simple RBJ biquad shared across extra FX */
struct SimpleBiquad {
    float b0 = 1.0f, b1 = 0.0f, b2 = 0.0f, a1 = 0.0f, a2 = 0.0f;
    float z1 = 0.0f, z2 = 0.0f;
    void reset() { z1 = z2 = 0.0f; }
    void set_peak(float hz, float q, float db, float fs);
    void set_lowshelf(float hz, float q, float db, float fs);
    void set_highshelf(float hz, float q, float db, float fs);
    void set_lpf(float hz, float q, float fs);
    void set_hpf(float hz, float q, float fs);
    inline float tick(float x) {
        float y = b0 * x + z1;
        z1 = b1 * x - a1 * y + z2;
        z2 = b2 * x - a2 * y;
        if (std::fabs(z1) < 1e-20f) z1 = 0.0f;
        if (std::fabs(z2) < 1e-20f) z2 = 0.0f;
        return y;
    }
};

/* ============================================================================
 * Dynamics: Compressor / Limiter / Noise Gate
 * ============================================================================ */
class DynamicsFX {
public:
    enum Mode { Compressor = 0, Limiter = 1, NoiseGate = 2 };

    void set_sample_rate(float fs);
    void set_mode(Mode m) { mode_ = m; }
    void reset();
    void set_params(float thresh_db, float ratio, float attack_ms, float release_ms,
                    float makeup_db, float mix_01);
    void process(float* l, float* r, int n);

private:
    float fs_ = 48000.0f;
    Mode  mode_ = Compressor;
    float thresh_db_ = -20.0f;
    float ratio_ = 4.0f;
    float attack_ms_ = 10.0f;
    float release_ms_ = 120.0f;
    float makeup_lin_ = 1.0f;
    float mix_ = 1.0f;
    float env_ = 0.0f;
    float gain_s_ = 1.0f;
    float att_coeff_ = 0.01f;
    float rel_coeff_ = 0.001f;
};

/* ============================================================================
 * 10-Band ISO Graphic EQ
 * ============================================================================ */
class GraphicEQ10 {
public:
    GraphicEQ10();
    void set_sample_rate(float fs);
    void reset();
    void set_band_db(int band, float db);
    void set_level_db(float db);
    void process(float* l, float* r, int n);

private:
    void update_band(int band);
    float fs_ = 48000.0f;
    float gains_db_[10] = {};
    float level_lin_ = 1.0f;
    SimpleBiquad fl_[10];
    SimpleBiquad fr_[10];
};

/* ============================================================================
 * 4-Band Parametric EQ
 * ============================================================================ */
class ParametricEQ4 {
public:
    ParametricEQ4();
    void set_sample_rate(float fs);
    void reset();
    void set_band(int band, float hz, float q, float db);
    void set_level_db(float db);
    void process(float* l, float* r, int n);

private:
    void update_band(int band);
    float fs_ = 48000.0f;
    float freq_[4] = { 120.0f, 500.0f, 2200.0f, 6500.0f };
    float q_[4]    = { 0.707f, 1.2f, 1.2f, 0.707f };
    float db_[4]   = { 0.0f, 0.0f, 0.0f, 0.0f };
    float level_lin_ = 1.0f;
    SimpleBiquad fl_[4];
    SimpleBiquad fr_[4];
};

/* ============================================================================
 * Stereo Delay Engine (Digital / Analog / Tape / PingPong / Dual / Mod / Reverse)
 * Up to 4.05 s per channel, smooth tap glide, BPM sync, and bypass trails.
 * ============================================================================ */
class StereoDelay {
public:
    enum Mode {
        Digital = 0,
        Analog = 1,
        Tape = 2,
        PingPong = 3,
        Dual = 4,
        Modulated = 5,
        Reverse = 6
    };

    StereoDelay();
    void set_sample_rate(float fs);
    void reset();
    void set_mode(Mode m);
    void set_params(float mix_01, float time_l_ms, float time_r_ms,
                    float fb_l, float fb_r, float tone_hz, float hp_hz,
                    float mod_depth_01, float mod_rate_hz,
                    float spread_neg1_pos1, float level_lin,
                    bool sync, float sync_beats_l, float sync_beats_r,
                    bool trail);
    void process(float* l, float* r, int n, float spb, bool bypassed);

private:
    float read_interp(const std::vector<float>& buf, float delay_samps) const;

    static constexpr float kMaxSeconds = 4.05f;
    float fs_ = 48000.0f;
    Mode  mode_ = Digital;

    float target_mix_ = 0.35f;
    float cur_mix_ = 0.35f;
    float time_l_ms_ = 400.0f;
    float time_r_ms_ = 400.0f;
    float target_fb_l_ = 0.35f;
    float target_fb_r_ = 0.35f;
    float cur_fb_l_ = 0.35f;
    float cur_fb_r_ = 0.35f;
    float tone_hz_ = 8000.0f;
    float hp_hz_ = 40.0f;
    float mod_depth_ = 0.0f;
    float mod_rate_hz_ = 0.7f;
    float spread_ = 1.0f;
    float target_level_ = 1.0f;
    float cur_level_ = 1.0f;
    bool  sync_ = false;
    float sync_beats_l_ = 1.0f;
    float sync_beats_r_ = 1.0f;
    bool  trail_ = false;

    std::vector<float> buf_l_;
    std::vector<float> buf_r_;
    int   buf_sz_ = 194400;
    int   w_ = 0;

    float cur_delay_l_ = 19200.0f;
    float cur_delay_r_ = 19200.0f;
    bool  delay_init_ = false;

    float lp_l_ = 0.0f, lp_r_ = 0.0f;
    float hp_l_ = 0.0f, hp_r_ = 0.0f;
    float mod_ph_ = 0.0f;
    float rev_ph_ = 0.0f;
};

/* ============================================================================
 * Lush 8-Line Stereo FDN Reverb (Room / Hall / Plate / Spring / Shimmer)
 * ============================================================================ */
class StereoFDNReverb {
public:
    enum Mode { Room = 0, Hall = 1, Plate = 2, Spring = 3, Shimmer = 4 };

    StereoFDNReverb();
    void set_sample_rate(float fs);
    void reset();
    void set_mode(Mode m);
    void set_params(float decay_01, float damping_01, float predelay_ms,
                    float tone_hz, float mix_01, float shimmer_01);
    void process(float* l, float* r, int n);

private:
    static constexpr int kNumLines = 8;
    float fs_ = 48000.0f;
    Mode  mode_ = Hall;
    float decay_ = 0.5f;
    float damping_ = 0.4f;
    float predelay_ms_ = 18.0f;
    float tone_hz_ = 6500.0f;
    float mix_ = 0.30f;
    float shimmer_ = 0.0f;

    std::vector<float> pre_l_, pre_r_;
    int pre_pos_ = 0;
    int pre_delay_samps_ = 864;

    std::vector<float> lines_[kNumLines];
    int line_len_[kNumLines] = {};
    int line_pos_[kNumLines] = {};
    float lp_state_[kNumLines] = {};
    float hp_state_[kNumLines] = {};
    float damp_coeff_ = 0.4f;
    float hp_coeff_ = 0.01f;
    float fb_gain_ = 0.80f;

    /* Simple octave-up grain buffer for Shimmer mode */
    std::vector<float> shim_buf_;
    int shim_w_ = 0;
    float shim_ph_ = 0.0f;
};

/* ============================================================================
 * Dual-Grain Pitch / Octave Shifter
 * ============================================================================ */
class PitchShifter {
public:
    PitchShifter();
    void set_sample_rate(float fs);
    void reset();
    void set_params(float semitones, float mix_01, float level_lin);
    void process(float* l, float* r, int n);

private:
    float fs_ = 48000.0f;
    float semitones_ = 0.0f;
    float mix_ = 0.5f;
    float level_ = 1.0f;
    std::vector<float> buf_l_, buf_r_;
    int w_ = 0;
    float ph_ = 0.0f;
};

/* ============================================================================
 * Volume / Pan / FX Loop Passthrough
 * ============================================================================ */
class VolumePanFX {
public:
    void set_params(float gain_lin, float pan_neg1_pos1) {
        target_gain_ = gain_lin;
        pan_ = pan_neg1_pos1;
    }
    void reset() { cur_gain_ = target_gain_; }
    void process(float* l, float* r, int n);

private:
    float target_gain_ = 1.0f;
    float cur_gain_ = 1.0f;
    float pan_ = 0.0f;
};

/* ============================================================================
 * 60-Second Stereo Looper (Stop / Record / Play / Overdub / Clear / Undo)
 * ============================================================================ */
class StereoLooper {
public:
    enum State { Stopped = 0, Recording = 1, Playing = 2, Overdubbing = 3 };

    StereoLooper();
    void set_sample_rate(float fs);
    void set_action(int action, float level);
    void process(const float* in_l, const float* in_r, float* out_l, float* out_r, int n);

    int   state() const { return static_cast<int>(state_); }
    float loop_length_sec() const { return fs_ > 0.0f ? static_cast<float>(loop_len_) / fs_ : 0.0f; }
    float position_sec() const { return fs_ > 0.0f ? static_cast<float>(play_pos_) / fs_ : 0.0f; }

private:
    static constexpr int kMaxSeconds = 60;
    void ensure_allocated();

    float fs_ = 48000.0f;
    int   max_frames_ = 48000 * kMaxSeconds;
    std::vector<float> buf_l_;
    std::vector<float> buf_r_;
    std::vector<float> undo_l_;
    std::vector<float> undo_r_;
    bool has_undo_ = false;

    State state_ = Stopped;
    int   loop_len_ = 0;
    int   play_pos_ = 0;
    float level_ = 0.8f;
};

/* ============================================================================
 * 13-Sample Drum Machine Sequencer (loads extracted drum_kit.bin @ 48 kHz)
 * ============================================================================ */
class DrumMachine {
public:
    DrumMachine();
    void set_sample_rate(float fs);
    bool load_drum_kit(const std::string& bin_path, const std::string& manifest_path);
    int  sample_count() const { return static_cast<int>(samples_.size()); }

    void set_state(bool playing, int pattern, float bpm, float level);
    void reset();
    void process_add(float* out_l, float* out_r, int n);

private:
    struct Sample {
        std::vector<float> pcm;
        float pan = 0.0f;
        float gain = 1.0f;
    };
    struct Voice {
        int sample_idx = -1;
        float pos = 0.0f;
        float vel = 0.0f;
        bool active = false;
    };

    float fs_ = 48000.0f;
    float kit_sr_ = 48000.0f;
    bool  playing_ = false;
    int   pattern_ = 0;
    float bpm_ = 120.0f;
    float level_ = 0.7f;

    std::vector<Sample> samples_;
    Voice voices_[16];
    double step_phase_ = 0.0;
    int    cur_step_ = 0;
};

/* ============================================================================
 * YIN Chromatic Tuner
 * ============================================================================ */
class YinTuner {
public:
    YinTuner();
    void set_sample_rate(float fs);
    void reset();
    void feed(const float* in_l, const float* in_r, int n);
    void compute();

    float freq_hz() const { return freq_hz_; }
    float cents() const { return cents_; }
    float confidence() const { return confidence_; }
    const char* note_name() const { return note_name_; }

private:
    static constexpr int kBufSize = 4096;
    static constexpr int kWinSize = 2048;

    float fs_ = 48000.0f;
    float ring_[kBufSize] = {};
    int   wp_ = 0;
    int   samples_since_update_ = 0;

    float freq_hz_ = 0.0f;
    float cents_ = 0.0f;
    float confidence_ = 0.0f;
    char  note_name_[8] = "--";
};

} /* namespace ampero */

#endif /* AMPERO_EXTRA_FX_H */
