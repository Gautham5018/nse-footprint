"""Configuration.

* Settings      — process settings from environment variables prefixed FP_ (Kite, auth, data dir, feed).
* StrategyConfig — every knob of the POC-break strategy, its exits, sizing, risk limits and charges. Defaults come
  from FP_ env vars; the live values are edited in the UI and stored in the app database, and the same dataclass
  drives the backtester, so a backtest and the live engine run the identical rules.

Exchange facts that change (lot sizes, tick sizes, strikes, expiries) are never hardcoded: they come from the
Kite instrument master at runtime (instruments.py).
"""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field, fields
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


# Allowed values for the enumerated settings (validated on every update from the UI or API).
CHOICES = {
    "setup": ("early_move", "zone_break"),
    "zone_level": ("va", "poc"),
    "direction": ("both", "long", "short"),
    "instrument": ("EQ", "OPT"),
    "stop_mode": ("extreme", "pct", "atr", "zone"),
    "eq_sizing": ("capital", "risk"),
    "opt_sizing": ("capital", "delta", "lots"),
    "opt_pricing": ("modelled", "kite"),
    "trail_mode": ("none", "r", "bars"),
    "universe": ("fno", "custom"),
}

# Human labels and groups for the UI form; order here is the order on screen.
SCHEMA = [
    ("Setup", [
        ("setup", "Setup (early_move = early move then POC break; zone_break = break out of the high-volume zone on volume)", "choice", list(CHOICES["setup"])),
        ("tf", "Signal timeframe (min)", "int", [1, 3, 5, 15]),
        ("early_bars", "Early window (first N candles)", "int", None),
        ("early_move_min_pct", "Early move at least (%)", "float", None),
        ("early_move_max_pct", "Early move at most (%)", "float", None),
        ("row_frac_pct", "Profile row size (% of price)", "float", None),
        ("direction", "Direction", "choice", list(CHOICES["direction"])),
        ("zone_level", "Zone break: level to break (va = value-area edge, poc = POC line)", "choice", list(CHOICES["zone_level"])),
        ("zone_va_pct", "Zone break: value area = share of the day's volume (%)", "float", None),
        ("zone_min_bars", "Zone break: candles that build the zone before a break counts", "int", None),
        ("zone_vol_mult", "Zone break: break candle volume ≥ × average of last N candles", "float", None),
        ("zone_vol_lookback", "Zone break: N candles for the volume average", "int", None),
    ]),
    ("Entry", [
        ("entry_start", "First entry at", "time", None),
        ("entry_end", "Last entry at", "time", None),
        ("min_bars_before_break", "Min candles before a break", "int", None),
        ("require_strong", "Require strong break candle", "bool", None),
        ("strong_body", "Strong: body ≥ fraction of range", "float", None),
        ("strong_close", "Strong: close in top/bottom fraction", "float", None),
        ("strong_range_mult", "Strong: range ≥ × median of last 6", "float", None),
        ("strong_vol_mult", "Strong: or volume ≥ × median of last 6", "float", None),
        ("one_trade_per_stock", "One trade per stock per day", "bool", None),
        ("ema_len", "EMA length (signal candles, carried over from previous days)", "int", None),
        ("short_ema_gap_pct", "Short: break candle closes ≥ % above EMA (0 = off)", "float", None),
        ("long_ema_gap_pct", "Long: break candle closes ≥ % below EMA (0 = off)", "float", None),
        ("short_ema_gap_max_pct", "Short: skip if break candle closes > % above EMA (0 = off)", "float", None),
        ("rank_weak_first", "Same-candle signals: weakest 5-day stock first", "bool", None),
        ("nifty_gate", "NIFTY gate: shorts only when NIFTY is below its open (longs: above)", "bool", None),
    ]),
    ("Stop & exits", [
        ("stop_mode", "Stop", "choice", list(CHOICES["stop_mode"])),
        ("stop_pct", "Stop % (pct mode)", "float", None),
        ("stop_atr_mult", "Stop × ATR(14) (atr mode)", "float", None),
        ("stop_buffer_pct", "Extra buffer beyond stop (%)", "float", None),
        ("stop_floor_pct", "Initial stop at least this far from entry (%, 0 = off)", "float", None),
        ("min_stop_pct", "Skip if stop closer than (%)", "float", None),
        ("max_stop_pct", "Skip if stop wider than (%)", "float", None),
        ("short_stop_on_close", "Short stop: exit only when a candle CLOSES beyond it", "bool", None),
        ("long_stop_on_close", "Long stop: exit only when a candle CLOSES beyond it", "bool", None),
        ("close_stop_safety_r", "Live: exchange safety SL beyond a close-stop (R)", "float", None),
        ("target_r", "Target (R, 0 = none)", "float", None),
        ("breakeven_r", "Move stop to entry at (R, 0 = off)", "float", None),
        ("trail_mode", "Trailing stop", "choice", list(CHOICES["trail_mode"])),
        ("trail_r", "Trail distance (R, r mode)", "float", None),
        ("trail_bars", "Trail behind last N candles (bars mode)", "int", None),
        ("square_off", "Square off at", "time", None),
    ]),
    ("Instrument & sizing", [
        ("instrument", "Trade with", "choice", list(CHOICES["instrument"])),
        ("eq_sizing", "Equity sizing", "choice", list(CHOICES["eq_sizing"])),
        ("eq_leverage", "Equity leverage (MIS)", "float", None),
        ("margin_per_trade", "Margin / premium per trade (₹)", "float", None),
        ("risk_per_trade", "Risk per trade (₹, risk sizing)", "float", None),
        ("opt_sizing", "Option sizing", "choice", list(CHOICES["opt_sizing"])),
        ("opt_lots", "Option lots (lots sizing)", "int", None),
        ("opt_roll_days", "Use next month if expiry within (days)", "int", None),
        ("opt_hard_stop_pct", "Option safety stop (premium −%)", "float", None),
        ("opt_max_premium", "Skip if one lot's premium is above (₹, 0 = off)", "float", None),
        ("opt_trail_act_pct", "Option trail starts when premium is up (%, 0 = off)", "float", None),
        ("opt_trail_keep_pct", "Option trail keeps this share of the peak gain (%)", "float", None),
        ("opt_max_stale_min", "Skip option if its last trade is older than (min, 0 = off)", "int", None),
        ("opt_pricing", "Backtest option prices", "choice", list(CHOICES["opt_pricing"])),
        ("iv_mult", "Backtest IV = realised vol ×", "float", None),
        ("iv_floor_pct", "Backtest IV floor (%)", "float", None),
        ("opt_slippage_pct", "Backtest option slippage per side (%)", "float", None),
        ("eq_slippage_pct", "Backtest equity slippage per side (%)", "float", None),
    ]),
    ("Risk limits", [
        ("capital", "Total capital (₹)", "float", None),
        ("max_open_positions", "Max open positions", "int", None),
        ("max_trades_per_day", "Max trades per day", "int", None),
        ("max_daily_loss", "Max daily loss (₹)", "float", None),
        ("max_consecutive_losses", "Stop after N losses in a row", "int", None),
    ]),
    ("Universe", [
        ("universe", "Stocks", "choice", list(CHOICES["universe"])),
        ("custom_symbols", "Custom list (comma separated)", "text", None),
        ("min_price", "Ignore stocks below (₹)", "float", None),
    ]),
]


