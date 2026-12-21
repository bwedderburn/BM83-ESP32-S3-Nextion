// Included from the private copy of main.cpp after its LVGL helpers.
#pragma once
#include "audio.h"

bool network_setup_audio_ready(uint32_t &generation);

bool bwa_audio::attested() {
#if BWA_VERIFIED_V3_R4_GPIO38 == 1 && !BWA_COMPILE_TEST_ONLY
    return true;
#else
    return false;
#endif
}

namespace bwa_ui {
using bwa_audio::State;
static bool requested = false, loaded = false;
static bool power_ok = false, rendered = false;
static uint32_t last_playing = 0;
static lv_obj_t *open_button, *back, *start, *stop, *pane, *detail, *heading;

static const char *name(State state) {
    switch (state) {
    case State::Locked: return "Output locked";
    case State::Off: return "Off";
    case State::Stopping: return "Stopping";
    case State::Offline: return "Waiting for Wi-Fi";
    case State::Starting: return "Starting";
    case State::Waiting: return "Waiting for PC audio";
    case State::Playing: return "Playing";
    case State::Memory: return "Memory limit";
    case State::Socket: return "Retrying network";
    case State::Output: return "Output fault";
    }
    return "Unavailable";
}

static void tick() {
    uint32_t generation = 0;
    const bool online = requested && network_setup_audio_ready(generation);
    const auto state = bwa_audio::tick(requested, online, generation);
    const bool load = requested && online && state == State::Playing;
    if (!requested || !power_ok || state == State::Memory || state == State::Output) rendered = false;
    else if (load) {
        last_playing = millis();
        rendered = true;
    }
    if (loaded != load) {
        battery_note_load_change(load);
        loaded = load;
    }
    static int prior = -1;
    const int snapshot = int(state) * 4 + int(requested) * 2 + int(power_ok);
    if (prior == snapshot) return;
    prior = snapshot;
    if (bwa_audio::attested() && power_ok) lv_obj_clear_state(start, LV_STATE_DISABLED);
    else lv_obj_add_state(start, LV_STATE_DISABLED);
    set_label(detail, !power_ok && bwa_audio::attested() ? "Check battery" : name(state));
    lv_obj_set_style_text_color(detail, lv_color_hex(load ? 0x55E1C1 : 0xFFCA80), 0);
    set_label(lv_obj_get_child(open_button, 0), requested ? "PC audio  /  On" : "PC audio");
    if (requested || state == State::Stopping) lv_label_set_text_fmt(heading, "PC audio  /  %s", name(state));
    else set_label(heading, "");
    lv_obj_set_style_bg_color(stop, lv_color_hex(requested ? 0x203246 : 0x267BE8), 0);
    lv_obj_set_style_bg_color(start, lv_color_hex(requested ? 0x267BE8 : 0x203246), 0);
}

static void click(lv_event_t *event) {
    auto *button = lv_event_get_target(event);
    if (button == open_button) lv_obj_clear_flag(pane, LV_OBJ_FLAG_HIDDEN);
    if (button == back) lv_obj_add_flag(pane, LV_OBJ_FLAG_HIDDEN);
    if (button == stop) requested = false;
    if (button == start && power_ok && bwa_audio::attested()) requested = true;
    tick();
}

static lv_obj_t *button(lv_obj_t *parent, const char *text, int x, int y, int w, int h) {
    auto *result = make_button(parent, text, x, y, w, h);
    lv_obj_add_event_cb(result, click, LV_EVENT_CLICKED, nullptr);
    return result;
}

static void build(lv_obj_t *settings) {
    heading = make_label(lv_obj_get_parent(settings), "", 190, 26, &lv_font_montserrat_14, 0xB9D5FF);
    open_button = button(settings, "PC audio", 256, 140, 240, 64);
    pane = make_plain(settings, 752, 302);
    lv_obj_add_flag(pane, LV_OBJ_FLAG_HIDDEN | LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_style_bg_opa(pane, LV_OPA_COVER, 0);
    lv_obj_set_style_bg_color(pane, lv_color_hex(0x101418), 0);
    make_label(pane, "PC audio on this panel", 0, 12, &lv_font_montserrat_20, COLOR_FG);
    back = button(pane, LV_SYMBOL_LEFT "  Back", 622, 0, 130, 48);
    stop = button(pane, "Off", 0, 72, 142, 62);
    start = button(pane, "Listen", 154, 72, 142, 62);
    detail = make_label(pane, "", 328, 91, &lv_font_montserrat_18, COLOR_FG);
    if (!bwa_audio::attested()) lv_obj_add_state(start, LV_STATE_DISABLED);
    make_label(pane, bwa_audio::attested() ? "Listen to the paired PC over the saved Wi-Fi network." :
               "This build cannot start the speaker. Hardware approval and pairing are required.",
               0, 164, &lv_font_montserrat_16, 0xBAC7D3);
    make_label(pane, "Use Off here to silence this panel. Sleep also turns listening off.",
               0, 205, &lv_font_montserrat_16, 0xBAC7D3);
    make_label(pane, "The controls below still operate the BM83 source.",
               0, 246, &lv_font_montserrat_16, 0x9AAAB8);
    tick();
}

// Match the red gauge threshold. The unfiltered voltage protects against a
// lagging state-of-charge estimate. A fresh tap is needed after a low reading.
static void battery(int percent, float volts) {
    power_ok = percent >= 20 && percent <= 100 && volts > 3.35f && volts <= 4.5f;
    if (!power_ok) requested = false;
    tick();
}

static bool hold_awake() {
    if (rendered && millis() - last_playing >= 10000u) rendered = false;
    return requested && power_ok && rendered;
}

static bool prepare_sleep() {
    requested = false;
    tick();
    return bwa_audio::stopped();
}
}  // namespace bwa_ui
