from datetime import datetime
from types import SimpleNamespace

from aimios.engines.h1v1h2h3 import DayExtremeH1V1H2H3Detector


def candle(ts: str, high: float, low: float) -> SimpleNamespace:
    return SimpleNamespace(
        timestamp=datetime.strptime(ts, "%H:%M"),
        high=high,
        low=low,
        close=(high + low) / 2,
    )


def test_day_high_setup_does_not_require_point5_percent_trigger() -> None:
    detector = DayExtremeH1V1H2H3Detector(min_wait_minutes=0)
    candles = [
        candle("09:15", 10050.0, 9980.0),
        candle("09:20", 10020.0, 9990.0),
        candle("09:25", 10015.0, 9992.0),
        candle("09:30", 10044.0, 9989.0),
        candle("09:35", 10010.0, 9991.0),
    ]

    alerts = detector.process_candle(
        "NIFTY", candles[-1], candles, day_high=10050.0, day_low=9980.0
    )

    assert any(alert["trigger_type"] == "day_high" for alert in alerts)
    assert any(alert["direction"] == "CE" for alert in alerts)


def test_day_low_setup_uses_day_low_as_h1() -> None:
    detector = DayExtremeH1V1H2H3Detector(min_wait_minutes=0)
    candles = [
        candle("09:15", 10020.0, 9900.0),
        candle("09:20", 9915.0, 9890.0),
        candle("09:25", 9908.0, 9895.0),
        candle("09:30", 9910.0, 9892.0),
        candle("09:35", 9920.0, 9905.0),
        candle("09:40", 9912.0, 9893.0),
    ]

    alerts = detector.process_candle(
        "SENSEX", candles[-1], candles, day_high=10020.0, day_low=9890.0
    )

    pe_alerts = [alert for alert in alerts if alert["direction"] == "PE"]
    assert pe_alerts
    assert pe_alerts[0]["h1"] == 9890.0


def test_duplicate_setup_key_is_emitted_only_once() -> None:
    detector = DayExtremeH1V1H2H3Detector(min_wait_minutes=0)
    candles = [
        candle("09:15", 10050.0, 9980.0),
        candle("09:20", 10020.0, 9990.0),
        candle("09:25", 10015.0, 9992.0),
        candle("09:30", 10044.0, 9989.0),
        candle("09:35", 10010.0, 9991.0),
    ]

    first = detector.process_candle("NIFTY", candles[-1], candles, day_high=10050.0)
    second = detector.process_candle("NIFTY", candles[-1], candles, day_high=10050.0)

    assert first
    assert second == []