@dataclass
class StrategyConfig:
    # setup
    tf: int = env("TF", 5)
    early_bars: int = env("EARLY_BARS", 6)
    early_move_min_pct: float = env("EARLY_MOVE_MIN_PCT", 1.5)
    early_move_max_pct: float = env("EARLY_MOVE_MAX_PCT", 10.0)
    row_frac_pct: float = env("ROW_FRAC_PCT", 0.05)
    direction: str = env("DIRECTION", "both")
    setup: str = env("SETUP", "early_move")
    zone_level: str = env("ZONE_LEVEL", "va")
    zone_va_pct: float = env("ZONE_VA_PCT", 70.0)
    zone_min_bars: int = env("ZONE_MIN_BARS", 6)
    zone_vol_mult: float = env("ZONE_VOL_MULT", 1.5)
    zone_vol_lookback: int = env("ZONE_VOL_LOOKBACK", 6)
    # entry
    entry_start: str = env("ENTRY_START", "09:20")
    entry_end: str = env("ENTRY_END", "11:00")
    min_bars_before_break: int = env("MIN_BARS_BEFORE_BREAK", 2)
    require_strong: bool = env("REQUIRE_STRONG", False)
    strong_body: float = env("STRONG_BODY", 0.6)
    strong_close: float = env("STRONG_CLOSE", 0.7)
    strong_range_mult: float = env("STRONG_RANGE_MULT", 1.3)
    strong_vol_mult: float = env("STRONG_VOL_MULT", 1.3)
    one_trade_per_stock: bool = env("ONE_TRADE_PER_STOCK", True)
    ema_len: int = env("EMA_LEN", 20)
    short_ema_gap_pct: float = env("SHORT_EMA_GAP_PCT", 0.75)
    long_ema_gap_pct: float = env("LONG_EMA_GAP_PCT", 0.0)
    short_ema_gap_max_pct: float = env("SHORT_EMA_GAP_MAX_PCT", 0.0)
    rank_weak_first: bool = env("RANK_WEAK_FIRST", False)
    nifty_gate: bool = env("NIFTY_GATE", False)
    # stop & exits
    stop_mode: str = env("STOP_MODE", "extreme")
    stop_pct: float = env("STOP_PCT", 1.0)
    stop_atr_mult: float = env("STOP_ATR_MULT", 1.5)
    stop_buffer_pct: float = env("STOP_BUFFER_PCT", 0.0)
    stop_floor_pct: float = env("STOP_FLOOR_PCT", 0.0)
    min_stop_pct: float = env("MIN_STOP_PCT", 0.5)
    max_stop_pct: float = env("MAX_STOP_PCT", 1.5)
    short_stop_on_close: bool = env("SHORT_STOP_ON_CLOSE", True)
    long_stop_on_close: bool = env("LONG_STOP_ON_CLOSE", False)
    close_stop_safety_r: float = env("CLOSE_STOP_SAFETY_R", 1.0)
    target_r: float = env("TARGET_R", 0.0)
    breakeven_r: float = env("BREAKEVEN_R", 0.0)
    trail_mode: str = env("TRAIL_MODE", "none")
    trail_r: float = env("TRAIL_R", 1.0)
    trail_bars: int = env("TRAIL_BARS", 3)
    square_off: str = env("SQUARE_OFF", "15:15")
    # instrument & sizing
    instrument: str = env("INSTRUMENT", "EQ")
    eq_sizing: str = env("EQ_SIZING", "capital")
    eq_leverage: float = env("EQ_LEVERAGE", 5.0)
    margin_per_trade: float = env("MARGIN_PER_TRADE", 25_000.0)
    risk_per_trade: float = env("RISK_PER_TRADE", 1_000.0)
    opt_sizing: str = env("OPT_SIZING", "capital")
    opt_lots: int = env("OPT_LOTS", 1)
    opt_roll_days: int = env("OPT_ROLL_DAYS", 3)
    opt_hard_stop_pct: float = env("OPT_HARD_STOP_PCT", 40.0)
    opt_max_premium: float = env("OPT_MAX_PREMIUM", 0.0)
    opt_trail_act_pct: float = env("OPT_TRAIL_ACT_PCT", 0.0)
    opt_trail_keep_pct: float = env("OPT_TRAIL_KEEP_PCT", 60.0)
    opt_max_stale_min: int = env("OPT_MAX_STALE_MIN", 0)
    opt_pricing: str = env("OPT_PRICING", "modelled")
    iv_mult: float = env("IV_MULT", 1.15)
    iv_floor_pct: float = env("IV_FLOOR_PCT", 25.0)
    opt_slippage_pct: float = env("OPT_SLIPPAGE_PCT", 0.5)
    eq_slippage_pct: float = env("EQ_SLIPPAGE_PCT", 0.02)
    # risk limits
    capital: float = env("CAPITAL", 100_000.0)
    max_open_positions: int = env("MAX_OPEN_POSITIONS", 4)
    max_trades_per_day: int = env("MAX_TRADES_PER_DAY", 8)
    max_daily_loss: float = env("MAX_DAILY_LOSS", 5_000.0)
    max_consecutive_losses: int = env("MAX_CONSECUTIVE_LOSSES", 4)
    # universe
    universe: str = env("UNIVERSE", "fno")
    custom_symbols: str = env("CUSTOM_SYMBOLS", "")
    min_price: float = env("MIN_PRICE", 50.0)

    def to_dict(self) -> dict:
        return asdict(self)

    def updated(self, changes: dict) -> "StrategyConfig":
        """New config with `changes` applied, coerced to each field's type and validated. Raises ValueError."""
        types = {f.name: f.type for f in fields(self)}
        d = self.to_dict()
        for k, v in (changes or {}).items():
            if k not in types:
                raise ValueError(f"unknown setting {k}")
            cur = d[k]
            try:
                if isinstance(cur, bool):
                    v = v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes", "on")
                elif isinstance(cur, int):
                    v = int(float(v))
                elif isinstance(cur, float):
                    v = float(v)
                else:
                    v = str(v).strip()
            except (TypeError, ValueError):
                raise ValueError(f"{k}: bad value {v!r}")
            d[k] = v
        cfg = StrategyConfig(**d)
        cfg.validate()
        return cfg

    def validate(self):
        for k, opts in CHOICES.items():
            if getattr(self, k) not in opts:
                raise ValueError(f"{k} must be one of {', '.join(opts)}")
        for k in ("entry_start", "entry_end", "square_off"):
            hm(getattr(self, k))
        if self.tf not in (1, 3, 5, 15):
            raise ValueError("tf must be 1, 3, 5 or 15")
        if not (1 <= self.early_bars <= 60):
            raise ValueError("early_bars must be 1–60")
        if self.early_move_min_pct < 0 or self.early_move_max_pct < self.early_move_min_pct:
            raise ValueError("early move range is invalid")
        if not (0.005 <= self.row_frac_pct <= 1):
            raise ValueError("row_frac_pct must be 0.005–1")
        if self.min_stop_pct < 0 or self.max_stop_pct <= self.min_stop_pct:
            raise ValueError("stop band is invalid")
        if self.eq_leverage <= 0 or self.eq_leverage > 5:
            raise ValueError("eq_leverage must be in (0, 5]")
        for k in ("margin_per_trade", "risk_per_trade", "capital", "max_daily_loss"):
            if getattr(self, k) <= 0:
                raise ValueError(f"{k} must be positive")
        for k in ("max_open_positions", "max_trades_per_day", "max_consecutive_losses", "opt_lots", "trail_bars"):
            if getattr(self, k) < 1:
                raise ValueError(f"{k} must be at least 1")
        if not (hm(self.entry_start) <= hm(self.entry_end) < hm(self.square_off)):
            raise ValueError("need entry_start ≤ entry_end < square_off")
        if not (2 <= self.ema_len <= 200):
            raise ValueError("ema_len must be 2–200")
        if self.short_ema_gap_pct < 0 or self.long_ema_gap_pct < 0 or self.close_stop_safety_r <= 0:
            raise ValueError("EMA gaps must be ≥ 0 and the safety R > 0")
        if self.short_ema_gap_max_pct < 0 or (self.short_ema_gap_max_pct and self.short_ema_gap_max_pct <= self.short_ema_gap_pct):
            raise ValueError("short EMA gap max must be 0 (off) or above the minimum gap")
        if not (30 <= self.zone_va_pct <= 95):
            raise ValueError("zone_va_pct must be 30–95")
        if not (2 <= self.zone_min_bars <= 60) or not (1 <= self.zone_vol_lookback <= 30) or self.zone_vol_mult < 0:
            raise ValueError("zone: min bars 2–60, volume lookback 1–30, volume multiple ≥ 0")
        if self.stop_mode == "zone" and self.setup != "zone_break":
            raise ValueError("stop_mode zone needs setup zone_break")
        if not (0 <= self.stop_floor_pct <= 5):
            raise ValueError("stop_floor_pct must be 0–5")
        if self.opt_trail_act_pct < 0 or not (0 < self.opt_trail_keep_pct < 100):
            raise ValueError("option trail: start % must be ≥ 0 and keep % between 1 and 99")
        if self.opt_max_premium < 0 or self.opt_max_stale_min < 0:
            raise ValueError("option premium cap and staleness must be ≥ 0")
        if not (0 < self.opt_hard_stop_pct <= 100):
            raise ValueError("opt_hard_stop_pct must be 1–100")

    def symbols(self) -> list[str]:
        return [s.strip().upper() for s in self.custom_symbols.split(",") if s.strip()]


