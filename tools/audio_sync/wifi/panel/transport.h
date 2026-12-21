#pragma once

#include "protocol.h"
#ifdef ESP_PLATFORM
#include <esp_system.h>
#include <esp_timer.h>
#include <lwip/sockets.h>
#else
#include <chrono>
#include <netinet/in.h>
#include <sys/random.h>
#include <sys/socket.h>
#include <unistd.h>
#endif

namespace bwa {

// One task owns the socket, receiver and I2S writer. Never block the LVGL
// thread on network input. The Linux test build can only bind to loopback.
class Transport {
public:
    ~Transport() { end(); }

    bool begin(const uint8_t* key) {
        end();
        if (!receiver_.init(key, randomBytes)) return false;
        socket_ = ::socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
        if (socket_ < 0) return false;
        sockaddr_in addr = {};
        addr.sin_family = AF_INET;
        addr.sin_port = htons(45839);
#ifdef ESP_PLATFORM
        addr.sin_addr.s_addr = htonl(INADDR_ANY);
#else
        addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
#endif
        if (::bind(socket_, reinterpret_cast<sockaddr*>(&addr), sizeof(addr))) {
            end();
            return false;
        }
        return true;
    }

    void end() {
        if (socket_ >= 0) ::close(socket_);
        socket_ = -1;
        receiver_.clear();
    }

    void poll() {
        if (socket_ < 0) return;
        receiver_.expire(nowMs());
        for (unsigned i = 0; i < 6; ++i) {
            sockaddr_in from = {};
            socklen_t len = sizeof(from);
            auto* peer = reinterpret_cast<sockaddr*>(&from);
            const int n = ::recvfrom(socket_, wire_, sizeof(wire_), MSG_DONTWAIT,
                                     peer, &len);
            if (n < 0) break;
            if (len != sizeof(from) || !from.sin_port || from.sin_family != AF_INET)
                continue;
            const uint64_t id = (uint64_t(from.sin_addr.s_addr) << 16) | from.sin_port;
            uint8_t response[Receiver::ControlSize];
            const size_t count = receiver_.ingest(id, nowMs(), wire_, size_t(n), response);
            if (count)
                ::sendto(socket_, response, count, MSG_DONTWAIT, peer, len);
        }
    }

    void render(int16_t* mono) { receiver_.render(mono); }
    bool playing() const { return receiver_.playing(); }

private:
    static bool randomBytes(void* bytes, size_t size) {
#ifdef ESP_PLATFORM
        // Caller enables this task only with Wi-Fi up.
        esp_fill_random(bytes, size);
        return true;
#else
        return ::getrandom(bytes, size, 0) == static_cast<ssize_t>(size);
#endif
    }

    static uint32_t nowMs() {
#ifdef ESP_PLATFORM
        return uint32_t(esp_timer_get_time() / 1000);
#else
        using namespace std::chrono;
        return uint32_t(duration_cast<milliseconds>(
            steady_clock::now().time_since_epoch()).count());
#endif
    }

    Receiver receiver_;
    int socket_ = -1;
    // One extra byte distinguishes oversized datagrams after truncation.
    uint8_t wire_[Receiver::AudioSize + 1];
};

} // namespace bwa
