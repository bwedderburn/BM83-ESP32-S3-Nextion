#include "../panel/v3/audio.h"
#include "../panel/v3/power_guard.h"
#include <assert.h>
#include <limits.h>
#include <algorithm>
#include <cmath>
#include <iterator>

using namespace panel_speaker;

static void warm(Gauge &g, uint32_t start, int pct = 90, float v = 4.09f) {
    assert(!g.sample(start, pct, v));
    assert(!g.sample(start, pct, v));
    assert(!g.sample(start + 1000, pct, v));
    assert(g.sample(start + 2000, pct, v));
}

int main() {
    PadControl pad;
    assert(pad.adc_owned() && !pad.grant() && !pad.claim(false));
    assert(!pad.claim(true) && pad.wants() && pad.adc_owned());
    assert(!pad.claim(false) && !pad.wants() && !pad.grant());
    // Single audible block, UI grant, then silence before worker claim.
    assert(!pad.claim(true) && pad.grant() && !pad.adc_owned());
    assert(!pad.claim(false) && !pad.streaming());
    assert(pad.take_release() && pad.adc_owned() && !pad.take_release());
    // Rejoin and then ask to stop. ADC stays disabled until cleanup.
    assert(!pad.claim(true) && pad.grant() && pad.claim(true) && pad.streaming());
    pad.revoke();
    assert(pad.stopping() && !pad.adc_owned() && !pad.take_release());
    pad.finish(true);
    assert(pad.take_release() && pad.adc_owned());
    assert(!pad.claim(true) && pad.grant() && pad.claim(true));
    pad.revoke();
    pad.finish(false);
    pad.revoke();
    assert(pad.unsafe() && !pad.take_release() && !pad.claim(true) && !pad.adc_owned());
    assert(!render_stalled(139,100) && render_stalled(140,100));
    assert(!render_stalled(4,UINT32_MAX-10) && render_stalled(30,UINT32_MAX-10));

    // Model a plausible reading with no confirmed cell or supply.
    PowerChoice choice;
    Gauge phantom;
    assert(!choice.listening_allowed() && !choice.monitoring());
    warm(phantom, 0, 100, 4.049f);
    assert(phantom.fresh(2000) && !choice.listening_allowed() && !choice.monitoring());
    // Confirming USB-C power makes no assertion about an attached battery.
    choice.confirm_usb_power();
    assert(choice.listening_allowed() && !choice.monitoring() && !choice.can_select_cell());
    choice.confirm_cell();
    assert(!choice.monitoring());
    choice.stop();
    choice.confirm_cell();
    assert(!choice.listening_allowed() && !choice.monitoring());
    assert(!choice.can_select_cell());
    choice.confirm_usb_power();
    assert(choice.listening_allowed() && !choice.monitoring() && !choice.can_select_cell());
    // Only a fresh boot restores the choice to monitor the attached battery.
    PowerChoice gauge_boot;
    assert(gauge_boot.can_select_cell() && !gauge_boot.listening_allowed());
    gauge_boot.confirm_cell();
    gauge_boot.confirm_usb_power();
    assert(gauge_boot.monitoring() && !gauge_boot.listening_allowed());
    gauge_boot.stop();
    assert(gauge_boot.monitoring() && !gauge_boot.listening_allowed());
    for (int x = -32; x <= 32; ++x) assert(!audible_sample(x));
    assert(audible_sample(-33) && audible_sample(33));
    // Same board, clocks parked and released, before/after I2S.
    assert(normal_loading(2.519f, 4.131f));
    assert(!normal_loading(4.598f, 4.559f));
    assert(!normal_loading(4.610f, 4.615f));
    assert(!normal_loading(3.910f, 3.950f)); // plausible volts, wrong loading
    assert(!normal_loading(2.810f, 4.451f)); // high, even with plausible ratio
    assert(!normal_loading(NAN, 4.10f));
    assert(!normal_loading(2.49f, NAN));
    Gauge g;
    assert(!g.fresh(0));
    warm(g, 0);
    assert(g.fresh(2000));
    assert(!g.fresh(2000 + Gauge::FreshMs));
    assert(!g.sample(4000, 90, 4.09f));
    g.clear();
    warm(g, 5000, 19, 3.8f);
    assert(g.fresh(7000));
    g.clear();
    warm(g, 8000, 90, 3.51f);
    assert(g.fresh(10000));
    for (float invalid : {-1.0f, 0.0f, 2.49f, 4.442f, 4.485f, INFINITY, NAN}) {
        g.clear();
        warm(g, 11000);
        assert(!g.sample(14000, 100, invalid));
        assert(!g.fresh(14001));
    }
    g.clear();
    warm(g, 16000);
    assert(!g.sample(19000, 100, 4.21f));
    assert(!g.sample(20000, -1, 4.06f));
    g.clear();
    warm(g, UINT32_MAX - 1200);
    assert(g.fresh(799) && !g.fresh(2500));
    int16_t pcm[480];
    Level level;
    for (unsigned v : {0u, 25u, 50u, 75u, 100u, 120u, 0u}) {
        std::fill(std::begin(pcm), std::end(pcm), 10000);
        level.scale(pcm, v);
        const int target = int(std::min(10000u, v*v));
        assert(pcm[479] == target);
        for (int i = 1; i < 480; ++i) assert(std::abs(pcm[i]-pcm[i-1]) <= 22);
    }
    for (int v : {INT16_MIN, INT16_MAX}) {
        std::fill(std::begin(pcm), std::end(pcm), v);
        level.scale(pcm, 100);
        for (int x : pcm) assert(std::abs(x) <= 10000);
    }
    level.scale(pcm, 0);
    level.scale(pcm, 0);
    for (auto x : pcm) assert(!x);
}
