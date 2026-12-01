from app.config import FlowConfig
from app.strategies import absorption, delta_divergence, evaluate, exhaustion, initiative_breakout, stacked_imbalance
from tests.helpers import bar

CFG = FlowConfig()


def test_absorption_long():
    w = [bar(i, 120, 125, 100, 105, {100: [900, 100], 105: [800, 120], 110: [100, 90], 115: [80, 70], 120: [60, 50]},
             refills={100.0: [2, 0]}) for i in range(3)]
    last = bar(3, 105, 125, 100, 120, {105: [20, 120], 110: [30, 140], 115: [20, 150], 120: [10, 90]})
    s = absorption(w + [last], CFG, has_depth=True)
    assert s and s.setup == "ABSORPTION" and s.side == "LONG"
    assert s.stop == 95.0 and s.t1 == 120 + 1.5 * 25 and s.t2 == 120 + 3 * 25


def test_absorption_needs_refills_when_depth_is_available():
    w = [bar(i, 120, 125, 100, 105, {100: [900, 100], 105: [800, 120], 110: [100, 90], 115: [80, 70], 120: [60, 50]}) for i in range(3)]
    last = bar(3, 105, 125, 100, 120, {105: [20, 120], 110: [30, 140], 115: [20, 150], 120: [10, 90]})
    assert absorption(w + [last], CFG, has_depth=True) is None
    assert absorption(w + [last], CFG, has_depth=False) is not None


def test_stacked_imbalance_short():
    b = bar(0, 120, 120, 100, 100, {100: [40, 2], 105: [30, 3], 110: [20, 4], 115: [5, 6], 120: [3, 4]})
    s = stacked_imbalance([b], CFG)
    assert s and s.side == "SHORT" and s.stop == 110 + 2 * 5


def test_delta_divergence_long():
    prev = [bar(i, 120, 125, 110, 115, {110: [50, 40], 115: [30, 30]}, cvd=-500) for i in range(10)]
    prev[4] = bar(4, 115, 120, 105, 108, {105: [80, 20], 110: [40, 30]}, cvd=-900)
    sig = bar(10, 108, 110, 100, 102, {100: [60, 50], 105: [40, 45]}, cvd=-400)        # lower low, higher CVD
    conf = bar(11, 102, 115, 100, 112, {100: [10, 40], 105: [10, 50], 110: [5, 30]}, cvd=-295)
    s = delta_divergence(prev + [sig, conf], CFG)
    assert s and s.side == "LONG" and s.stop == 95.0


def test_exhaustion_long_thin_low():
    look = [bar(i, 150, 155, 140, 145, {140: [40, 40], 145: [40, 40], 150: [40, 40]}) for i in range(7)]
    run = [bar(7 + i, 140 - 5 * i, 141 - 5 * i, 130 - 5 * i, 131 - 5 * i, {130 - 5 * i: [50, 30], 135 - 5 * i: [50, 30]}) for i in range(3)]
    ex = bar(10, 120, 125, 110, 116, {110: [2, 1], 115: [60, 50], 120: [60, 60]})
    last = bar(11, 116, 130, 115, 125, {115: [10, 40], 120: [10, 50], 125: [5, 30]})
    s = exhaustion(look + run + [ex, last], CFG)
    assert s and s.side == "LONG" and s.stop == 105.0


def test_initiative_breakout_long_after_opening_range():
    orb = [bar(i, 100, 110, 95, 105, {95: [10, 10], 100: [10, 10], 105: [10, 10]}) for i in range(5)]   # 15 min of 3m bars
    mid = [bar(5 + i, 104, 109, 100, 106, {100: [10, 12], 105: [10, 12]}) for i in range(3)]
    br = bar(8, 106, 125, 105, 120, {105: [10, 80], 110: [5, 90], 115: [5, 90], 120: [5, 40]})
    s = initiative_breakout(orb + mid + [br], CFG)
    assert s and s.side == "LONG" and s.stop == 100.0


def test_stop_bounds_drop_wide_setups():
    b = bar(0, 200, 200, 100, 100, {100 + 5 * k: [40, 2] for k in range(21)})
    assert stacked_imbalance([b], CFG) is None        # stop far beyond max_stop_rows


def test_evaluate_oi_filter():
    from dataclasses import replace
    b = bar(0, 120, 120, 100, 100, {100: [40, 2], 105: [30, 3], 110: [20, 4], 115: [5, 6], 120: [3, 4]})
    bars = [bar(i, 110, 115, 95, 104, {95: [1, 2]}) for i in range(2)] + [b]
    bars[0].oi_open, bars[-1].oi_close = 1000, 1200        # price down + OI up = short buildup -> shorts allowed
    out = evaluate(bars, replace(CFG, require_oi_agreement=True), ["STACKED_IMBALANCE"], is_future=True)
    assert out and out[0].oi_context == "SHORT_BUILDUP"
