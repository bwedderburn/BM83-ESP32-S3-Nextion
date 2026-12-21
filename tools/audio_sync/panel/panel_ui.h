// Included after the CrowPanel's LVGL v8 widget helpers in a private build.
// The surrounding header, gauge and transport stay outside this 752x302 pane.
#pragma once
#include "panel_speaker.h"
static_assert(BATTERY_ADC_PIN == 17, "Keep the existing IO17 divider");

namespace speaker_ui {
static speaker::Policy policy;
static speaker::Route route;  // all checks remain false in the sizing build
static speaker::Feed feed;    // no radio is started by this prototype
static speaker::Load load;
static lv_obj_t *heading, *pane, *summary, *status, *limit, *on, *off, *mute;
static lv_obj_t *openBtn, *back, *lower, *higher, *bar;
static uint32_t previous = 0xffffffffu;

static void tint(lv_obj_t *btn, bool active) {
    lv_obj_set_style_bg_color(btn, lv_color_hex(active ? 0x267BE8 : 0x203246), 0);
}

static void refresh() {
    using speaker::State;
    const auto state = policy.update(millis(), route, feed);
    const uint32_t key = (uint32_t(state) << 16) | (policy.level() << 4) |
                         (policy.enabled() ? 2u : 0u) | (policy.muted() ? 1u : 0u);
    if (key == previous) return;
    previous = key;
    set_label(summary, !policy.enabled() ? "Speaker  /  Off" :
              state == State::Blocked ? "Speaker  /  Locked" : "Speaker  /  On");
    set_label(status, speaker::name(state));
    if (!policy.enabled()) set_label(heading, "");
    else lv_label_set_text_fmt(heading, "Speaker  /  %s", state == State::Blocked ? "Locked" : speaker::name(state));
    lv_obj_set_style_text_color(status, lv_color_hex(state == State::Blocked ? 0xFFBC61 :
                                state == State::Playing ? 0x55E1C1 : 0xB9D5FF), 0);
    lv_label_set_text_fmt(limit, "%u%%", policy.level());
    lv_obj_set_width(bar, int(policy.level()) * 12);
    tint(on, policy.enabled() && state != State::Blocked);
    tint(off, !policy.enabled());
    tint(mute, policy.muted());
    set_label(lv_obj_get_child(mute, 0), policy.muted() ? "Unmute" : "Mute");
}

static void click(lv_event_t *e) {
    lv_obj_t *btn = lv_event_get_target(e);
    if (btn == openBtn) lv_obj_clear_flag(pane, LV_OBJ_FLAG_HIDDEN);
    else if (btn == back) lv_obj_add_flag(pane, LV_OBJ_FLAG_HIDDEN);
    else if (btn == off) policy.enable(false);
    else if (btn == on) policy.enable(true);
    else if (btn == mute) policy.mute(!policy.muted());
    else if (btn == lower) policy.limit(int(policy.level()) - 5);
    else if (btn == higher) policy.limit(int(policy.level()) + 5);
    refresh();
}

static lv_obj_t *button(lv_obj_t *parent, const char *title, int x, int y, int w, int h) {
    auto *btn = make_button(parent, title, x, y, w, h);
    lv_obj_add_event_cb(btn, click, LV_EVENT_CLICKED, nullptr);
    return btn;
}

static void build(lv_obj_t *settings) {
    heading = make_label(lv_obj_get_parent(settings), "", 192, 26, &lv_font_montserrat_14, 0xB9D5FF);
    openBtn = button(settings, "Speaker", 256, 140, 240, 64);
    summary = lv_obj_get_child(openBtn, 0);
    pane = make_plain(settings, 752, 302);
    lv_obj_add_flag(pane, LV_OBJ_FLAG_HIDDEN | LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_style_bg_opa(pane, LV_OPA_COVER, 0);
    lv_obj_set_style_bg_color(pane, lv_color_hex(0x101418), 0);
    make_label(pane, "Panel speaker", 0, 13, &lv_font_montserrat_20, COLOR_FG);
    back = button(pane, LV_SYMBOL_LEFT "  Back", 622, 0, 130, 48);
    off = button(pane, "Off", 0, 64, 116, 56);
    on = button(pane, "On", 126, 64, 116, 56);
    mute = button(pane, "Mute", 252, 64, 136, 56);
    status = make_label(pane, "", 408, 81, &lv_font_montserrat_18, 0xB9D5FF);
    make_label(pane, "Local level limit", 0, 151, &lv_font_montserrat_18, COLOR_FG);
    limit = make_label(pane, "", 181, 144, &lv_font_montserrat_28, COLOR_FG);
    auto *track = make_plain(pane, 300, 8);
    lv_obj_set_pos(track, 0, 194);
    lv_obj_set_style_bg_color(track, lv_color_hex(0x30435A), 0);
    lv_obj_set_style_bg_opa(track, LV_OPA_COVER, 0);
    bar = make_plain(track, 120, 8);
    lv_obj_set_style_bg_color(bar, lv_color_hex(0x55E1C1), 0);
    lv_obj_set_style_bg_opa(bar, LV_OPA_COVER, 0);
    lower = button(pane, "- 5%", 408, 143, 162, 60);
    higher = button(pane, "+ 5%", 590, 143, 162, 60);
    make_label(pane, "This limit affects only the panel speaker.", 0, 235,
               &lv_font_montserrat_16, 0xBAC7D3);
    make_label(pane, "The volume and mute keys below still control the source.", 0, 262,
               &lv_font_montserrat_16, 0x9AAAB8);
    refresh();
}

static bool keep_awake() {
    refresh();
    return policy.holdAwake(millis(), feed);
}

static void before_poll() {
    const int change = load.transition(policy);
    if (change) battery_note_load_change(change > 0);
}
}  // namespace speaker_ui