# Named settings bundles. Applying one only changes strategy settings: it never switches paper → live.
PRESETS = {
    "frvp_pe_options": {
        "label": "FRVP PE options (buy ATM PE, % trail, ₹1L)",
        "note": "Chartink FRVP PE alerts, Dec 1–14 2026, real Kite 1-minute put prices: 26 trades taken, +₹60.1k net, "
                "PF 4.34 (all 31: +₹91.9k). Only 9 sessions and the trail was chosen on them — paper-trade first.",
        "changes": {
            "direction": "short", "tf": 5, "early_bars": 9, "early_move_min_pct": 0.0, "early_move_max_pct": 2.0,
            "entry_start": "09:20", "entry_end": "10:00", "one_trade_per_stock": True, "require_strong": False,
            "ema_len": 20, "short_ema_gap_pct": 0.75, "short_ema_gap_max_pct": 1.5, "rank_weak_first": True,
            "stop_mode": "extreme", "stop_buffer_pct": 0.0, "stop_floor_pct": 0.3, "min_stop_pct": 0.0,
            "max_stop_pct": 3.0, "short_stop_on_close": False, "target_r": 0.0, "breakeven_r": 0.0,
            "trail_mode": "none", "square_off": "15:15",
            "instrument": "OPT", "opt_sizing": "lots", "opt_lots": 1, "opt_max_premium": 33_000.0,
            "opt_trail_act_pct": 20.0, "opt_trail_keep_pct": 60.0, "opt_max_stale_min": 15, "opt_hard_stop_pct": 40.0,
            "opt_roll_days": 3, "opt_pricing": "kite", "opt_slippage_pct": 0.5,
            "capital": 100_000.0, "max_open_positions": 3, "max_trades_per_day": 10, "max_daily_loss": 5_000.0,
            "max_consecutive_losses": 10,
        },
    },
    "frvp_pe_final": {
        "label": "FRVP PE final (short, equity MIS, ₹1L)",
        "note": "Backtested on Chartink FRVP PE alerts 5 Nov–14 Dec 2026 (real candles): 94 trades, +₹26.7k net, "
                "PF 1.71 with zero slippage; +₹12.6k at 0.05%/side slippage. Paper-trade before going live.",
        "changes": {
            "direction": "short", "tf": 5, "early_bars": 9, "early_move_min_pct": 0.0, "early_move_max_pct": 2.0,
            "entry_start": "09:20", "entry_end": "10:00", "one_trade_per_stock": True, "require_strong": False,
            "ema_len": 20, "short_ema_gap_pct": 0.75, "short_ema_gap_max_pct": 1.5, "rank_weak_first": True,
            "stop_mode": "extreme", "stop_buffer_pct": 0.0, "stop_floor_pct": 0.3, "min_stop_pct": 0.0,
            "max_stop_pct": 3.0, "short_stop_on_close": False, "target_r": 0.0, "breakeven_r": 0.0,
            "trail_mode": "none", "square_off": "15:15",
            "instrument": "EQ", "eq_sizing": "risk", "risk_per_trade": 500.0, "eq_leverage": 5.0,
            "margin_per_trade": 100_000.0, "capital": 100_000.0, "max_open_positions": 3,
            "max_trades_per_day": 10, "max_daily_loss": 2_500.0, "max_consecutive_losses": 10,
        },
    },
}


