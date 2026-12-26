#include "nam_engine.h"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <sstream>
#include <unordered_map>

namespace ampero {

/* ============================================================================
 * Minimal self-contained JSON parser (handles objects, arrays, numbers,
 * strings, booleans, null; safe depth & size bounds).
 * ============================================================================ */
namespace {

struct JsonVal {
    enum Type { Null, Bool, Number, String, Array, Object } type = Null;
    bool b = false;
    double num = 0.0;
    std::string str;
    std::vector<JsonVal> arr;
    std::unordered_map<std::string, JsonVal> obj;

    bool has(const char* k) const {
        return type == Object && obj.find(k) != obj.end();
    }
    const JsonVal* get(const char* k) const {
        if (type != Object) return nullptr;
        auto it = obj.find(k);
        return it == obj.end() ? nullptr : &it->second;
    }
    double as_num(double def = 0.0) const {
        return type == Number ? num : def;
    }
    int as_int(int def = 0) const {
        return type == Number ? static_cast<int>(std::llround(num)) : def;
    }
    bool as_bool(bool def = false) const {
        return type == Bool ? b : def;
    }
    std::string as_str(const std::string& def = "") const {
        return type == String ? str : def;
    }
};

class JsonParser {
public:
    explicit JsonParser(const std::string& src) : s_(src) {}

    bool parse(JsonVal& out, std::string& err) {
        skip_ws();
        if (!parse_val(out, 0, err)) return false;
        skip_ws();
        return true;
    }

private:
    const std::string& s_;
    size_t p_ = 0;

    void skip_ws() {
        while (p_ < s_.size() && (s_[p_] == ' ' || s_[p_] == '\t' || s_[p_] == '\r' || s_[p_] == '\n')) {
            p_++;
        }
    }

    bool parse_val(JsonVal& out, int depth, std::string& err) {
        if (depth > 32) { err = "JSON nesting too deep"; return false; }
        skip_ws();
        if (p_ >= s_.size()) { err = "Unexpected end of JSON"; return false; }
        char c = s_[p_];
        if (c == '{') return parse_obj(out, depth + 1, err);
        if (c == '[') return parse_arr(out, depth + 1, err);
        if (c == '"') { out.type = JsonVal::String; return parse_str(out.str, err); }
        if (c == 't' && s_.compare(p_, 4, "true") == 0)  { p_ += 4; out.type = JsonVal::Bool; out.b = true; return true; }
        if (c == 'f' && s_.compare(p_, 5, "false") == 0) { p_ += 5; out.type = JsonVal::Bool; out.b = false; return true; }
        if (c == 'n' && s_.compare(p_, 4, "null") == 0)  { p_ += 4; out.type = JsonVal::Null; return true; }
        if (c == '-' || std::isdigit(static_cast<unsigned char>(c))) {
            return parse_num(out, err);
        }
        err = std::string("Unexpected character in JSON: '") + c + "'";
        return false;
    }

    bool parse_str(std::string& out, std::string& err) {
        if (p_ >= s_.size() || s_[p_] != '"') { err = "Expected '\"'"; return false; }
        p_++;
        out.clear();
        while (p_ < s_.size()) {
            char c = s_[p_++];
            if (c == '"') return true;
            if (c == '\\') {
                if (p_ >= s_.size()) { err = "Unterminated escape"; return false; }
                char e = s_[p_++];
                switch (e) {
                    case '"': out.push_back('"'); break;
                    case '\\': out.push_back('\\'); break;
                    case '/': out.push_back('/'); break;
                    case 'b': out.push_back('\b'); break;
                    case 'f': out.push_back('\f'); break;
                    case 'n': out.push_back('\n'); break;
                    case 'r': out.push_back('\r'); break;
                    case 't': out.push_back('\t'); break;
                    case 'u':
                        if (p_ + 4 > s_.size()) { err = "Invalid \\u escape"; return false; }
                        p_ += 4;
                        out.push_back('?');
                        break;
                    default: out.push_back(e); break;
                }
            } else {
                out.push_back(c);
            }
        }
        err = "Unterminated string";
        return false;
    }

