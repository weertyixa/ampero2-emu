#ifndef AMPERO2_MCU_H
#define AMPERO2_MCU_H

#include <stdint.h>

#ifdef _WIN32
  #ifdef AMPERO2_MCU_EXPORTS
    #define MCU_API __declspec(dllexport)
  #else
    #define MCU_API __declspec(dllimport)
  #endif
#else
  #define MCU_API __attribute__((visibility("default")))
#endif

#ifdef __cplusplus
extern "C" {
#endif

typedef struct AmperoMcu AmperoMcu;

/* Firmware hook/address table passed from Python (verified built-in or scanned). */
typedef struct AmperoMcuConfig {
    int32_t  is_mp380;          /* 1 = MP-380, 0 = MP-350 */
    uint32_t systick_interval;  /* instructions per SysTick/TMR2 tick */
    uint32_t step_size;         /* instructions per worker iteration */
    uint32_t app_process;
    uint32_t flexspi_read;
    uint32_t flexspi_erase;
    uint32_t flexspi_page_write;
    uint32_t flexspi_read_id;
    uint32_t dsp_tx;
    uint32_t dsp_rx;
    uint32_t lpi2c_xfer;
    uint32_t esp_lpspi_xfer;    /* 0 if unused (MP-350) */
    uint32_t esp_lpspi_busy;    /* 0 if unused (MP-350) */
    uint32_t ui_post_event;     /* 0 if unknown */
    uint32_t sr_refresh;        /* 0 if unused */
    uint32_t sr_sw_buf;
    uint32_t sr_led_buf;
    uint32_t aeabi_memcpy;      /* 0 to disable acceleration */
    uint32_t aeabi_memcpy4;
    uint32_t aeabi_memmove;
    uint32_t c_memset;
    uint32_t aeabi_memset;
    uint32_t aeabi_memclr;
    uint32_t aeabi_memclr4;
    uint32_t usb_connected_addr; /* DTCM byte flag (0x200047C6 on MP-380 V1.7.0) */
    uint32_t usb_midi_rx_fn;     /* 0x034AF4 on MP-380 V1.7.0 */
    uint32_t usb_midi_tx_fn;     /* 0x034AC0 on MP-380 V1.7.0 */
} AmperoMcuConfig;

typedef struct AmperoMcuStats {
    uint64_t instructions;
    uint64_t frame_count;
    uint64_t vsync_count;
    uint64_t dsp_cmd_count;
    uint32_t pc;
    int32_t  in_app_loop;
    int32_t  active_slot;
    int32_t  swap_only_mode;
    int32_t  fault_count;
    double   mips;
} AmperoMcuStats;

/* Lifecycle */
MCU_API AmperoMcu* mcu_create(const AmperoMcuConfig* cfg);
MCU_API void       mcu_destroy(AmperoMcu* h);

/* Memory loading */
MCU_API int32_t mcu_load_boot_images(
    AmperoMcu* h,
    const uint8_t* part1, uint32_t part1_len,
    const uint8_t* part2, uint32_t part2_len,
    const uint8_t* flash, uint32_t flash_len
);

MCU_API int32_t mcu_load_ram_snapshot(
    AmperoMcu* h,
    const uint8_t* itcm,  uint32_t itcm_len,
    const uint8_t* dtcm,  uint32_t dtcm_len,
    const uint8_t* ocram, uint32_t ocram_len,
    const uint8_t* sdram, uint32_t sdram_len,
    const int32_t* reg_ids, const uint32_t* reg_vals, uint32_t num_regs,
    const uint64_t* vfp_d_vals, uint32_t num_d_regs,
    uint32_t fpscr, uint32_t cpacr, uint32_t fpexc,
    const uint32_t* nvic_iser, uint32_t num_nvic,
    uint64_t instructions, int32_t in_app_loop,
    uint32_t systick_accum, uint32_t tick_count,
    uint32_t last_fb_addr, int32_t lcdif_active,
    int32_t dsp_booted, uint32_t initial_dsp_cmds
);

MCU_API int32_t mcu_set_periph_regs(
    AmperoMcu* h,
    const uint32_t* addrs, const uint32_t* vals, uint32_t count,
    const uint32_t gpio_dr[3]
);

/* Execution control */
MCU_API uint32_t mcu_step(AmperoMcu* h, uint32_t max_instructions);
MCU_API int32_t  mcu_start_thread(AmperoMcu* h);
MCU_API void     mcu_stop_thread(AmperoMcu* h);
MCU_API void     mcu_set_systick_interval(AmperoMcu* h, uint32_t interval);

/* Thread-safe input injection */
MCU_API void mcu_set_touch(AmperoMcu* h, int32_t x, int32_t y, int32_t pressed);
MCU_API void mcu_post_ui_event(AmperoMcu* h, int32_t ev_type, int32_t ev_id, int32_t ev_state, int32_t ev_extra);
MCU_API void mcu_set_gpio_pin(AmperoMcu* h, int32_t port, int32_t pin, int32_t level);
MCU_API void mcu_set_adc(AmperoMcu* h, int32_t adc_num, int32_t val_12bit);
MCU_API void mcu_set_sr_switches(AmperoMcu* h, uint32_t mask16);

/* Zero-copy double-buffered RGB888 framebuffer (480x800x3) */
MCU_API const uint8_t* mcu_get_fb_ptr(AmperoMcu* h, uint64_t* out_frame_count);
MCU_API void           mcu_get_stats(AmperoMcu* h, AmperoMcuStats* out_stats);
MCU_API int32_t        mcu_get_led_bytes(AmperoMcu* h, uint8_t* out_buf, int32_t max_len);
MCU_API int32_t        mcu_get_last_fault(AmperoMcu* h, char* out_buf, int32_t max_len);

/* Lock-free/mutex-safe DSP IPC queue poll (returns payload length, or -1 if empty) */
MCU_API int32_t mcu_pop_dsp_cmd(AmperoMcu* h, uint32_t* out_cmd_id, uint8_t* out_buf, int32_t max_len);

/* Real USB-MIDI SysEx bridge (connects Hotone Ampero II.exe directly to live firmware!) */
MCU_API void    mcu_set_usb_connected(AmperoMcu* h, int32_t connected);
MCU_API void    mcu_push_usb_midi(AmperoMcu* h, const uint8_t* data, int32_t len);
MCU_API int32_t mcu_pop_usb_midi(AmperoMcu* h, uint8_t* out_buf, int32_t max_len);

#ifdef __cplusplus
}
#endif

#endif /* AMPERO2_MCU_H */
