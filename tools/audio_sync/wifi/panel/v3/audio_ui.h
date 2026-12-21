#pragma once
// Included after the stock LVGL helpers in the private V3 build.
#include "audio.h"
#include "power_guard.h"
bool network_setup_audio_ready(uint32_t &generation);

namespace bwa_ui {
using namespace panel_speaker;
static Gauge gauge;
static PowerChoice power;
static bool requested = false, muted = false, fault = false;
static bool stopped = true, playing = false, check_loading = true, blocked = false;
static uint32_t tried = 0;
static unsigned volume = 75;
static lv_obj_t *pane, *show, *back, *listen, *off, *minus, *plus, *mute, *value, *detail, *heading;
static lv_obj_t *usb, *cell;

static void blank() {
    g_batt = {-1, -1, Supply::Unknown, false};
    ui_set_battery(g_batt);
    // No inference of external power from an unqualified voltage.
    apply_power_mode(power.listening_allowed() ? Supply::Usb : Supply::Battery);
}
static void invalidate() {
    gauge.clear();
    battery_forget();
    check_loading = true;
    blank();
}

static void poll() {
    if (!power.monitoring() || !adc_owned()) return;
    const uint32_t now = millis();
    if (check_loading) {
        if (blocked && now - tried < 10000) return;
        tried = now;
        blocked = !battery_check_loading();
        invalidate();
        if (blocked) return;
        check_loading = false;
    }
    auto b = battery_poll();
    if (!gauge.sample(now, b.percent, b.volts)) {
        if (b.percent < 0) invalidate();
        else blank();
        return;
    }
    // CHRG is not wired. Never report the stock voltage-based charge guess.
    b.charging = false;
    b.supply = Supply::Unknown;
    g_batt = b;
    ui_set_battery(g_batt);
    apply_power_mode(Supply::Battery);
}

static void stop() {
    requested = false;
    if (power.listening_allowed()) {
        power.stop();
        invalidate();
    }
}
static void enable(lv_obj_t *obj, bool yes) {
    if (yes) lv_obj_clear_state(obj, LV_STATE_DISABLED);
    else lv_obj_add_state(obj, LV_STATE_DISABLED);
}
static void tick() {
    const uint32_t now = millis();
    if (take_release()) invalidate();
    if (g_batt.percent >= 0 && !gauge.fresh(now)) invalidate();
    const bool permit = power.listening_allowed();
    uint32_t gen = 0;
    const bool online = permit && requested && network_setup_audio_ready(gen);
    const bool run = online && !muted && volume && !fault;
    Status s = panel_speaker::tick(run, gen, muted ? 0 : volume);
    if (s.state == State::Fault) { fault = true; stop(); }
    if (!run || fault) revoke();
    else if (s.needs_pad && adc_owned()) {
        invalidate();
        offer();
    }
    stopped = s.stopped;
    playing = requested && run && s.state == State::Playing && !adc_owned();
    const char *reason =
        fault ? "Speaker stopped. Check output." :
        power.monitoring() ? (gauge.fresh(now) ? "Battery fitted. Audio locked." :
                                                 "Battery unavailable. Audio off.") :
        !adc_owned() ? (playing ? "Playing  /  Keep USB-C connected" : "Switching audio") :
        !permit ? "Confirm power below" :
        !requested ? "Off" :
        muted || !volume ? "Muted" :
        !online ? "Waiting for Wi-Fi" : "Waiting for PC audio";
    set_label(detail, reason);
    set_label(heading, requested || fault || blocked ? reason : "");
    set_label(lv_obj_get_child(show, 0), requested ? "Speaker  /  On" : "Speaker");
    enable(usb, !power.monitoring() && !permit && stopped && !fault);
    enable(cell, power.can_select_cell() && stopped && !fault);
    enable(listen, permit && stopped && !fault && !requested);
}

static void show_level() {
    lv_label_set_text_fmt(value, "%d%%", int(volume));
    set_label(lv_obj_get_child(mute, 0), (muted || !volume) ? "Unmute" : "Mute");
}

static void click(lv_event_t *event) {
    auto *b = lv_event_get_target(event);
    if (b == show) lv_obj_clear_flag(pane, LV_OBJ_FLAG_HIDDEN);
    if (b == back) lv_obj_add_flag(pane, LV_OBJ_FLAG_HIDDEN);
    if (b == usb && stopped && !fault) {
        power.confirm_usb_power();
        invalidate();
    }
    if (b == cell && stopped && !fault && power.can_select_cell()) {
        power.confirm_cell();
        invalidate();
        battery_init(nullptr);
    }
    if (b == listen && power.listening_allowed() && stopped && adc_owned() && !fault) {
        requested = true;
        muted = false;
    }
    if (b == off) { stop(); fault = false; }
    if (b == mute) {
        if (volume == 0) { volume = 5; muted = false; }
        else muted = !muted;
    }
    if (b == minus && volume >= 5) { volume -= 5; muted = false; }
    if (b == plus && volume < 100) { volume += 5; muted = false; }
    show_level();
    tick();
}

static lv_obj_t *button(lv_obj_t *parent, const char *text, int x, int y, int w, int h) {
    auto *b = make_button(parent, text, x, y, w, h);
    lv_obj_add_event_cb(b, click, LV_EVENT_CLICKED, nullptr);
    return b;
}
static void build(lv_obj_t *settings) {
    heading = make_label(lv_obj_get_parent(settings), "", 186, 26, &lv_font_montserrat_14, 0xB9D5FF);
    lv_obj_set_width(heading, 292);
    lv_label_set_long_mode(heading, LV_LABEL_LONG_DOT);
    show = button(settings, "Speaker", 256, 140, 240, 64);
    pane = make_plain(settings, 752, 302);
    lv_obj_add_flag(pane, LV_OBJ_FLAG_HIDDEN | LV_OBJ_FLAG_CLICKABLE);
    lv_obj_set_style_bg_opa(pane, LV_OPA_COVER, 0);
    lv_obj_set_style_bg_color(pane, lv_color_hex(0x101418), 0);
    make_label(pane, "CrowPanel speaker", 0, 12, &lv_font_montserrat_20, COLOR_FG);
    back = button(pane, LV_SYMBOL_LEFT "  Back", 620, 0, 132, 48);
    listen = button(pane, "Listen", 0, 56, 148, 56);
    off = button(pane, "Off", 162, 56, 118, 56);
    detail = make_label(pane, "", 300, 74, &lv_font_montserrat_18, 0xFFCA80);
    make_label(pane, "Speaker volume", 0, 145, &lv_font_montserrat_18, COLOR_FG);
    minus = button(pane, LV_SYMBOL_MINUS, 188, 123, 94, 64);
    value = make_label(pane, "", 294, 144, &lv_font_montserrat_20, 0x55E1C1);
    lv_obj_set_width(value, 96);
    lv_obj_set_style_text_align(value, LV_TEXT_ALIGN_CENTER, 0);
    plus = button(pane, LV_SYMBOL_PLUS, 402, 123, 94, 64);
    mute = button(pane, "Mute", 518, 123, 175, 64);
    make_label(pane, "For audio, keep USB-C connected. Battery may stay fitted. Gauge off until restart.",
               0, 199, &lv_font_montserrat_16, 0xBAC7D3);
    usb = button(pane, "USB-C connected / Speaker", 0, 230, 360, 60);
    cell = button(pane, "Battery fitted / Gauge only", 374, 230, 372, 60);
    invalidate();
    show_level();
    tick();
}
static bool hold_awake() { return playing; }
static bool prepare_sleep() {
    stop();
    tick();
    return stopped;
}
} // namespace bwa_ui
