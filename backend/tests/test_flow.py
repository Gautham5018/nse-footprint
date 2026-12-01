from datetime import timedelta

from app.flow import BarBuilder, Classifier, DepthTracker, Trade, bar_start, row_of
from tests.helpers import D0, bar, tick


def test_classifier_quote_rule_then_tick_rule():
    c = Classifier()
    assert c.on_tick(tick(D0, 100.0, 1000, bid=99.9, ask=100.1)) is None          # first tick: no previous volume
    t = c.on_tick(tick(D0, 100.1, 1050))                                           # traded at previous ask
    assert (t.side, t.qty, t.price) == ("BUY", 50, 100.1)
    t = c.on_tick(tick(D0, 100.0, 1080))                                           # at previous bid (100.0)
    assert t.side == "SELL" and t.qty == 30
    assert c.on_tick(tick(D0, 100.0, 1080)) is None                                # no new volume -> no trade


def test_bar_start_alignment_and_rows():
    assert bar_start(D0 + timedelta(minutes=4, seconds=59), 3) == D0 + timedelta(minutes=3)
    assert bar_start(D0 - timedelta(minutes=5), 3) == D0
    assert row_of(24187.3, 5) == 24185.0 and row_of(24185.0, 5) == 24185.0


def test_builder_footprint_delta_cvd_and_close():
    b = BarBuilder(3, 5.0)
    b.on_trade(Trade(D0, 100.0, 10, "BUY"))
    b.on_trade(Trade(D0 + timedelta(seconds=30), 103.0, 4, "SELL"))
    closed = b.on_trade(Trade(D0 + timedelta(minutes=3), 106.0, 7, "BUY"))
    assert closed is not None and closed.closed
    assert closed.cells == {100.0: [4, 10]}
    assert (closed.volume, closed.delta, closed.cvd) == (14, 6, 6)
    assert b.live.cvd == 13                      # session CVD carries into the next bar


def test_roll_closes_quiet_bar():
    b = BarBuilder(1, 5.0)
    b.on_trade(Trade(D0, 100.0, 1, "BUY"))
    assert b.roll(D0 + timedelta(seconds=59)) is None
    assert b.roll(D0 + timedelta(minutes=1)).closed


def test_diagonal_imbalance_and_stack():
    # buy imbalance at p when ask[p] >= 3 * bid[p - row]
    b = bar(0, 100, 120, 100, 120, {100: [10, 5], 105: [2, 40], 110: [3, 30], 115: [4, 20]})
    buy, sell = b.imbalances(3.0, 1)
    assert buy == {105.0, 110.0, 115.0} and sell == set()
    assert b.stacked(buy, 3) == (105.0, 115.0)
    assert b.poc() == 105.0


def test_depth_refill_detected_when_bid_holds():
    d = DepthTracker()
    p = tick(D0, 100.0, 1000, bid=100.0, ask=100.1, bq=5000)
    d.on_tick(p, None)
    t = tick(D0, 100.0, 1400, bid=100.0, ask=100.1, bq=4800)
    assert d.on_tick(t, Trade(D0, 100.0, 400, "SELL")) == [(100.0, "BID")]
    t2 = tick(D0, 99.9, 1500, bid=99.9, ask=100.0, bq=900)
    assert d.on_tick(t2, Trade(D0, 100.0, 100, "SELL")) == []     # bid gave way: no refill
