#include "ampero2_ble.h"

#include <windows.h>
#include <winrt/Windows.Foundation.h>
#include <winrt/Windows.Foundation.Collections.h>
#include <winrt/Windows.Devices.Bluetooth.h>
#include <winrt/Windows.Devices.Bluetooth.GenericAttributeProfile.h>
#include <winrt/Windows.Storage.Streams.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <mutex>
#include <string>
#include <vector>

using namespace winrt;
using namespace winrt::Windows::Devices::Bluetooth;
using namespace winrt::Windows::Devices::Bluetooth::GenericAttributeProfile;
using namespace winrt::Windows::Storage::Streams;

/* Standard BLE MIDI Service & Characteristic UUIDs (verified from MP-380 ESP32 firmware!) */
static const winrt::guid kBleMidiServiceUuid{
    0x03B80E5Au, 0xEDE8u, 0x4B33u, { 0xA7, 0x51, 0x6C, 0xE3, 0x4E, 0xC4, 0xC7, 0x00 }
};
static const winrt::guid kBleMidiCharUuid{
    0x7772E5DBu, 0x3868u, 0x4112u, { 0xA1, 0xA9, 0xF2, 0x66, 0x9D, 0x10, 0x6B, 0xF3 }
};

static void write_err(char* buf, int32_t len, const std::string& msg) {
    if (!buf || len <= 0) return;
    size_t n = std::min(msg.size(), static_cast<size_t>(len - 1));
    if (n > 0) std::memcpy(buf, msg.data(), n);
    buf[n] = '\0';
}

struct ampero_ble_server {
    std::string device_name;
    ampero_ble_rx_cb rx_cb = nullptr;
    void* user_data = nullptr;

    std::mutex mutex;
    GattServiceProvider provider{nullptr};
    GattLocalCharacteristic midi_char{nullptr};
    winrt::event_token write_token{};
    winrt::event_token read_token{};
    winrt::event_token sub_token{};
    winrt::event_token adv_token{};

    std::atomic<bool> advertising{false};
    std::atomic<int32_t> client_count{0};
    std::vector<uint8_t> rx_sysex;
    bool in_sysex = false;
};

static void decode_ble_midi_packet(ampero_ble_server_t* srv, const uint8_t* data, size_t len) {
    /* BLE MIDI packet format:
     *   [0]: header byte (0x80 | ts_hi)
     *   [1]: timestamp byte (0x80 | ts_lo) before each MIDI event or SysEx start
     *   SysEx may span multiple BLE packets; continuation omits F0. */
    if (!srv || !srv->rx_cb || len < 2) return;
    std::lock_guard<std::mutex> lk(srv->mutex);
    for (size_t i = 1; i < len; i++) {
        uint8_t b = data[i];
        if (b & 0x80u) {
            if (b == 0xF0u) {
                srv->rx_sysex.clear();
                srv->rx_sysex.push_back(0xF0u);
                srv->in_sysex = true;
            } else if (b == 0xF7u) {
                if (srv->in_sysex) {
                    srv->rx_sysex.push_back(0xF7u);
                    srv->in_sysex = false;
                    std::vector<uint8_t> copy = srv->rx_sysex;
                    srv->rx_sysex.clear();
                    srv->rx_cb(copy.data(), static_cast<int32_t>(copy.size()), srv->user_data);
                }
            }
            /* Other bytes with MSB set are BLE MIDI timestamp bytes or realtime status — skip inside SysEx */
        } else if (srv->in_sysex) {
            srv->rx_sysex.push_back(b);
            if (srv->rx_sysex.size() > 65536) {
                srv->rx_sysex.clear();
                srv->in_sysex = false;
            }
        }
    }
}

