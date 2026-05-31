"""
kite_connector.py - Zerodha Kite Connect Integration Layer
Manages authentication, live WebSocket tick feed, candle building, and order placement.
"""
import datetime
import threading
import logging
import time
import json
from collections import deque

import config

logger = logging.getLogger(__name__)

# ─── Lazy import kiteconnect so backend still runs without API keys ───
try:
    from kiteconnect import KiteConnect, KiteTicker
    KITE_AVAILABLE = True
except ImportError:
    KITE_AVAILABLE = False
    logger.warning("kiteconnect package not found. Live trading disabled.")


# ══════════════════════════════════════════════════════════════
# LIVE CANDLE BUILDER
# Aggregates raw ticks into completed 15-minute OHLCV bars
# ══════════════════════════════════════════════════════════════
class CandleBuilder:
    """Aggregates real-time ticks into N-minute OHLCV candles."""

    def __init__(self, interval_minutes: int = 15):
        self.interval = interval_minutes
        self.current_candle = None
        self.completed_candles = deque(maxlen=500)  # last 500 bars
        self._lock = threading.Lock()

    def _candle_start(self, tick_time: datetime.datetime) -> datetime.datetime:
        """Floors the timestamp to the nearest N-minute boundary."""
        total_minutes = tick_time.hour * 60 + tick_time.minute
        bar_start_minutes = (total_minutes // self.interval) * self.interval
        return tick_time.replace(
            hour=bar_start_minutes // 60,
            minute=bar_start_minutes % 60,
            second=0, microsecond=0
        )

    def on_tick(self, ltp: float, tick_time: datetime.datetime = None) -> dict | None:
        """
        Process a new price tick. Returns completed candle dict if a bar just closed, else None.

        Args:
            ltp: Last traded price (Nifty 50 index)
            tick_time: Timestamp of tick (defaults to now)

        Returns:
            Completed candle dict with keys: datetime, open, high, low, close, volume
            or None if current bar not yet closed.
        """
        if tick_time is None:
            tick_time = datetime.datetime.now()

        with self._lock:
            bar_start = self._candle_start(tick_time)

            if self.current_candle is None:
                # Start first candle
                self.current_candle = {
                    "datetime": bar_start,
                    "open": ltp, "high": ltp, "low": ltp, "close": ltp,
                    "volume": 0
                }
                return None

            if bar_start == self.current_candle["datetime"]:
                # Same bar — update OHLC
                self.current_candle["high"] = max(self.current_candle["high"], ltp)
                self.current_candle["low"]  = min(self.current_candle["low"],  ltp)
                self.current_candle["close"] = ltp
                return None
            else:
                # New bar started — seal the old one
                completed = dict(self.current_candle)
                self.completed_candles.append(completed)

                # Start new candle
                self.current_candle = {
                    "datetime": bar_start,
                    "open": ltp, "high": ltp, "low": ltp, "close": ltp,
                    "volume": 0
                }
                logger.info(f"✅ Candle closed: {completed['datetime']} O={completed['open']} H={completed['high']} L={completed['low']} C={completed['close']}")
                return completed

    def get_candles(self) -> list:
        """Returns list of completed candles (oldest first)."""
        with self._lock:
            return list(self.completed_candles)

    def get_current_candle(self) -> dict | None:
        """Returns the currently forming (open) candle."""
        with self._lock:
            return dict(self.current_candle) if self.current_candle else None


# ══════════════════════════════════════════════════════════════
# KITE CONNECTOR — Main Class
# ══════════════════════════════════════════════════════════════
class KiteConnector:
    """
    Wraps Zerodha Kite Connect REST API and WebSocket ticker.
    Manages authentication, live data, and order placement.
    """

    def __init__(self):
        self.kite: "KiteConnect | None" = None
        self.ticker: "KiteTicker | None" = None
        self.access_token: str | None = None
        self.is_connected: bool = False
        self.is_ticker_running: bool = False

        self.candle_builder = CandleBuilder(interval_minutes=15)
        self.latest_ltp: float = 0.0
        self.nifty_token: int = 256265  # Default Nifty 50 index token

        # Callbacks — set by the trading bot
        self.on_candle_closed = None   # called with completed candle dict
        self.on_tick_update = None     # called with ltp on every tick

        # Session info
        self.profile: dict = {}
        self.margin: dict = {}

    # ─────────────────────────────────────────────
    # AUTHENTICATION
    # ─────────────────────────────────────────────
    def get_login_url(self) -> str:
        """Returns the Kite Connect OAuth login URL."""
        if not KITE_AVAILABLE:
            return ""
        if not config.KITE_API_KEY:
            raise ValueError("KITE_API_KEY is not set in .env file")
        self.kite = KiteConnect(api_key=config.KITE_API_KEY)
        return self.kite.login_url()

    def create_session(self, request_token: str) -> dict:
        """
        Exchanges request_token for access_token and initializes session.

        Args:
            request_token: Token from Kite login callback URL

        Returns:
            Session data including access_token and user profile
        """
        if not KITE_AVAILABLE:
            raise RuntimeError("kiteconnect not installed")
        if not self.kite:
            self.kite = KiteConnect(api_key=config.KITE_API_KEY)

        data = self.kite.generate_session(request_token, api_secret=config.KITE_API_SECRET)
        self.access_token = data["access_token"]
        self.kite.set_access_token(self.access_token)
        self.is_connected = True

        # Fetch profile and margins
        try:
            self.profile = self.kite.profile()
            self.margin = self.kite.margins()
        except Exception as e:
            logger.warning(f"Could not fetch profile/margin: {e}")

        logger.info(f"✅ Kite session created for user: {self.profile.get('user_name', 'Unknown')}")
        return {
            "access_token": self.access_token,
            "user_name": self.profile.get("user_name", ""),
            "email": self.profile.get("email", ""),
            "broker": self.profile.get("broker", "ZERODHA")
        }

    def set_access_token(self, access_token: str):
        """Restores a session from a saved access token."""
        if not KITE_AVAILABLE:
            return
        if not self.kite:
            self.kite = KiteConnect(api_key=config.KITE_API_KEY)
        self.access_token = access_token
        self.kite.set_access_token(access_token)
        self.is_connected = True

    def get_margins(self) -> dict:
        """Returns available margin in the account."""
        if not self.is_connected or not self.kite:
            return {}
        try:
            self.margin = self.kite.margins()
            return self.margin
        except Exception as e:
            logger.error(f"Error fetching margins: {e}")
            return {}

    # ─────────────────────────────────────────────
    # LIVE TICKER (WebSocket)
    # ─────────────────────────────────────────────
    def start_ticker(self):
        """Starts the KiteTicker WebSocket for live Nifty 50 price feed."""
        if not KITE_AVAILABLE or not self.is_connected:
            logger.warning("Cannot start ticker: not connected to Kite.")
            return

        if self.is_ticker_running:
            logger.info("Ticker already running.")
            return

        self.ticker = KiteTicker(config.KITE_API_KEY, self.access_token)

        def on_ticks(ws, ticks):
            for tick in ticks:
                if tick.get("instrument_token") == self.nifty_token:
                    ltp = tick.get("last_price", 0)
                    if ltp > 0:
                        self.latest_ltp = ltp
                        tick_time = tick.get("timestamp") or datetime.datetime.now()
                        if isinstance(tick_time, str):
                            tick_time = datetime.datetime.fromisoformat(tick_time)

                        # Notify tick update
                        if self.on_tick_update:
                            self.on_tick_update(ltp)

                        # Feed into candle builder
                        completed = self.candle_builder.on_tick(ltp, tick_time)
                        if completed and self.on_candle_closed:
                            self.on_candle_closed(completed)

        def on_connect(ws, response):
            logger.info("KiteTicker connected. Subscribing to Nifty 50...")
            ws.subscribe([self.nifty_token])
            ws.set_mode(ws.MODE_FULL, [self.nifty_token])
            self.is_ticker_running = True

        def on_close(ws, code, reason):
            logger.warning(f"KiteTicker closed: {code} - {reason}")
            self.is_ticker_running = False

        def on_error(ws, code, reason):
            logger.error(f"KiteTicker error: {code} - {reason}")

        self.ticker.on_ticks   = on_ticks
        self.ticker.on_connect = on_connect
        self.ticker.on_close   = on_close
        self.ticker.on_error   = on_error

        # Run in background thread
        t = threading.Thread(target=self.ticker.connect, kwargs={"threaded": True}, daemon=True)
        t.start()
        logger.info("KiteTicker started in background thread.")

    def stop_ticker(self):
        """Stops the live WebSocket feed."""
        if self.ticker and self.is_ticker_running:
            self.ticker.close()
            self.is_ticker_running = False
            logger.info("KiteTicker stopped.")

    # ─────────────────────────────────────────────
    # ORDER MANAGEMENT
    # ─────────────────────────────────────────────
    def place_order(self, tradingsymbol: str, exchange: str, transaction_type: str,
                    quantity: int, order_type: str = "MARKET", price: float = 0,
                    product: str = "MIS") -> str | None:
        """
        Places an order on Kite Connect.

        Args:
            tradingsymbol: e.g. "NIFTY2406621000CE"
            exchange: "NFO"
            transaction_type: "BUY" or "SELL"
            quantity: Number of units (lot_size × lots)
            order_type: "MARKET" or "LIMIT"
            price: Limit price (only for LIMIT orders)
            product: "MIS" (intraday) or "NRML" (carry forward)

        Returns:
            Order ID string if successful, None otherwise
        """
        if not self.is_connected or not self.kite:
            logger.error("Not connected to Kite. Cannot place order.")
            return None

        if config.PAPER_TRADING:
            fake_order_id = f"PAPER-{int(time.time())}"
            logger.info(f"📄 PAPER TRADE: {transaction_type} {quantity}x {tradingsymbol} @ {order_type} → ID: {fake_order_id}")
            return fake_order_id

        try:
            order_id = self.kite.place_order(
                variety=self.kite.VARIETY_REGULAR,
                exchange=exchange,
                tradingsymbol=tradingsymbol,
                transaction_type=transaction_type,
                quantity=quantity,
                order_type=order_type if order_type == "MARKET" else self.kite.ORDER_TYPE_LIMIT,
                price=price if order_type == "LIMIT" else None,
                product=product,
                validity=self.kite.VALIDITY_DAY,
            )
            logger.info(f"✅ Order placed: {transaction_type} {quantity}x {tradingsymbol} → ID: {order_id}")
            return str(order_id)
        except Exception as e:
            logger.error(f"❌ Order placement failed: {e}")
            return None

    def cancel_order(self, order_id: str) -> bool:
        """Cancels an open order."""
        if config.PAPER_TRADING:
            logger.info(f"📄 PAPER: Cancel order {order_id}")
            return True
        try:
            self.kite.cancel_order(variety=self.kite.VARIETY_REGULAR, order_id=order_id)
            return True
        except Exception as e:
            logger.error(f"Cancel order failed: {e}")
            return False

    def get_positions(self) -> list:
        """Returns current open positions."""
        if not self.is_connected or not self.kite:
            return []
        try:
            pos = self.kite.positions()
            return pos.get("net", [])
        except Exception as e:
            logger.error(f"Error fetching positions: {e}")
            return []

    def get_orders(self) -> list:
        """Returns today's order log."""
        if not self.is_connected or not self.kite:
            return []
        try:
            return self.kite.orders()
        except Exception as e:
            logger.error(f"Error fetching orders: {e}")
            return []

    def get_ltp(self, tradingsymbol: str, exchange: str = "NFO") -> float:
        """Gets the last traded price for a given symbol."""
        if not self.is_connected or not self.kite:
            return 0.0
        try:
            key = f"{exchange}:{tradingsymbol}"
            data = self.kite.ltp([key])
            return data[key]["last_price"]
        except Exception as e:
            logger.error(f"Error fetching LTP for {tradingsymbol}: {e}")
            return 0.0


# Singleton instance
kite_connector = KiteConnector()
