/* dubshift_adapters.c
 *
 * Compiles and registers ALL 21 MIT C modules from ref/dubshift-sdk/library/
 * plus 5 reference modules from ref/dubshift-sdk/examples/ WITHOUT modifying
 * any file in ref/dubshift-sdk/.
 *
 * On MSVC, CMake compiles this file as C++17 (/TP) so each unmodified C module
 * sits cleanly inside its own namespace (zero symbol collisions) and our
 * MSVC-compatible fxmath shim provides the fx2 stereo-pair vector operators.
 */

#include "dubshift_adapters.h"

#include <stdint.h>
#include <stdlib.h>
#include <string.h>

/* Runtime sample rate shared by all wrapped dubshift-sdk modules */
static float g_ds_sample_rate = 48000.0f;

/* ============================================================================
 * MSVC compatibility shim for ref/dubshift-sdk/include/{fxmath.h, fx.h}
 * Pre-defines FXMATH_H so fx.h skips GCC vector_size(8) syntax cleanly.
 * ============================================================================ */
#ifndef _MSC_VER
#  define DS_ALWAYS_INLINE static inline __attribute__((always_inline))
#  define DS_NOINLINE      static __attribute__((noinline))
#else
#  define __attribute__(x)
#  ifndef _Static_assert
#    define _Static_assert static_assert
#  endif
#  define DS_ALWAYS_INLINE static __forceinline
#  define DS_NOINLINE      static __declspec(noinline)
#endif

#define FXMATH_H
#define FX_LOG2E 1.4426950f
#define FX_PI    3.14159265f
#define FX_TINY  1e-20f
#define FX_FS    g_ds_sample_rate

static inline float fx_abs(float x)   { return x < 0.0f ? -x : x; }
static inline float fx_min(float a, float b) { return a < b ? a : b; }
static inline float fx_max(float a, float b) { return a > b ? a : b; }
static inline float fx_clamp(float x, float lo, float hi) { return x < lo ? lo : (x > hi ? hi : x); }
static inline float fx_sign(float x)  { return x < 0.0f ? -1.0f : 1.0f; }
static inline int   fx_isnan(float x) { return x != x; }
static inline int   fx_isfinite(float x) { return (x - x) == 0.0f; }
static inline float fx_finite(float x)   { return (x - x) == 0.0f ? x : 0.0f; }
static inline float fx_clamp_safe(float x, float lo, float hi) { return x > lo ? (x < hi ? x : hi) : lo; }
static inline float fx_guard(float x, float lim) { return fx_clamp_safe(fx_finite(x), -lim, lim); }
static inline float fx_div(float a, float b) { return a / b; }

static inline float fx_exp2(float x)
{
    if (!(x >= -126.0f)) return 0.0f;
    if (x > 126.0f) x = 126.0f;
    int i = (int)x;
    if ((float)i > x) i--;
    float f = x - (float)i;
    float p = 1.0f + f * (0.6931472f + f * (0.2402265f + f * (0.05550411f
              + f * (0.009618129f + f * (0.001333355f + f * 0.0001540353f)))));
    union { float f; uint32_t u; } b;
    b.u = (uint32_t)(i + 127) << 23;
    return p * b.f;
}

static inline float fx_log2(float x)
{
    if (!(x >= 1.17549435e-38f)) return -126.0f;
    union { float f; uint32_t u; } b;
    b.f = x;
    float e = (float)((int)(b.u >> 23) - 127);
    b.u = (b.u & 0x7fffff) | 0x3f800000;
    float m = b.f - 1.0f;
    return e + m * (1.44265926f + m * (-0.720458317f + m * (0.472893375f + m * (-0.324294866f
             + m * (0.192307104f + m * (-0.0783569111f + m * 0.0152510467f))))));
}

static inline float fx_tanh(float x)
{
    x = fx_clamp(x, -3.0f, 3.0f);
    float x2 = x * x;
    return fx_div(x * (27.0f + x2), 27.0f + 9.0f * x2);
}

static inline float fx_softclip(float x, float lim)
{
    float t = fx_clamp(fx_div(fx_finite(x), lim), -3.0f, 3.0f);
    float t2 = t * t;
    return lim * fx_div(t * (27.0f + t2), 27.0f + 9.0f * t2);
}

