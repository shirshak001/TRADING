"""
option_resolver.py - Resolves Nifty 50 weekly option instrument tokens
Downloads the Kite instruments list and finds the correct tradeable symbol.
"""
import datetime
import requests
import csv
import io
import logging

logger = logging.getLogger(__name__)

# Cache instruments so we don't re-download every request
_instrument_cache = {}
_cache_date = None


def get_next_thursday(from_date: datetime.date = None) -> datetime.date:
    """Returns the next Thursday on or after from_date (weekly expiry)."""
    if from_date is None:
        from_date = datetime.date.today()
    days_ahead = (3 - from_date.weekday()) % 7  # Thursday = 3
    if days_ahead == 0:
        # Today is Thursday — use today unless it's after 3:30 PM
        now = datetime.datetime.now()
        if now.hour >= 15 and now.minute >= 30:
            days_ahead = 7
    return from_date + datetime.timedelta(days=days_ahead)


def get_monthly_expiry(from_date: datetime.date = None) -> datetime.date:
    """Returns the last Thursday of the current month (monthly expiry)."""
    if from_date is None:
        from_date = datetime.date.today()
    # Find last Thursday of this month
    year, month = from_date.year, from_date.month
    if month == 12:
        next_month_first = datetime.date(year + 1, 1, 1)
    else:
        next_month_first = datetime.date(year, month + 1, 1)
    last_day = next_month_first - datetime.timedelta(days=1)
    # Walk backwards to find last Thursday
    offset = (last_day.weekday() - 3) % 7
    return last_day - datetime.timedelta(days=offset)


def fetch_instruments(kite) -> list:
    """
    Fetches the full instrument list from Kite Connect (NSE segment).
    Cached once per day.
    """
    global _instrument_cache, _cache_date

    today = datetime.date.today()
    if _cache_date == today and _instrument_cache:
        return _instrument_cache

    try:
        logger.info("Downloading NSE instruments from Kite Connect...")
        instruments = kite.instruments("NFO")  # NFO = NSE F&O
        _instrument_cache = instruments
        _cache_date = today
        logger.info(f"Downloaded {len(instruments)} NFO instruments.")
        return instruments
    except Exception as e:
        logger.error(f"Failed to fetch instruments: {e}")
        return []


def resolve_option_symbol(kite, spot_price: float, option_type: str, strike_type: str = "ATM",
                           expiry_type: str = "weekly") -> dict | None:
    """
    Resolves the tradeable Nifty option instrument from Kite Connect.

    Args:
        kite: KiteConnect instance (authenticated)
        spot_price: Current Nifty 50 spot price
        option_type: "CE" or "PE"
        strike_type: "ATM", "ITM", or "OTM"
        expiry_type: "weekly" or "monthly"

    Returns:
        dict with keys: tradingsymbol, instrument_token, strike, expiry, lot_size
    """
    instruments = fetch_instruments(kite)
    if not instruments:
        return None

    # Determine ATM strike (Nifty strikes are multiples of 50)
    atm_strike = round(spot_price / 50) * 50

    if option_type == "CE":
        if strike_type == "ATM":
            target_strike = atm_strike
        elif strike_type == "ITM":
            target_strike = atm_strike - 100  # 2 strikes ITM for CE
        else:  # OTM
            target_strike = atm_strike + 100
    else:  # PE
        if strike_type == "ATM":
            target_strike = atm_strike
        elif strike_type == "ITM":
            target_strike = atm_strike + 100  # 2 strikes ITM for PE
        else:  # OTM
            target_strike = atm_strike - 100

    # Determine expiry date
    if expiry_type == "weekly":
        target_expiry = get_next_thursday()
    else:
        target_expiry = get_monthly_expiry()

    # Search for matching instrument
    best_match = None
    min_expiry_diff = None

    for inst in instruments:
        if inst.get("name") != "NIFTY":
            continue
        if inst.get("instrument_type") != option_type:
            continue
        if inst.get("strike") != target_strike:
            continue

        inst_expiry = inst.get("expiry")
        if isinstance(inst_expiry, str):
            inst_expiry = datetime.datetime.strptime(inst_expiry, "%Y-%m-%d").date()
        elif isinstance(inst_expiry, datetime.datetime):
            inst_expiry = inst_expiry.date()

        if inst_expiry < datetime.date.today():
            continue

        diff = abs((inst_expiry - target_expiry).days)
        if min_expiry_diff is None or diff < min_expiry_diff:
            min_expiry_diff = diff
            best_match = inst

    if best_match is None:
        logger.warning(f"No instrument found for NIFTY {target_strike} {option_type} near {target_expiry}")
        return None

    expiry_date = best_match.get("expiry")
    if isinstance(expiry_date, datetime.datetime):
        expiry_date = expiry_date.date()

    return {
        "tradingsymbol": best_match["tradingsymbol"],
        "instrument_token": best_match["instrument_token"],
        "strike": target_strike,
        "expiry": str(expiry_date),
        "lot_size": int(best_match.get("lot_size", 50)),
        "exchange": "NFO"
    }


def get_nifty_spot_token(kite) -> int | None:
    """Returns the instrument token for NIFTY 50 index (for live tick subscription)."""
    try:
        instruments = kite.instruments("NSE")
        for inst in instruments:
            if inst.get("tradingsymbol") == "NIFTY 50":
                return inst["instrument_token"]
    except Exception as e:
        logger.error(f"Could not get Nifty spot token: {e}")
    return 256265  # Fallback: known Nifty 50 token
