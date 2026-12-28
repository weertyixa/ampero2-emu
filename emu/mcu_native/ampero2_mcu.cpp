#include "ampero2_mcu.h"

#include <unicorn/arm.h>
#include <unicorn/unicorn.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstring>
#include <deque>
#include <mutex>
#include <string>
#include <thread>
#include <unordered_map>
#include <vector>

#ifdef _WIN32
  #define WIN32_LEAN_AND_MEAN
  #include <windows.h>
#endif

/* ============================================================================
 * MIMXRT1052 Memory Map & Constants
 * ============================================================================ */
static constexpr uint32_t ITCM_BASE      = 0x00000000u;
static constexpr uint32_t ITCM_SIZE      = 0x00080000u; /* 512 KB */
static constexpr uint32_t DTCM_BASE      = 0x20000000u;
static constexpr uint32_t DTCM_SIZE      = 0x00080000u; /* 512 KB */
static constexpr uint32_t OCRAM_BASE     = 0x20200000u;
static constexpr uint32_t OCRAM_SIZE     = 0x00100000u; /* 1 MB */
static constexpr uint32_t SDRAM_BASE     = 0x80000000u;
static constexpr uint32_t SDRAM_SIZE     = 0x02000000u; /* 32 MB */
static constexpr uint32_t FLASH_AHB_BASE = 0x60000000u;
static constexpr uint32_t FLASH_SIZE     = 0x01000000u; /* 16 MB */
static constexpr uint32_t MMIO_BASE      = 0x40000000u;
static constexpr uint32_t MMIO_SIZE      = 0x00400000u; /* 4 MB */
static constexpr uint32_t PPB_BASE       = 0xE0000000u;
static constexpr uint32_t PPB_SIZE       = 0x00100000u; /* 1 MB */

static constexpr uint32_t IRQ_TRAP_ADDR  = 0x0007FFF0u;
static constexpr int      SYSTICK_EXC    = 15;
static constexpr int      LCDIF_IRQ      = 42;

static constexpr uint32_t LCD_WIDTH      = 800u;
static constexpr uint32_t LCD_HEIGHT     = 480u;
static constexpr uint32_t LCD_FB_BYTES   = LCD_WIDTH * LCD_HEIGHT * 2u; /* 768,000 B */
static constexpr uint32_t LCD_RGB_BYTES  = LCD_WIDTH * LCD_HEIGHT * 3u; /* 1,152,000 B */
static constexpr uint32_t LCD_FB_BASE    = 0x808001C0u;

static constexpr uint32_t CCM_ANALOG_BASE = 0x400D8000u;
static constexpr uint32_t CCM_CDHIPR      = 0x400FC048u;
static constexpr uint32_t DCDC_REG0       = 0x40080000u;
static constexpr uint32_t ADC1_BASE       = 0x400C4000u;
static constexpr uint32_t ADC2_BASE       = 0x400C8000u;
static constexpr uint32_t FLEXIO1_BASE    = 0x401AC000u;
static constexpr uint32_t FLEXIO2_BASE    = 0x401B0000u;
static constexpr uint32_t GPIO1_BASE      = 0x401B8000u;
static constexpr uint32_t GPIO2_BASE      = 0x401BC000u;
static constexpr uint32_t GPIO3_BASE      = 0x401C0000u;
static constexpr uint32_t TMR2_BASE       = 0x401E0000u;
static constexpr uint32_t TMR3_BASE       = 0x401E4000u;
static constexpr uint32_t TMR4_BASE       = 0x401E8000u;
static constexpr uint32_t GPT1_BASE       = 0x401EC000u;
static constexpr uint32_t GPT2_BASE       = 0x401F0000u;
static constexpr uint32_t FLEXSPI_BASE    = 0x402A8000u;
static constexpr uint32_t LCDIF_CTRL      = 0x402B8000u;
static constexpr uint32_t LCDIF_CTRL_SET  = 0x402B8004u;
static constexpr uint32_t LCDIF_CTRL_CLR  = 0x402B8008u;
static constexpr uint32_t LCDIF_CTRL_TOG  = 0x402B800Cu;
static constexpr uint32_t LCDIF_CTRL1     = 0x402B8010u;
static constexpr uint32_t LCDIF_CTRL1_SET = 0x402B8014u;
static constexpr uint32_t LCDIF_CTRL1_CLR = 0x402B8018u;
static constexpr uint32_t LCDIF_CTRL1_TOG = 0x402B801Cu;
static constexpr uint32_t LCDIF_TRANSFER_COUNT = 0x402B8030u;
static constexpr uint32_t LCDIF_CUR_BUF   = 0x402B8040u;
static constexpr uint32_t LCDIF_NEXT_BUF  = 0x402B8050u;
static constexpr uint32_t USB1_USBCMD     = 0x402E0140u;
static constexpr uint32_t SAI1_BASE       = 0x40384000u;
static constexpr uint32_t SAI3_BASE       = 0x4038C000u;
static constexpr uint32_t LPSPI1_BASE     = 0x40394000u;
static constexpr uint32_t LPSPI4_BASE     = 0x403A0000u;
static constexpr uint32_t LPI2C1_BASE     = 0x403F0000u;

static constexpr uint32_t MP380_ESP_STATE_ADDR = 0x20029AF0u;
static constexpr uint32_t DSP_FRAME_SIZE       = 512u;
static constexpr uint32_t DSP_PAYLOAD_AREA     = DSP_FRAME_SIZE - 0x16u;

static uint8_t g_rgb565_lut[65536][3];
static std::once_flag g_lut_once;

static void init_rgb565_lut() {
    std::call_once(g_lut_once, []() {
        for (uint32_t i = 0; i < 65536u; ++i) {
            uint8_t r = static_cast<uint8_t>((i >> 11) & 0x1Fu);
            uint8_t g = static_cast<uint8_t>((i >> 5) & 0x3Fu);
            uint8_t b = static_cast<uint8_t>(i & 0x1Fu);
            g_rgb565_lut[i][0] = static_cast<uint8_t>((r << 3) | (r >> 2));
            g_rgb565_lut[i][1] = static_cast<uint8_t>((g << 2) | (g >> 4));
            g_rgb565_lut[i][2] = static_cast<uint8_t>((b << 3) | (b >> 2));
        }
    });
}

static inline bool is_pll_reg(uint32_t a) {
    return a == 0x400D8000u || a == 0x400D8010u || a == 0x400D8030u || a == 0x400D80A0u;
}

static inline bool is_lpuart_stat(uint32_t a) {
    return a >= 0x40184014u && a <= 0x401A0014u && ((a - 0x40184014u) & 0x3FFFu) == 0u;
}

static inline bool is_lpuart_global(uint32_t a) {
    return a >= 0x40184008u && a <= 0x401A0008u && ((a - 0x40184008u) & 0x3FFFu) == 0u;
}

static uint32_t known_dsp_cmd_size(uint32_t cmd_id) {
    switch (cmd_id) {
        case 0x3003000Fu: return 1u;
        case 0x30010002u: return 0x648u;
        case 0x30010004u: return 4u;
        case 0x30010006u: return 6u;
        case 0x30010009u: return 24u;
        case 0x3001000Au: return 124u;
        case 0x3001000Cu: return 16u;
        case 0x3001000Eu: return 24u;
        case 0x30010010u: return 28u;
        case 0x30010012u: return 40u;
        case 0x30010013u:
        case 0x30010015u:
        case 0x30010016u: return 0x3004u;
        case 0x30020002u: return 10u;
        case 0x30020004u: return 28u;
        case 0x30020006u: return 144u;
        case 0x30030002u: return 2u;
        case 0x30030003u:
        case 0x30030004u:
        case 0x30030007u:
        case 0x30030008u: return 4u;
        case 0x3003000Du: return 16u;
        case 0x30030010u: return 112u;
        case 0x30040002u: return 28u;
        case 0x30040003u: return 10u;
        case 0x30040004u: return 2u;
        case 0x30040005u: return 12u;
        case 0x30040008u: return 4u;
        default:          return 0u;
    }
}

struct InputEvent {
    enum Kind { TOUCH, UI_EVT, GPIO, ADC, SR_SW } kind;
    int32_t a, b, c, d;
};

struct DspCmdItem {
    uint32_t cmd_id;
    std::vector<uint8_t> payload;
};

struct AmperoMcu {
    AmperoMcuConfig cfg{};
    uc_engine* uc = nullptr;

    /* Host-backed zero-copy memory */
    uint8_t* itcm  = nullptr;
    uint8_t* dtcm  = nullptr;
    uint8_t* ocram = nullptr;
    uint8_t* sdram = nullptr;
    uint8_t* flash = nullptr;

    /* Double-buffered RGB888 output */
    uint8_t* rgb_slots[2] = {nullptr, nullptr};
    std::atomic<int32_t>  active_slot{0};
    std::atomic<uint64_t> frame_count{0};
    std::atomic<uint64_t> vsync_count{0};

    /* Execution & IRQ state */
    uint32_t vector_table[176]{};
    uint32_t nvic_iser[8]{};
    std::deque<int> irq_queue;
    std::atomic<uint64_t> instructions{0};
    std::atomic<uint64_t> dsp_cmd_count{0};
    std::atomic<int32_t>  in_app_loop{0};
    std::atomic<int32_t>  swap_only_mode{0};
    std::atomic<uint32_t> current_pc{0};
    std::atomic<int32_t>  fault_count{0};
    std::atomic<double>   mips{0.0};
    uint32_t systick_accum = 0;
    uint32_t tick_count = 0;
    std::atomic<uint32_t> systick_interval{20000};
    bool in_irq = false;
    bool need_irq_stop = false;

    /* Peripherals */
    std::unordered_map<uint32_t, uint32_t> regs;
    uint32_t gpio_dr[3]{0, 0, 0};
    uint32_t gpio_in_mask[3]{0, 0, 0}; /* bit=1 if overridden */
    uint32_t gpio_in_val[3]{0, 0, 0};
    int32_t  adc_val[2]{2048, 2048};
    uint32_t gpt_cnt[2]{0, 0};
    uint16_t tmr_cnt[3]{0, 0, 0};

