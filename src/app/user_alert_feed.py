from __future__ import annotations

import json
import signal
import time
from pathlib import Path
from types import SimpleNamespace

from broker.kite_feed import KiteFeed
from aimios.engines.user_alerts import UserInitiatedPriceAlertManager

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
CONFIG_PATH = PROJECT_ROOT / "config" / "user_alerts.json"
INDICES_PATH = PROJECT_ROOT / "config" / "indices.json"


class UserAlertFeed:
    def __init__(self) -> None:
        self._broker = KiteFeed()
        self._running = True
        self._last_mtime = 0.0
        self.manager = UserInitiatedPriceAlertManager(config_path=CONFIG_PATH)
        self._index_map = self._load_index_map()

    @staticmethod
    def _load_index_map() -> dict[str, str]:
        payload = json.loads(INDICES_PATH.read_text(encoding="utf-8"))
        return {
            item["id"]: f"{item['exchange']}:{item['symbol']}"
            for item in payload.get("indices", [])
        }

    def start(self) -> None:
        self._broker.connect()
        if not self._broker.login(timeout=180):
            raise RuntimeError("Kite authentication failed")

        print("AIMIOS USER ALERT FEED STARTED")
        print(f"Watching config: {CONFIG_PATH}")

        while self._running:
            self._reload_if_needed()
            self._poll_quotes()
            time.sleep(2)

    def stop(self) -> None:
        self._running = False

    def _reload_if_needed(self) -> None:
        if not CONFIG_PATH.exists():
            return
        mtime = CONFIG_PATH.stat().st_mtime
        if mtime == self._last_mtime:
            return
        count = self.manager.reload_from_file(CONFIG_PATH)
        self._last_mtime = mtime
        print(f"USER ALERTS RELOADED | active={count}")

    def _poll_quotes(self) -> None:
        instruments = list(self._index_map.values())
        try:
            quotes = self._broker.get_quotes(instruments)
        except Exception:
            return

        for symbol, instrument in self._index_map.items():
            quote = quotes.get(instrument)
            if not isinstance(quote, dict):
                continue

            ltp = quote.get("last_price")
            if ltp is None:
                continue

            close = quote.get("ohlc", {}).get("close")
            snapshot = SimpleNamespace(
                ltp=float(ltp),
                previous_close=close,
                close=close,
                open=quote.get("ohlc", {}).get("open"),
                high=quote.get("ohlc", {}).get("high"),
                low=quote.get("ohlc", {}).get("low"),
            )
            self.manager.process_snapshot(symbol, snapshot)


def main() -> None:
    feed = UserAlertFeed()

    def handle_shutdown(signum, frame) -> None:
        feed.stop()

    signal.signal(signal.SIGINT, handle_shutdown)
    signal.signal(signal.SIGTERM, handle_shutdown)

    try:
        feed.start()
    except KeyboardInterrupt:
        pass
    finally:
        feed.stop()


if __name__ == "__main__":
    main()
