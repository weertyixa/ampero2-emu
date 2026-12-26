#ifndef AMPERO2_DSP_API_H
#define AMPERO2_DSP_API_H

#include <stdint.h>

#ifdef _WIN32
#  ifdef AMPERO_DSP_EXPORTS
#    define AMPERO_API __declspec(dllexport)
#  else
#    define AMPERO_API __declspec(dllimport)
#  endif
#else
#  define AMPERO_API __attribute__((visibility("default")))
#endif

#ifdef __cplusplus
extern "C" {
#endif

#define AMPERO_NUM_SLOTS   12
#define AMPERO_MAX_PARAMS  25
#define AMPERO_BLOCK_SIZE  32

typedef struct ampero_dsp ampero_dsp_t;

enum ampero_routing_mode {
    AMPERO_ROUTE_SERIES      = 0,
    AMPERO_ROUTE_PARALLEL_AB = 1,
    AMPERO_ROUTE_SPLIT_A_B   = 2,
    AMPERO_ROUTE_MIX         = 3
};

enum ampero_looper_action {
    AMPERO_LOOPER_STOP    = 0,
    AMPERO_LOOPER_RECORD  = 1,
    AMPERO_LOOPER_PLAY    = 2,
    AMPERO_LOOPER_OVERDUB = 3,
    AMPERO_LOOPER_CLEAR   = 4,
    AMPERO_LOOPER_UNDO    = 5
};

/* Lifecycle */
AMPERO_API ampero_dsp_t* ampero_dsp_create(float sample_rate, const char* assets_dir);
AMPERO_API void          ampero_dsp_destroy(ampero_dsp_t* dsp);
AMPERO_API void          ampero_dsp_reset(ampero_dsp_t* dsp);
AMPERO_API void          ampero_dsp_set_sample_rate(ampero_dsp_t* dsp, float sample_rate);

/* Real-time interleaved stereo float32 audio processing (num_frames frames, 2*num_frames floats) */
AMPERO_API void ampero_dsp_process(ampero_dsp_t* dsp,
                                   const float* in_interleaved,
                                   float* out_interleaved,
                                   int num_frames);

/* Routing & Signal Chain */
AMPERO_API void ampero_dsp_set_routing(ampero_dsp_t* dsp,
                                       int mode,
                                       int split_point,
                                       float mix_a,
                                       float mix_b,
                                       float pan_a,
                                       float pan_b,
                                       float level_a,
                                       float level_b);

AMPERO_API void ampero_dsp_set_slot_order(ampero_dsp_t* dsp, const int* order, int count);
AMPERO_API void ampero_dsp_set_slot_chain(ampero_dsp_t* dsp, int slot_idx, int chain_id);
AMPERO_API void ampero_dsp_set_slot_effect(ampero_dsp_t* dsp, int slot_idx, uint32_t eff_id);
AMPERO_API void ampero_dsp_set_slot_bypass(ampero_dsp_t* dsp, int slot_idx, int bypassed);
AMPERO_API void ampero_dsp_set_slot_param(ampero_dsp_t* dsp, int slot_idx, int param_idx, float value);
AMPERO_API void ampero_dsp_set_slot_params(ampero_dsp_t* dsp, int slot_idx, const float* values, int count);
AMPERO_API void ampero_dsp_set_master_volume(ampero_dsp_t* dsp, float vol);
AMPERO_API void ampero_dsp_set_bpm(ampero_dsp_t* dsp, float bpm);
AMPERO_API void ampero_dsp_set_tuner_enabled(ampero_dsp_t* dsp, int enabled);
AMPERO_API void ampero_dsp_set_tuner_mute(ampero_dsp_t* dsp, int mute);

/* Assets / IR / NAM Loading (slot_idx < 0 targets first matching slot or fallback slot) */
AMPERO_API int ampero_dsp_load_sharc_cab_ir(ampero_dsp_t* dsp, int ir_index, int slot_idx);
AMPERO_API int ampero_dsp_load_ir_wav(ampero_dsp_t* dsp, const char* path, int slot_idx,
                                      char* err_buf, int err_buf_len);
AMPERO_API int ampero_dsp_load_ir_samples(ampero_dsp_t* dsp, const float* samples,
                                          int num_samples, float ir_sr, int slot_idx);
AMPERO_API int ampero_dsp_load_nam(ampero_dsp_t* dsp, const char* path, int slot_idx,
                                   char* err_buf, int err_buf_len);
AMPERO_API int ampero_dsp_get_sharc_ir_count(ampero_dsp_t* dsp);
AMPERO_API int ampero_dsp_get_drum_sample_count(ampero_dsp_t* dsp);

/* Drum Machine & Looper */
AMPERO_API void ampero_dsp_set_drum(ampero_dsp_t* dsp, int playing, int pattern, float bpm, float level);
AMPERO_API void ampero_dsp_set_looper(ampero_dsp_t* dsp, int action, float level);
AMPERO_API void ampero_dsp_get_looper_state(ampero_dsp_t* dsp, int* state,
                                            float* loop_len_sec, float* pos_sec);

/* Telemetry & Inspection */
AMPERO_API void  ampero_dsp_get_meters(ampero_dsp_t* dsp,
                                       float* in_rms_l, float* in_rms_r,
                                       float* in_pk_l, float* in_pk_r,
                                       float* out_rms_l, float* out_rms_r,
                                       float* out_pk_l, float* out_pk_r);
AMPERO_API void  ampero_dsp_get_tuner(ampero_dsp_t* dsp,
                                      float* freq_hz, char* note_buf, int note_buf_len,
                                      float* cents, float* confidence);
AMPERO_API float ampero_dsp_get_cpu_load(ampero_dsp_t* dsp);
AMPERO_API int   ampero_dsp_get_dubshift_module_count(void);
AMPERO_API int   ampero_dsp_get_dubshift_module_name(int idx, char* name_buf, int name_len,
                                                     char* tag_buf, int tag_len,
                                                     int* cat_out, int* nparam_out);
AMPERO_API void  ampero_dsp_get_slot_info(ampero_dsp_t* dsp, int slot_idx,
                                          uint32_t* eff_id, int* bypassed,
                                          char* backend_buf, int backend_len);
AMPERO_API const char* ampero_dsp_get_last_error(ampero_dsp_t* dsp);

#ifdef __cplusplus
}
#endif

#endif /* AMPERO2_DSP_API_H */