    uint32_t last_fb_addr = LCD_FB_BASE;
    bool     lcdif_active = false;
    uint32_t seen_fb_addrs[4]{0, 0, 0, 0};
    int      seen_fb_count = 0;
    std::chrono::steady_clock::time_point last_cap_time{};

    /* GT911 Touch (latched so fast mouse taps are NEVER dropped!) */
    int32_t touch_x = 0;
    int32_t touch_y = 0;
    bool    touch_pressed = false;
    bool    touch_dirty = false;
    bool    touch_down_unread = false;
    bool    touch_release_pending = false;

    /* Shift-register buttons/LEDs */
    uint16_t sr_switches = 0xFFFFu;
    uint8_t  led_bytes[4]{0, 0, 0, 0};

    /* SHARC+ DSP IPC state */
    bool     dsp_booted = false;
    bool     dsp_rx_pending = false;
    uint8_t  dsp_last_rx[DSP_FRAME_SIZE]{};
    uint32_t dsp_active_cmd = 0;
    std::vector<std::pair<uint32_t, std::vector<uint8_t>>> dsp_chunks;
    std::mutex dsp_q_mtx;
    std::deque<DspCmdItem> dsp_q;

    /* ESP32 stub state */
    bool esp_cs_low = false;
    bool esp_data_ready = false;

    /* Real USB-MIDI SysEx bridge (Hotone Ampero II.exe <-> live MP-380 firmware) */
    std::atomic<int32_t> usb_connected{0};
    std::mutex usb_mtx;
    std::deque<uint8_t> usb_rx_bytes;
    std::deque<std::vector<uint8_t>> usb_tx_msgs;

    /* Fault log */
    std::mutex fault_mtx;
    std::string last_fault;

    /* Worker thread & input queue */
    std::thread worker;
    std::atomic<bool> running{false};
    std::mutex in_q_mtx;
    std::deque<InputEvent> in_q;

    /* Helpers */
    inline uint8_t* translate_ptr(uint32_t addr, uint32_t len) const {
        if (addr >= ITCM_BASE && addr + len <= ITCM_BASE + ITCM_SIZE && addr + len >= addr)
            return itcm + (addr - ITCM_BASE);
        if (addr >= DTCM_BASE && addr + len <= DTCM_BASE + DTCM_SIZE && addr + len >= addr)
            return dtcm + (addr - DTCM_BASE);
        if (addr >= OCRAM_BASE && addr + len <= OCRAM_BASE + OCRAM_SIZE && addr + len >= addr)
            return ocram + (addr - OCRAM_BASE);
        if (addr >= SDRAM_BASE && addr + len <= SDRAM_BASE + SDRAM_SIZE && addr + len >= addr)
            return sdram + (addr - SDRAM_BASE);
        return nullptr;
    }

    inline uint8_t* translate_read_ptr(uint32_t addr, uint32_t len) const {
        uint8_t* p = translate_ptr(addr, len);
        if (p) return p;
        if (addr >= FLASH_AHB_BASE && addr + len <= FLASH_AHB_BASE + FLASH_SIZE && addr + len >= addr)
            return flash + (addr - FLASH_AHB_BASE);
        return nullptr;
    }

    inline void force_return(uint32_t r0 = 0) {
        uint32_t lr = 0;
        uc_reg_read(uc, UC_ARM_REG_LR, &lr);
        uc_reg_write(uc, UC_ARM_REG_R0, &r0);
        uint32_t next_pc = lr | 1u;
        uc_reg_write(uc, UC_ARM_REG_PC, &next_pc);
    }

    inline bool is_irq_enabled(int irq_num) const {
        int word = irq_num >> 5;
        if (word >= 0 && word < 8)
            return ((nvic_iser[word] >> (irq_num & 31)) & 1u) != 0u;
        return false;
    }

    inline void enqueue_exc(int exc) {
        for (int q : irq_queue) if (q == exc) return;
        irq_queue.push_back(exc);
    }

    inline void enqueue_irq(int irq_num) {
        enqueue_exc(irq_num + 16);
        if (!in_irq) {
            need_irq_stop = true;
            uc_emu_stop(uc);
        }
    }

    void record_fault(const std::string& msg) {
        fault_count.fetch_add(1, std::memory_order_relaxed);
        std::lock_guard<std::mutex> lk(fault_mtx);
        if (last_fault.empty()) last_fault = msg;
    }

    void capture_frame(uint32_t fb_addr) {
        if (fb_addr < SDRAM_BASE || fb_addr > SDRAM_BASE + SDRAM_SIZE - LCD_FB_BYTES)
            return;
        last_fb_addr = fb_addr;
        const uint16_t* src = reinterpret_cast<const uint16_t*>(sdram + (fb_addr - SDRAM_BASE));
        int wslot = 1 - (active_slot.load(std::memory_order_relaxed) & 1);
        uint8_t* dst = rgb_slots[wslot];
        auto tcit = regs.find(LCDIF_TRANSFER_COUNT);
        uint32_t tc = (tcit != regs.end()) ? tcit->second : 0u;
        bool is_portrait_480x800 = ((tc & 0xFFFFu) == 480u) && ((tc >> 16) == 800u);
        if (is_portrait_480x800) {
            /* MP-300 (Stomp) scans out 480x800 portrait; rotate 90 deg CCW (rot90 k=1) to upright 800x480 */
            for (uint32_t y = 0; y < LCD_HEIGHT; ++y) {
                uint32_t sx_col = (LCD_HEIGHT - 1u) - y;
                uint8_t* row = dst + (y * LCD_WIDTH * 3u);
                for (uint32_t x = 0; x < LCD_WIDTH; ++x) {
                    const uint8_t* c = g_rgb565_lut[src[x * 480u + sx_col]];
                    row[x * 3u + 0u] = c[0];
                    row[x * 3u + 1u] = c[1];
                    row[x * 3u + 2u] = c[2];
                }
            }
        } else {
            const uint32_t total_px = LCD_WIDTH * LCD_HEIGHT;
            for (uint32_t i = 0; i < total_px; ++i) {
                const uint8_t* c = g_rgb565_lut[src[i]];
                dst[i * 3 + 0] = c[0];
                dst[i * 3 + 1] = c[1];
                dst[i * 3 + 2] = c[2];
            }
        }
        active_slot.store(wslot, std::memory_order_release);
        frame_count.fetch_add(1, std::memory_order_release);
        last_cap_time = std::chrono::steady_clock::now();
    }

    void build_dsp_ack(uint32_t cmd_id, uint8_t pkt_type, uint8_t status) {
        std::memset(dsp_last_rx, 0, DSP_FRAME_SIZE);
        static const uint8_t hdr[8] = {0xF0, 0x21, 0x25, 0x00, 'M', 'P', '-', 'd'};
        std::memcpy(dsp_last_rx, hdr, 8);
        dsp_last_rx[8] = pkt_type;
        std::memcpy(dsp_last_rx + 9, &cmd_id, 4);
        for (int k = 0; k < 4; ++k)
            dsp_last_rx[13 + k] = static_cast<uint8_t>((DSP_PAYLOAD_AREA >> (4 * k)) & 0x0Fu);
        dsp_last_rx[0x11] = static_cast<uint8_t>(status & 0x0Fu);
        uint32_t csum = 0;
        for (uint32_t i = 0; i < 0x1FBu; ++i) csum += dsp_last_rx[i];
        csum &= 0xFFFFu;
        for (int k = 0; k < 4; ++k)
            dsp_last_rx[0x1FB + k] = static_cast<uint8_t>((csum >> (4 * k)) & 0x0Fu);
        dsp_last_rx[0x1FF] = 0xF7;
    }

    void emit_dsp_cmd(uint32_t cmd_id, std::vector<uint8_t> payload) {
        dsp_cmd_count.fetch_add(1, std::memory_order_relaxed);
        std::lock_guard<std::mutex> lk(dsp_q_mtx);
        if (dsp_q.size() > 256) dsp_q.pop_front();
        dsp_q.push_back(DspCmdItem{cmd_id, std::move(payload)});
    }

    void flush_dsp_chunks() {
        if (dsp_active_cmd == 0 || dsp_chunks.empty()) return;
        std::sort(dsp_chunks.begin(), dsp_chunks.end(),
                  [](const auto& a, const auto& b) { return a.first < b.first; });
        std::vector<uint8_t> buf;
        for (const auto& kv : dsp_chunks)
            buf.insert(buf.end(), kv.second.begin(), kv.second.end());
        uint32_t cid = dsp_active_cmd;
        dsp_active_cmd = 0;
        dsp_chunks.clear();
        emit_dsp_cmd(cid, std::move(buf));
    }

