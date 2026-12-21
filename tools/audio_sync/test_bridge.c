/* Single-threaded adapter for the offline ctypes integration test only. */
#define AUDIO_CONTROLLER_BUILD
#define AUDIO_PANEL_BUILD
#include "dsp.h"
#include <string.h>

static AudioController main_state;
static AudioPanel panel_state;

void init_audio(uint32_t rate, uint32_t delay) {
    memset(&main_state, 0, sizeof main_state);
    memset(&panel_state, 0, sizeof panel_state);
    main_state.rate = panel_state.rate = rate;
    main_state.delay = delay;
    panel_state.step = AUDIO_ONE;
}

int capture_block(const int32_t *input, int32_t *output, int16_t *copy) {
    const uint32_t block = main_state.rate / 100;
    if (audio_controller_probe(&main_state, sizeof main_state, input, output, block)
        != (int)block || main_state.count != 1) return -1;
    memcpy(copy, main_state.mono[main_state.first], block * sizeof *copy);
    --main_state.count;
    main_state.first = (main_state.first + 1) % AUDIO_QUEUE;
    return 0;
}

int panel_block(const int16_t *input, int16_t *output, size_t count) {
    return audio_panel_probe(&panel_state, sizeof panel_state, input, output, count);
}
