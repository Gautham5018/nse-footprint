from app import costs
from app.config import Charges


def test_equity_intraday_round_trip():
    rt = costs.round_trip("EQ", 1000, 1010, 500, Charges())
    # brokerage capped ₹20×2, STT 0.025% of sell ₹5.05L ≈ ₹126, exchange ≈ ₹30
    assert 190 < rt < 230


def test_option_round_trip_flat_brokerage_and_stt_on_premium():
    rt = costs.round_trip("OPT", 20, 25, 1000, Charges())
    # ₹40 brokerage + STT 0.1% of ₹25,000 = ₹25 + exchange 0.035% of ₹45,000 ≈ ₹16 + GST
    assert 85 < rt < 100


def test_disabled_and_zero():
    assert costs.round_trip("EQ", 100, 101, 10, Charges(enabled=False)) == 0
    assert costs.round_trip("OPT", 1, 1, 0, Charges()) == 0