static inline float fx_sin01(float ph)
{
    float t = ph < 0.5f ? ph : ph - 1.0f;
    float y = 8.0f * t * (1.0f - 2.0f * fx_abs(t));
    return 0.225f * (y * fx_abs(y) - y) + y;
}

static inline float fx_lpc(float hz)   { return 1.0f - fx_exp2(-6.2831853f * FX_LOG2E / FX_FS * hz); }
static inline float fx_tc_ms(float ms) { return 1.0f - fx_exp2(fx_div(-FX_LOG2E * 1000.0f, FX_FS * ms)); }

#ifdef __cplusplus
struct fx2 {
    float v[2];
    float& operator[](int i) { return v[i]; }
    float  operator[](int i) const { return v[i]; }
    fx2& operator+=(const fx2& b) { v[0] += b.v[0]; v[1] += b.v[1]; return *this; }
    fx2& operator-=(const fx2& b) { v[0] -= b.v[0]; v[1] -= b.v[1]; return *this; }
    fx2& operator*=(const fx2& b) { v[0] *= b.v[0]; v[1] *= b.v[1]; return *this; }
    fx2& operator+=(float s) { v[0] += s; v[1] += s; return *this; }
    fx2& operator-=(float s) { v[0] -= s; v[1] -= s; return *this; }
    fx2& operator*=(float s) { v[0] *= s; v[1] *= s; return *this; }
};

static inline fx2 operator+(const fx2& a, const fx2& b) { return fx2{{a.v[0] + b.v[0], a.v[1] + b.v[1]}}; }
static inline fx2 operator-(const fx2& a, const fx2& b) { return fx2{{a.v[0] - b.v[0], a.v[1] - b.v[1]}}; }
static inline fx2 operator*(const fx2& a, const fx2& b) { return fx2{{a.v[0] * b.v[0], a.v[1] * b.v[1]}}; }
static inline fx2 operator+(const fx2& a, float s)      { return fx2{{a.v[0] + s, a.v[1] + s}}; }
static inline fx2 operator+(float s, const fx2& b)      { return fx2{{s + b.v[0], s + b.v[1]}}; }
static inline fx2 operator-(const fx2& a, float s)      { return fx2{{a.v[0] - s, a.v[1] - s}}; }
static inline fx2 operator-(float s, const fx2& b)      { return fx2{{s - b.v[0], s - b.v[1]}}; }
static inline fx2 operator*(const fx2& a, float s)      { return fx2{{a.v[0] * s, a.v[1] * s}}; }
static inline fx2 operator*(float s, const fx2& b)      { return fx2{{s * b.v[0], s * b.v[1]}}; }
static inline fx2 operator-(const fx2& a)               { return fx2{{-a.v[0], -a.v[1]}}; }

static inline fx2 fx2__2(float l, float r) { return fx2{{l, r}}; }
static inline fx2 fx2_mk(float l, float r) { return fx2{{l, r}}; }
static inline fx2 fx2_dup(float x)         { return fx2{{x, x}}; }
static inline float fx2_l(fx2 v)           { return v.v[0]; }
static inline float fx2_r(fx2 v)           { return v.v[1]; }
static inline fx2 fx2_min(fx2 a, fx2 b)    { return fx2__2(fx_min(a[0], b[0]), fx_min(a[1], b[1])); }
static inline fx2 fx2_max(fx2 a, fx2 b)    { return fx2__2(fx_max(a[0], b[0]), fx_max(a[1], b[1])); }
static inline fx2 fx2_div(fx2 a, fx2 b)    { return fx2__2(fx_div(a[0], b[0]), fx_div(a[1], b[1])); }
static inline fx2 fx2_abs(fx2 x)           { return fx2__2(fx_abs(x[0]), fx_abs(x[1])); }
static inline fx2 fx2_kill(fx2 x)          { return fx2__2(fx_abs(x[0]) < FX_TINY ? 0.0f : x[0],
                                                           fx_abs(x[1]) < FX_TINY ? 0.0f : x[1]); }
static inline fx2 fx2_clamp(fx2 x, float lo, float hi) {
    return fx2__2(fx_clamp(x[0], lo, hi), fx_clamp(x[1], lo, hi));
}
static inline fx2 fx2_tanh(fx2 x) {
    x = fx2_clamp(x, -3.0f, 3.0f);
    fx2 x2 = x * x;
    return fx2_div(x * (27.0f + x2), 27.0f + 9.0f * x2);
}
#endif

