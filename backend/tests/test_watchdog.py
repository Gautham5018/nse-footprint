from datetime import datetime, timedelta

from app.config import IST
from tests.helpers import NIFTY, STOCK, settings, tick


def test_watchdog_restarts_only_when_ticks_stop_in_market_hours(tmp_path, monkeypatch):
    from app.config import settings as live_settings
    object.__setattr__(live_settings, "data_dir", str(tmp_path))     # app.main opens its store at import; keep it off /data
    from app.engine import Engine
    from app.main import Supervisor
    from app.store import Store
    e = Engine(settings(tmp_path), Store(str(tmp_path / "w.db")))
    e.set_instruments([NIFTY, STOCK])
    sup = Supervisor(e)
    exits = []
    sup._exit = lambda code: exits.append(code)
    now = datetime(2026, 12, 3, 11, 0, tzinfo=IST)            # Thursday, market hours
    e.on_ticks([tick(now - timedelta(seconds=60), 24200.0, 1000)])
    assert sup._watchdog(now) is False and not exits           # fresh tick
    assert sup._watchdog(now + timedelta(minutes=5)) is True and exits == [3]   # 5 min silent
    assert sup._watchdog(datetime(2026, 12, 3, 16, 0, tzinfo=IST)) is False    # after hours
    assert sup._watchdog(datetime(2026, 12, 5, 11, 0, tzinfo=IST)) is False    # Saturday
