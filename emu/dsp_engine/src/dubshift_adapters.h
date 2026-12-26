#ifndef AMPERO_DUBSHIFT_ADAPTERS_H
#define AMPERO_DUBSHIFT_ADAPTERS_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Registered Dubshift FX SDK module identifiers (21 library + 5 examples = 26) */
typedef enum ds_mod_id {
    /* Amps (4) */
    DS_MOD_HIGHWAY_CLEAN = 0,
    DS_MOD_CHIME_30,
    DS_MOD_TEATIME_800,
    DS_MOD_RIFT_51,
    /* Drives / Fuzz (5) */
    DS_MOD_MID_DRIVE,
    DS_MOD_OPAMP_DIST,
    DS_MOD_SUSTAIN_FUZZ,
    DS_MOD_SLUDGE_FUZZ,
    DS_MOD_TITAN_FUZZ,
    /* Cabs (4) */
    DS_MOD_CAB_1X12_OPEN,
    DS_MOD_CAB_2X12_CHIME,
    DS_MOD_CAB_4X12_MODERN,
    DS_MOD_CAB_4X12_VINTAGE,
    /* Modulation (6) */
    DS_MOD_CHORUS,
    DS_MOD_TRI_CHORUS,
    DS_MOD_FLANGER,
    DS_MOD_TZ_FLANGER,
    DS_MOD_PHASER,
    DS_MOD_VIBE,
    /* Delay (2) */
    DS_MOD_ANALOG_DELAY,
    DS_MOD_PINGPONG,
    /* Examples (5) */
    DS_MOD_AUTOWAH,
    DS_MOD_DELAY_SYNC,
    DS_MOD_EQ_PEAK,
    DS_MOD_TAPE_ECHO,
    DS_MOD_TREM_SOFT,
    DS_MOD_COUNT
} ds_mod_id_t;

typedef struct ds_param_info {
    float lo, hi, def;
    uint16_t flags;
    uint8_t unit;
    char name[16];
} ds_param_info_t;

typedef struct ds_mod_info {
    const char* name;
    const char* tag;
    const char* hint;
    uint8_t cat;
    uint16_t nparam;
    uint32_t st_bytes;
    uint32_t ext_bytes;
    const ds_param_info_t* params;
} ds_mod_info_t;

typedef struct ds_instance ds_instance_t;

void                ds_set_global_sample_rate(float fs);
float               ds_get_global_sample_rate(void);
int                 ds_get_module_count(void);
const ds_mod_info_t* ds_get_module_info(int mod_id);

ds_instance_t*      ds_instance_create(int mod_id);
void                ds_instance_destroy(ds_instance_t* inst);
void                ds_instance_reset(ds_instance_t* inst);
void                ds_instance_set_param(ds_instance_t* inst, int idx, float val);
void                ds_instance_set_param_norm(ds_instance_t* inst, int idx, float norm01);
void                ds_instance_process(ds_instance_t* inst, float* l, float* r, int n, float spb);
int                 ds_instance_get_mod_id(const ds_instance_t* inst);

#ifdef __cplusplus
}
#endif

#endif /* AMPERO_DUBSHIFT_ADAPTERS_H */