    void handle_dsp_tx(const uint8_t* tx, uint32_t len) {
        if (len < DSP_FRAME_SIZE) {
            build_dsp_ack(0x30050001u, 0x11, 1);
            dsp_rx_pending = true;
            return;
        }
        if (len > DSP_FRAME_SIZE && tx[0] == 0xF0 && std::memcmp(tx + 4, "MP-d", 4) == 0) {
            uint8_t pkt_type = tx[8];
            uint32_t cmd_id = 0;
            std::memcpy(&cmd_id, tx + 9, 4);
            uint32_t raw_len = (len - 0x16u) / 2u;
            std::vector<uint8_t> decoded(raw_len);
            for (uint32_t i = 0; i < raw_len; ++i)
                decoded[i] = static_cast<uint8_t>((tx[0x11 + 2 * i] & 0x0Fu) | ((tx[0x11 + 2 * i + 1] & 0x0Fu) << 4));
            flush_dsp_chunks();
            emit_dsp_cmd(cmd_id, std::move(decoded));
            build_dsp_ack(cmd_id, pkt_type, 1);
            dsp_rx_pending = true;
            return;
        }
        /* Validate 512B MP-d frame */
        if (tx[0] != 0xF0 || tx[1] != 0x21 || tx[2] != 0x25 || tx[3] != 0x00 ||
            std::memcmp(tx + 4, "MP-d", 4) != 0 || tx[0x1FF] != 0xF7) {
            dsp_rx_pending = true;
            return;
        }
        uint32_t csum = 0;
        for (uint32_t i = 0; i < 0x1FBu; ++i) csum += tx[i];
        csum &= 0xFFFFu;
        uint32_t wire = 0;
        for (int k = 0; k < 4; ++k) wire |= static_cast<uint32_t>(tx[0x1FB + k] & 0x0Fu) << (4 * k);
        if (csum != wire) {
            dsp_rx_pending = true;
            return;
        }

        uint8_t pkt_type = tx[8];
        uint32_t cmd_id = 0;
        std::memcpy(&cmd_id, tx + 9, 4);

        if (pkt_type == 0x11) {
            flush_dsp_chunks();
            uint8_t arg = static_cast<uint8_t>((tx[0x11] & 0x0Fu) | ((tx[0x12] & 0x0Fu) << 4));
            emit_dsp_cmd(cmd_id, std::vector<uint8_t>{arg});
            build_dsp_ack(cmd_id, 0x11, 1);
        } else if (pkt_type == 0x12) {
            uint32_t chunk_idx = 0;
            for (int k = 0; k < 4; ++k) chunk_idx |= static_cast<uint32_t>(tx[0x11 + k] & 0x0Fu) << (4 * k);
            const uint32_t n_bytes = (0x1FBu - 0x15u) / 2u;
            std::vector<uint8_t> cbytes(n_bytes);
            for (uint32_t i = 0; i < n_bytes; ++i)
                cbytes[i] = static_cast<uint8_t>((tx[0x15 + 2 * i] & 0x0Fu) | ((tx[0x15 + 2 * i + 1] & 0x0Fu) << 4));
            if (dsp_active_cmd != 0 && (dsp_active_cmd != cmd_id || chunk_idx == 0))
                flush_dsp_chunks();
            dsp_active_cmd = cmd_id;
            bool replaced = false;
            for (auto& kv : dsp_chunks) {
                if (kv.first == chunk_idx) { kv.second = std::move(cbytes); replaced = true; break; }
            }
            if (!replaced) dsp_chunks.emplace_back(chunk_idx, std::move(cbytes));
            uint32_t exp_sz = known_dsp_cmd_size(cmd_id);
            uint32_t total_len = 0;
            for (const auto& kv : dsp_chunks) total_len += static_cast<uint32_t>(kv.second.size());
            if (exp_sz > 0 && total_len >= exp_sz) {
                std::sort(dsp_chunks.begin(), dsp_chunks.end(),
                          [](const auto& a, const auto& b) { return a.first < b.first; });
                std::vector<uint8_t> buf;
                for (const auto& kv : dsp_chunks)
                    buf.insert(buf.end(), kv.second.begin(), kv.second.end());
                if (buf.size() > exp_sz) buf.resize(exp_sz);
                dsp_active_cmd = 0;
                dsp_chunks.clear();
                emit_dsp_cmd(cmd_id, std::move(buf));
            } else if (exp_sz == 0 && chunk_idx == 0) {
                flush_dsp_chunks();
            }
            build_dsp_ack(cmd_id, 0x12, 1);
        } else {
            emit_dsp_cmd(cmd_id, std::vector<uint8_t>(tx + 0x11, tx + 0x1FB));
            build_dsp_ack(cmd_id, pkt_type, 1);
        }
        dsp_rx_pending = true;
    }

    uint32_t compute_gpio_dr(int port_idx, uint32_t base) {
        auto it = regs.find(base + 0x04u);
        uint32_t gdir = (it != regs.end()) ? it->second : 0u;
        uint32_t val = (gpio_dr[port_idx] & gdir) | ((~gdir) & 0xFFFFFFFFu);
        /* Explicit overrides */
        uint32_t mask = gpio_in_mask[port_idx];
        val = (val & ~mask) | (gpio_in_val[port_idx] & mask);
        /* Dynamic DSP ready (GPIO1_IO16) */
        if (port_idx == 0 && !(mask & (1u << 16))) {
            int ready = (dsp_booted && !dsp_rx_pending) ? 1 : 0;
            if (ready) val |= (1u << 16); else val &= ~(1u << 16);
        }
        /* Dynamic ESP32 DRDY (GPIO1_IO18) on MP-380 */
        if (port_idx == 0 && cfg.is_mp380 && !(mask & (1u << 18))) {
            if (esp_data_ready) val |= (1u << 18); else val &= ~(1u << 18);
        }
        /* GT911 INT (GPIO3_IO03) active-low when touch dirty */
        if (port_idx == 2 && !(mask & (1u << 3))) {
            if (touch_dirty) val &= ~(1u << 3); else val |= (1u << 3);
        }
        return val;
    }

    void handle_gpio_write(int port_idx, uint32_t off, uint32_t value) {
        if (off == 0x00u) {
            uint32_t old = gpio_dr[port_idx];
            gpio_dr[port_idx] = value;
            uint32_t changed = old ^ value;
            if (port_idx == 2 && (changed & (1u << 27))) {
                if (((value >> 27) & 1u) == 0u) {
                    dsp_booted = false;
                    dsp_rx_pending = false;
                    dsp_active_cmd = 0;
                    dsp_chunks.clear();
                }
            }
            if (port_idx == 1 && cfg.is_mp380 && (changed & (1u << 20))) {
                esp_cs_low = (((value >> 20) & 1u) == 0u);
            }
        } else if (off == 0x84u) {
            handle_gpio_write(port_idx, 0x00u, gpio_dr[port_idx] | value);
        } else if (off == 0x88u) {
            handle_gpio_write(port_idx, 0x00u, gpio_dr[port_idx] & ~value);
        } else if (off == 0x8Cu) {
            handle_gpio_write(port_idx, 0x00u, gpio_dr[port_idx] ^ value);
        }
    }

    void tick_frame() {
        if (!lcdif_active) return;
        vsync_count.fetch_add(1, std::memory_order_relaxed);
        if (!swap_only_mode.load(std::memory_order_relaxed)) {
            auto now = std::chrono::steady_clock::now();
            double elapsed = std::chrono::duration<double>(now - last_cap_time).count();
            if (frame_count.load(std::memory_order_relaxed) == 0 || elapsed >= (1.0 / 30.0)) {
                capture_frame(last_fb_addr);
            }
        }
        uint32_t ctrl1 = regs[LCDIF_CTRL1] | 0x200u; /* CUR_FRAME_DONE_IRQ */
        regs[LCDIF_CTRL1] = ctrl1;
        if (ctrl1 & (1u << 13)) {
            enqueue_irq(LCDIF_IRQ);
        }
    }

    void call_thumb_void(uint32_t fn_addr, uint32_t r0, uint32_t r1, uint32_t r2, uint32_t r3, uint32_t max_cnt) {
        if (fn_addr == 0) return;
        static const int kRegs[10] = {
            UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
            UC_ARM_REG_R12, UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_CPSR,
            UC_ARM_REG_SP, UC_ARM_REG_FPSCR
        };
        uint32_t saved[10]{};
        void* ptrs[10];
        for (int i = 0; i < 10; ++i) ptrs[i] = &saved[i];
        int reg_cnt = (uc_reg_read_batch(uc, const_cast<int*>(kRegs), ptrs, 10) == UC_ERR_OK) ? 10 : 9;
        if (reg_cnt == 9) uc_reg_read_batch(uc, const_cast<int*>(kRegs), ptrs, 9);

        in_irq = true;
        uint32_t args[4] = {r0, r1, r2, r3};
        uint32_t trap_lr = IRQ_TRAP_ADDR | 1u;
        uc_reg_write(uc, UC_ARM_REG_R0, &args[0]);
        uc_reg_write(uc, UC_ARM_REG_R1, &args[1]);
        uc_reg_write(uc, UC_ARM_REG_R2, &args[2]);
        uc_reg_write(uc, UC_ARM_REG_R3, &args[3]);
        uc_reg_write(uc, UC_ARM_REG_LR, &trap_lr);

        uc_err err = uc_emu_start(uc, fn_addr | 1u, IRQ_TRAP_ADDR, 0, max_cnt);
        if (err != UC_ERR_OK) {
            record_fault("call_thumb_err=" + std::to_string(err));
        }
        in_irq = false;
        if (saved[7] & (1u << 5)) saved[6] |= 1u; /* Preserve Thumb bit */
        uc_reg_write_batch(uc, const_cast<int*>(kRegs), ptrs, reg_cnt);
    }

    void deliver_irq(int exc_num) {
        if (exc_num < 0 || exc_num >= 176) return;
        uint32_t handler = vector_table[exc_num];
        if ((handler & ~1u) == 0u) return;
        uint32_t r0 = 0, r1 = 0, r2 = 0, r3 = 0;
        call_thumb_void(handler, r0, r1, r2, r3, 50000u);
    }

    void drain_inputs() {
        std::deque<InputEvent> local;
        {
            std::lock_guard<std::mutex> lk(in_q_mtx);
            local.swap(in_q);
        }
        for (const auto& ev : local) {
            switch (ev.kind) {
                case InputEvent::TOUCH:
                    touch_x = std::max(0, std::min(static_cast<int>(LCD_WIDTH - 1), ev.a));
                    touch_y = std::max(0, std::min(static_cast<int>(LCD_HEIGHT - 1), ev.b));
                    if (ev.c != 0) {
                        touch_pressed = true;
                        touch_dirty = true;
                        touch_down_unread = true;
                        touch_release_pending = false;
                    } else {
                        if (touch_down_unread) {
                            /* Keep press alive until GT911 actually reads 0x814F once! */
                            touch_release_pending = true;
                        } else {
                            touch_pressed = false;
                            touch_dirty = true;
                        }
                    }
                    break;
                case InputEvent::GPIO:
                    if (ev.a >= 1 && ev.a <= 3 && ev.b >= 0 && ev.b < 32) {
                        int pi = ev.a - 1;
                        uint32_t bit = 1u << ev.b;
                        gpio_in_mask[pi] |= bit;
                        if (ev.c) gpio_in_val[pi] |= bit; else gpio_in_val[pi] &= ~bit;
                    }
                    break;
                case InputEvent::ADC:
                    if (ev.a == 1 || ev.a == 2)
                        adc_val[ev.a - 1] = std::max(0, std::min(4095, ev.b));
                    break;
                case InputEvent::SR_SW:
                    sr_switches = static_cast<uint16_t>(ev.a & 0xFFFF);
                    break;
                case InputEvent::UI_EVT:
                    if (cfg.ui_post_event != 0) {
                        call_thumb_void(
                            cfg.ui_post_event,
                            static_cast<uint32_t>(ev.a),
                            static_cast<uint32_t>(ev.b),
                            static_cast<uint32_t>(ev.c),
                            static_cast<uint32_t>(ev.d),
                            20000u
                        );
                    }
                    break;
            }
        }
    }
};

