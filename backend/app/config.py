"""Configuration. Every value is overridable via environment variables prefixed FP_.

Exchange facts that change (lot sizes, tick sizes, expiries) are never hardcoded: they come from the
Kite instrument master at runtime (instruments.py).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def env(name: str, default):
    raw = os.getenv(f"FP_{name}")
    if raw is None:
        return default
    if isinstance(default, bool):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(default, (list, tuple)):
        return [x.strip() for x in raw.split(",") if x.strip()]
    return type(default)(raw)


@dataclass(frozen=True)
class FlowConfig:
    """Order-flow thresholds used by the footprint builder and the strategies."""
    imbalance_ratio: float = env("IMBALANCE_RATIO", 3.0)        # diagonal ask/bid ratio
    imbalance_min_vol: int = env("IMBALANCE_MIN_VOL", 1)          # minimum aggressive volume in the cell (units)
    # aggressive side must also be >= this fraction of the bar's mean row volume (filters thin-cell noise)
    imbalance_min_frac: float = env("IMBALANCE_MIN_FRAC", 0.5)
    stacked_rows: int = env("STACKED_ROWS", 3)                    # consecutive imbalance rows
    absorption_bars: int = env("ABSORPTION_BARS", 3)
    absorption_mult: float = env("ABSORPTION_MULT", 2.5)         # zone aggressive vol vs mean row vol
    absorption_min_refills: int = env("ABSORPTION_MIN_REFILLS", 2)
    divergence_lookback: int = env("DIVERGENCE_LOOKBACK", 10)
    exhaustion_frac: float = env("EXHAUSTION_FRAC", 0.15)
    breakout_delta_mult: float = env("BREAKOUT_DELTA_MULT", 2.0)
    breakout_vol_mult: float = env("BREAKOUT_VOL_MULT", 1.5)
    opening_range_min: int = env("OPENING_RANGE_MIN", 15)
    min_stop_rows: int = env("MIN_STOP_ROWS", 2)
    max_stop_rows: int = env("MAX_STOP_ROWS", 12)
    t1_r: float = env("T1_R", 1.5)
    t2_r: float = env("T2_R", 3.0)
    require_oi_agreement: bool = env("REQUIRE_OI_AGREEMENT", False)


@dataclass(frozen=True)
class RiskConfig:
    capital: float = env("CAPITAL", 100_000.0)
    risk_per_trade: float = env("RISK_PER_TRADE", 2_000.0)       # rupees at stop
    max_daily_loss: float = env("MAX_DAILY_LOSS", 5_000.0)       # rupees, realised + open
    max_open_positions: int = env("MAX_OPEN_POSITIONS", 2)
    max_trades_per_day: int = env("MAX_TRADES_PER_DAY", 6)
    max_consecutive_losses: int = env("MAX_CONSECUTIVE_LOSSES", 3)
    equity_leverage: float = env("EQUITY_LEVERAGE", 5.0)          # MIS cap for share sizing
    no_entries_before: str = env("NO_ENTRIES_BEFORE", "09:20")
    no_entries_after: str = env("NO_ENTRIES_AFTER", "14:45")
    square_off_at: str = env("SQUARE_OFF_AT", "15:15")
    slippage_ticks: int = env("SLIPPAGE_TICKS", 1)
    stop_limit_buffer_pct: float = env("STOP_LIMIT_BUFFER_PCT", 0.5)
    # ---- charges (percent of turnover unless noted); P&L is booked NET of these ----
    charges_enabled: bool = env("CHARGES_ENABLED", True)
    brokerage_per_order: float = env("BROKERAGE_PER_ORDER", 20.0)  # ₹, capped
    brokerage_pct: float = env("BROKERAGE_PCT", 0.03)
    fut_stt_sell_pct: float = env("FUT_STT_SELL_PCT", 0.05)       # from 1-Apr-2026
    eq_stt_sell_pct: float = env("EQ_STT_SELL_PCT", 0.025)         # equity intraday
    fut_exch_pct: float = env("FUT_EXCH_PCT", 0.00173)
    eq_exch_pct: float = env("EQ_EXCH_PCT", 0.00297)
    fut_stamp_buy_pct: float = env("FUT_STAMP_BUY_PCT", 0.002)
    eq_stamp_buy_pct: float = env("EQ_STAMP_BUY_PCT", 0.003)
    sebi_pct: float = env("SEBI_PCT", 0.0001)
    gst_pct: float = env("GST_PCT", 18.0)
    # stop distance must be >= this multiple of round-trip charges per unit, else the trade is skipped
    min_r_to_cost: float = env("MIN_R_TO_COST", 3.0)
    # 1-lot (unsplittable) positions at T1: EXIT books the whole 1.5R; BREAKEVEN keeps the old behaviour
    single_lot_t1: str = env("SINGLE_LOT_T1", "EXIT")


@dataclass(frozen=True)
class Settings:
    data_dir: str = env("DATA_DIR", "/data")
    feed: str = env("FEED", "kite")                       # kite | replay | sim
    replay_date: str = env("REPLAY_DATE", "")             # YYYY-MM-DD for FEED=replay
    replay_speed: float = env("REPLAY_SPEED", 10.0)
    kite_api_key: str = env("KITE_API_KEY", "")
    kite_api_secret: str = env("KITE_API_SECRET", "")
    kite_access_token: str = env("KITE_ACCESS_TOKEN", "")  # dev override; normally read from the trading agent DB
    nta_database_url: str = env("NTA_DATABASE_URL", "")    # read-only: reuse nse-trading-agent's daily Kite login
    index_futures: list = field(default_factory=lambda: env("INDEX_FUTURES", ["NIFTY", "BANKNIFTY"]))
    stocks: list = field(default_factory=lambda: env("STOCKS", ["RELIANCE", "HDFCBANK", "ICICIBANK", "INFY", "SBIN"]))
    row_sizes: str = env("ROW_SIZES", "NIFTY=5,BANKNIFTY=10")   # others: auto from price and tick size
    timeframes: list = field(default_factory=lambda: [int(x) for x in env("TIMEFRAMES", ["1", "3", "5", "15"])])
    strategy_tf: int = env("STRATEGY_TF", 3)
    enabled_setups: list = field(default_factory=lambda: env(
        "SETUPS", ["ABSORPTION", "STACKED_IMBALANCE", "DELTA_DIVERGENCE", "EXHAUSTION", "INITIATIVE_BREAKOUT"]))
    app_username: str = env("APP_USERNAME", "gautham")
    app_password_hash: str = env("APP_PASSWORD_HASH", "")  # sha256 hex of the password
    session_secret: str = env("SESSION_SECRET", "dev-secret-change-me")
    flow: FlowConfig = field(default_factory=FlowConfig)
    risk: RiskConfig = field(default_factory=RiskConfig)

    def row_size_override(self, name: str) -> float | None:
        for part in self.row_sizes.split(","):
            if "=" in part:
                k, v = part.split("=", 1)
                if k.strip().upper() == name.upper():
                    return float(v)
        return None


settings = Settings()