    bool parse_num(JsonVal& out, std::string& err) {
        const char* start = s_.c_str() + p_;
        char* endp = nullptr;
        double v = std::strtod(start, &endp);
        if (endp == start) { err = "Invalid number"; return false; }
        p_ = static_cast<size_t>(endp - s_.c_str());
        out.type = JsonVal::Number;
        out.num = std::isfinite(v) ? v : 0.0;
        return true;
    }

    bool parse_arr(JsonVal& out, int depth, std::string& err) {
        out.type = JsonVal::Array;
        p_++; /* skip '[' */
        skip_ws();
        if (p_ < s_.size() && s_[p_] == ']') { p_++; return true; }
        while (p_ < s_.size()) {
            JsonVal elem;
            if (!parse_val(elem, depth, err)) return false;
            out.arr.push_back(std::move(elem));
            skip_ws();
            if (p_ >= s_.size()) break;
            if (s_[p_] == ',') { p_++; continue; }
            if (s_[p_] == ']') { p_++; return true; }
            err = "Expected ',' or ']' in array";
            return false;
        }
        err = "Unterminated array";
        return false;
    }

    bool parse_obj(JsonVal& out, int depth, std::string& err) {
        out.type = JsonVal::Object;
        p_++; /* skip '{' */
        skip_ws();
        if (p_ < s_.size() && s_[p_] == '}') { p_++; return true; }
        while (p_ < s_.size()) {
            skip_ws();
            std::string key;
            if (!parse_str(key, err)) return false;
            skip_ws();
            if (p_ >= s_.size() || s_[p_] != ':') { err = "Expected ':' in object"; return false; }
            p_++;
            JsonVal val;
            if (!parse_val(val, depth, err)) return false;
            out.obj.emplace(std::move(key), std::move(val));
            skip_ws();
            if (p_ >= s_.size()) break;
            if (s_[p_] == ',') { p_++; continue; }
            if (s_[p_] == '}') { p_++; return true; }
            err = "Expected ',' or '}' in object";
            return false;
        }
        err = "Unterminated object";
        return false;
    }
};

} /* anonymous namespace */

NamEngine::Activation NamEngine::parse_activation(const std::string& name)
{
    if (name == "Tanh" || name == "tanh") return Activation::Tanh;
    if (name == "Sigmoid" || name == "sigmoid") return Activation::Sigmoid;
    if (name == "ReLU" || name == "relu") return Activation::ReLU;
    if (name == "SiLU" || name == "Swish" || name == "silu") return Activation::SiLU;
    if (name == "LeakyReLU" || name == "leaky_relu") return Activation::LeakyReLU;
    if (name == "Softsign" || name == "softsign") return Activation::Softsign;
    return Activation::Tanh;
}

inline float NamEngine::eval_act(Activation a, float x)
{
    switch (a) {
        case Activation::Tanh:      return std::tanh(x);
        case Activation::Sigmoid:   return 1.0f / (1.0f + std::exp(-std::max(-20.0f, std::min(20.0f, x))));
        case Activation::ReLU:      return x > 0.0f ? x : 0.0f;
        case Activation::SiLU:      return x / (1.0f + std::exp(-std::max(-20.0f, std::min(20.0f, x))));
        case Activation::LeakyReLU: return x > 0.0f ? x : 0.01f * x;
        case Activation::Softsign:  return x / (1.0f + std::fabs(x));
        default:                    return x;
    }
}

void NamEngine::clear()
{
    arch_ = Arch::None;
    arch_name_ = "none";
    wn_l_.clear();
    wn_r_.clear();
    lstm_l_.clear();
    lstm_r_.clear();
    lstm_head_w_.clear();
    lstm_head_b_ = 0.0f;
    wn_head_scale_ = 1.0f;
}

void NamEngine::reset()
{
    for (auto& arr : {&wn_l_, &wn_r_}) {
        for (auto& a : *arr) {
            for (auto& lay : a.layers) {
                std::fill(lay.ring.begin(), lay.ring.end(), 0.0f);
                lay.ring_pos = 0;
            }
            std::fill(a.cur_act.begin(), a.cur_act.end(), 0.0f);
            std::fill(a.next_act.begin(), a.next_act.end(), 0.0f);
            std::fill(a.skip_sum.begin(), a.skip_sum.end(), 0.0f);
            std::fill(a.head_out_buf.begin(), a.head_out_buf.end(), 0.0f);
        }
    }
    for (auto& cells : {&lstm_l_, &lstm_r_}) {
        for (auto& c : *cells) {
            std::fill(c.h.begin(), c.h.end(), 0.0f);
            std::fill(c.c.begin(), c.c.end(), 0.0f);
        }
    }
}

bool NamEngine::load_file(const std::string& path, std::string& err_out)
{
    std::ifstream ifs(path, std::ios::binary);
    if (!ifs) {
        err_out = "Cannot open NAM file: " + path;
        return false;
    }
    ifs.seekg(0, std::ios::end);
    std::streamsize sz = ifs.tellg();
    ifs.seekg(0, std::ios::beg);
    if (sz <= 2 || sz > 32 * 1024 * 1024) {
        err_out = "Invalid NAM file size";
        return false;
    }
    std::string text(static_cast<size_t>(sz), '\0');
    if (!ifs.read(&text[0], sz)) {
        err_out = "Failed to read NAM file";
        return false;
    }

    JsonVal root;
    JsonParser parser(text);
    if (!parser.parse(root, err_out)) {
        return false;
    }
    if (root.type != JsonVal::Object) {
        err_out = "NAM root must be a JSON object";
        return false;
    }

    const JsonVal* j_arch = root.get("architecture");
    const JsonVal* j_cfg  = root.get("config");
    const JsonVal* j_wts  = root.get("weights");
    if (!j_arch || !j_cfg || !j_wts || j_wts->type != JsonVal::Array) {
        err_out = "NAM missing architecture/config/weights fields";
        return false;
    }

    std::string arch = j_arch->as_str();
    std::vector<float> wts;
    wts.reserve(j_wts->arr.size());
    for (const auto& w : j_wts->arr) {
        float fv = static_cast<float>(w.as_num(0.0));
        if (!std::isfinite(fv)) {
            err_out = "NAM contains non-finite weight value";
            return false;
        }
        wts.push_back(fv);
    }

    float sr = 48000.0f;
    if (const JsonVal* jsr = root.get("sample_rate")) {
        if (jsr->type == JsonVal::Number && jsr->num > 8000.0) {
            sr = static_cast<float>(jsr->num);
        }
    }

    size_t wi = 0;
    auto take = [&](std::vector<float>& dst, size_t n) -> bool {
        if (wi + n > wts.size()) return false;
        dst.assign(wts.begin() + static_cast<ptrdiff_t>(wi),
                   wts.begin() + static_cast<ptrdiff_t>(wi + n));
        wi += n;
        return true;
    };

    if (arch == "WaveNet") {
        const JsonVal* j_layers = j_cfg->get("layers");
        if (!j_layers || j_layers->type != JsonVal::Array || j_layers->arr.empty()) {
            err_out = "WaveNet config missing non-empty 'layers' array";
            return false;
        }

        std::vector<WaveNetArray> parsed;
        for (const auto& jl : j_layers->arr) {
            if (jl.type != JsonVal::Object) {
                err_out = "Invalid WaveNet layer array entry";
                return false;
            }
            WaveNetArray arr;
            arr.input_size     = jl.get("input_size")     ? jl.get("input_size")->as_int(1) : 1;
            arr.condition_size = jl.get("condition_size") ? jl.get("condition_size")->as_int(1) : 1;
            arr.head_size      = jl.get("head_size")      ? jl.get("head_size")->as_int(1) : 1;
            arr.channels       = jl.get("channels")       ? jl.get("channels")->as_int(1) : 1;
            arr.head_bias      = jl.get("head_bias")      ? jl.get("head_bias")->as_bool(false) : false;
            int ksize          = jl.get("kernel_size")    ? jl.get("kernel_size")->as_int(3) : 3;
            bool gated         = jl.get("gated")          ? jl.get("gated")->as_bool(false) : false;
            std::string act_s  = jl.get("activation")     ? jl.get("activation")->as_str("Tanh") : "Tanh";
            const JsonVal* jd  = jl.get("dilations");

            if (arr.channels <= 0 || arr.channels > 128 || ksize <= 0 || ksize > 16 ||
                arr.input_size <= 0 || arr.input_size > 128 ||
                arr.condition_size <= 0 || arr.condition_size > 64 ||
                arr.head_size <= 0 || arr.head_size > 128 ||
                !jd || jd->type != JsonVal::Array || jd->arr.empty()) {
                err_out = "WaveNet layer parameters out of supported bounds";
                return false;
            }

            if (!take(arr.rechannel_w, static_cast<size_t>(arr.channels * arr.input_size))) {
                err_out = "WaveNet weights truncated at rechannel";
                return false;
            }

            int out_ch = gated ? (arr.channels * 2) : arr.channels;
            for (const auto& dval : jd->arr) {
                int dil = dval.as_int(1);
                if (dil <= 0 || dil > 4096) {
                    err_out = "WaveNet dilation out of bounds";
                    return false;
                }
                WaveNetLayer lay;
                lay.channels = arr.channels;
                lay.condition_size = arr.condition_size;
                lay.kernel_size = ksize;
                lay.dilation = dil;
                lay.gated = gated;
                lay.act = parse_activation(act_s);
                lay.conv_out = out_ch;

                if (!take(lay.conv_w, static_cast<size_t>(out_ch * arr.channels * ksize)) ||
                    !take(lay.conv_b, static_cast<size_t>(out_ch)) ||
                    !take(lay.mix_w,  static_cast<size_t>(out_ch * arr.condition_size)) ||
                    !take(lay.o1x1_w, static_cast<size_t>(arr.channels * arr.channels)) ||
                    !take(lay.o1x1_b, static_cast<size_t>(arr.channels))) {
                    err_out = "WaveNet weights truncated in dilated layer";
                    return false;
                }
                lay.ring_len = (ksize - 1) * dil + 1;
                lay.ring.assign(static_cast<size_t>(lay.ring_len * arr.channels), 0.0f);
                lay.ring_pos = 0;
                arr.layers.push_back(std::move(lay));
            }

            if (!take(arr.head_w, static_cast<size_t>(arr.head_size * arr.channels))) {
                err_out = "WaveNet weights truncated at head_rechannel";
                return false;
            }
            if (arr.head_bias) {
                if (!take(arr.head_b, static_cast<size_t>(arr.head_size))) {
                    err_out = "WaveNet weights truncated at head_bias";
                    return false;
                }
            } else {
                arr.head_b.assign(static_cast<size_t>(arr.head_size), 0.0f);
            }

            arr.cur_act.assign(arr.channels, 0.0f);
            arr.next_act.assign(arr.channels, 0.0f);
            arr.conv_out_buf.assign(out_ch, 0.0f);
            arr.skip_sum.assign(arr.channels, 0.0f);
            arr.head_out_buf.assign(arr.head_size, 0.0f);
            parsed.push_back(std::move(arr));
        }

        float hs = 1.0f;
        if (wi < wts.size()) {
            hs = wts[wi++];
        } else if (const JsonVal* jhs = j_cfg->get("head_scale")) {
            hs = static_cast<float>(jhs->as_num(1.0));
        }

        clear();
        arch_ = Arch::WaveNet;
        arch_name_ = "WaveNet";
        model_sr_ = sr;
        wn_head_scale_ = std::isfinite(hs) ? hs : 1.0f;
        wn_l_ = parsed;
        wn_r_ = parsed;
        reset();
        return true;
    }

    if (arch == "LSTM") {
        int num_layers  = j_cfg->get("num_layers")  ? j_cfg->get("num_layers")->as_int(1) : 1;
        int input_size  = j_cfg->get("input_size")  ? j_cfg->get("input_size")->as_int(1) : 1;
        int hidden_size = j_cfg->get("hidden_size") ? j_cfg->get("hidden_size")->as_int(1) : 1;
        if (num_layers <= 0 || num_layers > 8 || input_size != 1 || hidden_size <= 0 || hidden_size > 128) {
            err_out = "LSTM dimensions out of supported bounds";
            return false;
        }
        std::vector<LstmCell> cells;
        for (int l = 0; l < num_layers; l++) {
            LstmCell cell;
            cell.input_size = (l == 0) ? input_size : hidden_size;
            cell.hidden_size = hidden_size;
            int G = 4 * hidden_size;
            int IH = cell.input_size + hidden_size;
            if (!take(cell.w, static_cast<size_t>(G * IH)) ||
                !take(cell.b, static_cast<size_t>(G))) {
                err_out = "LSTM weights truncated in layer";
                return false;
            }
            cell.h.assign(hidden_size, 0.0f);
            cell.c.assign(hidden_size, 0.0f);
            cell.gates.assign(G, 0.0f);
            cell.xh.assign(IH, 0.0f);
            cells.push_back(std::move(cell));
        }
        std::vector<float> hw;
        if (!take(hw, static_cast<size_t>(hidden_size)) || wi >= wts.size()) {
            err_out = "LSTM weights truncated at head";
            return false;
        }
        float hb = wts[wi++];

        clear();
        arch_ = Arch::LSTM;
        arch_name_ = "LSTM";
        model_sr_ = sr;
        lstm_l_ = cells;
        lstm_r_ = cells;
        lstm_head_w_ = std::move(hw);
        lstm_head_b_ = hb;
        reset();
        return true;
    }

    err_out = "Unsupported NAM architecture: " + arch;
    return false;
}

float NamEngine::tick_wavenet(float x, std::vector<WaveNetArray>& arrays)
{
    if (arrays.empty()) return x;

    float head_accum_scalar = 0.0f;
    float prev_arr_out = x;

    for (size_t ai = 0; ai < arrays.size(); ai++) {
        WaveNetArray& arr = arrays[ai];
        const int C = arr.channels;
        const int H = arr.head_size;

        /* 1. Rechannel input -> cur_act */
        for (int o = 0; o < C; o++) {
            arr.cur_act[o] = arr.rechannel_w[static_cast<size_t>(o * arr.input_size)] * prev_arr_out;
        }

        std::fill(arr.skip_sum.begin(), arr.skip_sum.end(), 0.0f);

        /* 2. Dilated conv layers */
        for (auto& lay : arr.layers) {
            const int O = lay.conv_out;
            const int K = lay.kernel_size;
            const int D = lay.dilation;
            const int RL = lay.ring_len;

            /* Write current activation into circular ring buffer */
            int wp = lay.ring_pos;
            float* slot = lay.ring.data() + static_cast<size_t>(wp * C);
            std::memcpy(slot, arr.cur_act.data(), sizeof(float) * C);

            /* Conv1D (out_ch, in_ch, k) + bias + input_mixer(x) */
            for (int o = 0; o < O; o++) {
                float sum = lay.conv_b[o] + lay.mix_w[static_cast<size_t>(o * lay.condition_size)] * x;
                const float* w_row = lay.conv_w.data() + static_cast<size_t>(o * C * K);
                for (int k = 0; k < K; k++) {
                    int back = (K - 1 - k) * D;
                    int rp = wp - back;
                    if (rp < 0) rp += RL;
                    const float* rptr = lay.ring.data() + static_cast<size_t>(rp * C);
                    for (int ci = 0; ci < C; ci++) {
                        sum += w_row[static_cast<size_t>(ci * K + k)] * rptr[ci];
                    }
                }
                arr.conv_out_buf[o] = sum;
            }

            lay.ring_pos++;
            if (lay.ring_pos >= RL) lay.ring_pos = 0;

            /* Activation (optionally gated) */
            if (lay.gated) {
                for (int ci = 0; ci < C; ci++) {
                    float a = eval_act(lay.act, arr.conv_out_buf[ci]);
                    float g = eval_act(Activation::Sigmoid, arr.conv_out_buf[ci + C]);
                    float z = a * g;
                    arr.next_act[ci] = z;
                    arr.skip_sum[ci] += z;
                }
            } else {
                for (int ci = 0; ci < C; ci++) {
                    float z = eval_act(lay.act, arr.conv_out_buf[ci]);
                    arr.next_act[ci] = z;
                    arr.skip_sum[ci] += z;
                }
            }

            /* 1x1 residual projection: cur_act += o1x1 * next_act + bias */
            for (int o = 0; o < C; o++) {
                float sum = lay.o1x1_b[o];
                const float* w_row = lay.o1x1_w.data() + static_cast<size_t>(o * C);
                for (int ci = 0; ci < C; ci++) {
                    sum += w_row[ci] * arr.next_act[ci];
                }
                arr.cur_act[o] += sum;
            }
        }

        /* 3. Head rechannel */
        for (int o = 0; o < H; o++) {
            float sum = arr.head_b[o];
            const float* w_row = arr.head_w.data() + static_cast<size_t>(o * C);
            for (int ci = 0; ci < C; ci++) {
                sum += w_row[ci] * arr.skip_sum[ci];
            }
            arr.head_out_buf[o] = sum;
        }

        if (ai + 1 < arrays.size()) {
            prev_arr_out = arr.cur_act[0];
            head_accum_scalar += arr.head_out_buf[0];
        } else {
            head_accum_scalar += arr.head_out_buf[0];
        }
    }

    float out = head_accum_scalar * wn_head_scale_;
    return std::isfinite(out) ? std::max(-8.0f, std::min(8.0f, out)) : 0.0f;
}

float NamEngine::tick_lstm(float x, std::vector<LstmCell>& cells)
{
    if (cells.empty()) return x;
    const float* cur_in = &x;
    for (auto& cell : cells) {
        const int I = cell.input_size;
        const int H = cell.hidden_size;
        const int G = 4 * H;
        const int IH = I + H;

        std::memcpy(cell.xh.data(), cur_in, sizeof(float) * I);
        std::memcpy(cell.xh.data() + I, cell.h.data(), sizeof(float) * H);

        for (int g = 0; g < G; g++) {
            float sum = cell.b[g];
            const float* w_row = cell.w.data() + static_cast<size_t>(g * IH);
            for (int j = 0; j < IH; j++) {
                sum += w_row[j] * cell.xh[j];
            }
            cell.gates[g] = sum;
        }

        for (int j = 0; j < H; j++) {
            float ig = eval_act(Activation::Sigmoid, cell.gates[j]);
            float fg = eval_act(Activation::Sigmoid, cell.gates[H + j]);
            float gg = std::tanh(cell.gates[2 * H + j]);
            float og = eval_act(Activation::Sigmoid, cell.gates[3 * H + j]);
            float cv = fg * cell.c[j] + ig * gg;
            cell.c[j] = cv;
            cell.h[j] = og * std::tanh(cv);
        }
        cur_in = cell.h.data();
    }

    const LstmCell& last = cells.back();
    float sum = lstm_head_b_;
    for (int j = 0; j < last.hidden_size; j++) {
        sum += lstm_head_w_[j] * last.h[j];
    }
    float out = x + sum;
    return std::isfinite(out) ? std::max(-8.0f, std::min(8.0f, out)) : 0.0f;
}

void NamEngine::process(float* l, float* r, int n)
{
    if (arch_ == Arch::None || n <= 0) return;
    if (arch_ == Arch::WaveNet) {
        for (int i = 0; i < n; i++) {
            l[i] = tick_wavenet(l[i], wn_l_);
            r[i] = tick_wavenet(r[i], wn_r_);
        }
    } else if (arch_ == Arch::LSTM) {
        for (int i = 0; i < n; i++) {
            l[i] = tick_lstm(l[i], lstm_l_);
            r[i] = tick_lstm(r[i], lstm_r_);
        }
    }
}

} /* namespace ampero */
