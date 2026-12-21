#pragma once
#include <stdint.h>

namespace panel_speaker {
enum class State : uint8_t { Off, Waiting, Playing, Fault };
struct Status {
    State state;
    bool needs_pad;
    bool stopped;
};
Status tick(bool request, uint32_t network, unsigned volume);
bool offer();
void revoke();
bool take_release();
bool adc_owned();
} // namespace panel_speaker