def hm(s: str) -> tuple[int, int]:
    try:
        h, m = s.strip().split(":")
        h, m = int(h), int(m)
        assert 0 <= h < 24 and 0 <= m < 60
        return h, m
    except Exception:
        raise ValueError(f"bad time {s!r}, use HH:MM")


@dataclass(frozen=True)
class Charges:
    """Zerodha-style intraday charges, percent of turnover unless noted. Verify against the broker's charge sheet and
    override via env if they change."""
    enabled: bool = env("CHARGES_ENABLED", True)
    brokerage_per_order: float = env("BROKERAGE_PER_ORDER", 20.0)    # ₹ cap (equity) / flat (options)
    eq_brokerage_pct: float = env("EQ_BROKERAGE_PCT", 0.03)
    eq_stt_sell_pct: float = env("EQ_STT_SELL_PCT", 0.025)
    eq_exch_pct: float = env("EQ_EXCH_PCT", 0.00297)
    eq_stamp_buy_pct: float = env("EQ_STAMP_BUY_PCT", 0.003)
    opt_stt_sell_pct: float = env("OPT_STT_SELL_PCT", 0.1)          # on sell premium
    opt_exch_pct: float = env("OPT_EXCH_PCT", 0.03503)
    opt_stamp_buy_pct: float = env("OPT_STAMP_BUY_PCT", 0.003)
    sebi_pct: float = env("SEBI_PCT", 0.0001)
    gst_pct: float = env("GST_PCT", 18.0)


@dataclass(frozen=True)
class Settings:
    data_dir: str = env("DATA_DIR", "/data")
    feed: str = env("FEED", "kite")                       # kite | sim
    kite_api_key: str = env("KITE_API_KEY", "")
    kite_access_token: str = env("KITE_ACCESS_TOKEN", "")  # dev override; normally read from the trading agent DB
    nta_database_url: str = env("NTA_DATABASE_URL", "")    # read-only: reuse nse-trading-agent's daily Kite login
    history_days: int = env("HISTORY_DAYS", 183)           # backtest data kept (5-minute candles)
    history_tf: int = env("HISTORY_TF", 5)
    rate_per_sec: float = env("KITE_RATE_PER_SEC", 2.5)
    stock_depth: bool = env("STOCK_DEPTH", True)          # stream stocks in FULL mode (bid/ask) for fills + slippage    # historical API calls per second (Kite limit is 3)
    app_username: str = env("APP_USERNAME", "gautham")
    app_password_hash: str = env("APP_PASSWORD_HASH", "")  # sha256 hex of the password
    session_secret: str = env("SESSION_SECRET", "dev-secret-change-me")
    charges: Charges = field(default_factory=Charges)


settings = Settings()
