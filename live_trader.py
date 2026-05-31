"""
live_trader.py - Automated Live Trading Bot
Listens for completed 15-minute candles, runs the selected strategy,
and places option orders on Kite Connect (or paper trades).
"""
import datetime
import logging
import threading
import time
import math

import config
from kite_connector import kite_connector
from option_resolver import resolve_option_symbol

logger = logging.getLogger(__name__)


def norm_cdf(x):
    return (1.0 + math.erf(x / math.sqrt(2.0))) / 2.0


def black_scholes_price(S, K, T, r, sigma, option_type="CE"):
    if T <= 0.00001:
        return max(0.0, S - K) if option_type == "CE" else max(0.0, K - S)
    if S <= 0 or K <= 0 or sigma <= 0:
        return 0.0
    try:
        d1 = (math.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * math.sqrt(T))
        d2 = d1 - sigma * math.sqrt(T)
        if option_type == "CE":
            return max(0.0, S * norm_cdf(d1) - K * math.exp(-r * T) * norm_cdf(d2))
        else:
            return max(0.0, K * math.exp(-r * T) * norm_cdf(-d2) - S * norm_cdf(-d1))
    except Exception:
        return max(0.0, S - K) if option_type == "CE" else max(0.0, K - S)


class LiveTradingBot:
    """
    Core trading bot. Runs in a background thread, processing candle events
    and managing option positions automatically.
    """

    def __init__(self):
        self.is_running = False
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

        # Strategy settings (configurable from UI)
        self.strategy = "EMA_Crossover"
        self.fast_ema = 9
        self.slow_ema = 21
        self.orb_minutes = 15
        self.stop_loss_pct = 15.0
        self.take_profit_pct = 30.0
        self.strike_type = "ATM"
        self.option_type_filter = "CE_PE"
        self.iv_pct = 16.0
        self.risk_free_rate = 7.0
        self.lots = config.LOT_SIZE

        # State tracking
        self.candle_history: list = []   # completed 15m candles (OHLC)
        self.position: dict | None = None  # current open option position
        self.order_log: list = []           # all orders placed today
        self.daily_pnl: float = 0.0
        self.realized_pnl: float = 0.0
        self.unrealized_pnl: float = 0.0
        self.equity_curve: list = []
        self.starting_capital: float = 100000.0

        # EMA state (incremental calculation)
        self._fast_ema_val: float | None = None
        self._slow_ema_val: float | None = None
        self._prev_fast_ema: float | None = None
        self._prev_slow_ema: float | None = None

        # ORB daily state
        self._orb_high: float | None = None
        self._orb_low: float | None = None
        self._orb_bar_count: int = 0
        self._last_orb_date: datetime.date | None = None

    # ─────────────────────────────────────────────
    # PUBLIC CONTROL
    # ─────────────────────────────────────────────
    def start(self, strategy_config: dict = None):
        """Starts the live trading bot."""
        if self.is_running:
            logger.info("Bot already running.")
            return

        if strategy_config:
            self.strategy             = strategy_config.get("strategy", self.strategy)
            self.fast_ema             = strategy_config.get("fast_ema", self.fast_ema)
            self.slow_ema             = strategy_config.get("slow_ema", self.slow_ema)
            self.orb_minutes          = strategy_config.get("orb_minutes", self.orb_minutes)
            self.stop_loss_pct        = strategy_config.get("stop_loss_pct", self.stop_loss_pct)
            self.take_profit_pct      = strategy_config.get("take_profit_pct", self.take_profit_pct)
            self.strike_type          = strategy_config.get("strike_type", self.strike_type)
            self.option_type_filter   = strategy_config.get("option_type", self.option_type_filter)
            self.iv_pct               = strategy_config.get("iv_pct", self.iv_pct)
            self.risk_free_rate       = strategy_config.get("risk_free_rate", self.risk_free_rate)
            self.lots                 = strategy_config.get("lots", self.lots)

        self.is_running = True
        self.daily_pnl = 0.0
        self.order_log = []

        # Hook candle callback
        kite_connector.on_candle_closed = self._on_new_candle

        # Start the ticker
        kite_connector.start_ticker()

        # Start position monitoring thread
        self._thread = threading.Thread(target=self._monitor_loop, daemon=True)
        self._thread.start()

        mode = "📄 PAPER" if config.PAPER_TRADING else "🔴 LIVE"
        logger.info(f"{mode} Trading Bot STARTED | Strategy: {self.strategy}")

    def stop(self):
        """Stops the trading bot and closes open positions."""
        self.is_running = False
        kite_connector.on_candle_closed = None

        # Close any open position
        if self.position:
            self._exit_position("Manual Stop")

        kite_connector.stop_ticker()
        logger.info("Trading Bot STOPPED.")

    # ─────────────────────────────────────────────
    # CANDLE CALLBACK (called when a 15m bar closes)
    # ─────────────────────────────────────────────
    def _on_new_candle(self, candle: dict):
        """Called whenever a 15-minute candle completes."""
        with self._lock:
            self.candle_history.append(candle)
            if len(self.candle_history) > 500:
                self.candle_history = self.candle_history[-500:]

            now = datetime.datetime.now()

            # Auto square-off check
            sq_time = datetime.time(config.SQUARE_OFF_HOUR, config.SQUARE_OFF_MINUTE)
            if now.time() >= sq_time and self.position:
                logger.info("⏰ Auto square-off time reached.")
                self._exit_position("Square-Off")
                return

            # Daily loss limit check
            if self.daily_pnl <= -config.MAX_DAILY_LOSS:
                logger.warning(f"🛑 Daily loss limit hit: ₹{self.daily_pnl:.0f}. Stopping bot.")
                self.stop()
                return

            # Generate signal
            signal = self._compute_signal(candle)
            logger.info(f"📊 Candle: {candle['datetime']} | Close: {candle['close']:.1f} | Signal: {signal}")

            # Manage existing position
            if self.position:
                self._update_position(candle, signal)

            # Open new position on signal
            if not self.position and signal != 0:
                self._open_position(candle, signal)

    # ─────────────────────────────────────────────
    # STRATEGY SIGNAL ENGINE
    # ─────────────────────────────────────────────
    def _compute_signal(self, candle: dict) -> int:
        """
        Returns:
            1 = Buy Call signal
           -1 = Buy Put signal
            0 = No signal
        """
        close = candle["close"]

        if self.strategy == "EMA_Crossover":
            alpha_fast = 2.0 / (self.fast_ema + 1)
            alpha_slow = 2.0 / (self.slow_ema + 1)

            self._prev_fast_ema = self._fast_ema_val
            self._prev_slow_ema = self._slow_ema_val

            if self._fast_ema_val is None:
                self._fast_ema_val = close
                self._slow_ema_val = close
                return 0

            self._fast_ema_val = close * alpha_fast + self._fast_ema_val * (1 - alpha_fast)
            self._slow_ema_val = close * alpha_slow + self._slow_ema_val * (1 - alpha_slow)

            if self._prev_fast_ema is None or self._prev_slow_ema is None:
                return 0

            # Bullish crossover
            if self._fast_ema_val > self._slow_ema_val and self._prev_fast_ema <= self._prev_slow_ema:
                return 1
            # Bearish crossover
            if self._fast_ema_val < self._slow_ema_val and self._prev_fast_ema >= self._prev_slow_ema:
                return -1
            return 0

        elif self.strategy == "ORB":
            candle_time = candle["datetime"]
            candle_date = candle_time.date() if isinstance(candle_time, datetime.datetime) else candle_time

            # Reset ORB on new day
            if self._last_orb_date != candle_date:
                self._last_orb_date = candle_date
                self._orb_high = None
                self._orb_low = None
                self._orb_bar_count = 0

            bars_needed = self.orb_minutes // 15
            self._orb_bar_count += 1

            # Build ORB range from first N bars
            if self._orb_bar_count <= bars_needed:
                if self._orb_high is None:
                    self._orb_high = candle["high"]
                    self._orb_low  = candle["low"]
                else:
                    self._orb_high = max(self._orb_high, candle["high"])
                    self._orb_low  = min(self._orb_low,  candle["low"])
                return 0

            # After ORB formed — check for breakout
            if self._orb_high and self._orb_low:
                if candle["close"] > self._orb_high:
                    return 1
                if candle["close"] < self._orb_low:
                    return -1
            return 0

        return 0

    # ─────────────────────────────────────────────
    # POSITION MANAGEMENT
    # ─────────────────────────────────────────────
    def _open_position(self, candle: dict, signal: int):
        """Opens a new option position based on signal."""
        spot = candle["close"]

        # Determine option type
        if signal == 1 and self.option_type_filter in ("CE_PE", "CE"):
            opt_type = "CE"
            trade_label = "Buy Call"
        elif signal == -1 and self.option_type_filter in ("CE_PE", "PE"):
            opt_type = "PE"
            trade_label = "Buy Put"
        else:
            return

        # Resolve Kite instrument (or use paper fallback)
        instrument = None
        lot_size = 50

        if kite_connector.is_connected:
            try:
                instrument = resolve_option_symbol(
                    kite_connector.kite, spot, opt_type, self.strike_type
                )
                if instrument:
                    lot_size = instrument.get("lot_size", 50)
            except Exception as e:
                logger.warning(f"Instrument resolve failed: {e}")

        # Fallback: calculate ATM strike manually
        atm_strike = round(spot / 50) * 50
        if opt_type == "CE":
            strike = atm_strike if self.strike_type == "ATM" else (atm_strike - 100 if self.strike_type == "ITM" else atm_strike + 100)
        else:
            strike = atm_strike if self.strike_type == "ATM" else (atm_strike + 100 if self.strike_type == "ITM" else atm_strike - 100)

        if instrument:
            strike = instrument["strike"]

        # Calculate entry premium using Black-Scholes
        from option_resolver import get_next_thursday
        expiry = get_next_thursday()
        days_to_expiry = max(1, (expiry - datetime.date.today()).days)
        T = days_to_expiry / 365.0

        entry_premium = black_scholes_price(spot, strike, T, self.risk_free_rate / 100, self.iv_pct / 100, opt_type)
        if entry_premium < 1.0:
            logger.warning(f"Premium too low ({entry_premium:.2f}), skipping trade.")
            return

        quantity = lot_size * self.lots

        # Place order
        tradingsymbol = instrument["tradingsymbol"] if instrument else f"NIFTY{expiry.strftime('%y%m%d')}{strike}{opt_type}"
        exchange = instrument["exchange"] if instrument else "NFO"

        order_id = kite_connector.place_order(
            tradingsymbol=tradingsymbol,
            exchange=exchange,
            transaction_type="BUY",
            quantity=quantity
        )

        if order_id is None:
            logger.error("Order placement failed. No position opened.")
            return

        self.position = {
            "type": trade_label,
            "option_type": opt_type,
            "tradingsymbol": tradingsymbol,
            "exchange": exchange,
            "strike": strike,
            "entry_datetime": candle["datetime"],
            "entry_spot": spot,
            "entry_premium": entry_premium,
            "initial_T": T,
            "quantity": quantity,
            "lot_size": lot_size,
            "order_id": order_id,
            "sl_price": entry_premium * (1 - self.stop_loss_pct / 100),
            "tp_price": entry_premium * (1 + self.take_profit_pct / 100),
        }

        log_entry = {
            "time": str(candle["datetime"]),
            "action": "ENTRY",
            "type": trade_label,
            "symbol": tradingsymbol,
            "strike": strike,
            "spot": round(spot, 2),
            "premium": round(entry_premium, 2),
            "qty": quantity,
            "order_id": order_id,
            "mode": "PAPER" if config.PAPER_TRADING else "LIVE"
        }
        self.order_log.append(log_entry)
        self.equity_curve.append({"time": str(datetime.date.today()), "value": round(self.starting_capital + self.realized_pnl, 2)})
        logger.info(f"📈 Position OPENED: {trade_label} | {tradingsymbol} | Entry: ₹{entry_premium:.2f} | SL: ₹{self.position['sl_price']:.2f} | TP: ₹{self.position['tp_price']:.2f}")

    def _update_position(self, candle: dict, signal: int):
        """Checks SL/TP/opposite signal for the open position."""
        if not self.position:
            return

        spot = candle["close"]
        T_elapsed = (datetime.datetime.now() - self.position["entry_datetime"]).total_seconds() / (365 * 24 * 3600)
        current_T = max(0.00001, self.position["initial_T"] - T_elapsed)

        current_premium = black_scholes_price(
            spot, self.position["strike"], current_T,
            self.risk_free_rate / 100, self.iv_pct / 100, self.position["option_type"]
        )
        self.unrealized_pnl = (current_premium - self.position["entry_premium"]) * self.position["quantity"]

        # Check exit conditions
        exit_reason = None
        exit_premium = current_premium

        if current_premium <= self.position["sl_price"]:
            exit_reason = "Stop Loss"
            exit_premium = self.position["sl_price"]
        elif current_premium >= self.position["tp_price"]:
            exit_reason = "Take Profit"
            exit_premium = self.position["tp_price"]
        elif signal != 0:
            expected_signal = 1 if self.position["option_type"] == "CE" else -1
            if signal != expected_signal:
                exit_reason = "Opposite Signal"

        if exit_reason:
            self._exit_position(exit_reason, exit_premium)

    def _exit_position(self, reason: str, exit_premium: float = None):
        """Closes the current open position."""
        if not self.position:
            return

        spot = kite_connector.latest_ltp or self.position["entry_spot"]
        T_elapsed = (datetime.datetime.now() - self.position["entry_datetime"]).total_seconds() / (365 * 24 * 3600)
        current_T = max(0.00001, self.position["initial_T"] - T_elapsed)

        if exit_premium is None:
            exit_premium = black_scholes_price(
                spot, self.position["strike"], current_T,
                self.risk_free_rate / 100, self.iv_pct / 100, self.position["option_type"]
            )

        # Place exit order
        kite_connector.place_order(
            tradingsymbol=self.position["tradingsymbol"],
            exchange=self.position["exchange"],
            transaction_type="SELL",
            quantity=self.position["quantity"]
        )

        pnl = (exit_premium - self.position["entry_premium"]) * self.position["quantity"]
        self.realized_pnl += pnl
        self.daily_pnl += pnl
        self.unrealized_pnl = 0.0

        log_entry = {
            "time": str(datetime.datetime.now().replace(microsecond=0)),
            "action": "EXIT",
            "type": self.position["type"],
            "symbol": self.position["tradingsymbol"],
            "strike": self.position["strike"],
            "spot": round(spot, 2),
            "premium": round(exit_premium, 2),
            "qty": self.position["quantity"],
            "reason": reason,
            "pnl": round(pnl, 2),
            "mode": "PAPER" if config.PAPER_TRADING else "LIVE"
        }
        self.order_log.append(log_entry)
        self.equity_curve.append({
            "time": str(datetime.date.today()),
            "value": round(self.starting_capital + self.realized_pnl, 2)
        })

        emoji = "✅" if pnl >= 0 else "❌"
        logger.info(f"{emoji} Position CLOSED: {reason} | PnL: ₹{pnl:+.2f} | Daily PnL: ₹{self.daily_pnl:+.2f}")
        self.position = None

    # ─────────────────────────────────────────────
    # POSITION MONITOR LOOP
    # ─────────────────────────────────────────────
    def _monitor_loop(self):
        """
        Monitors open position every 60 seconds for SL/TP/square-off.
        This runs between candle events as a safety net.
        """
        while self.is_running:
            time.sleep(60)

            with self._lock:
                if not self.position:
                    continue

                now = datetime.datetime.now()

                # Auto square-off at 15:15
                sq_time = datetime.time(config.SQUARE_OFF_HOUR, config.SQUARE_OFF_MINUTE)
                if now.time() >= sq_time:
                    logger.info("⏰ Monitor: Auto square-off.")
                    self._exit_position("Auto Square-Off")
                    continue

                # Real-time LTP check using Kite REST (if connected)
                if kite_connector.is_connected and not config.PAPER_TRADING:
                    ltp = kite_connector.get_ltp(
                        self.position["tradingsymbol"], self.position["exchange"]
                    )
                    if ltp > 0:
                        sl_hit = ltp <= self.position["sl_price"]
                        tp_hit = ltp >= self.position["tp_price"]
                        if sl_hit:
                            self._exit_position("Stop Loss (Monitor)", ltp)
                        elif tp_hit:
                            self._exit_position("Take Profit (Monitor)", ltp)


# Singleton bot instance
live_bot = LiveTradingBot()