/* ============================================================================
 * uc_mmio_map Callbacks (ZERO hook overhead on RAM!)
 * ============================================================================ */
static uint64_t cb_mmio_read(uc_engine* /*uc*/, uint64_t offset, unsigned /*size*/, void* ud) {
    AmperoMcu* m = static_cast<AmperoMcu*>(ud);
    uint32_t addr = MMIO_BASE + static_cast<uint32_t>(offset);
    uint32_t a32 = addr & ~3u;

    if (is_pll_reg(a32)) {
        auto it = m->regs.find(a32);
        return ((it != m->regs.end()) ? it->second : 0u) | 0x80000000u;
    }
    if (a32 == CCM_CDHIPR) return 0u;
    if (a32 == DCDC_REG0) {
        auto it = m->regs.find(DCDC_REG0);
        return ((it != m->regs.end()) ? it->second : 0u) | 0x80000000u;
    }
    if (is_lpuart_stat(a32)) return 0x00C00000u;
    if (a32 == USB1_USBCMD) {
        uint32_t v = m->regs[a32] & ~0x02u;
        m->regs[a32] = v;
        return v;
    }
    if (a32 == GPT1_BASE || a32 == GPT2_BASE)
        return m->regs[a32] & ~0x8000u;
    if (a32 == GPT1_BASE + 0x24u) return (m->gpt_cnt[0] += 100u);
    if (a32 == GPT2_BASE + 0x24u) return (m->gpt_cnt[1] += 100u);

    if (addr >= TMR2_BASE && addr < TMR4_BASE + 0x80u && (addr & 0x1Eu) == 0x0Au) {
        int ti = static_cast<int>((addr - TMR2_BASE) / 0x4000u);
        if (ti >= 0 && ti < 3) return (m->tmr_cnt[ti] = static_cast<uint16_t>(m->tmr_cnt[ti] + 16u));
    }

    if (a32 == ADC1_BASE + 0x08u || a32 == ADC2_BASE + 0x08u) return 1u;
    if (a32 == ADC1_BASE + 0x10u) return static_cast<uint32_t>(m->adc_val[0]);
    if (a32 == ADC2_BASE + 0x10u) return static_cast<uint32_t>(m->adc_val[1]);
    if (a32 == ADC1_BASE + 0x44u || a32 == ADC2_BASE + 0x44u) return m->regs[a32] & ~0x80u;
    if (a32 == ADC1_BASE + 0x48u || a32 == ADC2_BASE + 0x48u) return 0u;

    uint32_t gbase = a32 & 0xFFFFF000u;
    if (gbase == GPIO1_BASE || gbase == GPIO2_BASE || gbase == GPIO3_BASE) {
        uint32_t off = a32 - gbase;
        if (off == 0x00u || off == 0x08u) {
            int pi = static_cast<int>((gbase - GPIO1_BASE) / 0x4000u);
            return m->compute_gpio_dr(pi, gbase);
        }
    }

    if (a32 == FLEXIO1_BASE || a32 == FLEXIO2_BASE) return m->regs[a32] & ~0x02u;
    if (a32 == FLEXIO1_BASE + 0x10u || a32 == FLEXIO2_BASE + 0x10u) return 0x0Fu;

    if (a32 >= FLEXSPI_BASE && a32 < FLEXSPI_BASE + 0x200u) {
        uint32_t off = a32 - FLEXSPI_BASE;
        if (off == 0x00u) return m->regs[a32] & ~0x01u;
        if (off == 0xE0u) return 0x03u;
        if (off == 0x14u) return 0x61u;
        if (off == 0xF0u) return 0xFFu;
        if (off == 0xF4u) return 0x00u;
    }

    if (a32 >= SAI1_BASE && a32 < SAI3_BASE + 0x4000u) {
        uint32_t off = a32 & 0xFFFu;
        if (off == 0x00u || off == 0x80u) return m->regs[a32] & ~0x03000000u;
    }
    if (a32 >= LPI2C1_BASE && a32 < LPI2C1_BASE + 0x10000u) {
        uint32_t off = a32 & 0xFFFu;
        if (off == 0x10u) return m->regs[a32] & ~0x02u;
        if (off == 0x14u) return 0x01u;
    }
    if (a32 >= LPSPI1_BASE && a32 < LPSPI4_BASE + 0x4000u) {
        uint32_t off = a32 & 0xFFFu;
        if (off == 0x10u) return m->regs[a32] & ~0x02u;
        if (off == 0x14u) return 0x01u;
    }

    auto it = m->regs.find(a32);
    return (it != m->regs.end()) ? it->second : 0u;
}

static void cb_mmio_write(uc_engine* /*uc*/, uint64_t offset, unsigned /*size*/, uint64_t value64, void* ud) {
    AmperoMcu* m = static_cast<AmperoMcu*>(ud);
    uint32_t addr = MMIO_BASE + static_cast<uint32_t>(offset);
    uint32_t a32 = addr & ~3u;
    uint32_t val = static_cast<uint32_t>(value64);

    if (a32 >= CCM_ANALOG_BASE && a32 < CCM_ANALOG_BASE + 0x200u) {
        uint32_t off = a32 - CCM_ANALOG_BASE;
        uint32_t breg = CCM_ANALOG_BASE + (off & ~0xFu);
        if (is_pll_reg(breg)) {
            uint32_t cur = m->regs.count(breg) ? m->regs[breg] : 0x80000000u;
            uint32_t op = off & 0xFu;
            if (op == 0x00u) cur = val;
            else if (op == 0x04u) cur |= val;
            else if (op == 0x08u) cur &= ~val;
            else if (op == 0x0Cu) cur ^= val;
            m->regs[breg] = cur | 0x80000000u;
            return;
        }
    }
    if (a32 == USB1_USBCMD) { m->regs[a32] = val & ~0x02u; return; }
    if (a32 == DCDC_REG0)   { m->regs[a32] = val | 0x80000000u; return; }
    if (a32 == GPT1_BASE || a32 == GPT2_BASE) { m->regs[a32] = val & ~0x8000u; return; }
    if (is_lpuart_global(a32)) { m->regs[a32] = val & ~0x02u; return; }
    if (a32 == FLEXIO1_BASE || a32 == FLEXIO2_BASE) { m->regs[a32] = val & ~0x02u; return; }
    if (a32 == FLEXSPI_BASE) { m->regs[a32] = val & ~0x01u; return; }
    if (a32 == ADC1_BASE + 0x44u || a32 == ADC2_BASE + 0x44u) { m->regs[a32] = val & ~0x80u; return; }
    if (a32 >= SAI1_BASE && a32 < SAI3_BASE + 0x4000u) {
        uint32_t off = a32 & 0xFFFu;
        if (off == 0x00u || off == 0x80u) { m->regs[a32] = val & ~0x03000000u; return; }
    }
    if (a32 >= LPI2C1_BASE && a32 < LPI2C1_BASE + 0x10000u && (a32 & 0xFFFu) == 0x10u) {
        m->regs[a32] = val & ~0x02u; return;
    }
    if (a32 >= LPSPI1_BASE && a32 < LPSPI4_BASE + 0x4000u && (a32 & 0xFFFu) == 0x10u) {
        m->regs[a32] = val & ~0x02u; return;
    }

    uint32_t gbase = a32 & 0xFFFFF000u;
    if (gbase == GPIO1_BASE || gbase == GPIO2_BASE || gbase == GPIO3_BASE) {
        uint32_t off = a32 - gbase;
        if (off == 0x00u || off == 0x84u || off == 0x88u || off == 0x8Cu) {
            int pi = static_cast<int>((gbase - GPIO1_BASE) / 0x4000u);
            m->handle_gpio_write(pi, off, val);
            return;
        }
    }

    if (a32 == LCDIF_CTRL || a32 == LCDIF_CTRL_SET || a32 == LCDIF_CTRL_CLR || a32 == LCDIF_CTRL_TOG) {
        uint32_t cur = m->regs[LCDIF_CTRL];
        uint32_t nv = cur;
        if (a32 == LCDIF_CTRL) nv = val;
        else if (a32 == LCDIF_CTRL_SET) nv = cur | val;
        else if (a32 == LCDIF_CTRL_CLR) nv = cur & ~val;
        else nv = cur ^ val;
        if ((nv & 0x80000000u) && !(cur & 0x80000000u)) nv |= 0x40000000u;
        m->regs[LCDIF_CTRL] = nv;
        return;
    }
    if (a32 == LCDIF_CTRL1)     { m->regs[LCDIF_CTRL1] = val; return; }
    if (a32 == LCDIF_CTRL1_SET) { m->regs[LCDIF_CTRL1] |= val; return; }
    if (a32 == LCDIF_CTRL1_CLR) { m->regs[LCDIF_CTRL1] &= ~val; return; }
    if (a32 == LCDIF_CTRL1_TOG) { m->regs[LCDIF_CTRL1] ^= val; return; }

    if (a32 == LCDIF_NEXT_BUF) {
        m->regs[LCDIF_NEXT_BUF] = val;
        m->regs[LCDIF_CUR_BUF] = val;
        m->lcdif_active = true;
        m->last_fb_addr = val;
        if (val >= SDRAM_BASE && val <= SDRAM_BASE + SDRAM_SIZE - LCD_FB_BYTES) {
            bool seen = false;
            for (int i = 0; i < m->seen_fb_count; ++i)
                if (m->seen_fb_addrs[i] == val) { seen = true; break; }
            if (!seen && m->seen_fb_count < 4)
                m->seen_fb_addrs[m->seen_fb_count++] = val;
            if (m->in_app_loop.load(std::memory_order_relaxed) && m->seen_fb_count >= 2)
                m->swap_only_mode.store(1, std::memory_order_relaxed);
            m->capture_frame(val);
        }
        return;
    }

    m->regs[a32] = val;
}

