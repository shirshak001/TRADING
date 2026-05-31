import os
import glob
import math
import datetime
import threading
import logging
import pandas as pd
import numpy as np
from fastapi import FastAPI, Query, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from typing import Optional
import uvicorn
import yfinance as yf

# Live trading modules
try:
    from kite_connector import kite_connector
    from live_trader import live_bot
    import config
    LIVE_TRADING_ENABLED = True
except Exception as _e:
    LIVE_TRADING_ENABLED = False
    logging.warning(f"Live trading modules not loaded: {_e}")

logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(levelname)s] %(name)s: %(message)s')

app = FastAPI(title="Nifty 50 Option Trading System")

# Enable CORS for frontend integration
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Global variables
KAGGLE_DATA_DIR = os.path.expanduser(r"~/.cache/kagglehub/datasets/debashis74017/nifty-50-minute-data")
DATA_STATUS = {
    "kaggle_download_running": False,
    "data_source": "Simulated",
    "loaded_records": 0,
    "last_updated": None
}
DF_KAGGL = None  # Kaggle historical data
DF_SIM = None    # Simulated Nifty data
DF_YFIN = None   # Yahoo Finance real-time data

# ==========================================
# 1. BLACK-SCHOLES OPTION PRICING ENGINE
# ==========================================

def norm_cdf(x):
    """Cumulative standard normal distribution function using math.erf"""
    return (1.0 + math.erf(x / math.sqrt(2.0))) / 2.0

def black_scholes_price(S, K, T, r, sigma, option_type="CE"):
    """
    S: Spot price
    K: Strike price
    T: Time to expiry (in years)
    r: Risk-free rate (decimal, e.g., 0.07 for 7%)
    sigma: Implied volatility (decimal, e.g., 0.15 for 15%)
    option_type: "CE" for Call, "PE" for Put
    """
    # Prevent divide by zero or negative T
    if T <= 0.00001:
        if option_type == "CE":
            return max(0.0, S - K)
        else:
            return max(0.0, K - S)
            
    if S <= 0 or K <= 0 or sigma <= 0:
        return 0.0
        
    try:
        d1 = (math.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * math.sqrt(T))
        d2 = d1 - sigma * math.sqrt(T)
        
        if option_type == "CE":
            price = S * norm_cdf(d1) - K * math.exp(-r * T) * norm_cdf(d2)
        else:
            price = K * math.exp(-r * T) * norm_cdf(-d2) - S * norm_cdf(-d1)
            
        return max(0.0, price)
    except Exception as e:
        # Fallback to intrinsic value if numerical error occurs
        if option_type == "CE":
            return max(0.0, S - K)
        else:
            return max(0.0, K - S)

# ==========================================
# 2. DATA MANAGER AND SYNTHETIC GENERATOR
# ==========================================

def generate_synthetic_nifty_data(days=90):
    """
    Generates realistic Nifty 50 1-minute data for the last N trading days.
    Includes intraday patterns, random walk drift, market open gaps, and volatility.
    Nifty index spot price is simulated around 22,000.
    """
    print(f"Generating {days} days of high-fidelity synthetic Nifty 50 minute data...")
    
    # 1 day has 375 minutes (9:15 AM to 3:30 PM, inclusive of start and end)
    # Trading hours: 9:15 to 15:30 -> 6 hours 15 mins -> 375 minutes
    start_date = datetime.datetime.now() - datetime.timedelta(days=days * 1.5)
    trading_days = []
    curr = start_date
    while len(trading_days) < days:
        # Skip weekends
        if curr.weekday() < 5:
            trading_days.append(curr.date())
        curr += datetime.timedelta(days=1)
        
    base_price = 22000.0
    records = []
    
    # Volatility parameters
    daily_vol = 0.008  # 0.8% daily move
    min_vol = 0.0004   # minute-level volatility
    
    for i, t_day in enumerate(trading_days):
        # Open Gap
        gap_percent = np.random.normal(0, 0.003)  # 0.3% standard deviation gaps
        base_price = base_price * (1 + gap_percent)
        
        # Open price at 9:15
        open_p = base_price
        
        # Intraday drift direction for this day
        day_trend = np.random.choice([-1, 0, 1], p=[0.35, 0.3, 0.35])
        day_drift = day_trend * (daily_vol / 375.0)
        
        curr_price = open_p
        
        # Generate minutes
        for minute in range(375):
            dt = datetime.datetime.combine(t_day, datetime.time(9, 15)) + datetime.timedelta(minutes=minute)
            
            # Simulated return
            ret = np.random.normal(day_drift, min_vol)
            
            # Intraday volatility smile (higher volatility near open and close)
            time_factor = 1.0
            if minute < 30:  # first 30 mins
                time_factor = 1.8
            elif minute > 345:  # last 30 mins
                time_factor = 1.5
                
            ret *= time_factor
            
            close_p = curr_price * (1 + ret)
            
            # Form high and low
            high_p = max(curr_price, close_p) * (1 + abs(np.random.normal(0, min_vol * 0.5)))
            low_p = min(curr_price, close_p) * (1 - abs(np.random.normal(0, min_vol * 0.5)))
            
            records.append({
                "datetime": dt,
                "open": round(curr_price, 2),
                "high": round(high_p, 2),
                "low": round(low_p, 2),
                "close": round(close_p, 2),
                "volume": int(np.random.lognormal(9.5, 0.8))
            })
            curr_price = close_p
            
        base_price = curr_price # Set base for tomorrow
        
    df = pd.DataFrame(records)
    df.set_index("datetime", inplace=True)
    return df

