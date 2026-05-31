"""
config.py - Configuration & Secrets Manager
Loads Kite Connect API credentials from .env file.
"""
import os
from dotenv import load_dotenv

# Load .env file if it exists
load_dotenv(dotenv_path=os.path.join(os.path.dirname(__file__), ".env"))

# ─────────────────────────────────────────────
# KITE CONNECT CREDENTIALS
# Set these in your .env file, NOT here.
# ─────────────────────────────────────────────
KITE_API_KEY    = os.getenv("KITE_API_KEY", "")
KITE_API_SECRET = os.getenv("KITE_API_SECRET", "")

# ─────────────────────────────────────────────
# TRADING SAFETY SETTINGS
# ─────────────────────────────────────────────
# Paper Trading = True means NO real orders are placed (simulation only)
# Switch to False only when you are confident in the strategy.
PAPER_TRADING   = os.getenv("PAPER_TRADING", "true").lower() == "true"

# Maximum daily loss in INR - bot auto-stops if this is breached
MAX_DAILY_LOSS  = float(os.getenv("MAX_DAILY_LOSS", "5000"))

# Number of Nifty lots per trade (1 lot = 50 units)
LOT_SIZE        = int(os.getenv("LOT_SIZE", "1"))

# Auto square-off all positions at this time (IST)
SQUARE_OFF_HOUR   = 15
SQUARE_OFF_MINUTE = 15

# ─────────────────────────────────────────────
# KITE CONNECT ENDPOINTS
# ─────────────────────────────────────────────
KITE_LOGIN_URL   = "https://kite.zerodha.com/connect/login?api_key={api_key}&v=3"
REDIRECT_URL     = "http://127.0.0.1:8000/api/kite/callback"