/* Suppress .fxmeta section attribute when including unmodified fx.h */
#define FX_META_DECL(NAME) static const fx_mod NAME##_mod

/* Include SDK headers ONCE at global scope so types/inline helpers live cleanly */
#define FX_FLAGS 0
#include "fx.h"
#include "fxlib.h"
#include "fxdrive.h"
#undef FX_FLAGS

/* Re-override FX_INLINE / FX_NOINLINE for MSVC cleanly */
#undef FX_INLINE
#undef FX_NOINLINE
#define FX_INLINE   DS_ALWAYS_INLINE
#define FX_NOINLINE DS_NOINLINE

/* Now include all 26 unmodified dubshift-sdk modules inside isolated namespaces */
#define DS_WRAP_BEGIN(NS) namespace NS {
#define DS_WRAP_END(NS, MODSYM) } /* namespace NS */

/* Clean macro for wrapping each module in its own namespace */
DS_WRAP_BEGIN(ds_highway_clean)
#include "library/highway_clean.c"
#undef PARAMS
#undef FX_FLAGS
#undef HB_A0
#undef HB_B0
#undef HB_A1
#undef HB_B1
#undef T8_CH
DS_WRAP_END(ds_highway_clean, highway_clean_mod)

DS_WRAP_BEGIN(ds_chime_30)
#include "library/chime_30.c"
#undef PARAMS
#undef FX_FLAGS
#undef HB_A0
#undef HB_B0
#undef HB_A1
#undef HB_B1
#undef T8_CH
DS_WRAP_END(ds_chime_30, chime_30_mod)

DS_WRAP_BEGIN(ds_teatime_800)
#include "library/teatime_800.c"
#undef PARAMS
#undef FX_FLAGS
#undef HB_A0
#undef HB_B0
#undef HB_A1
#undef HB_B1
#undef T8_CH
DS_WRAP_END(ds_teatime_800, teatime_800_mod)

DS_WRAP_BEGIN(ds_rift_51)
#include "library/rift_51.c"
#undef PARAMS
#undef FX_FLAGS
#undef HB_A0
#undef HB_B0
#undef HB_A1
#undef HB_B1
#undef T8_CH
DS_WRAP_END(ds_rift_51, rift_51_mod)

DS_WRAP_BEGIN(ds_mid_drive)
#include "library/mid_drive.c"
#undef PARAMS
#undef FX_FLAGS
DS_WRAP_END(ds_mid_drive, mdrive_mod)

DS_WRAP_BEGIN(ds_opamp_dist)
#include "library/opamp_dist.c"
#undef PARAMS
#undef FX_FLAGS
DS_WRAP_END(ds_opamp_dist, rdist_mod)

DS_WRAP_BEGIN(ds_sustain_fuzz)
#include "library/sustain_fuzz.c"
#undef PARAMS
#undef FX_FLAGS
DS_WRAP_END(ds_sustain_fuzz, sfuzz_mod)

DS_WRAP_BEGIN(ds_sludge_fuzz)
#include "library/sludge_fuzz.c"
#undef PARAMS
#undef FX_FLAGS
DS_WRAP_END(ds_sludge_fuzz, sludge_mod)

DS_WRAP_BEGIN(ds_titan_fuzz)
#include "library/titan_fuzz.c"
#undef PARAMS
#undef FX_FLAGS
DS_WRAP_END(ds_titan_fuzz, titan_fuzz_mod)

DS_WRAP_BEGIN(ds_cab_1x12_open)
#include "library/cab_1x12_open.c"
#undef PARAMS
#undef FX_FLAGS
#undef CV_HP
#undef CV_RES
#undef CV_DIP
#undef CV_PRES
#undef CV_LP
#undef CV_TRIM
#undef CV_NAME
#undef CV_TAG
#undef CV_HINT
DS_WRAP_END(ds_cab_1x12_open, c1o_mod)

DS_WRAP_BEGIN(ds_cab_2x12_chime)
#include "library/cab_2x12_chime.c"
#undef PARAMS
#undef FX_FLAGS
#undef CV_HP
#undef CV_RES
#undef CV_DIP
#undef CV_PRES
#undef CV_LP
#undef CV_TRIM
#undef CV_NAME
#undef CV_TAG
#undef CV_HINT
DS_WRAP_END(ds_cab_2x12_chime, c2c_mod)

