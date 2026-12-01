from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

try:
    import winsound
except ImportError:  # pragma: no cover - non-Windows safe fallback
    winsound = None


def play_user_alert_beep(frequency_hz: int = 900, duration_ms: int = 180) -> None:
    """Play a short, non-intrusive beep for user-triggered manual alerts."""
    if winsound is None:
        return

    try:
        winsound.Beep(frequency_hz, duration_ms)
    except Exception:
        pass


def play_pattern_alert_beep(frequency_hz: int = 1400, duration_ms: int = 220) -> None:
    """Play a distinct, slightly sharper beep for final pattern alerts."""
    if winsound is None:
        return

    try:
        winsound.Beep(frequency_hz, duration_ms)
    except Exception:
        pass


def play_alert_beep(frequency_hz: int = 900, duration_ms: int = 180) -> None:
    """Backward-compatible alias for user alerts."""
    play_user_alert_beep(frequency_hz=frequency_hz, duration_ms=duration_ms)


@dataclass(frozen=True)
class UserAlertConfig:
    symbol: str
    trigger_price: float | None = None
    direction: str = "down"
    label: str = "user target"
    enabled: bool = True
    resistance: float | None = None
    support: float | None = None
    previous_close_reversal: bool = False

    def match_key(self) -> str:
        return f"{self.symbol.upper()}::{self.label}"