static uint64_t cb_ppb_read(uc_engine* /*uc*/, uint64_t offset, unsigned /*size*/, void* ud) {
    AmperoMcu* m = static_cast<AmperoMcu*>(ud);
    uint32_t a32 = PPB_BASE + (static_cast<uint32_t>(offset) & ~3u);
    if (a32 == 0xE000ED88u) return 0x00F00000u; /* CPACR */
    if (a32 >= 0xE000E100u && a32 <= 0xE000E11Cu) return m->nvic_iser[(a32 - 0xE000E100u) >> 2];
    if (a32 >= 0xE000E180u && a32 <= 0xE000E19Cu) return m->nvic_iser[(a32 - 0xE000E180u) >> 2];
    auto it = m->regs.find(a32);
    return (it != m->regs.end()) ? it->second : 0u;
}

static void cb_ppb_write(uc_engine* uc, uint64_t offset, unsigned /*size*/, uint64_t value64, void* ud) {
    AmperoMcu* m = static_cast<AmperoMcu*>(ud);
    uint32_t a32 = PPB_BASE + (static_cast<uint32_t>(offset) & ~3u);
    uint32_t val = static_cast<uint32_t>(value64);
    if (a32 == 0xE000ED88u) {
        uint32_t cp = 0x00F00000u, fp = 0x40000000u;
        uc_reg_write(uc, UC_ARM_REG_C1_C0_2, &cp);
        uc_reg_write(uc, UC_ARM_REG_FPEXC, &fp);
        m->regs[a32] = 0x00F00000u;
        return;
    }
    if (a32 >= 0xE000E100u && a32 <= 0xE000E11Cu) {
        m->nvic_iser[(a32 - 0xE000E100u) >> 2] |= val;
        return;
    }
    if (a32 >= 0xE000E180u && a32 <= 0xE000E19Cu) {
        m->nvic_iser[(a32 - 0xE000E180u) >> 2] &= ~val;
        return;
    }
    m->regs[a32] = val;
}

/* ============================================================================
 * Native C++ Code Hooks (Zero Python!)
 * ============================================================================ */
static void cb_app_process(uc_engine*, uint64_t, uint32_t, void* ud) {
    static_cast<AmperoMcu*>(ud)->in_app_loop.store(1, std::memory_order_relaxed);
}

static void cb_flexspi_read(uc_engine* uc, uint64_t, uint32_t, void* ud) {
    AmperoMcu* m = static_cast<AmperoMcu*>(ud);
    uint32_t faddr = 0, len = 0, dst = 0;
    uc_reg_read(uc, UC_ARM_REG_R0, &faddr);
    uc_reg_read(uc, UC_ARM_REG_R1, &len);
    uc_reg_read(uc, UC_ARM_REG_R2, &dst);
    uint32_t off = faddr & (FLASH_SIZE - 1u);
    uint8_t* dp = m->translate_ptr(dst, len);
    if (dp && off + len <= FLASH_SIZE) {
        std::memcpy(dp, m->flash + off, len);
    } else if (len > 0) {
        for (uint32_t i = 0; i < len; ++i) {
            uint8_t b = m->flash[(off + i) & (FLASH_SIZE - 1u)];
            uc_mem_write(uc, dst + i, &b, 1);
        }
    }
    m->force_return(0);
}

static void cb_flexspi_erase(uc_engine* uc, uint64_t, uint32_t, void* ud) {
    AmperoMcu* m = static_cast<AmperoMcu*>(ud);
    uint32_t faddr = 0;
    uc_reg_read(uc, UC_ARM_REG_R0, &faddr);
    uint32_t base = faddr & ~0xFFFu & (FLASH_SIZE - 1u);
    std::memset(m->flash + base, 0xFF, 0x1000u);
    m->force_return(0);
}

static void cb_flexspi_page_write(uc_engine* uc, uint64_t, uint32_t, void* ud) {
    AmperoMcu* m = static_cast<AmperoMcu*>(ud);
    uint32_t faddr = 0, src = 0;
    uc_reg_read(uc, UC_ARM_REG_R1, &faddr);
    uc_reg_read(uc, UC_ARM_REG_R2, &src);
    uint8_t buf[256];
    uint8_t* sp = m->translate_read_ptr(src, 256);
    if (sp) std::memcpy(buf, sp, 256);
    else uc_mem_read(uc, src, buf, 256);
    uint32_t off = faddr & (FLASH_SIZE - 1u);
    for (uint32_t i = 0; i < 256u; ++i)
        m->flash[(off + i) & (FLASH_SIZE - 1u)] &= buf[i];
    m->force_return(0);
}

static void cb_flexspi_read_id(uc_engine* uc, uint64_t, uint32_t, void* ud) {
    AmperoMcu* m = static_cast<AmperoMcu*>(ud);
    uint32_t dst = 0;
    uc_reg_read(uc, UC_ARM_REG_R0, &dst);
    uint8_t zeros[8]{};
    uint8_t* dp = m->translate_ptr(dst, 8);
    if (dp) std::memcpy(dp, zeros, 8);
    else if (dst) uc_mem_write(uc, dst, zeros, 8);
    m->force_return(0);
}

static void cb_dsp_tx(uc_engine* uc, uint64_t, uint32_t, void* ud) {
    AmperoMcu* m = static_cast<AmperoMcu*>(ud);
    uint32_t ptr = 0, len = 0;
    uc_reg_read(uc, UC_ARM_REG_R0, &ptr);
    uc_reg_read(uc, UC_ARM_REG_R1, &len);
    len = std::min(len, 0x4000u);
    if (len > 0) {
        uint8_t* sp = m->translate_read_ptr(ptr, len);
        if (sp) {
            m->handle_dsp_tx(sp, len);
        } else {
            std::vector<uint8_t> tmp(len);
            uc_mem_read(uc, ptr, tmp.data(), len);
            m->handle_dsp_tx(tmp.data(), len);
        }
    }
    m->force_return(1);
}

static void cb_dsp_rx(uc_engine* uc, uint64_t, uint32_t, void* ud) {
    AmperoMcu* m = static_cast<AmperoMcu*>(ud);
    uint32_t ptr = 0, len = 0;
    uc_reg_read(uc, UC_ARM_REG_R0, &ptr);
    uc_reg_read(uc, UC_ARM_REG_R1, &len);
    len = std::min(len, 0x4000u);
    m->dsp_rx_pending = false;
    if (len > 0) {
        uint32_t cp = std::min(len, DSP_FRAME_SIZE);
        uint8_t* dp = m->translate_ptr(ptr, len);
        if (dp) {
            std::memcpy(dp, m->dsp_last_rx, cp);
            if (len > cp) std::memset(dp + cp, 0, len - cp);
        } else {
            std::vector<uint8_t> tmp(len, 0);
            std::memcpy(tmp.data(), m->dsp_last_rx, cp);
            uc_mem_write(uc, ptr, tmp.data(), len);
        }
    }
    m->force_return(1);
}

static void cb_lpi2c_xfer(uc_engine* uc, uint64_t, uint32_t, void* ud) {
    AmperoMcu* m = static_cast<AmperoMcu*>(ud);
    uint32_t base = 0, xfer_ptr = 0;
    uc_reg_read(uc, UC_ARM_REG_R0, &base);
    uc_reg_read(uc, UC_ARM_REG_R1, &xfer_ptr);
    uint8_t raw[24]{};
    uint8_t* xp = m->translate_read_ptr(xfer_ptr, 24);
    if (xp) std::memcpy(raw, xp, 24);
    else if (uc_mem_read(uc, xfer_ptr, raw, 24) != UC_ERR_OK) { m->force_return(1); return; }

    uint16_t slave = 0;
    uint8_t dir = 0;
    uint32_t subaddr = 0, data_ptr = 0, data_sz = 0;
    std::memcpy(&slave, raw + 4, 2);
    dir = raw[6];
    std::memcpy(&subaddr, raw + 8, 4);
    std::memcpy(&data_ptr, raw + 16, 4);
    std::memcpy(&data_sz, raw + 20, 4);

    if (base == LPI2C1_BASE && slave == 0x14u && data_sz <= 256u) {
        if (dir == 1) {
            uint8_t out[256]{};
            if (subaddr == 0x814Eu) {
                out[0] = m->touch_pressed ? 0x81 : (m->touch_dirty ? 0x80 : 0x00);
            } else if (subaddr == 0x814Fu) {
                if (m->touch_pressed) {
                    uint16_t tx = static_cast<uint16_t>(m->touch_x);
                    uint16_t ty = static_cast<uint16_t>(m->touch_y);
                    uint16_t sz = 20;
                    out[0] = 0;
                    std::memcpy(out + 1, &tx, 2);
                    std::memcpy(out + 3, &ty, 2);
                    std::memcpy(out + 5, &sz, 2);
                    m->touch_down_unread = false;
                }
            } else if (subaddr == 0x8140u) {
                out[0] = '9'; out[1] = '1'; out[2] = '1'; out[3] = 0;
            }
            if (data_ptr && data_sz) {
                uint8_t* dp = m->translate_ptr(data_ptr, data_sz);
                if (dp) std::memcpy(dp, out, data_sz);
                else uc_mem_write(uc, data_ptr, out, data_sz);
            }
        } else {
            uint8_t b0 = 0;
            if (data_ptr && data_sz) {
                uint8_t* sp = m->translate_read_ptr(data_ptr, 1);
                if (sp) b0 = *sp; else uc_mem_read(uc, data_ptr, &b0, 1);
            }
            if (subaddr == 0x814Eu && data_sz && b0 == 0) {
                if (m->touch_release_pending && !m->touch_down_unread) {
                    m->touch_release_pending = false;
                    m->touch_pressed = false;
                    m->touch_dirty = true;
                } else {
                    m->touch_dirty = false;
                }
            }
        }
        m->force_return(0);
    } else {
        m->force_return(1);
    }
}