DS_WRAP_BEGIN(ds_cab_4x12_modern)
#include "library/cab_4x12_modern.c"
#undef PARAMS
#undef FX_FLAGS
#undef CV_HP
#undef CV_RES
#undef CV_DIP
#undef CV_PRES
#undef CV_LP
#undef CV_TRIM
#undef CV_NAME
#undef CV_TAG
#undef CV_HINT
DS_WRAP_END(ds_cab_4x12_modern, c4m_mod)

DS_WRAP_BEGIN(ds_cab_4x12_vintage)
#include "library/cab_4x12_vintage.c"
#undef PARAMS
#undef FX_FLAGS
#undef CV_HP
#undef CV_RES
#undef CV_DIP
#undef CV_PRES
#undef CV_LP
#undef CV_TRIM
#undef CV_NAME
#undef CV_TAG
#undef CV_HINT
DS_WRAP_END(ds_cab_4x12_vintage, c4v_mod)

DS_WRAP_BEGIN(ds_chorus)
#include "library/chorus.c"
#undef PARAMS
#undef FX_FLAGS
DS_WRAP_END(ds_chorus, chorus_mod)

DS_WRAP_BEGIN(ds_tri_chorus)
#include "library/tri_chorus.c"
#undef PARAMS
#undef FX_FLAGS
DS_WRAP_END(ds_tri_chorus, tchorus_mod)

DS_WRAP_BEGIN(ds_flanger)
#include "library/flanger.c"
#undef PARAMS
#undef FX_FLAGS
DS_WRAP_END(ds_flanger, flanger_mod)

DS_WRAP_BEGIN(ds_tz_flanger)
#include "library/tz_flanger.c"
#undef PARAMS
#undef FX_FLAGS
DS_WRAP_END(ds_tz_flanger, tzfl_mod)

DS_WRAP_BEGIN(ds_phaser)
#include "library/phaser.c"
#undef PARAMS
#undef FX_FLAGS
DS_WRAP_END(ds_phaser, phaser_mod)

DS_WRAP_BEGIN(ds_vibe)
#include "library/vibe.c"
#undef PARAMS
#undef FX_FLAGS
DS_WRAP_END(ds_vibe, vibe_mod)

DS_WRAP_BEGIN(ds_analog_delay)
#include "library/analog_delay.c"
#undef PARAMS
#undef FX_FLAGS
DS_WRAP_END(ds_analog_delay, adelay_mod)

DS_WRAP_BEGIN(ds_pingpong)
#include "library/pingpong.c"
#undef PARAMS
#undef FX_FLAGS
DS_WRAP_END(ds_pingpong, pingpong_mod)

/* 5 reference examples */
DS_WRAP_BEGIN(ds_autowah)
#include "examples/autowah.c"
#undef PARAMS
#undef FX_FLAGS
DS_WRAP_END(ds_autowah, autowah_mod)

DS_WRAP_BEGIN(ds_delay_sync)
#include "examples/delay_sync.c"
#undef PARAMS
#undef FX_FLAGS
DS_WRAP_END(ds_delay_sync, dlsync_mod)

DS_WRAP_BEGIN(ds_eq_peak)
#define FX_FLAGS 0
#include "examples/eq_peak.c"
#undef PARAMS
#undef FX_FLAGS
DS_WRAP_END(ds_eq_peak, peakeq_mod)

DS_WRAP_BEGIN(ds_tape_echo)
#include "examples/tape_echo.c"
#undef PARAMS
#undef FX_FLAGS
DS_WRAP_END(ds_tape_echo, tapeecho_mod)

DS_WRAP_BEGIN(ds_trem_soft)
#include "examples/trem_soft.c"
#undef PARAMS
#undef FX_FLAGS
DS_WRAP_END(ds_trem_soft, trem_mod)

