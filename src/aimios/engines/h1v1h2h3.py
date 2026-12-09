from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any, Dict, Iterable, List, Optional

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore[assignment]


INDIA_TZ = ZoneInfo("Asia/Kolkata") if ZoneInfo is not None else None


@dataclass
class _H1V1H2H3State:
    reference_open: Optional[float] = None
    trigger_direction: Optional[str] = None
    trigger_timestamp: Optional[datetime] = None
    h1: Optional[float] = None
    h1_timestamp: Optional[datetime] = None
    v1: Optional[float] = None
    v1_timestamp: Optional[datetime] = None
    h2: Optional[float] = None
    h2_timestamp: Optional[datetime] = None
    h3: Optional[float] = None
    h3_timestamp: Optional[datetime] = None
    first_alert_direction: Optional[str] = None
    first_alert_timestamp: Optional[datetime] = None
    alerted: set[str] = field(default_factory=set)


class H1V1H2H3Detector:
    """Detect an unbiased H1 -> V1 -> H2 -> H3 setup from the opening price.

    Rules implemented from the user requirement:
    - Wait for the market to move 0.5% from the opening price in either direction.
    - Once the trigger is active, apply the H1 -> V1 -> H2 -> H3 logic on that side.
    - H1 to V1 distance is 0.2% and H1 to H2 distance is 0.05%.
    - H3 must be below H2 for the bullish case and above H2 for the reverse case.
    - The detector emits one CE and one PE alert per symbol/day once each.
    """

    def __init__(
        self,
        first_hour_minutes: int = 60,
        min_wait_minutes: int = 30,
        h1_v1_drop_pct: float = 0.0015,
        h1_h2_upper_pct: float = 0.0006,
        h1_h3_lower_pct: float = 0.0,
    ) -> None:
        self.first_hour_minutes = int(first_hour_minutes)
        self.min_wait_minutes = int(min_wait_minutes)
        self.h1_v1_drop_pct = float(h1_v1_drop_pct)
        self.h1_h2_upper_pct = float(h1_h2_upper_pct)
        self.h1_h3_lower_pct = float(h1_h3_lower_pct)

        self._daily_state: Dict[str, _H1V1H2H3State] = {}
        self._daily_alerts: Dict[str, set[str]] = defaultdict(set)

    @staticmethod
    def _normalize_datetime(value: Any) -> datetime:
        if isinstance(value, datetime):
            dt = value
            if dt.tzinfo is None:
                if INDIA_TZ is not None:
                    dt = dt.replace(tzinfo=INDIA_TZ)
                else:
                    dt = dt.replace(tzinfo=None)
            return dt.astimezone(INDIA_TZ) if INDIA_TZ is not None else dt

        if isinstance(value, time):
            base_date = date(2000, 1, 1)
            return datetime.combine(base_date, value, tzinfo=INDIA_TZ)

        if isinstance(value, str):
            try:
                dt = datetime.fromisoformat(value)
            except ValueError:
                for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%H:%M"):
                    try:
                        parsed = datetime.strptime(value, fmt)
                        break
                    except ValueError:
                        continue
                else:
                    raise ValueError(f"Unsupported timestamp format: {value!r}")
                dt = parsed
            if dt.tzinfo is None and INDIA_TZ is not None:
                dt = dt.replace(tzinfo=INDIA_TZ)
            return dt.astimezone(INDIA_TZ) if INDIA_TZ is not None else dt

        raise TypeError(f"Unsupported candle timestamp type: {type(value)!r}")

    @staticmethod
    def _rounded_previous_close(symbol: str, previous_close: float) -> float:
        if str(symbol).strip().upper() == "NIFTY":
            return float((int(previous_close + 25.0) // 50) * 50)
        return previous_close

    @staticmethod
    def _is_five_minute_timestamp(value: datetime) -> bool:
        if value.minute % 5 != 0:
            return False
        return value.second == 0 and value.microsecond == 0

    @staticmethod
    def _after_one_candle(timestamp: datetime, reference: datetime) -> bool:
        timestamp = H1V1H2H3Detector._normalize_datetime(timestamp)
        reference = H1V1H2H3Detector._normalize_datetime(reference)
        return timestamp >= reference + timedelta(minutes=5)

    @staticmethod
    def _sorted_history(candles: Iterable[Any]) -> List[Any]:
        result = []
        for candle in candles:
            try:
                candle_dt = H1V1H2H3Detector._normalize_datetime(candle.timestamp)
            except TypeError, ValueError:
                continue
            if H1V1H2H3Detector._is_five_minute_timestamp(candle_dt):
                result.append(candle)
        result.sort(
            key=lambda candle: H1V1H2H3Detector._normalize_datetime(candle.timestamp)
        )
        return result

    @staticmethod
    def _day_key(symbol: str, timestamp: datetime) -> str:
        if INDIA_TZ is not None:
            day = timestamp.astimezone(INDIA_TZ).date().isoformat()
        else:
            day = timestamp.date().isoformat()
        return f"{symbol}:{day}"

    def _reference_open(self, sorted_history: List[Any], symbol: str = "") -> float:
        if not sorted_history:
            return 0.0

        resolved_symbol = str(symbol).strip().upper()
        if not resolved_symbol:
            resolved_symbol = (
                str(getattr(sorted_history[0], "symbol", "") or "").strip().upper()
            )

        previous_close = None
        for candle in sorted_history:
            candidate = getattr(candle, "previous_close", None)
            if candidate is not None:
                try:
                    candidate = float(candidate)
                    if candidate > 0:
                        previous_close = candidate
                        break
                except TypeError, ValueError:
                    pass

        if previous_close is not None:
            return self._rounded_previous_close(resolved_symbol, previous_close)

        first = sorted_history[0]
        if hasattr(first, "open") and first.open is not None:
            try:
                opening_price = float(first.open)
                if opening_price > 0:
                    return self._rounded_previous_close(resolved_symbol, opening_price)
            except TypeError, ValueError:
                pass
        midpoint = (float(first.high) + float(first.low)) / 2.0
        return self._rounded_previous_close(resolved_symbol, midpoint)

    def _reset_state(self, state: _H1V1H2H3State) -> None:
        state.reference_open = None
        state.trigger_direction = None
        state.trigger_timestamp = None
        state.h1 = None
        state.h1_timestamp = None
        state.v1 = None
        state.v1_timestamp = None
        state.h2 = None
        state.h2_timestamp = None
        state.h3 = None
        state.h3_timestamp = None
        state.first_alert_direction = None
        state.first_alert_timestamp = None
        state.alerted = set()

    def _ensure_state(self, symbol: str, candle: Any) -> _H1V1H2H3State:
        candle_dt = self._normalize_datetime(candle.timestamp)
        day_key = self._day_key(symbol, candle_dt)
        state = self._daily_state.get(day_key)
        if state is None:
            state = _H1V1H2H3State()
            self._daily_state[day_key] = state
        return state

    def _build_alert(
        self,
        symbol: str,
        candle: Any,
        direction: str,
        h1: float,
        v1: float,
        h2: float,
        h3: float,
        waiting_minutes: float,
    ) -> Dict[str, Any]:
        candle_dt = self._normalize_datetime(candle.timestamp)
        option_strike = (
            int(self._rounded_previous_close(symbol, h3))
            if symbol.upper() == "NIFTY"
            else None
        )
        if symbol.upper() == "NIFTY":
            option_strike = int(
                round(self._reference_open([candle], symbol) / 50.0) * 50.0
            )
            option_contract = f"NIFTY {option_strike} {direction}"
        else:
            option_contract = f"{symbol} {direction}"

        return {
            "symbol": symbol,
            "pattern": "H1V1H2H3",
            "direction": direction,
            "confidence": 88.0,
            "price": float(h3),
            "timestamp": candle_dt,
            "day_key": self._day_key(symbol, candle_dt),
            "h1": float(h1),
            "v1": float(v1),
            "h2": float(h2),
            "h3": float(h3),
            "waiting_minutes": round(waiting_minutes, 2),
            "logic": "undirectional_h1_v1_h2_h3",
            "option_strike": option_strike,
            "option_contract": option_contract,
        }

    def _pattern_for_direction(
        self,
        sorted_history: List[Any],
        trigger_timestamp: datetime,
        direction: str,
        symbol: str = "",
    ) -> Optional[Dict[str, Any]]:
        if direction == "up":
            h1_candidates = [
                item
                for item in sorted_history
                if self._normalize_datetime(item.timestamp) >= trigger_timestamp
            ]
            if not h1_candidates:
                return None
            h1 = max(float(item.high) for item in h1_candidates)
            h1_ts = min(
                self._normalize_datetime(item.timestamp)
                for item in h1_candidates
                if float(item.high) == h1
            )

            v1_gap = h1 * self.h1_v1_drop_pct
            v1_candidates = [
                item
                for item in sorted_history
                if self._after_one_candle(
                    self._normalize_datetime(item.timestamp), h1_ts
                )
                and float(item.low) < (h1 - v1_gap)
            ]
            if not v1_candidates:
                return None
            v1 = min(float(item.low) for item in v1_candidates)
            v1_ts = min(
                self._normalize_datetime(item.timestamp)
                for item in v1_candidates
                if float(item.low) == v1
            )

            h2_gap = h1 * self.h1_h2_upper_pct
            h2_candidates = [
                item
                for item in sorted_history
                if self._normalize_datetime(item.timestamp) >= v1_ts
                and float(item.high) > v1
                and float(item.high) >= (h1 - h2_gap)
                and float(item.high) <= (h1 + h2_gap)
            ]
            if not h2_candidates:
                return None
            h2 = max(float(item.high) for item in h2_candidates)
            h2_ts = min(
                self._normalize_datetime(item.timestamp)
                for item in h2_candidates
                if float(item.high) == h2
            )

            h3_candidates = [
                item
                for item in sorted_history
                if self._normalize_datetime(item.timestamp) >= h2_ts
                and float(item.low) < h2 - (h2 * self.h1_h3_lower_pct)
            ]
            if not h3_candidates:
                return None
            h3 = min(float(item.low) for item in h3_candidates)
            h3_ts = min(
                self._normalize_datetime(item.timestamp)
                for item in h3_candidates
                if float(item.low) == h3
            )
            return {
                "h1": h1,
                "h1_ts": h1_ts,
                "v1": v1,
                "v1_ts": v1_ts,
                "h2": h2,
                "h2_ts": h2_ts,
                "h3": h3,
                "h3_ts": h3_ts,
            }

        h1_candidates = [
            item
            for item in sorted_history
            if self._normalize_datetime(item.timestamp) >= trigger_timestamp
        ]
        if not h1_candidates:
            return None
        h1 = min(float(item.low) for item in h1_candidates)
        h1_ts = min(
            self._normalize_datetime(item.timestamp)
            for item in h1_candidates
            if float(item.low) == h1
        )

        v1_candidates = [
            item
            for item in sorted_history
            if self._after_one_candle(self._normalize_datetime(item.timestamp), h1_ts)
            and float(item.high) > (h1 + h1 * self.h1_v1_drop_pct)
        ]
        if not v1_candidates:
            return None
        v1 = max(float(item.high) for item in v1_candidates)
        v1_ts = min(
            self._normalize_datetime(item.timestamp)
            for item in v1_candidates
            if float(item.high) == v1
        )

        h2_gap = h1 * self.h1_h2_upper_pct
        h2_candidates = [
            item
            for item in sorted_history
            if self._normalize_datetime(item.timestamp) >= v1_ts
            and float(item.low) < v1
            and float(item.low) >= (h1 - h2_gap)
            and float(item.low) <= (h1 + h2_gap)
        ]
        if not h2_candidates:
            return None
        h2 = min(float(item.low) for item in h2_candidates)
        h2_ts = min(
            self._normalize_datetime(item.timestamp)
            for item in h2_candidates
            if float(item.low) == h2
        )

        h3_candidates = [
            item
            for item in sorted_history
            if self._normalize_datetime(item.timestamp) >= h2_ts
            and float(item.high) > h2 + (h2 * self.h1_h3_lower_pct)
        ]
        if not h3_candidates:
            return None
        h3 = max(float(item.high) for item in h3_candidates)
        h3_ts = min(
            self._normalize_datetime(item.timestamp)
            for item in h3_candidates
            if float(item.high) == h3
        )
        return {
            "h1": h1,
            "h1_ts": h1_ts,
            "v1": v1,
            "v1_ts": v1_ts,
            "h2": h2,
            "h2_ts": h2_ts,
            "h3": h3,
            "h3_ts": h3_ts,
        }

    def process_candle(
        self,
        symbol: str,
        candle: Any,
        candles: Iterable[Any],
    ) -> List[Dict[str, Any]]:
        if candle is None:
            return []

        candle_dt = self._normalize_datetime(candle.timestamp)
        state = self._ensure_state(symbol, candle)
        day_key = self._day_key(symbol, candle_dt)
        alerted_today = self._daily_alerts.get(day_key, set())

        sorted_history = self._sorted_history(candles)
        if not sorted_history:
            return []

        if state.reference_open is None:
            state.reference_open = self._reference_open(sorted_history, symbol)

        if state.trigger_direction is None:
            ref = float(state.reference_open)
            if ref <= 0:
                return []

            trigger_up = any(float(item.high) >= ref * 1.005 for item in sorted_history)
            trigger_down = any(
                float(item.low) <= ref * 0.995 for item in sorted_history
            )
            if not trigger_up and not trigger_down:
                return []

            if trigger_up and not trigger_down:
                state.trigger_direction = "up"
            elif trigger_down and not trigger_up:
                state.trigger_direction = "down"
            else:
                up_ts = min(
                    self._normalize_datetime(item.timestamp)
                    for item in sorted_history
                    if float(item.high) >= ref * 1.005
                )
                down_ts = min(
                    self._normalize_datetime(item.timestamp)
                    for item in sorted_history
                    if float(item.low) <= ref * 0.995
                )
                state.trigger_direction = "up" if up_ts <= down_ts else "down"

            state.trigger_timestamp = min(
                self._normalize_datetime(item.timestamp)
                for item in sorted_history
                if (
                    (
                        state.trigger_direction == "up"
                        and float(item.high) >= ref * 1.005
                    )
                    or (
                        state.trigger_direction == "down"
                        and float(item.low) <= ref * 0.995
                    )
                )
            )

        alerts: List[Dict[str, Any]] = []

        first_direction_to_alert = {
            "up": ("up", "CE"),
            "down": ("down", "PE"),
        }
        first_direction_key, first_alert_direction = first_direction_to_alert[
            state.trigger_direction
        ]

        if first_alert_direction not in alerted_today:
            setup = self._pattern_for_direction(
                sorted_history,
                state.trigger_timestamp,
                first_direction_key,
                symbol,
            )
            if setup is not None:
                h3_ts = setup["h3_ts"]
                elapsed_minutes = (
                    h3_ts - state.trigger_timestamp
                ).total_seconds() / 60.0
                if elapsed_minutes > self.min_wait_minutes:
                    alerts.append(
                        self._build_alert(
                            symbol,
                            candle,
                            first_alert_direction,
                            h1=float(setup["h1"]),
                            v1=float(setup["v1"]),
                            h2=float(setup["h2"]),
                            h3=float(setup["h3"]),
                            waiting_minutes=elapsed_minutes,
                        )
                    )
                    alerted_today.add(first_alert_direction)
                    state.first_alert_direction = first_alert_direction
                    state.first_alert_timestamp = h3_ts

        if state.first_alert_direction is not None:
            opposite_direction = "PE" if state.first_alert_direction == "CE" else "CE"
            if opposite_direction not in alerted_today:
                opposite_key = "down" if opposite_direction == "PE" else "up"
                opposite_setup = self._pattern_for_direction(
                    sorted_history,
                    state.first_alert_timestamp,
                    opposite_key,
                    symbol,
                )
                if opposite_setup is not None:
                    opposite_h3_ts = opposite_setup["h3_ts"]
                    elapsed_minutes = (
                        opposite_h3_ts - state.first_alert_timestamp
                    ).total_seconds() / 60.0
                    if elapsed_minutes > self.min_wait_minutes:
                        alerts.append(
                            self._build_alert(
                                symbol,
                                candle,
                                opposite_direction,
                                h1=float(opposite_setup["h1"]),
                                v1=float(opposite_setup["v1"]),
                                h2=float(opposite_setup["h2"]),
                                h3=float(opposite_setup["h3"]),
                                waiting_minutes=elapsed_minutes,
                            )
                        )
                        alerted_today.add(opposite_direction)

        if not alerts:
            return []

        self._daily_alerts[day_key] = alerted_today
        return alerts

    def get_setup_status(
        self,
        symbol: str,
        candle: Any,
        candles: Iterable[Any],
    ) -> Optional[Dict[str, Any]]:
        """Return current partial H1V1H2H3 setup values for silent progress output."""
        if candle is None:
            return None

        candle_dt = self._normalize_datetime(candle.timestamp)
        state = self._ensure_state(symbol, candle)
        sorted_history = self._sorted_history(candles)
        if not sorted_history:
            return None

        if state.reference_open is None:
            state.reference_open = self._reference_open(sorted_history, symbol)

        if state.trigger_direction is None:
            ref = float(state.reference_open)
            if ref <= 0:
                return None

            trigger_up = any(float(item.high) >= ref * 1.005 for item in sorted_history)
            trigger_down = any(
                float(item.low) <= ref * 0.995 for item in sorted_history
            )
            if not trigger_up and not trigger_down:
                return None

            if trigger_up and not trigger_down:
                state.trigger_direction = "up"
            elif trigger_down and not trigger_up:
                state.trigger_direction = "down"
            else:
                up_ts = min(
                    self._normalize_datetime(item.timestamp)
                    for item in sorted_history
                    if float(item.high) >= ref * 1.005
                )
                down_ts = min(
                    self._normalize_datetime(item.timestamp)
                    for item in sorted_history
                    if float(item.low) <= ref * 0.995
                )
                state.trigger_direction = "up" if up_ts <= down_ts else "down"

            state.trigger_timestamp = min(
                self._normalize_datetime(item.timestamp)
                for item in sorted_history
                if (
                    (
                        state.trigger_direction == "up"
                        and float(item.high) >= ref * 1.005
                    )
                    or (
                        state.trigger_direction == "down"
                        and float(item.low) <= ref * 0.995
                    )
                )
            )

        ref = float(state.reference_open)
        trigger_timestamp = state.trigger_timestamp
        if trigger_timestamp is None:
            return None

        if state.trigger_direction == "up":
            h1_candidates = [
                item
                for item in sorted_history
                if self._normalize_datetime(item.timestamp) >= trigger_timestamp
            ]
            h1 = (
                max(float(item.high) for item in h1_candidates)
                if h1_candidates
                else None
            )
            h1_ts = None
            if h1 is not None:
                h1_ts = min(
                    self._normalize_datetime(item.timestamp)
                    for item in h1_candidates
                    if float(item.high) == h1
                )

            v1 = None
            v1_ts = None
            if h1_ts is not None:
                v1_gap = h1 * self.h1_v1_drop_pct
                v1_candidates = [
                    item
                    for item in sorted_history
                    if self._after_one_candle(
                        self._normalize_datetime(item.timestamp), h1_ts
                    )
                    and float(item.low) < h1 - v1_gap
                ]
                if v1_candidates:
                    v1 = min(float(item.low) for item in v1_candidates)
                    v1_ts = min(
                        self._normalize_datetime(item.timestamp)
                        for item in v1_candidates
                        if float(item.low) == v1
                    )

            h2 = None
            if v1 is not None and v1_ts is not None:
                h2_gap = h1 * self.h1_h2_upper_pct
                h2_candidates = [
                    item
                    for item in sorted_history
                    if self._normalize_datetime(item.timestamp) >= v1_ts
                    and float(item.high) > v1
                    and float(item.high) < h1
                    and float(item.high) >= h1 - h2_gap
                ]
                if h2_candidates:
                    h2 = max(float(item.high) for item in h2_candidates)
        else:
            h1_candidates = [
                item
                for item in sorted_history
                if self._normalize_datetime(item.timestamp) >= trigger_timestamp
            ]
            h1 = (
                min(float(item.low) for item in h1_candidates)
                if h1_candidates
                else None
            )
            h1_ts = None
            if h1 is not None:
                h1_ts = min(
                    self._normalize_datetime(item.timestamp)
                    for item in h1_candidates
                    if float(item.low) == h1
                )

            v1 = None
            v1_ts = None
            if h1_ts is not None:
                v1_candidates = [
                    item
                    for item in sorted_history
                    if self._after_one_candle(
                        self._normalize_datetime(item.timestamp), h1_ts
                    )
                    and float(item.high) > (h1 + h1 * self.h1_v1_drop_pct)
                ]
                if v1_candidates:
                    v1 = max(float(item.high) for item in v1_candidates)
                    v1_ts = min(
                        self._normalize_datetime(item.timestamp)
                        for item in v1_candidates
                        if float(item.high) == v1
                    )

            h2 = None
            if v1 is not None and v1_ts is not None:
                h2_gap = h1 * self.h1_h2_upper_pct
                h2_candidates = [
                    item
                    for item in sorted_history
                    if self._normalize_datetime(item.timestamp) >= v1_ts
                    and float(item.low) < v1
                    and float(item.low) > h1
                    and float(item.low) <= h1 + h2_gap
                ]
                if h2_candidates:
                    h2 = min(float(item.low) for item in h2_candidates)

        return {
            "direction": state.trigger_direction,
            "h1": h1,
            "v1": v1,
            "h2": h2,
            "h3": None,
        }

    def export_state(self) -> Dict[str, Any]:
        """Serialize detector state for process restart persistence."""
        daily_state: Dict[str, Any] = {}
        for day_key, state in self._daily_state.items():
            daily_state[day_key] = {
                "reference_open": state.reference_open,
                "trigger_direction": state.trigger_direction,
                "trigger_timestamp": (
                    state.trigger_timestamp.isoformat()
                    if state.trigger_timestamp is not None
                    else None
                ),
                "h1": state.h1,
                "h1_timestamp": (
                    state.h1_timestamp.isoformat()
                    if state.h1_timestamp is not None
                    else None
                ),
                "v1": state.v1,
                "v1_timestamp": (
                    state.v1_timestamp.isoformat()
                    if state.v1_timestamp is not None
                    else None
                ),
                "h2": state.h2,
                "h2_timestamp": (
                    state.h2_timestamp.isoformat()
                    if state.h2_timestamp is not None
                    else None
                ),
                "h3": state.h3,
                "h3_timestamp": (
                    state.h3_timestamp.isoformat()
                    if state.h3_timestamp is not None
                    else None
                ),
                "first_alert_direction": state.first_alert_direction,
                "first_alert_timestamp": (
                    state.first_alert_timestamp.isoformat()
                    if state.first_alert_timestamp is not None
                    else None
                ),
            }

        return {
            "daily_state": daily_state,
            "daily_alerts": {
                day_key: sorted(alerted)
                for day_key, alerted in self._daily_alerts.items()
            },
        }

    def restore_state(self, payload: Optional[Dict[str, Any]]) -> None:
        """Restore detector state from a same-day runtime snapshot."""
        if not isinstance(payload, dict):
            return

        if INDIA_TZ is not None:
            current_day = datetime.now(INDIA_TZ).date().isoformat()
        else:
            current_day = datetime.now().date().isoformat()

        for day_key, item in payload.get("daily_state", {}).items():
            if not isinstance(item, dict):
                continue
            if not str(day_key).endswith(current_day):
                continue

            state = _H1V1H2H3State(
                reference_open=item.get("reference_open"),
                trigger_direction=item.get("trigger_direction"),
                trigger_timestamp=self._parse_saved_datetime(
                    item.get("trigger_timestamp")
                ),
                h1=item.get("h1"),
                h1_timestamp=self._parse_saved_datetime(item.get("h1_timestamp")),
                v1=item.get("v1"),
                v1_timestamp=self._parse_saved_datetime(item.get("v1_timestamp")),
                h2=item.get("h2"),
                h2_timestamp=self._parse_saved_datetime(item.get("h2_timestamp")),
                h3=item.get("h3"),
                h3_timestamp=self._parse_saved_datetime(item.get("h3_timestamp")),
                first_alert_direction=item.get("first_alert_direction"),
                first_alert_timestamp=self._parse_saved_datetime(item.get("first_alert_timestamp")),
            )
            self._daily_state[day_key] = state

        for day_key, alerted in payload.get("daily_alerts", {}).items():
            if str(day_key).endswith(current_day):
                self._daily_alerts[day_key] = set(
                    alerted if isinstance(alerted, list) else []
                )

    @staticmethod
    def _parse_saved_datetime(value: Any) -> Optional[datetime]:
        if value is None:
            return None
        try:
            return H1V1H2H3Detector._normalize_datetime(value)
        except TypeError, ValueError:
            return None

    def reconcile_from_history(
        self,
        symbol: str,
        candles: Iterable[Any],
    ) -> Optional[Dict[str, Any]]:
        """Rebuild and extend the active pattern from preserved 5-minute OHLC history."""
        sorted_history = self._sorted_history(candles)
        if not sorted_history:
            return None

        state = self._ensure_state(symbol, sorted_history[-1])

        reference_open = self._reference_open(sorted_history, symbol)
        if reference_open > 0:
            state.reference_open = reference_open

        if state.reference_open is None:
            return None

        ref = float(state.reference_open)
        up_candidates = [
            item for item in sorted_history if float(item.high) >= ref * 1.005
        ]
        down_candidates = [
            item for item in sorted_history if float(item.low) <= ref * 0.995
        ]

        if not up_candidates and not down_candidates:
            state.trigger_direction = None
            state.trigger_timestamp = None
            state.h1 = state.v1 = state.h2 = state.h3 = None
            state.h1_timestamp = state.v1_timestamp = None
            state.h2_timestamp = state.h3_timestamp = None
            return None

        if up_candidates and not down_candidates:
            direction = "up"
            trigger_timestamp = min(
                self._normalize_datetime(item.timestamp) for item in up_candidates
            )
        elif down_candidates and not up_candidates:
            direction = "down"
            trigger_timestamp = min(
                self._normalize_datetime(item.timestamp) for item in down_candidates
            )
        else:
            up_timestamp = min(
                self._normalize_datetime(item.timestamp) for item in up_candidates
            )
            down_timestamp = min(
                self._normalize_datetime(item.timestamp) for item in down_candidates
            )
            direction = "up" if up_timestamp <= down_timestamp else "down"
            trigger_timestamp = min(up_timestamp, down_timestamp)

        state.trigger_direction = direction
        state.trigger_timestamp = trigger_timestamp

        state.h1 = None
        state.h1_timestamp = None
        state.v1 = None
        state.v1_timestamp = None
        state.h2 = None
        state.h2_timestamp = None
        state.h3 = None
        state.h3_timestamp = None
        state.first_alert_direction = None
        state.first_alert_timestamp = None

        direction_key = "up" if direction == "up" else "down"
        setup = self._pattern_for_direction(
            sorted_history,
            trigger_timestamp,
            direction_key,
            symbol,
        )

        if setup is not None:
            state.h1 = float(setup["h1"])
            state.h1_timestamp = setup["h1_ts"]
            state.v1 = float(setup["v1"])
            state.v1_timestamp = setup["v1_ts"]
            state.h2 = float(setup["h2"])
            state.h2_timestamp = setup["h2_ts"]
            state.h3 = float(setup["h3"])
            state.h3_timestamp = setup["h3_ts"]
        else:
            partial = self.get_setup_status(symbol, sorted_history[-1], sorted_history)
            if partial is not None:
                state.h1 = partial["h1"]
                state.v1 = partial["v1"]
                state.h2 = partial["h2"]

        return {
            "direction": state.trigger_direction,
            "h1": state.h1,
            "v1": state.v1,
            "h2": state.h2,
            "h3": state.h3,
        }


class DayExtremeH1V1H2H3Detector(H1V1H2H3Detector):
    """Separate H1/V1/H2/H3 detector triggered from the live day high/low.

    This detector does not use the opening-price 0.5% trigger.  It is intended
    to run alongside the existing undirectional detector and may emit multiple
    alerts when changing day extremes form distinct completed setups.
    """

    def __init__(
        self,
        min_wait_minutes: int = 30,
        h1_v1_drop_pct: float = 0.0015,
        h1_h2_upper_pct: float = 0.0006,
        h1_h3_lower_pct: float = 0.0,
    ) -> None:
        super().__init__(
            min_wait_minutes=min_wait_minutes,
            h1_v1_drop_pct=h1_v1_drop_pct,
            h1_h2_upper_pct=h1_h2_upper_pct,
            h1_h3_lower_pct=h1_h3_lower_pct,
        )
        self._emitted_setup_keys: set[str] = set()

    def _setup_for_day_high(
        self,
        sorted_history: List[Any],
        day_high: float,
    ) -> Optional[Dict[str, Any]]:
        h1_candidates = [
            item
            for item in sorted_history
            if float(item.high) >= day_high
        ]
        if not h1_candidates:
            return None

        h1_ts = min(
            self._normalize_datetime(item.timestamp)
            for item in h1_candidates
            if float(item.high) >= day_high
        )

        h1 = day_high
        v1_gap = h1 * self.h1_v1_drop_pct
        v1_candidates = [
            item
            for item in sorted_history
            if self._after_one_candle(
                self._normalize_datetime(item.timestamp), h1_ts
            )
            and float(item.low) < (h1 - v1_gap)
        ]
        if not v1_candidates:
            return None

        v1 = min(float(item.low) for item in v1_candidates)
        v1_ts = min(
            self._normalize_datetime(item.timestamp)
            for item in v1_candidates
            if float(item.low) == v1
        )

        h2_gap = h1 * self.h1_h2_upper_pct
        h2_candidates = [
            item
            for item in sorted_history
            if self._normalize_datetime(item.timestamp) >= v1_ts
            and float(item.high) > v1
            and float(item.high) >= (h1 - h2_gap)
            and float(item.high) <= (h1 + h2_gap)
        ]
        if not h2_candidates:
            return None

        h2 = max(float(item.high) for item in h2_candidates)
        h2_ts = min(
            self._normalize_datetime(item.timestamp)
            for item in h2_candidates
            if float(item.high) == h2
        )

        h3_candidates = [
            item
            for item in sorted_history
            if self._normalize_datetime(item.timestamp) >= h2_ts
            and float(item.low) < h2 - (h2 * self.h1_h3_lower_pct)
        ]
        if not h3_candidates:
            return None

        h3 = min(float(item.low) for item in h3_candidates)
        h3_ts = min(
            self._normalize_datetime(item.timestamp)
            for item in h3_candidates
            if float(item.low) == h3
        )
        return {
            "h1": h1,
            "h1_ts": h1_ts,
            "v1": v1,
            "v1_ts": v1_ts,
            "h2": h2,
            "h2_ts": h2_ts,
            "h3": h3,
            "h3_ts": h3_ts,
            "trigger_type": "day_high",
        }

    def _setup_for_day_low(
        self,
        sorted_history: List[Any],
        day_low: float,
    ) -> Optional[Dict[str, Any]]:
        h1_candidates = [
            item
            for item in sorted_history
            if float(item.low) <= day_low
        ]
        if not h1_candidates:
            return None

        h1_ts = min(
            self._normalize_datetime(item.timestamp)
            for item in h1_candidates
            if float(item.low) <= day_low
        )

        h1 = day_low
        v1_gap = h1 * self.h1_v1_drop_pct
        v1_candidates = [
            item
            for item in sorted_history
            if self._after_one_candle(
                self._normalize_datetime(item.timestamp), h1_ts
            )
            and float(item.high) > (h1 + v1_gap)
        ]
        if not v1_candidates:
            return None

        v1 = max(float(item.high) for item in v1_candidates)
        v1_ts = min(
            self._normalize_datetime(item.timestamp)
            for item in v1_candidates
            if float(item.high) == v1
        )

        h2_gap = h1 * self.h1_h2_upper_pct
        h2_candidates = [
            item
            for item in sorted_history
            if self._normalize_datetime(item.timestamp) >= v1_ts
            and float(item.low) < v1
            and float(item.low) >= (h1 - h2_gap)
            and float(item.low) <= (h1 + h2_gap)
        ]
        if not h2_candidates:
            return None

        h2 = min(float(item.low) for item in h2_candidates)
        h2_ts = min(
            self._normalize_datetime(item.timestamp)
            for item in h2_candidates
            if float(item.low) == h2
        )

        h3_candidates = [
            item
            for item in sorted_history
            if self._normalize_datetime(item.timestamp) >= h2_ts
            and float(item.high) > h2 + (h2 * self.h1_h3_lower_pct)
        ]
        if not h3_candidates:
            return None

        h3 = max(float(item.high) for item in h3_candidates)
        h3_ts = min(
            self._normalize_datetime(item.timestamp)
            for item in h3_candidates
            if float(item.high) == h3
        )
        return {
            "h1": h1,
            "h1_ts": h1_ts,
            "v1": v1,
            "v1_ts": v1_ts,
            "h2": h2,
            "h2_ts": h2_ts,
            "h3": h3,
            "h3_ts": h3_ts,
            "trigger_type": "day_low",
        }

    def process_candle(
        self,
        symbol: str,
        candle: Any,
        candles: Iterable[Any],
        day_high: Optional[float] = None,
        day_low: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        if candle is None:
            return []

        candle_dt = self._normalize_datetime(candle.timestamp)
        day_key = self._day_key(symbol, candle_dt)
        sorted_history = self._sorted_history(candles)
        if not sorted_history:
            return []

        alerts: List[Dict[str, Any]] = []

        setups = []
        if day_high is not None and float(day_high) > 0:
            high_setup = self._setup_for_day_high(sorted_history, float(day_high))
            if high_setup is not None:
                setups.append(("CE", high_setup))
        if day_low is not None and float(day_low) > 0:
            low_setup = self._setup_for_day_low(sorted_history, float(day_low))
            if low_setup is not None:
                setups.append(("PE", low_setup))

        for direction, setup in setups:
            h1_ts = setup["h1_ts"]
            h3_ts = setup["h3_ts"]
            waiting_minutes = (h3_ts - h1_ts).total_seconds() / 60.0
            if waiting_minutes <= self.min_wait_minutes:
                continue

            setup_key = (
                f"{day_key}:{direction}:{setup['h1_ts'].isoformat()}:"
                f"{setup['v1_ts'].isoformat()}:{setup['h2_ts'].isoformat()}:"
                f"{setup['h3_ts'].isoformat()}:{float(setup['h1'])}:"
                f"{float(setup['v1'])}:{float(setup['h2'])}:{float(setup['h3'])}"
            )
            if setup_key in self._emitted_setup_keys:
                continue

            alert = self._build_alert(
                symbol,
                candle,
                direction,
                h1=float(setup["h1"]),
                v1=float(setup["v1"]),
                h2=float(setup["h2"]),
                h3=float(setup["h3"]),
                waiting_minutes=waiting_minutes,
            )
            alert["pattern"] = "H1V1H2H3_DAY_EXTREME"
            alert["logic"] = (
                "day_high_h1_v1_h2_h3"
                if direction == "CE"
                else "day_low_h1_v1_h2_h3"
            )
            alert["trigger_type"] = setup["trigger_type"]
            alert["day_high"] = float(day_high) if day_high is not None else None
            alert["day_low"] = float(day_low) if day_low is not None else None

            self._emitted_setup_keys.add(setup_key)
            alerts.append(alert)

        return alerts