extern "C" {

BLE_API ampero_ble_server_t* ampero_ble_create(const char* device_name,
                                               ampero_ble_rx_cb rx_cb,
                                               void* user_data) {
    auto* srv = new ampero_ble_server();
    srv->device_name = (device_name && device_name[0]) ? device_name : "Ampero II Stage";
    srv->rx_cb = rx_cb;
    srv->user_data = user_data;
    return srv;
}

BLE_API int32_t ampero_ble_start(ampero_ble_server_t* srv, char* err_buf, int32_t err_len) {
    if (!srv) {
        write_err(err_buf, err_len, "null BLE handle");
        return 0;
    }
    try {
        try {
            winrt::init_apartment(winrt::apartment_type::multi_threaded);
        } catch (...) {
            /* Already initialized in another mode on this thread — continue */
        }

        auto adapter = BluetoothAdapter::GetDefaultAsync().get();
        if (!adapter) {
            write_err(err_buf, err_len, "No Bluetooth adapter found");
            return 0;
        }
        if (!adapter.IsLowEnergySupported()) {
            write_err(err_buf, err_len, "Bluetooth adapter does not support BLE");
            return 0;
        }
        if (!adapter.IsPeripheralRoleSupported()) {
            write_err(err_buf, err_len, "PC Bluetooth adapter lacks BLE Peripheral (GATT server) role — use Wi-Fi Remote or USB MIDI");
            return 0;
        }

        auto prov_res = GattServiceProvider::CreateAsync(kBleMidiServiceUuid).get();
        if (prov_res.Error() != BluetoothError::Success) {
            write_err(err_buf, err_len, "GattServiceProvider::CreateAsync failed: error=" + std::to_string(static_cast<int>(prov_res.Error())));
            return 0;
        }

        srv->provider = prov_res.ServiceProvider();
        GattLocalCharacteristicParameters cp;
        cp.CharacteristicProperties(
            GattCharacteristicProperties::Read |
            GattCharacteristicProperties::Write |
            GattCharacteristicProperties::WriteWithoutResponse |
            GattCharacteristicProperties::Notify
        );
        cp.ReadProtectionLevel(GattProtectionLevel::Plain);
        cp.WriteProtectionLevel(GattProtectionLevel::Plain);
        cp.UserDescription(winrt::to_hstring("Hotone BLE MIDI"));

        auto char_res = srv->provider.Service().CreateCharacteristicAsync(kBleMidiCharUuid, cp).get();
        if (char_res.Error() != BluetoothError::Success) {
            write_err(err_buf, err_len, "CreateCharacteristicAsync failed: error=" + std::to_string(static_cast<int>(char_res.Error())));
            srv->provider = nullptr;
            return 0;
        }
        srv->midi_char = char_res.Characteristic();

        srv->read_token = srv->midi_char.ReadRequested([](GattLocalCharacteristic const&, GattReadRequestedEventArgs const& args) {
            auto deferral = args.GetDeferral();
            try {
                auto req = args.GetRequestAsync().get();
                if (req) {
                    DataWriter dw;
                    req.RespondWithValue(dw.DetachBuffer());
                }
            } catch (...) {}
            deferral.Complete();
        });

        srv->write_token = srv->midi_char.WriteRequested([srv](GattLocalCharacteristic const&, GattWriteRequestedEventArgs const& args) {
            auto deferral = args.GetDeferral();
            try {
                auto req = args.GetRequestAsync().get();
                if (req) {
                    auto buf = req.Value();
                    DataReader dr = DataReader::FromBuffer(buf);
                    uint32_t len = buf.Length();
                    if (len > 0) {
                        std::vector<uint8_t> bytes(len);
                        dr.ReadBytes(bytes);
                        decode_ble_midi_packet(srv, bytes.data(), bytes.size());
                    }
                    if (req.Option() == GattWriteOption::WriteWithResponse) {
                        req.Respond();
                    }
                }
            } catch (...) {}
            deferral.Complete();
        });

        srv->sub_token = srv->midi_char.SubscribedClientsChanged([srv](GattLocalCharacteristic const& sender, winrt::Windows::Foundation::IInspectable const&) {
            srv->client_count.store(static_cast<int32_t>(sender.SubscribedClients().Size()));
        });

        srv->adv_token = srv->provider.AdvertisementStatusChanged([srv](GattServiceProvider const&, GattServiceProviderAdvertisementStatusChangedEventArgs const& args) {
            auto st = args.Status();
            srv->advertising.store(st == GattServiceProviderAdvertisementStatus::Started ||
                                   st == GattServiceProviderAdvertisementStatus::StartedWithoutAllAdvertisementData);
        });

        GattServiceProviderAdvertisingParameters ap;
        ap.IsDiscoverable(true);
        ap.IsConnectable(true);
        srv->provider.StartAdvertising(ap);
        srv->advertising.store(
            srv->provider.AdvertisementStatus() == GattServiceProviderAdvertisementStatus::Started ||
            srv->provider.AdvertisementStatus() == GattServiceProviderAdvertisementStatus::StartedWithoutAllAdvertisementData
        );

        write_err(err_buf, err_len, "");
        return 1;
    } catch (winrt::hresult_error const& ex) {
        write_err(err_buf, err_len, winrt::to_string(ex.message()));
        return 0;
    } catch (std::exception const& ex) {
        write_err(err_buf, err_len, ex.what());
        return 0;
    } catch (...) {
        write_err(err_buf, err_len, "Unknown WinRT BLE error");
        return 0;
    }
}

BLE_API void ampero_ble_stop(ampero_ble_server_t* srv) {
    if (!srv) return;
    try {
        if (srv->midi_char) {
            srv->midi_char.WriteRequested(srv->write_token);
            srv->midi_char.ReadRequested(srv->read_token);
            srv->midi_char.SubscribedClientsChanged(srv->sub_token);
            srv->midi_char = nullptr;
        }
        if (srv->provider) {
            srv->provider.AdvertisementStatusChanged(srv->adv_token);
            srv->provider.StopAdvertising();
            srv->provider = nullptr;
        }
    } catch (...) {}
    srv->advertising.store(false);
    srv->client_count.store(0);
}

BLE_API int32_t ampero_ble_send_sysex(ampero_ble_server_t* srv, const uint8_t* sysex, int32_t len) {
    if (!srv || !srv->midi_char || !sysex || len <= 0) return 0;
    try {
        auto ms = static_cast<uint32_t>(
            std::chrono::duration_cast<std::chrono::milliseconds>(
                std::chrono::steady_clock::now().time_since_epoch()
            ).count() & 0x1FFFu
        );
        uint8_t ts_hi = static_cast<uint8_t>(0x80u | ((ms >> 7) & 0x3Fu));
        uint8_t ts_lo = static_cast<uint8_t>(0x80u | (ms & 0x7Fu));

        /* Chunk into ~18-byte BLE payloads (fits default 23-byte ATT MTU safely on every phone) */
        const int32_t kMaxChunk = 18;
        int32_t pos = 0;
        while (pos < len) {
            DataWriter dw;
            dw.WriteByte(ts_hi);
            if (pos == 0) {
                dw.WriteByte(ts_lo);
            }
            int32_t take = std::min(kMaxChunk, len - pos);
            for (int32_t i = 0; i < take; i++) {
                uint8_t b = sysex[pos + i];
                if (b == 0xF7u) {
                    dw.WriteByte(ts_lo);
                }
                dw.WriteByte(b);
            }
            srv->midi_char.NotifyValueAsync(dw.DetachBuffer()).get();
            pos += take;
        }
        return 1;
    } catch (...) {
        return 0;
    }
}

BLE_API int32_t ampero_ble_is_advertising(ampero_ble_server_t* srv) {
    return (srv && srv->advertising.load()) ? 1 : 0;
}

BLE_API int32_t ampero_ble_get_client_count(ampero_ble_server_t* srv) {
    return srv ? srv->client_count.load() : 0;
}

BLE_API void ampero_ble_destroy(ampero_ble_server_t* srv) {
    if (!srv) return;
    ampero_ble_stop(srv);
    delete srv;
}

} /* extern "C" */
