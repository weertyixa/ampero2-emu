#ifndef AMPERO_NAM_ENGINE_H
#define AMPERO_NAM_ENGINE_H

#include <string>
#include <vector>

namespace ampero {

class NamEngine {
public:
    NamEngine() = default;
    ~NamEngine() = default;

    bool load_file(const std::string& path, std::string& err_out);
    void clear();
    void reset();
    bool is_loaded() const { return arch_ != Arch::None; }
    const std::string& architecture_name() const { return arch_name_; }
    float model_sample_rate() const { return model_sr_; }

    /* Process mono or stereo (processes L and applies mono model or dual-mono cleanly) */
    void process(float* l, float* r, int n);

private:
    enum class Arch { None, WaveNet, LSTM };
    enum class Activation { Tanh, Sigmoid, ReLU, SiLU, LeakyReLU, Softsign, Identity };

    struct WaveNetLayer {
        int channels = 0;
        int condition_size = 0;
        int kernel_size = 0;
        int dilation = 1;
        bool gated = false;
        Activation act = Activation::Tanh;

        /* conv: out_ch x (channels * kernel_size) + bias[out_ch] */
        int conv_out = 0;
        std::vector<float> conv_w;
        std::vector<float> conv_b;

        /* input_mixer: out_ch x condition_size (no bias) */
        std::vector<float> mix_w;

        /* 1x1: channels x channels + bias[channels] */
        std::vector<float> o1x1_w;
        std::vector<float> o1x1_b;

        /* Circular input history: ring_len x channels */
        int ring_len = 0;
        int ring_pos = 0;
        std::vector<float> ring;
    };

    struct WaveNetArray {
        int input_size = 1;
        int condition_size = 1;
        int head_size = 1;
        int channels = 1;
        bool head_bias = false;

        std::vector<float> rechannel_w; /* channels x input_size */
        std::vector<WaveNetLayer> layers;
        std::vector<float> head_w;      /* head_size x channels */
        std::vector<float> head_b;      /* head_size (if head_bias) */

        /* Scratch buffers */
        std::vector<float> cur_act;
        std::vector<float> next_act;
        std::vector<float> conv_out_buf;
        std::vector<float> skip_sum;
        std::vector<float> head_out_buf;
    };

    struct LstmCell {
        int input_size = 1;
        int hidden_size = 1;
        std::vector<float> w; /* 4*H x (I + H) */
        std::vector<float> b; /* 4*H */
        std::vector<float> h;
        std::vector<float> c;
        std::vector<float> gates;
        std::vector<float> xh;
    };

    static Activation parse_activation(const std::string& name);
    static inline float eval_act(Activation a, float x);

    float tick_wavenet(float x, std::vector<WaveNetArray>& arrays);
    float tick_lstm(float x, std::vector<LstmCell>& cells);

    Arch arch_ = Arch::None;
    std::string arch_name_ = "none";
    float model_sr_ = 48000.0f;

    /* WaveNet model (dual instances for true stereo independence) */
    std::vector<WaveNetArray> wn_l_;
    std::vector<WaveNetArray> wn_r_;
    float wn_head_scale_ = 1.0f;

    /* LSTM model (dual instances for true stereo independence) */
    std::vector<LstmCell> lstm_l_;
    std::vector<LstmCell> lstm_r_;
    std::vector<float> lstm_head_w_;
    float lstm_head_b_ = 0.0f;
};

} /* namespace ampero */

#endif /* AMPERO_NAM_ENGINE_H */