static void cb_esp_lpspi_busy(uc_engine* uc, uint64_t, uint32_t, void* ud) {
    uint32_t dev = 0;
    uc_reg_read(uc, UC_ARM_REG_R0, &dev);
    if (dev == 3) static_cast<AmperoMcu*>(ud)->force_return(0);
}

static void cb_esp_lpspi_xfer(uc_engine* uc, uint64_t, uint32_t, void* ud) {
    AmperoMcu* m = static_cast<AmperoMcu*>(ud);
    uint32_t dev = 0, rx_buf = 0, len = 0;
    uc_reg_read(uc, UC_ARM_REG_R0, &dev);
    if (dev != 3 || !m->cfg.is_mp380) return;
    uc_reg_read(uc, UC_ARM_REG_R1, &rx_buf);
    uc_reg_read(uc, UC_ARM_REG_R3, &len);
    len = std::min(len, 0x400u);
    if (rx_buf && len) {
        uint8_t* dp = m->translate_ptr(rx_buf, len);
        if (dp) std::memset(dp, 0, len);
        else {
            std::vector<uint8_t> zeros(len, 0);
            uc_mem_write(uc, rx_buf, zeros.data(), len);
        }
    }
    m->handle_gpio_write(1, 0x84u, 1u << 20);
    uint8_t* st = m->translate_ptr(MP380_ESP_STATE_ADDR, 0x18u);
    if (st) {
        st[0] = 0;
        st[1] = 2;
        uint64_t tick_ms = m->instructions.load(std::memory_order_relaxed) / std::max(1u, m->systick_interval.load(std::memory_order_relaxed));
        std::memcpy(st + 0x10, &tick_ms, 8);
    }
    m->force_return(1);
}

static void cb_sr_refresh(uc_engine*, uint64_t, uint32_t, void* ud) {
    AmperoMcu* m = static_cast<AmperoMcu*>(ud);
    if (m->cfg.sr_sw_buf) {
        uint8_t* sw = m->translate_ptr(m->cfg.sr_sw_buf, 2);
        if (sw) std::memcpy(sw, &m->sr_switches, 2);
    }
    if (m->cfg.sr_led_buf) {
        uint8_t* ld = m->translate_ptr(m->cfg.sr_led_buf, 3);
        if (ld) std::memcpy(m->led_bytes, ld, 3);
    }
    m->force_return(0);
}

/* Native ARMCC bulk memory accelerators (50x-200x faster than emulating byte loops!) */
static void cb_memcpy(uc_engine* uc, uint64_t, uint32_t, void* ud) {
    AmperoMcu* m = static_cast<AmperoMcu*>(ud);
    uint32_t dst = 0, src = 0, n = 0;
    uc_reg_read(uc, UC_ARM_REG_R0, &dst);
    uc_reg_read(uc, UC_ARM_REG_R1, &src);
    uc_reg_read(uc, UC_ARM_REG_R2, &n);
    if (n == 0) { m->force_return(dst); return; }
    uint8_t* dp = m->translate_ptr(dst, n);
    uint8_t* sp = m->translate_read_ptr(src, n);
    if (dp && sp) {
        std::memmove(dp, sp, n);
        m->force_return(dst);
    }
}

static void cb_c_memset(uc_engine* uc, uint64_t, uint32_t, void* ud) {
    AmperoMcu* m = static_cast<AmperoMcu*>(ud);
    uint32_t dst = 0, val = 0, n = 0;
    uc_reg_read(uc, UC_ARM_REG_R0, &dst);
    uc_reg_read(uc, UC_ARM_REG_R1, &val);
    uc_reg_read(uc, UC_ARM_REG_R2, &n);
    if (n == 0) { m->force_return(dst); return; }
    uint8_t* dp = m->translate_ptr(dst, n);
    if (dp) {
        std::memset(dp, static_cast<int>(val & 0xFFu), n);
        m->force_return(dst);
    }
}

static void cb_aeabi_memset(uc_engine* uc, uint64_t, uint32_t, void* ud) {
    AmperoMcu* m = static_cast<AmperoMcu*>(ud);
    uint32_t dst = 0, n = 0, val = 0;
    uc_reg_read(uc, UC_ARM_REG_R0, &dst);
    uc_reg_read(uc, UC_ARM_REG_R1, &n);
    uc_reg_read(uc, UC_ARM_REG_R2, &val);
    if (n == 0) { m->force_return(dst); return; }
    uint8_t* dp = m->translate_ptr(dst, n);
    if (dp) {
        std::memset(dp, static_cast<int>(val & 0xFFu), n);
        m->force_return(dst);
    }
}

static void cb_aeabi_memclr(uc_engine* uc, uint64_t, uint32_t, void* ud) {
    AmperoMcu* m = static_cast<AmperoMcu*>(ud);
    uint32_t dst = 0, n = 0;
    uc_reg_read(uc, UC_ARM_REG_R0, &dst);
    uc_reg_read(uc, UC_ARM_REG_R1, &n);
    if (n == 0) { m->force_return(dst); return; }
    uint8_t* dp = m->translate_ptr(dst, n);
    if (dp) {
        std::memset(dp, 0, n);
        m->force_return(dst);
    }
}

static void cb_usb_midi_rx(uc_engine* uc, uint64_t, uint32_t, void* ud) {
    AmperoMcu* m = static_cast<AmperoMcu*>(ud);
    uint32_t dst = 0, max_len = 0;
    uc_reg_read(uc, UC_ARM_REG_R0, &dst);
    uc_reg_read(uc, UC_ARM_REG_R1, &max_len);
    uint32_t cap = (max_len > 0 && max_len <= 1024u) ? max_len : 512u;
    uint8_t tmp[1024];
    uint32_t n = 0;
    {
        std::lock_guard<std::mutex> lk(m->usb_mtx);
        while (n < cap && !m->usb_rx_bytes.empty()) {
            tmp[n++] = m->usb_rx_bytes.front();
            m->usb_rx_bytes.pop_front();
        }
    }
    if (n > 0 && dst != 0) {
        uint8_t* dp = m->translate_ptr(dst, n);
        if (dp) std::memcpy(dp, tmp, n);
        else uc_mem_write(uc, dst, tmp, n);
    }
    m->force_return(n);
}

static void cb_usb_midi_tx(uc_engine* uc, uint64_t, uint32_t, void* ud) {
    AmperoMcu* m = static_cast<AmperoMcu*>(ud);
    uint32_t src = 0, len = 0;
    uc_reg_read(uc, UC_ARM_REG_R0, &src);
    uc_reg_read(uc, UC_ARM_REG_R1, &len);
    if (src != 0 && len > 0 && len <= 16384u) {
        std::vector<uint8_t> msg(len);
        uint8_t* sp = m->translate_read_ptr(src, len);
        if (sp) std::memcpy(msg.data(), sp, len);
        else uc_mem_read(uc, src, msg.data(), len);
        std::lock_guard<std::mutex> lk(m->usb_mtx);
        if (m->usb_tx_msgs.size() < 256)
            m->usb_tx_msgs.push_back(std::move(msg));
    }
    m->force_return(len);
}

static bool cb_unmapped(uc_engine* uc, uc_mem_type, uint64_t addr, int size, int64_t, void* ud) {
    AmperoMcu* m = static_cast<AmperoMcu*>(ud);
    uint32_t pc = 0;
    uc_reg_read(uc, UC_ARM_REG_PC, &pc);
    char buf[128];
    std::snprintf(buf, sizeof(buf), "unmapped addr=0x%08llX size=%d pc=0x%08X",
                  static_cast<unsigned long long>(addr), size, pc);
    m->record_fault(buf);
    return false;
}

static void add_code_hook(uc_engine* uc, uint32_t addr, uc_cb_hookcode_t fn, void* ud) {
    if (addr == 0) return;
    uc_hook hh = 0;
    uc_hook_add(uc, &hh, UC_HOOK_CODE, reinterpret_cast<void*>(fn), ud, addr, addr);
}

/* ============================================================================
 * C API Implementation
 * ============================================================================ */
static uint8_t* alloc_zero(size_t n) {
    uint8_t* p = static_cast<uint8_t*>(
#ifdef _WIN32
        _aligned_malloc(n, 4096)
#else
        std::aligned_alloc(4096, n)
#endif
    );
    if (p) std::memset(p, 0, n);
    return p;
}

static void free_aligned(uint8_t* p) {
    if (!p) return;
#ifdef _WIN32
    _aligned_free(p);
#else
    std::free(p);
#endif
}