def try_load_kaggle_data():
    """
    Locates and loads the specific pre-resampled NIFTY 50 15-minute CSV file
    from the Kaggle dataset cache directory.
    """
    global DF_KAGGL, DATA_STATUS
    
    if not os.path.exists(KAGGLE_DATA_DIR):
        print(f"Kaggle cache directory {KAGGLE_DATA_DIR} does not exist yet.")
        return False
        
    # Walk the directory recursively to find the NIFTY 50_15minute.csv file
    target_file = None
    for root, dirs, files in os.walk(KAGGLE_DATA_DIR):
        for file in files:
            if file == "NIFTY 50_15minute.csv":
                target_file = os.path.join(root, file)
                break
        if target_file:
            break
            
    if not target_file:
        print("NIFTY 50_15minute.csv not found in Kaggle cache.")
        return False
        
    print(f"Loading Nifty 50 15-minute index data from: {target_file}")
    try:
        # Load columns
        df = pd.read_csv(target_file, parse_dates=['date'])
        
        # Standardize columns to standard names
        df.rename(columns={
            'date': 'datetime',
            'Open': 'open',
            'High': 'high',
            'Low': 'low',
            'Close': 'close',
            'Volume': 'volume'
        }, inplace=True)
        
        df.set_index('datetime', inplace=True)
        
        # Sort and clean index
        df = df.sort_index()
        df = df[~df.index.duplicated(keep='first')]
        df = df[['open', 'high', 'low', 'close']].dropna()
        
        DF_KAGGL = df
        DATA_STATUS["data_source"] = "Kaggle Dataset (Real)"
        DATA_STATUS["loaded_records"] = len(DF_KAGGL)
        DATA_STATUS["last_updated"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        print(f"Successfully loaded {len(DF_KAGGL)} bars from Kaggle Nifty 50 15m dataset.")
        return True
    except Exception as e:
        print(f"Error loading Kaggle CSV {target_file}: {e}")
        return False

def load_yfinance_data():
    """
    Downloads Nifty 50 Index (^NSEI) 15-minute candles for the last 60 days
    from Yahoo Finance.
    """
    global DF_YFIN, DATA_STATUS
    print("Downloading Nifty 50 live data from Yahoo Finance...")
    try:
        # ^NSEI is the Yahoo symbol for Nifty 50 Index
        # 15m interval allows up to 60 days of historical data
        ticker = yf.Ticker("^NSEI")
        df = ticker.history(period="60d", interval="15m")
        
        if df.empty:
            print("Received empty dataset from Yahoo Finance.")
            return False
            
        # Standardize columns to lowercase
        df.reset_index(inplace=True)
        # Look for datetime or Datetime column
        time_col = None
        for col in df.columns:
            if 'date' in col.lower() or 'time' in col.lower():
                time_col = col
                break
        
        if not time_col:
            time_col = df.columns[0]
            
        df.rename(columns={
            time_col: 'datetime',
            'Open': 'open',
            'High': 'high',
            'Low': 'low',
            'Close': 'close',
            'Volume': 'volume'
        }, inplace=True)
        
        # Clean datetime format (remove timezone if any for standard parsing)
        df['datetime'] = pd.to_datetime(df['datetime']).dt.tz_localize(None)
        df.set_index('datetime', inplace=True)
        
        # Keep only required columns
        df = df[['open', 'high', 'low', 'close']].dropna()
        
        DF_YFIN = df
        DATA_STATUS["data_source"] = "Yahoo Finance Live (^NSEI)"
        DATA_STATUS["loaded_records"] = len(DF_YFIN)
        DATA_STATUS["last_updated"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        print(f"Loaded {len(DF_YFIN)} live Nifty 15-min bars from Yahoo Finance.")
        return True
    except Exception as e:
        print(f"Error loading yfinance data: {e}")
        return False

def initialize_data():
    """Initializes the dataset, checking for Kaggle data first, then falling back to simulated data."""
    global DF_KAGGL, DF_SIM, DATA_STATUS
    
    success = try_load_kaggle_data()
    if not success:
        # Fallback to simulated data
        df_sim = generate_synthetic_nifty_data(days=120)
        # Resample simulated data
        DF_SIM = df_sim.resample('15Min').agg({
            'open': 'first',
            'high': 'max',
            'low': 'min',
            'close': 'last'
        }).dropna()
        DATA_STATUS["data_source"] = "Simulated (Kaggle download pending/stalled)"
        DATA_STATUS["loaded_records"] = len(DF_SIM)
        DATA_STATUS["last_updated"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        
    print(f"Data initialized. Total simulated bars: {len(DF_SIM) if DF_SIM is not None else 0}")

# ==========================================
# 3. TRADING STRATEGY BACKTEST ENGINE
# ==========================================

def get_weekly_expiry(trade_date):
    """Calculates the date of the next Thursday (weekly options expiry)"""
    days_ahead = 3 - trade_date.weekday() # Thursday is 3
    if days_ahead < 0: # Already past Thursday
        days_ahead += 7
    return trade_date + datetime.timedelta(days=days_ahead)

def run_backtest_engine(
    strategy_name="EMA_Crossover",
    fast_ema=9,
    slow_ema=21,
    orb_minutes=15,
    stop_loss_pct=15.0,     # Stop loss on option premium
    take_profit_pct=30.0,   # Take profit on option premium
    strike_type="ATM",      # "ATM", "ITM", "OTM"
    option_type="CE_PE",    # "CE_PE" (trades both calls/puts depending on signal), "CE" (only calls), "PE" (only puts)
    iv_pct=16.0,            # Implied volatility input
    risk_free_rate=7.0,     # Risk free rate input
    data_source="Simulated"  # Custom data source selection
):
    global DF_KAGGL, DF_SIM, DF_YFIN
    
    # Select the dataset based on data_source parameter
    if data_source == "Kaggle":
        if DF_KAGGL is None:
            # Try to load downloaded CSV files
            success = try_load_kaggle_data()
            if not success:
                raise Exception("Kaggle Nifty 50 dataset is not ready yet. Please wait for the download to finish or use Yahoo Finance Live.")
        df = DF_KAGGL.copy()
    elif data_source == "YahooFinance":
        # Always fetch fresh live data to ensure real-time signals
        success = load_yfinance_data()
        if not success:
            if DF_YFIN is not None:
                print("Using cached yfinance data due to fetch error.")
                df = DF_YFIN.copy()
            else:
                raise Exception("Failed to fetch live Nifty 50 data from Yahoo Finance. Check internet connection.")
        else:
            df = DF_YFIN.copy()
    else: # Simulated Nifty Data
        if DF_SIM is None:
            # Make sure simulated data is initialized
            df_sim = generate_synthetic_nifty_data(days=120)
            DF_SIM = df_sim.resample('15Min').agg({
                'open': 'first',
                'high': 'max',
                'low': 'min',
                'close': 'last'
            }).dropna()
        df = DF_SIM.copy()
        
    if df is None or len(df) == 0:
        return {"error": "No data available."}
    
    # Calculate indicators
    if strategy_name == "EMA_Crossover":
        df['fast_ema'] = df['close'].ewm(span=fast_ema, adjust=False).mean()
        df['slow_ema'] = df['close'].ewm(span=slow_ema, adjust=False).mean()
        
        # Calculate Crossovers
        df['signal'] = 0
        # Fast EMA crosses above Slow EMA -> Long Signal (1)
        df.loc[(df['fast_ema'] > df['slow_ema']) & (df['fast_ema'].shift(1) <= df['slow_ema'].shift(1)), 'signal'] = 1
        # Fast EMA crosses below Slow EMA -> Short Signal (-1)
        df.loc[(df['fast_ema'] < df['slow_ema']) & (df['fast_ema'].shift(1) >= df['slow_ema'].shift(1)), 'signal'] = -1
        
    elif strategy_name == "ORB":
        # Opening Range Breakout
        df['date'] = df.index.date
        df['time'] = df.index.time
        
        # Group by date and find the range of the first bar(s) of the day
        # Indian markets open at 9:15 AM. 15-minute ORB is 9:15 to 9:30.
        # We need the High/Low of candles where time is 09:15:00
        # If orb_minutes is 30, it is 09:15:00 and 09:30:00
        bars_needed = orb_minutes // 15
        
        # Store day's opening ranges
        daily_ranges = {}
        for date, group in df.groupby('date'):
            if len(group) >= bars_needed:
                first_bars = group.head(bars_needed)
                daily_ranges[date] = {
                    'high': first_bars['high'].max(),
                    'low': first_bars['low'].min()
                }
                
        df['signal'] = 0
        df['orb_high'] = np.nan
        df['orb_low'] = np.nan
        
        # Populate opening range values
        for date, ranges in daily_ranges.items():
            df.loc[df['date'] == date, 'orb_high'] = ranges['high']
            df.loc[df['date'] == date, 'orb_low'] = ranges['low']
            
        # Strategy logic: Enter on breakout of opening range (after the opening range bars)
        # Prevent signals inside the opening range itself
        for i in range(1, len(df)):
            curr_date = df.index[i].date()
            prev_date = df.index[i-1].date()
            
            # Skip first N bars of the day
            day_bars = df[df.index.date == curr_date]
            curr_bar_idx_in_day = len(day_bars[day_bars.index <= df.index[i]])
            
            if curr_bar_idx_in_day <= bars_needed:
                continue
                
            # If no position and close crosses above ORB High
            if df['close'].iloc[i] > df['orb_high'].iloc[i] and df['close'].iloc[i-1] <= df['orb_high'].iloc[i-1]:
                df.iloc[i, df.columns.get_loc('signal')] = 1
            # If no position and close crosses below ORB Low
            elif df['close'].iloc[i] < df['orb_low'].iloc[i] and df['close'].iloc[i-1] >= df['orb_low'].iloc[i-1]:
                df.iloc[i, df.columns.get_loc('signal')] = -1
                
    else:
        return {"error": "Unknown strategy."}

    # ==========================================
    # TRADE SIMULATOR LOOP
    # ==========================================
    trades = []
    position = None # None, or dict representing open trade
    
    # Financial parameters
    r_val = risk_free_rate / 100.0
    sigma_val = iv_pct / 100.0
    lot_size = 50 # Nifty 50 contract size
    
    # We will simulate buying options
    # In a long signal (signal = 1), we BUY Call Option (CE)
    # In a short signal (signal = -1), we BUY Put Option (PE)
    
    for i in range(len(df)):
        current_time = df.index[i]
        spot_price = df['close'].iloc[i]
        high_spot = df['high'].iloc[i]
        low_spot = df['low'].iloc[i]
        sig = df['signal'].iloc[i]
        
        # 1. CHECK IF WE HAVE AN ACTIVE POSITION TO UPDATE OR EXIT
        if position is not None:
            # Update expiry parameters
            entry_date = position['entry_datetime'].date()
            expiry_date = get_weekly_expiry(entry_date)
            
            # Time elapsed since entry (in days)
            time_delta = current_time - position['entry_datetime']
            days_elapsed = time_delta.total_seconds() / (24 * 3600)
            
            # Remaining time to expiry at current bar
            current_T = position['initial_T'] - (days_elapsed / 365.0)
            
            # Recalculate option price at current spot price
            curr_opt_price = black_scholes_price(
                S=spot_price,
                K=position['strike'],
                T=current_T,
                r=r_val,
                sigma=sigma_val,
                option_type=position['option_contract']
            )
            
            # Estimate high/low option price in this bar for SL/TP check
            # Best-case scenario (for TP): spot hit high (for CE) or low (for PE)
            # Worst-case scenario (for SL): spot hit low (for CE) or high (for PE)
            if position['option_contract'] == "CE":
                bar_max_opt = black_scholes_price(high_spot, position['strike'], current_T, r_val, sigma_val, "CE")
                bar_min_opt = black_scholes_price(low_spot, position['strike'], current_T, r_val, sigma_val, "CE")
            else:
                bar_max_opt = black_scholes_price(low_spot, position['strike'], current_T, r_val, sigma_val, "PE")
                bar_min_opt = black_scholes_price(high_spot, position['strike'], current_T, r_val, sigma_val, "PE")
                
            # Check Stop Loss or Take Profit
            exit_reason = None
            exit_price = curr_opt_price
            
            # If option drops below SL threshold
            sl_price = position['entry_premium'] * (1 - stop_loss_pct / 100.0)
            tp_price = position['entry_premium'] * (1 + take_profit_pct / 100.0)
            
            if bar_min_opt <= sl_price:
                exit_reason = "Stop Loss"
                exit_price = sl_price
            elif bar_max_opt >= tp_price:
                exit_reason = "Take Profit"
                exit_price = tp_price
            # Expiry Exit
            elif current_T <= 0.0001:
                exit_reason = "Expired"
                exit_price = curr_opt_price
            # End of Day Exit (Optional, ORB trades are usually intraday)
            elif strategy_name == "ORB" and current_time.time() >= datetime.time(15, 15):
                exit_reason = "End of Day"
                exit_price = curr_opt_price
            # Opposite Signal Exit
            elif sig != 0 and sig != (1 if position['type'] == 'Buy Call' else -1):
                exit_reason = "Opposite Crossover"
                exit_price = curr_opt_price
                
            if exit_reason is not None:
                # Close Position
                pnl_per_unit = exit_price - position['entry_premium']
                pnl = pnl_per_unit * lot_size
                pnl_pct = (pnl_per_unit / position['entry_premium']) * 100 if position['entry_premium'] > 0 else 0
                
                trades.append({
                    "id": len(trades) + 1,
                    "type": position['type'],
                    "strike": position['strike'],
                    "entry_time": position['entry_datetime'].strftime("%Y-%m-%d %H:%M"),
                    "entry_spot": round(position['entry_spot'], 2),
                    "entry_premium": round(position['entry_premium'], 2),
                    "exit_time": current_time.strftime("%Y-%m-%d %H:%M"),
                    "exit_spot": round(spot_price, 2),
                    "exit_premium": round(exit_price, 2),
                    "exit_reason": exit_reason,
                    "pnl": round(pnl, 2),
                    "pnl_pct": round(pnl_pct, 2)
                })
                position = None
                
        # 2. CHECK IF WE CAN OPEN A NEW POSITION
        # (Only if we aren't holding one and we have a signal)
        if position is None and sig != 0:
            trade_type = None
            opt_contract = None
            
            if sig == 1 and (option_type == "CE_PE" or option_type == "CE"):
                trade_type = "Buy Call"
                opt_contract = "CE"
            elif sig == -1 and (option_type == "CE_PE" or option_type == "PE"):
                trade_type = "Buy Put"
                opt_contract = "PE"
                
            if trade_type is not None:
                # Strike Selection (Nifty strikes are multiples of 50)
                atm_strike = round(spot_price / 50.0) * 50
                
                if opt_contract == "CE":
                    if strike_type == "ATM":
                        strike = atm_strike
                    elif strike_type == "ITM":
                        strike = atm_strike - 100
                    else: # OTM
                        strike = atm_strike + 100
                else: # PE
                    if strike_type == "ATM":
                        strike = atm_strike
                    elif strike_type == "ITM":
                        strike = atm_strike + 100
                    else: # OTM
                        strike = atm_strike - 100
                        
                # Expiry Details (estimate 5 days remaining if starting a trade)
                # Next thursday minus current date
                expiry_date = get_weekly_expiry(current_time.date())
                days_to_expiry = max(1, (expiry_date - current_time.date()).days)
                
                # Setup T in years
                initial_T = days_to_expiry / 365.0
                
                # Calculate entry premium
                entry_premium = black_scholes_price(
                    S=spot_price,
                    K=strike,
                    T=initial_T,
                    r=r_val,
                    sigma=sigma_val,
                    option_type=opt_contract
                )
                
                # Prevent entering if premium is extremely cheap or zero
                if entry_premium > 1.0:
                    position = {
                        "type": trade_type,
                        "option_contract": opt_contract,
                        "strike": strike,
                        "entry_datetime": current_time,
                        "entry_spot": spot_price,
                        "entry_premium": entry_premium,
                        "initial_T": initial_T
                    }

    # ==========================================
    # METRICS CALCULATION
    # ==========================================
    if not trades:
        return {
            "summary": {
                "total_trades": 0,
                "net_profit": 0,
                "win_rate": 0,
                "profit_factor": 0,
                "max_drawdown": 0
            },
            "trades": [],
            "equity_curve": []
        }
        
    trades_df = pd.DataFrame(trades)
    
    net_profit = trades_df['pnl'].sum()
    wins = trades_df[trades_df['pnl'] > 0]
    losses = trades_df[trades_df['pnl'] <= 0]
    
    win_rate = (len(wins) / len(trades_df)) * 100
    
    total_gains = wins['pnl'].sum()
    total_losses = abs(losses['pnl'].sum())
    profit_factor = total_gains / total_losses if total_losses > 0 else total_gains
    
    # Calculate Equity Curve and Drawdown
    equity = 100000.0  # Starting capital 1 Lakh INR
    equity_curve = [{"time": df.index[0].strftime("%Y-%m-%d"), "value": equity}]
    
    max_equity = equity
    max_dd_val = 0.0
    
    for tr in trades:
        equity += tr['pnl']
        if equity > max_equity:
            max_equity = equity
        dd = (max_equity - equity) / max_equity * 100
        if dd > max_dd_val:
            max_dd_val = dd
        equity_curve.append({
            "time": tr['exit_time'],
            "value": round(equity, 2)
        })
        
    # Standardize charts data: 15-minute candlesticks for display
    # Keep the last 300 bars for speed, or sample down
    chart_candles = []
    # Fetch subset for rendering
    df_subset = df.tail(300)
    for idx, row in df_subset.iterrows():
        candle = {
            "time": idx.timestamp(),
            "open": row['open'],
            "high": row['high'],
            "low": row['low'],
            "close": row['close']
        }
        if strategy_name == "EMA_Crossover":
            candle["fast_ema"] = round(row['fast_ema'], 2)
            candle["slow_ema"] = round(row['slow_ema'], 2)
        elif strategy_name == "ORB":
            candle["orb_high"] = round(row['orb_high'], 2) if not pd.isna(row['orb_high']) else None
            candle["orb_low"] = round(row['orb_low'], 2) if not pd.isna(row['orb_low']) else None
            
        # Include signal marker if any
        if row['signal'] != 0:
            candle["signal"] = "Buy" if row['signal'] == 1 else "Sell"
            
        chart_candles.append(candle)

    return {
        "summary": {
            "total_trades": len(trades_df),
            "net_profit": round(net_profit, 2),
            "win_rate": round(win_rate, 2),
            "profit_factor": round(profit_factor, 2),
            "max_drawdown": round(max_dd_val, 2),
            "wins_count": len(wins),
            "losses_count": len(losses)
        },
        "trades": trades,
        "equity_curve": equity_curve,
        "chart_data": chart_candles
    }

# ==========================================
# 4. API ROUTING / CONTROLLER
# ==========================================

class BacktestRequest(BaseModel):
    strategy: str = "EMA_Crossover"
    fast_ema: int = 9
    slow_ema: int = 21
    orb_minutes: int = 15
    stop_loss_pct: float = 15.0
    take_profit_pct: float = 30.0
    strike_type: str = "ATM"
    option_type: str = "CE_PE"
    iv_pct: float = 16.0
    risk_free_rate: float = 7.0
    data_source: str = "Simulated"

@app.get("/api/status")
def get_status():
    """Returns dataset loading and download status"""
    return DATA_STATUS

@app.post("/api/backtest")
def run_backtest(req: BacktestRequest):
    """Executes option backtest with user defined parameters"""
    try:
        results = run_backtest_engine(
            strategy_name=req.strategy,
            fast_ema=req.fast_ema,
            slow_ema=req.slow_ema,
            orb_minutes=req.orb_minutes,
            stop_loss_pct=req.stop_loss_pct,
            take_profit_pct=req.take_profit_pct,
            strike_type=req.strike_type,
            option_type=req.option_type,
            iv_pct=req.iv_pct,
            risk_free_rate=req.risk_free_rate,
            data_source=req.data_source
        )
        return results
    except Exception as e:
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=400, detail=str(e))

@app.post("/api/trigger-reload")
def reload_data():
    """Tries to check and load downloaded Kaggle data"""
    success = try_load_kaggle_data()
    if success:
        return {"status": "Success", "message": "Kaggle dataset loaded successfully."}
    else:
        return {"status": "Pending", "message": "Kaggle CSV files not found. Still using simulated data."}

@app.on_event("startup")
def startup_event():
    threading.Thread(target=run_download_monitor, daemon=True).start()

# Auto start thread to inspect dataset or keep downloading
def run_download_monitor():
    print("Background data initializer started.")
    initialize_data()

# ==========================================
# 5. KITE CONNECT LIVE TRADING ROUTES
# ==========================================

class TokenRequest(BaseModel):
    request_token: str

class AccessTokenRequest(BaseModel):
    access_token: str

class LiveStartRequest(BaseModel):
    strategy: str = "EMA_Crossover"
    fast_ema: int = 9
    slow_ema: int = 21
    orb_minutes: int = 15
    stop_loss_pct: float = 15.0
    take_profit_pct: float = 30.0
    strike_type: str = "ATM"
    option_type: str = "CE_PE"
    iv_pct: float = 16.0
    risk_free_rate: float = 7.0
    lots: int = 1

class SaveCredentialsRequest(BaseModel):
    api_key: str
    api_secret: str
    paper_trading: bool = True
    max_daily_loss: float = 5000.0
    lot_size: int = 1

@app.get("/api/kite/status")
def kite_status():
    """Returns Kite Connect connection status and account info."""
    if not LIVE_TRADING_ENABLED:
        return {"connected": False, "reason": "Live trading module not loaded"}
    margins = kite_connector.get_margins() if kite_connector.is_connected else {}
    equity_margin = 0
    try:
        equity_margin = margins.get("equity", {}).get("available", {}).get("live_balance", 0)
    except Exception:
        pass
    return {
        "connected": kite_connector.is_connected,
        "ticker_running": kite_connector.is_ticker_running,
        "bot_running": live_bot.is_running,
        "paper_trading": config.PAPER_TRADING if LIVE_TRADING_ENABLED else True,
        "user_name": kite_connector.profile.get("user_name", ""),
        "email": kite_connector.profile.get("email", ""),
        "available_margin": equity_margin,
        "api_key_set": bool(config.KITE_API_KEY),
        "daily_pnl": round(live_bot.daily_pnl, 2),
        "realized_pnl": round(live_bot.realized_pnl, 2),
        "unrealized_pnl": round(live_bot.unrealized_pnl, 2),
        "latest_ltp": kite_connector.latest_ltp
    }

@app.post("/api/kite/save-credentials")
def save_credentials(req: SaveCredentialsRequest):
    """Saves Kite API credentials to .env file."""
    env_path = os.path.join(os.path.dirname(__file__), ".env")
    lines = [
        f"KITE_API_KEY={req.api_key}\n",
        f"KITE_API_SECRET={req.api_secret}\n",
        f"PAPER_TRADING={'true' if req.paper_trading else 'false'}\n",
        f"MAX_DAILY_LOSS={req.max_daily_loss}\n",
        f"LOT_SIZE={req.lot_size}\n",
    ]
    with open(env_path, "w") as f:
        f.writelines(lines)
    # Reload config values
    if LIVE_TRADING_ENABLED:
        config.KITE_API_KEY    = req.api_key
        config.KITE_API_SECRET = req.api_secret
        config.PAPER_TRADING   = req.paper_trading
        config.MAX_DAILY_LOSS  = req.max_daily_loss
        config.LOT_SIZE        = req.lot_size
    return {"status": "saved", "message": "Credentials saved to .env file."}

@app.get("/api/kite/login-url")
def kite_login_url():
    """Returns Kite Connect OAuth login URL."""
    if not LIVE_TRADING_ENABLED:
        raise HTTPException(status_code=503, detail="Live trading not enabled")
    if not config.KITE_API_KEY:
        raise HTTPException(status_code=400, detail="KITE_API_KEY not set. Save credentials first.")
    try:
        url = kite_connector.get_login_url()
        return {"login_url": url}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/kite/set-token")
def set_request_token(req: TokenRequest):
    """Exchanges request_token for access_token and creates Kite session."""
    if not LIVE_TRADING_ENABLED:
        raise HTTPException(status_code=503, detail="Live trading not enabled")
    try:
        session_data = kite_connector.create_session(req.request_token)
        return {"status": "connected", "session": session_data}
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Session creation failed: {str(e)}")

@app.post("/api/kite/set-access-token")
def set_access_token(req: AccessTokenRequest):
    """Directly sets an access token (useful for same-day re-use)."""
    if not LIVE_TRADING_ENABLED:
        raise HTTPException(status_code=503, detail="Live trading not enabled")
    try:
        kite_connector.set_access_token(req.access_token)
        return {"status": "connected"}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

@app.get("/api/kite/callback")
def kite_callback(request_token: str = Query(None)):
    """Handles Kite Connect OAuth callback. Auto-exchanges the request_token."""
    if not request_token:
        return JSONResponse({"error": "No request_token in callback"}, status_code=400)
    try:
        if LIVE_TRADING_ENABLED:
            session_data = kite_connector.create_session(request_token)
            html = f"""
            <html><body style='font-family:sans-serif;background:#0d0b14;color:#eee;padding:40px;'>
            <h2 style='color:#00f0a8'>✅ Kite Connected!</h2>
            <p>Welcome, <b>{session_data.get('user_name', 'Trader')}</b></p>
            <p>Access Token: <code style='background:#1a1626;padding:4px 8px;border-radius:4px'>{session_data.get('access_token','')}</code></p>
            <p style='color:#aaa'>You can now close this window and return to the dashboard.</p>
            <script>setTimeout(() => window.close(), 5000);</script>
            </body></html>
            """
        else:
            html = "<html><body>Live trading module not available.</body></html>"
        from fastapi.responses import HTMLResponse
        return HTMLResponse(html)
    except Exception as e:
        from fastapi.responses import HTMLResponse
        return HTMLResponse(f"<html><body style='background:#0d0b14;color:#ff477e;padding:40px'><h2>❌ Connection Failed</h2><p>{str(e)}</p></body></html>", status_code=500)

@app.post("/api/kite/live/start")
def start_live_trading(req: LiveStartRequest):
    """Starts the live trading bot."""
    if not LIVE_TRADING_ENABLED:
        raise HTTPException(status_code=503, detail="Live trading not enabled")
    if not kite_connector.is_connected and not config.PAPER_TRADING:
        raise HTTPException(status_code=400, detail="Not connected to Kite. Login first or enable Paper Trading.")
    try:
        config_dict = req.model_dump()
        live_bot.start(strategy_config=config_dict)
        mode = "PAPER" if config.PAPER_TRADING else "LIVE"
        return {"status": "started", "mode": mode, "strategy": req.strategy}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/kite/live/stop")
def stop_live_trading():
    """Stops the live trading bot and closes all open positions."""
    if not LIVE_TRADING_ENABLED:
        raise HTTPException(status_code=503, detail="Live trading not enabled")
    live_bot.stop()
    return {"status": "stopped"}

@app.get("/api/kite/live/positions")
def get_live_positions():
    """Returns current open option position and unrealized P&L."""
    if not LIVE_TRADING_ENABLED:
        return {"position": None, "unrealized_pnl": 0}
    pos = live_bot.position
    if pos:
        pos_out = dict(pos)
        pos_out["entry_datetime"] = str(pos_out.get("entry_datetime", ""))
        pos_out["unrealized_pnl"] = round(live_bot.unrealized_pnl, 2)
        pos_out["current_ltp"]    = kite_connector.latest_ltp
    else:
        pos_out = None
    return {
        "position": pos_out,
        "unrealized_pnl": round(live_bot.unrealized_pnl, 2),
        "realized_pnl": round(live_bot.realized_pnl, 2),
        "daily_pnl": round(live_bot.daily_pnl, 2)
    }

@app.get("/api/kite/live/orders")
def get_live_orders():
    """Returns today's order log from the trading bot."""
    if not LIVE_TRADING_ENABLED:
        return {"orders": []}
    return {"orders": live_bot.order_log}

@app.get("/api/kite/live/candles")
def get_live_candles():
    """Returns recent completed 15-minute candles from the live ticker."""
    if not LIVE_TRADING_ENABLED:
        return {"candles": []}
    candles = kite_connector.candle_builder.get_candles()
    current = kite_connector.candle_builder.get_current_candle()
    out = []
    for c in candles[-100:]:
        out.append({
            "time": int(c["datetime"].timestamp()),
            "open": c["open"], "high": c["high"],
            "low": c["low"], "close": c["close"]
        })
    if current:
        out.append({
            "time": int(current["datetime"].timestamp()),
            "open": current["open"], "high": current["high"],
            "low": current["low"], "close": current["close"],
            "is_current": True
        })
    return {"candles": out, "ltp": kite_connector.latest_ltp}

@app.get("/api/kite/live/equity")
def get_live_equity():
    """Returns the live trading equity curve."""
    if not LIVE_TRADING_ENABLED:
        return {"equity_curve": []}
    return {"equity_curve": live_bot.equity_curve}

# ==========================================
# STATIC FILE SERVING
# ==========================================
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

@app.get("/")
def read_index():
    return FileResponse("index.html")

# Mount current directory at root to serve style.css, app.js
app.mount("/", StaticFiles(directory="."), name="static")

# ==========================================
# MAIN EXECUTION
# ==========================================
if __name__ == "__main__":
    uvicorn.run("backend:app", host="127.0.0.1", port=8000, reload=False)