class UserInitiatedPriceAlertManager:
    """Independent price-based alert watcher.

    This runs alongside pattern engines and is intended for manual user requests
    such as: "alert me when SENSEX reaches 80500".
    """

    def __init__(
        self,
        alerts: Iterable[dict[str, Any]] | None = None,
        config_path: str | Path | None = None,
    ) -> None:
        self._alerts: dict[str, UserAlertConfig] = {}
        self._triggered: set[str] = set()
        self._config_path: Path | None = None
        self._previous_close: dict[str, float] = {}
        self._reversal_zone: dict[str, str] = {}
        self._reversal_active: dict[str, bool] = {}
        self._condensing_fired: set[str] = set()

        if config_path is not None:
            self.load_from_file(config_path)
        else:
            for alert in alerts or []:
                config = self._coerce_alert(alert)
                if config is not None:
                    self._alerts[config.match_key()] = config

    @staticmethod
    def _optional_price(value: Any) -> float | None:
        if value in (None, ""):
            return None
        try:
            parsed = float(value)
            return parsed if parsed > 0 else None
        except TypeError, ValueError:
            return None

    @staticmethod
    def _coerce_alert(alert: dict[str, Any]) -> UserAlertConfig | None:
        if not isinstance(alert, dict):
            return None

        symbol = str(alert.get("symbol", "")).strip().upper()
        if not symbol:
            return None

        trigger_price = UserInitiatedPriceAlertManager._optional_price(
            alert.get("trigger_price")
        )
        resistance = UserInitiatedPriceAlertManager._optional_price(
            alert.get("resistance")
        )
        support = UserInitiatedPriceAlertManager._optional_price(alert.get("support"))
        direction = str(alert.get("direction", "")).strip().lower()
        if direction not in {"up", "down", "both"}:
            direction = "both" if trigger_price is None else "down"

        label = str(alert.get("label") or "user target").strip() or "user target"
        enabled = bool(alert.get("enabled", True))
        previous_close_reversal = bool(alert.get("previous_close_reversal", False))

        if (
            trigger_price is None
            and resistance is None
            and support is None
            and not previous_close_reversal
        ):
            return None

        return UserAlertConfig(
            symbol=symbol,
            trigger_price=trigger_price,
            direction=direction,
            label=label,
            enabled=enabled,
            resistance=resistance,
            support=support,
            previous_close_reversal=previous_close_reversal,
        )

    def register(
        self,
        symbol: str,
        trigger_price: float | None = None,
        direction: str = "down",
        label: str = "user target",
        resistance: float | None = None,
        support: float | None = None,
        previous_close_reversal: bool = False,
    ) -> None:
        config = UserAlertConfig(
            symbol=str(symbol).strip().upper(),
            trigger_price=None if trigger_price is None else float(trigger_price),
            direction=str(direction).strip().lower(),
            label=str(label).strip() or "user target",
            enabled=True,
            resistance=resistance,
            support=support,
            previous_close_reversal=previous_close_reversal,
        )
        self._alerts[config.match_key()] = config

    def load_from_file(self, path: str | Path) -> int:
        resolved = Path(path)
        self._config_path = resolved

        if not resolved.exists():
            self._alerts.clear()
            self._triggered.clear()
            return 0

        try:
            content = resolved.read_text(encoding="utf-8")
            payload = json.loads(content)
        except OSError, ValueError, TypeError:
            return 0

        entries: Any
        if isinstance(payload, dict):
            entries = payload.get("alerts", payload.get("watch_list", []))
        else:
            entries = payload

        if not isinstance(entries, list):
            return 0

        alerts: dict[str, UserAlertConfig] = {}
        for entry in entries:
            config = self._coerce_alert(entry)
            if config is not None:
                alerts[config.match_key()] = config

        self._alerts = alerts
        self._triggered.clear()
        return len(self._alerts)

    def reload_from_file(self, path: str | Path) -> int:
        return self.load_from_file(path)

    def process_price(self, symbol: str, current_price: float) -> None:
        """Process manual targets and bidirectional previous-close reversals."""
        if current_price is None:
            return

        symbol = str(symbol).strip().upper()
        for config in self._alerts.values():
            if not config.enabled or config.symbol != symbol:
                continue

            key = config.match_key()

            if config.trigger_price is not None and key not in self._triggered:
                if (
                    config.direction in {"down", "both"}
                    and current_price <= config.trigger_price
                ):
                    self._fire(config, current_price)
                elif (
                    config.direction in {"up", "both"}
                    and current_price >= config.trigger_price
                ):
                    self._fire(config, current_price)

            if config.resistance is not None and key not in self._triggered:
                if current_price >= config.resistance:
                    self._fire_level(
                        config, current_price, "RESISTANCE", config.resistance
                    )
            if config.support is not None and key not in self._triggered:
                if current_price <= config.support:
                    self._fire_level(config, current_price, "SUPPORT", config.support)

    def process_candles(self, symbol: str, candles: Iterable[Any]) -> None:
        """Detect six 5-minute candles condensed within 0.009%, followed by a 0.01% reversal."""
        symbol = str(symbol).strip().upper()
        recent = list(candles)[-7:] if candles is not None else []
        if len(recent) < 7:
            return

        body = recent[:6]
        latest = recent[-1]
        highs = [float(getattr(c, "high", getattr(c, "close", 0.0))) for c in body]
        lows = [float(getattr(c, "low", getattr(c, "close", 0.0))) for c in body]
        if not highs or not lows or max(highs) <= 0 or min(lows) <= 0:
            return

        peak_low = min(lows)
        peak_range_pct = (max(highs) - peak_low) / max(abs(peak_low), 1.0) * 100.0
        if peak_range_pct > 0.009:
            return

        first_close = float(getattr(body[0], "close", getattr(body[0], "ltp", 0.0)))
        latest_close = float(getattr(latest, "close", getattr(latest, "ltp", 0.0)))
        if first_close <= 0 or latest_close <= 0:
            return

        distance_pct = (latest_close - first_close) / first_close * 100.0
        if abs(distance_pct) < 0.01:
            return

        direction = "UP" if distance_pct > 0 else "DOWN"
        for config in self._alerts.values():
            if not config.enabled or config.symbol != symbol:
                continue
            key = f"{config.match_key()}::CONDENSING::{direction}"
            if key in self._condensing_fired:
                continue
            self._condensing_fired.add(key)
            self._fire_condensing(config, latest_close, direction, abs(distance_pct))

    def process_snapshot(self, symbol: str, snapshot: Any) -> None:
        if snapshot is None:
            return

        price = getattr(snapshot, "ltp", None)
        previous_close = getattr(snapshot, "previous_close", None)
        if price is None:
            try:
                price = float(snapshot.get("ltp", 0.0))
                previous_close = snapshot.get("previous_close", previous_close)
            except Exception:
                return

        symbol = str(symbol).strip().upper()
        current_price = float(price)

        if previous_close is not None:
            try:
                close = float(previous_close)
                if close > 0:
                    self._previous_close[symbol] = close
            except TypeError, ValueError:
                pass

        close = self._previous_close.get(symbol)
        if close:
            change_pct = (current_price - close) / close * 100.0
            if change_pct >= 0.5:
                self._reversal_active[symbol] = True
                zone = "UP"
            elif change_pct <= -0.5:
                self._reversal_active[symbol] = True
                zone = "DOWN"
            else:
                zone = "NEUTRAL"

            prior_zone = self._reversal_zone.get(symbol)
            if prior_zone is not None and prior_zone != zone:
                if zone == "NEUTRAL" or not self._reversal_active.get(symbol, False):
                    pass
                else:
                    for config in self._alerts.values():
                        if (
                            config.enabled
                            and config.symbol == symbol
                            and config.previous_close_reversal
                        ):
                            self._fire_reversal(
                                config, close, current_price, prior_zone, zone
                            )
            if zone != "NEUTRAL":
                self._reversal_zone[symbol] = zone

        self.process_price(symbol, current_price)

    def _fire_reversal(
        self,
        alert: UserAlertConfig,
        previous_close: float,
        current_price: float,
        from_zone: str,
        to_zone: str,
    ) -> None:
        key = f"{alert.match_key()}::REVERSAL::{to_zone}"
        if key in self._triggered:
            return
        self._triggered.add(key)
        play_user_alert_beep()
        print("\n" + "=" * 60)
        print("AIMIOS USER INITIATED ALERT")
        print("=" * 60)
        print(f"SYMBOL     : {alert.symbol}")
        print(f"TYPE       : PREVIOUS-CLOSE REVERSAL")
        print(f"PREV CLOSE : {previous_close:.2f}")
        print(f"CURRENT    : {current_price:.2f}")
        print(f"FROM ZONE  : {from_zone}")
        print(f"TO ZONE    : {to_zone}")
        print(f"LABEL      : {alert.label}")
        print("SOURCE     : USER CONFIG")
        print("=" * 60 + "\n")

    def _fire_level(
        self,
        alert: UserAlertConfig,
        current_price: float,
        level_name: str,
        level: float,
    ) -> None:
        key = f"{alert.match_key()}::{level_name}"
        if key in self._triggered:
            return
        self._triggered.add(key)
        play_user_alert_beep()
        print("\n" + "=" * 60)
        print("AIMIOS USER INITIATED ALERT")
        print("=" * 60)
        print(f"SYMBOL     : {alert.symbol}")
        print(f"TYPE       : {level_name}")
        print(f"LEVEL      : {level:.2f}")
        print(f"CURRENT    : {current_price:.2f}")
        print(f"LABEL      : {alert.label}")
        print("SOURCE     : USER CONFIG")
        print("=" * 60 + "\n")

    def _fire_condensing(
        self,
        alert: UserAlertConfig,
        current_price: float,
        direction: str,
        distance_pct: float,
    ) -> None:
        play_user_alert_beep()
        print("\n" + "=" * 60)
        print("AIMIOS USER INITIATED ALERT")
        print("=" * 60)
        print(f"SYMBOL     : {alert.symbol}")
        print("TYPE       : 6-CANDLE CONDENSING BREAK")
        print(f"DIRECTION  : {direction}")
        print(f"MOVE       : {distance_pct:.4f}%")
        print(f"CURRENT    : {current_price:.2f}")
        print(f"LABEL      : {alert.label}")
        print("SOURCE     : USER CONFIG")
        print("=" * 60 + "\n")

    def _fire(self, alert: UserAlertConfig, current_price: float) -> None:
        key = alert.match_key()
        if key in self._triggered:
            return
        self._triggered.add(key)
        play_user_alert_beep()
        print("\n" + "=" * 60)
        print("AIMIOS USER INITIATED ALERT")
        print("=" * 60)
        print(f"SYMBOL     : {alert.symbol}")
        print(
            f"TARGET     : {alert.trigger_price:.2f}"
            if alert.trigger_price is not None
            else "TARGET     : "
        )
        print(f"CURRENT    : {current_price:.2f}")
        print(f"DIRECTION  : {alert.direction.upper()}")
        print(f"LABEL      : {alert.label}")
        print("SOURCE     : USER CONFIG")
        print("=" * 60 + "\n")