/* Registry table matching ds_mod_id_t exactly */
static const fx_mod* const g_ds_mods[DS_MOD_COUNT] = {
    &ds_highway_clean::highway_clean_mod,
    &ds_chime_30::chime_30_mod,
    &ds_teatime_800::teatime_800_mod,
    &ds_rift_51::rift_51_mod,
    &ds_mid_drive::mdrive_mod,
    &ds_opamp_dist::rdist_mod,
    &ds_sustain_fuzz::sfuzz_mod,
    &ds_sludge_fuzz::sludge_mod,
    &ds_titan_fuzz::titan_fuzz_mod,
    &ds_cab_1x12_open::c1o_mod,
    &ds_cab_2x12_chime::c2c_mod,
    &ds_cab_4x12_modern::c4m_mod,
    &ds_cab_4x12_vintage::c4v_mod,
    &ds_chorus::chorus_mod,
    &ds_tri_chorus::tchorus_mod,
    &ds_flanger::flanger_mod,
    &ds_tz_flanger::tzfl_mod,
    &ds_phaser::phaser_mod,
    &ds_vibe::vibe_mod,
    &ds_analog_delay::adelay_mod,
    &ds_pingpong::pingpong_mod,
    &ds_autowah::autowah_mod,
    &ds_delay_sync::dlsync_mod,
    &ds_eq_peak::peakeq_mod,
    &ds_tape_echo::tapeecho_mod,
    &ds_trem_soft::trem_mod,
};

static ds_mod_info_t g_ds_info[DS_MOD_COUNT];
static ds_param_info_t g_ds_param_info[DS_MOD_COUNT][FX_MAXP];
static int g_ds_info_ready = 0;

static void ds_ensure_info_init(void)
{
    if (g_ds_info_ready) return;
    for (int i = 0; i < DS_MOD_COUNT; i++) {
        const fx_mod* m = g_ds_mods[i];
        int np = m->nparam <= FX_MAXP ? (int)m->nparam : FX_MAXP;
        for (int k = 0; k < np; k++) {
            g_ds_param_info[i][k].lo    = m->par[k].lo;
            g_ds_param_info[i][k].hi    = m->par[k].hi;
            g_ds_param_info[i][k].def   = m->par[k].def;
            g_ds_param_info[i][k].flags = m->par[k].flags;
            g_ds_param_info[i][k].unit  = m->par[k].unit;
            memcpy(g_ds_param_info[i][k].name, m->par[k].name, 16);
        }
        g_ds_info[i].name      = m->name;
        g_ds_info[i].tag       = m->tag;
        g_ds_info[i].hint      = m->hint;
        g_ds_info[i].cat       = m->cat;
        g_ds_info[i].nparam    = m->nparam;
        g_ds_info[i].st_bytes  = m->st_bytes;
        g_ds_info[i].ext_bytes = m->ext_bytes;
        g_ds_info[i].params    = g_ds_param_info[i];
    }
    g_ds_info_ready = 1;
}

struct ds_instance {
    int mod_id;
    const fx_mod* mod;
    void* st;
    void* ext;
    float p[FX_MAXP];
    float p_prev[FX_MAXP];
    float dp[FX_MAXP];
    uint32_t now;
    uint8_t first;
    uint8_t dirty;
};

static void* ds_aligned_alloc(size_t bytes)
{
    if (bytes == 0) return nullptr;
    size_t padded = (bytes + 15u) & ~15u;
#ifdef _MSC_VER
    void* p = _aligned_malloc(padded, 16);
#else
    void* p = calloc(1, padded);
#endif
    if (p) memset(p, 0, padded);
    return p;
}

static void ds_aligned_free(void* p)
{
    if (!p) return;
#ifdef _MSC_VER
    _aligned_free(p);
#else
    free(p);
#endif
}

