#ifndef AMPERO2_BLE_H
#define AMPERO2_BLE_H

#include <stdint.h>

#ifdef _WIN32
#  ifdef AMPERO2_BLE_EXPORTS
#    define BLE_API __declspec(dllexport)
#  else
#    define BLE_API __declspec(dllimport)
#  endif
#else
#  define BLE_API
#endif

#ifdef __cplusplus
extern "C" {
#endif

typedef void (*ampero_ble_rx_cb)(const uint8_t* sysex, int32_t len, void* user_data);

typedef struct ampero_ble_server ampero_ble_server_t;

BLE_API ampero_ble_server_t* ampero_ble_create(const char* device_name,
                                               ampero_ble_rx_cb rx_cb,
                                               void* user_data);
BLE_API int32_t ampero_ble_start(ampero_ble_server_t* srv, char* err_buf, int32_t err_len);
BLE_API void    ampero_ble_stop(ampero_ble_server_t* srv);
BLE_API int32_t ampero_ble_send_sysex(ampero_ble_server_t* srv, const uint8_t* sysex, int32_t len);
BLE_API int32_t ampero_ble_is_advertising(ampero_ble_server_t* srv);
BLE_API int32_t ampero_ble_get_client_count(ampero_ble_server_t* srv);
BLE_API void    ampero_ble_destroy(ampero_ble_server_t* srv);

#ifdef __cplusplus
}
#endif

#endif /* AMPERO2_BLE_H */
