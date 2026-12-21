"""Offline mapping from the panel's monotonic clock to the main unit's.

Times are integer microseconds. Four timestamps estimate the offset plus
half the forward-minus-return path delay. A fixed asymmetry is unobservable
here, so lock indicates a fresh consistent fit, not verified audio alignment.
"""

from collections import deque
from statistics import median


class ClockSync:
    """One stream epoch. Reset explicitly on a session or clock restart."""

    WINDOW = 120
    MIN_SAMPLES = 8
    MIN_SPAN_US = 600_000
    STALE_US = 1_000_000
    MAX_RTT_US = 12_000
    MAX_EXCHANGE_US = 20_000
    OFFSET_GATE_US = 900
    MAX_RATE_PPM = 300

    def __init__(self):
        self.reset()

    def reset(self):
        self.accepted = self.rejected = 0
        self._clear_fit()

    def _clear_fit(self):
        self._samples = deque(maxlen=self.WINDOW)
        self._last = None
        self._anchor = self._offset = self._slope = 0.0
        self._ready = False
        self._rtt_limit = self.MAX_RTT_US

    @property
    def rate_ppm(self):
        """Positive means the main clock advances faster than the panel."""
        return self._slope * 1_000_000

    def _predict(self, panel_us):
        return self._offset + (panel_us - self._anchor) * self._slope

    def main_us(self, panel_time_us):
        """Estimated time, including during warm-up. Gate playback on locked()."""
        return panel_time_us + self._predict(panel_time_us)

    def locked(self, panel_time_us):
        return self._ready and 0 <= panel_time_us - self._last[3] < self.STALE_US

    def _reject(self):
        self.rejected += 1
        return False

    def observe(self, t1, t2, t3, t4):
        """Accept or reject a sequential panel→main→panel probe.

        t1/t4 are panel send/receive, t2/t3 are main receive/send.
        Rejected probes never advance the last-good timestamp.
        """
        times = (t1, t2, t3, t4)
        if any(type(t) is not int or not 0 <= t < 2**64 for t in times):
            return self._reject()
        rtt = (t4 - t1) - (t3 - t2)
        if t3 < t2 or not 0 < rtt <= self.MAX_RTT_US or t4 - t1 > self.MAX_EXCHANGE_US:
            return self._reject()
        if self._last is not None:
            if t1 <= self._last[3] or t2 < self._last[2]:
                return self._reject()
            if t4 - self._last[3] >= self.STALE_US:
                self._clear_fit()

        midpoint = (t1 + t4) / 2
        offset = ((t2 - t1) + (t3 - t4)) / 2
        if rtt > self._rtt_limit:
            return self._reject()
        if len(self._samples) >= 3:
            if abs(offset - self._predict(midpoint)) > self.OFFSET_GATE_US:
                return self._reject()

        self._last = times
        self._samples.append((rtt, midpoint, offset))
        self.accepted += 1
        # With 100 ms probes the fit is refreshed every 800 ms after warm-up.
        if not self._ready or self.accepted % 8 == 0:
            self._fit()
        return True

    def _fit(self):
        rows = sorted(reversed(self._samples), key=lambda row: row[0])
        self._anchor = self._samples[-1][1]
        if len(rows) < self.MIN_SAMPLES:
            self._offset = median(y for _, _, y in rows)
            return
        # Keep low-delay observations, then discard bootstrap offsets that
        # disagree with the current trend. Center to avoid large time origins.
        self._rtt_limit = min(self.MAX_RTT_US, rows[len(rows)//4][0] + 3_000)
        best = rows[:max(self.MIN_SAMPLES, len(rows)//2)]
        center = median(y - self._slope * (x-self._anchor) for _, x, y in best)
        points = []
        for _, x, y in rows:
            if abs(y - self._slope * (x-self._anchor) - center) <= self.OFFSET_GATE_US:
                points.append((x-self._anchor, y))
                if len(points) == len(best):
                    break
        self._ready = False
        if len(points) < self.MIN_SAMPLES:
            self._offset = center
            return
        xs, ys = zip(*points)
        mx, my = sum(xs)/len(xs), sum(ys)/len(ys)
        if max(xs) - min(xs) < self.MIN_SPAN_US:
            self._offset = center
            return
        slope = sum((x-mx)*(y-my) for x, y in points) / sum((x-mx)**2 for x in xs)
        limit = self.MAX_RATE_PPM / 1_000_000
        self._slope = max(-limit, min(limit, slope))
        self._offset = my - self._slope * mx
        self._ready = True