extern "C" {

void ds_set_global_sample_rate(float fs)
{
    if (fs >= 8000.0f && fs <= 192000.0f) {
        g_ds_sample_rate = fs;
    }
}

float ds_get_global_sample_rate(void)
{
    return g_ds_sample_rate;
}

int ds_get_module_count(void)
{
    return DS_MOD_COUNT;
}

const ds_mod_info_t* ds_get_module_info(int mod_id)
{
    if (mod_id < 0 || mod_id >= DS_MOD_COUNT) return nullptr;
    ds_ensure_info_init();
    return &g_ds_info[mod_id];
}

ds_instance_t* ds_instance_create(int mod_id)
{
    if (mod_id < 0 || mod_id >= DS_MOD_COUNT) return nullptr;
    ds_ensure_info_init();
    const fx_mod* m = g_ds_mods[mod_id];
    ds_instance_t* inst = (ds_instance_t*)calloc(1, sizeof(ds_instance_t));
    if (!inst) return nullptr;
    inst->mod_id = mod_id;
    inst->mod = m;
    inst->st = ds_aligned_alloc(m->st_bytes);
    inst->ext = ds_aligned_alloc(m->ext_bytes);
    for (int k = 0; k < FX_MAXP; k++) {
        if (k < (int)m->nparam) {
            inst->p[k] = m->par[k].def;
            inst->p_prev[k] = m->par[k].def;
        }
        inst->dp[k] = 0.0f;
    }
    inst->first = 1;
    inst->dirty = 1;
    inst->now = 0;
    return inst;
}

void ds_instance_destroy(ds_instance_t* inst)
{
    if (!inst) return;
    ds_aligned_free(inst->st);
    ds_aligned_free(inst->ext);
    free(inst);
}

void ds_instance_reset(ds_instance_t* inst)
{
    if (!inst || !inst->mod) return;
    if (inst->st && inst->mod->st_bytes > 0) {
        memset(inst->st, 0, inst->mod->st_bytes);
    }
    if (inst->ext && inst->mod->ext_bytes > 0) {
        memset(inst->ext, 0, inst->mod->ext_bytes);
    }
    for (int k = 0; k < (int)inst->mod->nparam && k < FX_MAXP; k++) {
        inst->p_prev[k] = inst->p[k];
        inst->dp[k] = 0.0f;
    }
    inst->now = 0;
    inst->first = 1;
    inst->dirty = 1;
}

void ds_instance_set_param(ds_instance_t* inst, int idx, float val)
{
    if (!inst || !inst->mod || idx < 0 || idx >= (int)inst->mod->nparam || idx >= FX_MAXP) return;
    if (!fx_isfinite(val)) return;
    float lo = inst->mod->par[idx].lo;
    float hi = inst->mod->par[idx].hi;
    float clamped = fx_clamp_safe(val, lo, hi);
    if (clamped != inst->p[idx]) {
        inst->p[idx] = clamped;
        inst->dirty = 1;
    }
}

void ds_instance_set_param_norm(ds_instance_t* inst, int idx, float norm01)
{
    if (!inst || !inst->mod || idx < 0 || idx >= (int)inst->mod->nparam || idx >= FX_MAXP) return;
    if (!fx_isfinite(norm01)) return;
    float u = fx_clamp_safe(norm01, 0.0f, 1.0f);
    const fx_param* pr = &inst->mod->par[idx];
    float val;
    if ((pr->flags & FX_EXP) && pr->lo > 0.0f && pr->hi > pr->lo) {
        val = pr->lo * fx_exp2(u * fx_log2(pr->hi / pr->lo));
    } else {
        val = pr->lo + u * (pr->hi - pr->lo);
    }
    ds_instance_set_param(inst, idx, val);
}

void ds_instance_process(ds_instance_t* inst, float* l, float* r, int n, float spb)
{
    if (!inst || !inst->mod || !inst->mod->proc || n <= 0) return;
    const fx_mod* m = inst->mod;
    float inv_n = 1.0f / (float)n;
    int any_changed = inst->dirty || inst->first;

    for (int k = 0; k < (int)m->nparam && k < FX_MAXP; k++) {
        if (m->par[k].flags & FX_RAMP) {
            inst->dp[k] = (inst->p[k] - inst->p_prev[k]) * inv_n;
        } else {
            inst->dp[k] = 0.0f;
        }
        if (inst->p[k] != inst->p_prev[k]) any_changed = 1;
    }

    fx_ctx c;
    c.l = l;
    c.r = r;
    c.n = n;
    c.p = inst->p;
    c.dp = inst->dp;
    c.st = inst->st;
    c.ext = inst->ext;
    c.now = inst->now;
    c.spb = spb;
    c.first = inst->first;

    if (inst->first && m->init) {
        m->init(&c);
    }
    if (any_changed && m->ctl) {
        m->ctl(&c);
    }
    m->proc(&c);

    for (int k = 0; k < (int)m->nparam && k < FX_MAXP; k++) {
        inst->p_prev[k] = inst->p[k];
        inst->dp[k] = 0.0f;
    }
    inst->first = 0;
    inst->dirty = 0;
    inst->now += (uint32_t)n;
}

int ds_instance_get_mod_id(const ds_instance_t* inst)
{
    return inst ? inst->mod_id : -1;
}

} /* extern "C" */