extern "C" {

MCU_API AmperoMcu* mcu_create(const AmperoMcuConfig* cfg) {
    if (!cfg) return nullptr;
    init_rgb565_lut();

    AmperoMcu* m = new AmperoMcu();
    m->cfg = *cfg;
    m->systick_interval.store(cfg->systick_interval ? cfg->systick_interval : 20000u);
    if (m->cfg.step_size == 0) m->cfg.step_size = 50000u;

    m->itcm  = alloc_zero(ITCM_SIZE);
    m->dtcm  = alloc_zero(DTCM_SIZE);
    m->ocram = alloc_zero(OCRAM_SIZE);
    m->sdram = alloc_zero(SDRAM_SIZE);
    m->flash = alloc_zero(FLASH_SIZE);
    std::memset(m->flash, 0xFF, FLASH_SIZE);
    m->rgb_slots[0] = alloc_zero(LCD_RGB_BYTES);
    m->rgb_slots[1] = alloc_zero(LCD_RGB_BYTES);

    if (uc_open(UC_ARCH_ARM, UC_MODE_THUMB, &m->uc) != UC_ERR_OK) {
        mcu_destroy(m);
        return nullptr;
    }
    uc_ctl_set_cpu_model(m->uc, UC_CPU_ARM_CORTEX_M7);

    uc_mem_map_ptr(m->uc, ITCM_BASE, ITCM_SIZE, UC_PROT_ALL, m->itcm);
    uc_mem_map_ptr(m->uc, DTCM_BASE, DTCM_SIZE, UC_PROT_ALL, m->dtcm);
    uc_mem_map_ptr(m->uc, OCRAM_BASE, OCRAM_SIZE, UC_PROT_ALL, m->ocram);
    uc_mem_map_ptr(m->uc, SDRAM_BASE, SDRAM_SIZE, UC_PROT_ALL, m->sdram);
    uc_mem_map_ptr(m->uc, FLASH_AHB_BASE, FLASH_SIZE, UC_PROT_ALL, m->flash);

    uc_mmio_map(m->uc, MMIO_BASE, MMIO_SIZE, cb_mmio_read, m, cb_mmio_write, m);
    uc_mmio_map(m->uc, PPB_BASE, PPB_SIZE, cb_ppb_read, m, cb_ppb_write, m);

    /* Enable VFPv5/FPU */
    uint32_t cp = 0x00F00000u, fp = 0x40000000u;
    uc_reg_write(m->uc, UC_ARM_REG_C1_C0_2, &cp);
    uc_reg_write(m->uc, UC_ARM_REG_FPEXC, &fp);

    /* Default peripheral regs */
    m->regs[0x400D8000u] = 0x80000000u;
    m->regs[0x400D8010u] = 0x80000000u;
    m->regs[0x400D8030u] = 0x80000000u;
    m->regs[0x400D80A0u] = 0x80000000u;
    m->regs[DCDC_REG0]   = 0x80000000u;
    m->regs[LCDIF_CTRL]  = 0xC0000000u;
    m->regs[FLEXSPI_BASE + 0xE0u] = 0x02u;
    m->build_dsp_ack(0x30050001u, 0x11, 1);

    /* Unmapped guard */
    uc_hook hh_unmap = 0;
    uc_hook_add(m->uc, &hh_unmap, UC_HOOK_MEM_READ_UNMAPPED | UC_HOOK_MEM_WRITE_UNMAPPED,
                reinterpret_cast<void*>(cb_unmapped), m, 1, 0);

    /* Firmware function hooks */
    add_code_hook(m->uc, m->cfg.app_process, cb_app_process, m);
    add_code_hook(m->uc, m->cfg.flexspi_read, cb_flexspi_read, m);
    add_code_hook(m->uc, m->cfg.flexspi_erase, cb_flexspi_erase, m);
    add_code_hook(m->uc, m->cfg.flexspi_page_write, cb_flexspi_page_write, m);
    add_code_hook(m->uc, m->cfg.flexspi_read_id, cb_flexspi_read_id, m);
    add_code_hook(m->uc, m->cfg.dsp_tx, cb_dsp_tx, m);
    add_code_hook(m->uc, m->cfg.dsp_rx, cb_dsp_rx, m);
    add_code_hook(m->uc, m->cfg.lpi2c_xfer, cb_lpi2c_xfer, m);
    if (m->cfg.is_mp380) {
        add_code_hook(m->uc, m->cfg.esp_lpspi_xfer, cb_esp_lpspi_xfer, m);
        add_code_hook(m->uc, m->cfg.esp_lpspi_busy, cb_esp_lpspi_busy, m);
    }
    add_code_hook(m->uc, m->cfg.sr_refresh, cb_sr_refresh, m);
    add_code_hook(m->uc, m->cfg.usb_midi_rx_fn, cb_usb_midi_rx, m);
    add_code_hook(m->uc, m->cfg.usb_midi_tx_fn, cb_usb_midi_tx, m);

    /* Native C++ bulk memory accelerators */
    add_code_hook(m->uc, m->cfg.aeabi_memcpy, cb_memcpy, m);
    add_code_hook(m->uc, m->cfg.aeabi_memcpy4, cb_memcpy, m);
    add_code_hook(m->uc, m->cfg.aeabi_memmove, cb_memcpy, m);
    add_code_hook(m->uc, m->cfg.c_memset, cb_c_memset, m);
    add_code_hook(m->uc, m->cfg.aeabi_memset, cb_aeabi_memset, m);
    add_code_hook(m->uc, m->cfg.aeabi_memclr, cb_aeabi_memclr, m);
    add_code_hook(m->uc, m->cfg.aeabi_memclr4, cb_aeabi_memclr, m);

    return m;
}

MCU_API void mcu_destroy(AmperoMcu* h) {
    if (!h) return;
    mcu_stop_thread(h);
    if (h->uc) uc_close(h->uc);
    free_aligned(h->itcm);
    free_aligned(h->dtcm);
    free_aligned(h->ocram);
    free_aligned(h->sdram);
    free_aligned(h->flash);
    free_aligned(h->rgb_slots[0]);
    free_aligned(h->rgb_slots[1]);
    delete h;
}

MCU_API int32_t mcu_load_boot_images(
    AmperoMcu* h,
    const uint8_t* part1, uint32_t part1_len,
    const uint8_t* part2, uint32_t part2_len,
    const uint8_t* flash, uint32_t flash_len
) {
    if (!h) return -1;
    if (part1 && part1_len > 0) {
        uint32_t n = std::min(part1_len, ITCM_SIZE);
        std::memcpy(h->itcm, part1, n);
        uint32_t vn = std::min(n / 4u, 176u);
        std::memcpy(h->vector_table, part1, vn * 4u);
        uint32_t init_sp = h->vector_table[0];
        uint32_t reset_pc = h->vector_table[1] | 1u;
        uint32_t init_lr = 0xFFFFFFFFu;
        uc_reg_write(h->uc, UC_ARM_REG_SP, &init_sp);
        uc_reg_write(h->uc, UC_ARM_REG_PC, &reset_pc);
        uc_reg_write(h->uc, UC_ARM_REG_LR, &init_lr);
    }
    if (part2 && part2_len > 0)
        std::memcpy(h->sdram, part2, std::min(part2_len, SDRAM_SIZE));
    if (flash && flash_len > 0)
        std::memcpy(h->flash, flash, std::min(flash_len, FLASH_SIZE));
    return 0;
}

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
) {
    if (!h) return -1;
    if (itcm && itcm_len)   std::memcpy(h->itcm,  itcm,  std::min(itcm_len, ITCM_SIZE));
    if (dtcm && dtcm_len)   std::memcpy(h->dtcm,  dtcm,  std::min(dtcm_len, DTCM_SIZE));
    if (ocram && ocram_len) std::memcpy(h->ocram, ocram, std::min(ocram_len, OCRAM_SIZE));
    if (sdram && sdram_len) std::memcpy(h->sdram, sdram, std::min(sdram_len, SDRAM_SIZE));

    /* Refresh vector table from ITCM */
    std::memcpy(h->vector_table, h->itcm, sizeof(h->vector_table));

    /* Restore VFP first */
    uc_reg_write(h->uc, UC_ARM_REG_C1_C0_2, &cpacr);
    uc_reg_write(h->uc, UC_ARM_REG_FPEXC, &fpexc);
    uc_reg_write(h->uc, UC_ARM_REG_FPSCR, &fpscr);
    for (uint32_t i = 0; i < std::min(num_d_regs, 16u); ++i)
        uc_reg_write(h->uc, UC_ARM_REG_D0 + static_cast<int>(i), &vfp_d_vals[i]);

    for (uint32_t i = 0; i < num_regs; ++i) {
        uint32_t v = reg_vals[i];
        if (reg_ids[i] == UC_ARM_REG_PC) v |= 1u;
        uc_reg_write(h->uc, reg_ids[i], &v);
    }

    for (uint32_t i = 0; i < std::min(num_nvic, 8u); ++i)
        h->nvic_iser[i] = nvic_iser[i];
    h->irq_queue.clear();
    h->instructions.store(instructions, std::memory_order_relaxed);
    h->in_app_loop.store(in_app_loop ? 1 : 0, std::memory_order_relaxed);
    h->systick_accum = systick_accum;
    h->tick_count = tick_count;
    h->last_fb_addr = last_fb_addr;
    h->lcdif_active = (lcdif_active != 0);
    h->dsp_booted = (dsp_booted != 0);
    h->dsp_rx_pending = false;
    h->dsp_active_cmd = 0;
    h->dsp_chunks.clear();
    h->touch_pressed = false;
    h->touch_dirty = false;
    h->touch_down_unread = false;
    h->touch_release_pending = false;
    h->fault_count.store(0, std::memory_order_relaxed);
    {
        std::lock_guard<std::mutex> lk(h->in_q_mtx);
        h->in_q.clear();
    }
    {
        std::lock_guard<std::mutex> lk(h->fault_mtx);
        h->last_fault.clear();
    }
    h->dsp_cmd_count.store(initial_dsp_cmds, std::memory_order_relaxed);
    if (h->usb_connected.load(std::memory_order_relaxed) &&
        h->cfg.usb_connected_addr >= DTCM_BASE &&
        h->cfg.usb_connected_addr < DTCM_BASE + DTCM_SIZE) {
        h->dtcm[h->cfg.usb_connected_addr - DTCM_BASE] = 1u;
    }

    h->capture_frame(last_fb_addr);
    h->swap_only_mode.store(1, std::memory_order_relaxed);
    return 0;
}

MCU_API int32_t mcu_set_periph_regs(
    AmperoMcu* h,
    const uint32_t* addrs, const uint32_t* vals, uint32_t count,
    const uint32_t gpio_dr[3]
) {
    if (!h) return -1;
    h->regs.clear();
    for (uint32_t i = 0; i < count; ++i) h->regs[addrs[i]] = vals[i];
    if (gpio_dr) {
        h->gpio_dr[0] = gpio_dr[0];
        h->gpio_dr[1] = gpio_dr[1];
        h->gpio_dr[2] = gpio_dr[2];
    }
    return 0;
}

