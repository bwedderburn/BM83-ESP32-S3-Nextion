#pragma once
#include <stdint.h>

namespace bwa_audio {
enum class State : uint32_t { Locked, Off, Stopping, Offline, Starting, Waiting, Playing, Memory, Socket, Output };

// UI thread only. A new address generation invalidates all queued audio.
bool attested();
State tick(bool requested, bool committed, uint32_t generation);
bool stopped();
}  // namespace bwa_audio
