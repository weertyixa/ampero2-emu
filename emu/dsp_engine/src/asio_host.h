#ifndef AMPERO_ASIO_HOST_H
#define AMPERO_ASIO_HOST_H

#include "dsp_api.h"

#ifdef __cplusplus
extern "C" {
#endif

AMPERO_API int  ampero_asio_get_driver_count(void);
AMPERO_API int  ampero_asio_get_driver_name(int idx, char* buf, int buf_len);
AMPERO_API int  ampero_asio_start(ampero_dsp_t* dsp, const char* driver_name,
                                  int input_mode, char* err_buf, int err_len);
AMPERO_API void ampero_asio_stop(void);
AMPERO_API int  ampero_asio_is_running(void);
AMPERO_API int  ampero_asio_open_control_panel(void);
AMPERO_API int  ampero_asio_get_info(char* name_buf, int name_len,
                                     double* sr_out, int* buf_size_out,
                                     int* in_lat_out, int* out_lat_out,
                                     int* in_ch_out, int* out_ch_out);
AMPERO_API void ampero_asio_set_input_mode(int mode);
AMPERO_API void ampero_asio_set_test_di(int enabled, const float* mono_buf, int num_samples);
AMPERO_API void ampero_asio_get_meters(float* in_l, float* in_r, float* out_l, float* out_r);

#ifdef __cplusplus
}
#endif

#endif /* AMPERO_ASIO_HOST_H */