MCU_API uint32_t mcu_step(AmperoMcu* h, uint32_t max_instructions) {
    if (!h || !h->uc) return 0;
    h->drain_inputs();

    uint32_t remaining = std::max(1u, max_instructions);
    uint32_t executed = 0;
    uint32_t interval = std::max(1000u, h->systick_interval.load(std::memory_order_relaxed));

    while (remaining > 0) {
        while (!h->irq_queue.empty()) {
            uint32_t primask = 0;
            uc_reg_read(h->uc, UC_ARM_REG_PRIMASK, &primask);
            if (primask & 1u) break;
            int exc = h->irq_queue.front();
            h->irq_queue.pop_front();
            h->deliver_irq(exc);
        }

        uint32_t until_tick = (h->systick_accum < interval) ? (interval - h->systick_accum) : 1u;
        uint32_t chunk = std::min(remaining, until_tick);
        uint32_t pc = 0;
        uc_reg_read(h->uc, UC_ARM_REG_PC, &pc);
        h->need_irq_stop = false;

        uc_err err = uc_emu_start(h->uc, pc | 1u, 0x0007FFFFu, 0, chunk);
        if (err != UC_ERR_OK) {
            uint32_t epc = 0;
            uc_reg_read(h->uc, UC_ARM_REG_PC, &epc);
            char buf[128];
            std::snprintf(buf, sizeof(buf), "step_err=%d pc=0x%08X", static_cast<int>(err), epc);
            h->record_fault(buf);
            break;
        }

        uint32_t ran = h->need_irq_stop ? std::max(1u, chunk / 2u) : chunk;
        executed += ran;
        remaining -= ran;
        h->instructions.fetch_add(ran, std::memory_order_relaxed);
        h->systick_accum += ran;

        if (h->systick_accum >= interval) {
            h->systick_accum = 0;
            h->tick_count++;
            h->enqueue_exc(SYSTICK_EXC);
            h->tick_frame();
            if (h->is_irq_enabled(134)) h->enqueue_exc(134 + 16);
            if ((h->tick_count & 3u) == 0u) {
                static const int kTimers[3] = {136, 100, 101};
                for (int ti : kTimers)
                    if (h->is_irq_enabled(ti)) h->enqueue_exc(ti + 16);
            }
        }
    }

    uint32_t final_pc = 0;
    uc_reg_read(h->uc, UC_ARM_REG_PC, &final_pc);
    h->current_pc.store(final_pc, std::memory_order_relaxed);
    return executed;
}

MCU_API int32_t mcu_start_thread(AmperoMcu* h) {
    if (!h) return -1;
    if (h->running.load()) return 0;
    h->running.store(true);
    h->worker = std::thread([h]() {
#ifdef _WIN32
        SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_ABOVE_NORMAL);
#endif
        auto t0 = std::chrono::steady_clock::now();
        uint64_t inst0 = h->instructions.load(std::memory_order_relaxed);
        while (h->running.load(std::memory_order_relaxed)) {
            mcu_step(h, h->cfg.step_size);
            auto t1 = std::chrono::steady_clock::now();
            double dt = std::chrono::duration<double>(t1 - t0).count();
            if (dt >= 0.25) {
                uint64_t inst1 = h->instructions.load(std::memory_order_relaxed);
                h->mips.store(static_cast<double>(inst1 - inst0) / 1e6 / dt, std::memory_order_relaxed);
                t0 = t1;
                inst0 = inst1;
            }
            if (h->fault_count.load(std::memory_order_relaxed) > 0)
                break;
        }
    });
    return 0;
}

MCU_API void mcu_stop_thread(AmperoMcu* h) {
    if (!h) return;
    if (h->running.exchange(false)) {
        if (h->uc) uc_emu_stop(h->uc);
        if (h->worker.joinable()) h->worker.join();
    }
}

MCU_API void mcu_set_systick_interval(AmperoMcu* h, uint32_t interval) {
    if (h && interval >= 1000u)
        h->systick_interval.store(interval, std::memory_order_relaxed);
}

MCU_API void mcu_set_touch(AmperoMcu* h, int32_t x, int32_t y, int32_t pressed) {
    if (!h) return;
    std::lock_guard<std::mutex> lk(h->in_q_mtx);
    h->in_q.push_back(InputEvent{InputEvent::TOUCH, x, y, pressed, 0});
}

MCU_API void mcu_post_ui_event(AmperoMcu* h, int32_t ev_type, int32_t ev_id, int32_t ev_state, int32_t ev_extra) {
    if (!h) return;
    std::lock_guard<std::mutex> lk(h->in_q_mtx);
    h->in_q.push_back(InputEvent{InputEvent::UI_EVT, ev_type, ev_id, ev_state, ev_extra});
}

MCU_API void mcu_set_gpio_pin(AmperoMcu* h, int32_t port, int32_t pin, int32_t level) {
    if (!h) return;
    std::lock_guard<std::mutex> lk(h->in_q_mtx);
    h->in_q.push_back(InputEvent{InputEvent::GPIO, port, pin, level, 0});
}

MCU_API void mcu_set_adc(AmperoMcu* h, int32_t adc_num, int32_t val_12bit) {
    if (!h) return;
    std::lock_guard<std::mutex> lk(h->in_q_mtx);
    h->in_q.push_back(InputEvent{InputEvent::ADC, adc_num, val_12bit, 0, 0});
}

MCU_API void mcu_set_sr_switches(AmperoMcu* h, uint32_t mask16) {
    if (!h) return;
    std::lock_guard<std::mutex> lk(h->in_q_mtx);
    h->in_q.push_back(InputEvent{InputEvent::SR_SW, static_cast<int32_t>(mask16), 0, 0, 0});
}

MCU_API const uint8_t* mcu_get_fb_ptr(AmperoMcu* h, uint64_t* out_frame_count) {
    if (!h) return nullptr;
    int slot = h->active_slot.load(std::memory_order_acquire) & 1;
    if (out_frame_count)
        *out_frame_count = h->frame_count.load(std::memory_order_acquire);
    return h->rgb_slots[slot];
}

MCU_API void mcu_get_stats(AmperoMcu* h, AmperoMcuStats* out_stats) {
    if (!h || !out_stats) return;
    out_stats->instructions   = h->instructions.load(std::memory_order_relaxed);
    out_stats->frame_count    = h->frame_count.load(std::memory_order_acquire);
    out_stats->vsync_count    = h->vsync_count.load(std::memory_order_relaxed);
    out_stats->dsp_cmd_count  = h->dsp_cmd_count.load(std::memory_order_relaxed);
    out_stats->pc             = h->current_pc.load(std::memory_order_relaxed);
    out_stats->in_app_loop    = h->in_app_loop.load(std::memory_order_relaxed);
    out_stats->active_slot    = h->active_slot.load(std::memory_order_acquire);
    out_stats->swap_only_mode = h->swap_only_mode.load(std::memory_order_relaxed);
    out_stats->fault_count    = h->fault_count.load(std::memory_order_relaxed);
    out_stats->mips           = h->mips.load(std::memory_order_relaxed);
}

MCU_API int32_t mcu_get_led_bytes(AmperoMcu* h, uint8_t* out_buf, int32_t max_len) {
    if (!h || !out_buf || max_len <= 0) return 0;
    int n = std::min(max_len, 3);
    std::memcpy(out_buf, h->led_bytes, n);
    return n;
}

MCU_API int32_t mcu_get_last_fault(AmperoMcu* h, char* out_buf, int32_t max_len) {
    if (!h || !out_buf || max_len <= 0) return 0;
    std::lock_guard<std::mutex> lk(h->fault_mtx);
    int n = std::min(max_len - 1, static_cast<int>(h->last_fault.size()));
    if (n > 0) std::memcpy(out_buf, h->last_fault.data(), n);
    out_buf[n] = '\0';
    return n;
}

MCU_API int32_t mcu_pop_dsp_cmd(AmperoMcu* h, uint32_t* out_cmd_id, uint8_t* out_buf, int32_t max_len) {
    if (!h) return -1;
    std::lock_guard<std::mutex> lk(h->dsp_q_mtx);
    if (h->dsp_q.empty()) return -1;
    DspCmdItem item = std::move(h->dsp_q.front());
    h->dsp_q.pop_front();
    if (out_cmd_id) *out_cmd_id = item.cmd_id;
    int32_t cp = std::min(static_cast<int32_t>(item.payload.size()), max_len);
    if (out_buf && cp > 0)
        std::memcpy(out_buf, item.payload.data(), cp);
    return static_cast<int32_t>(item.payload.size());
}

MCU_API void mcu_set_usb_connected(AmperoMcu* h, int32_t connected) {
    if (!h) return;
    int32_t v = connected ? 1 : 0;
    h->usb_connected.store(v, std::memory_order_relaxed);
    if (h->cfg.usb_connected_addr >= DTCM_BASE &&
        h->cfg.usb_connected_addr < DTCM_BASE + DTCM_SIZE && h->dtcm) {
        h->dtcm[h->cfg.usb_connected_addr - DTCM_BASE] = static_cast<uint8_t>(v);
    }
}

MCU_API void mcu_push_usb_midi(AmperoMcu* h, const uint8_t* data, int32_t len) {
    if (!h || !data || len <= 0) return;
    std::lock_guard<std::mutex> lk(h->usb_mtx);
    for (int32_t i = 0; i < len && h->usb_rx_bytes.size() < 65536; ++i) {
        h->usb_rx_bytes.push_back(data[i]);
    }
}

MCU_API int32_t mcu_pop_usb_midi(AmperoMcu* h, uint8_t* out_buf, int32_t max_len) {
    if (!h) return -1;
    std::lock_guard<std::mutex> lk(h->usb_mtx);
    if (h->usb_tx_msgs.empty()) return -1;
    std::vector<uint8_t> msg = std::move(h->usb_tx_msgs.front());
    h->usb_tx_msgs.pop_front();
    int32_t cp = std::min(static_cast<int32_t>(msg.size()), max_len);
    if (out_buf && cp > 0)
        std::memcpy(out_buf, msg.data(), cp);
    return static_cast<int32_t>(msg.size());
}

} /* extern "C" */
