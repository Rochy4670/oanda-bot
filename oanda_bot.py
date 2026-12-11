# Starter OANDA bot - PRACTICE ACCOUNT ONLY. Not financial advice.
# Token and account ID come from GitHub Secrets, never type them here.
import datetime
import json
import os
import sys
import time

import requests

# ===== STRATEGY SETTINGS (safe to edit) =====
INSTRUMENT = "EUR_USD"
GRANULARITY = "H1"
FAST = 20
SLOW = 50
UNITS = 1000
STOP_LOSS_PIPS = 20
TAKE_PROFIT_PIPS = 40
DAILY_LOSS_LIMIT_PCT = 3.0
CHECK_EVERY_SECONDS = 60
# ============================================

API_TOKEN = os.environ.get("OANDA_TOKEN", "").strip()
ACCOUNT_ID = os.environ.get("OANDA_ACCOUNT_ID", "").strip()

BASE_URL = "https://api-fxpractice.oanda.com/v3"
PIP = 0.01 if "JPY" in INSTRUMENT else 0.0001
DECIMALS = 3 if "JPY" in INSTRUMENT else 5
HEADERS = {
    "Authorization": f"Bearer {API_TOKEN}",
    "Content-Type": "application/json",
}
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot_state.json")


def log(msg):
    print(f"[{datetime.datetime.utcnow():%Y-%m-%d %H:%M:%S} UTC] {msg}", flush=True)


def api(method, path, **kwargs):
    r = requests.request(method, BASE_URL + path, headers=HEADERS, timeout=20, **kwargs)
    if r.status_code >= 400:
        raise RuntimeError(f"OANDA error {r.status_code}: {r.text}")
    return r.json()


def get_closes():
    data = api("GET", f"/instruments/{INSTRUMENT}/candles",
               params={"count": SLOW + 5, "granularity": GRANULARITY, "price": "M"})
    candles = [c for c in data["candles"] if c["complete"]]
    closes = [float(c["mid"]["c"]) for c in candles]
    return closes, candles[-1]["time"]


def average(values, n):
    return sum(values[-n:]) / n


def get_nav():
    data = api("GET", f"/accounts/{ACCOUNT_ID}/summary")
    return float(data["account"]["NAV"])


def get_open_trades():
    data = api("GET", f"/accounts/{ACCOUNT_ID}/openTrades")
    return [t for t in data["trades"] if t["instrument"] == INSTRUMENT]


def close_trade(trade):
    api("PUT", f"/accounts/{ACCOUNT_ID}/trades/{trade['id']}/close")
    log(f"Closed trade {trade['id']} (P/L: {trade.get('unrealizedPL', '?')})")


def close_all():
    for t in get_open_trades():
        close_trade(t)


def get_price():
    data = api("GET", f"/accounts/{ACCOUNT_ID}/pricing", params={"instruments": INSTRUMENT})
    p = data["prices"][0]
    return float(p["bids"][0]["price"]), float(p["asks"][0]["price"])


def open_trade(direction):
    bid, ask = get_price()
    if direction == "BUY":
        units = UNITS
        take_profit = ask + TAKE_PROFIT_PIPS * PIP
    else:
        units = -UNITS
        take_profit = bid - TAKE_PROFIT_PIPS * PIP
    order = {
        "order": {
            "type": "MARKET",
            "instrument": INSTRUMENT,
            "units": str(units),
            "timeInForce": "FOK",
            "positionFill": "DEFAULT",
            "stopLossOnFill": {"distance": f"{STOP_LOSS_PIPS * PIP:.{DECIMALS}f}"},
            "takeProfitOnFill": {"price": f"{take_profit:.{DECIMALS}f}"},
        }
    }
    result = api("POST", f"/accounts/{ACCOUNT_ID}/orders", json=order)
    if "orderFillTransaction" in result:
        fill = result["orderFillTransaction"]
        log(f"{direction} {abs(units)} {INSTRUMENT} at {fill.get('price')} "
            f"(SL {STOP_LOSS_PIPS} pips, TP {TAKE_PROFIT_PIPS} pips)")
    else:
        log(f"Order not filled: {result}")


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f)


def load_state():
    today = str(datetime.datetime.utcnow().date())
    try:
        with open(STATE_FILE) as f:
            state = json.load(f)
        if state.get("day") == today:
            return state
    except (OSError, ValueError):
        pass
    state = {"day": today, "start_nav": get_nav(), "paused": False}
    save_state(state)
    log(f"New day. Starting balance (NAV): {state['start_nav']:.2f}")
    return state


def check_settings():
    if "fxpractice" not in BASE_URL:
        sys.exit("This starter bot only runs on the PRACTICE server. Stopping.")
    if not API_TOKEN or not ACCOUNT_ID:
        sys.exit("Missing OANDA_TOKEN or OANDA_ACCOUNT_ID. Add them as secrets "
                 "(GitHub: Settings -> Secrets and variables -> Actions).")
    if FAST >= SLOW:
        sys.exit("FAST must be smaller than SLOW.")


def check_once(last_candle=None):
    state = load_state()
    if state["paused"]:
        log("Paused for the rest of today (daily loss limit was hit).")
        return last_candle

    nav = get_nav()
    start_nav = state["start_nav"]
    log(f"Balance (NAV) {nav:.2f}, today's start {start_nav:.2f}")
    if nav <= start_nav * (1 - DAILY_LOSS_LIMIT_PCT / 100):
        log("Daily loss limit hit. Closing trades and PAUSING until tomorrow.")
        close_all()
        state["paused"] = True
        save_state(state)
        return last_candle

    closes, candle_time = get_closes()
    if candle_time == last_candle or len(closes) <= SLOW:
        return last_candle

    fast_now, slow_now = average(closes, FAST), average(closes, SLOW)
    fast_prev, slow_prev = average(closes[:-1], FAST), average(closes[:-1], SLOW)

    signal = None
    if fast_prev <= slow_prev and fast_now > slow_now:
        signal = "BUY"
    elif fast_prev >= slow_prev and fast_now < slow_now:
        signal = "SELL"

    log(f"Latest candle {candle_time[:16]}. Fast avg {fast_now:.{DECIMALS}f}, "
        f"slow avg {slow_now:.{DECIMALS}f}, signal: {signal or 'none'}")

    if signal:
        trades = get_open_trades()
        same_way = [t for t in trades
                    if (float(t["currentUnits"]) > 0) == (signal == "BUY")]
        for t in trades:
            if t not in same_way:
                close_trade(t)
        if same_way:
            log("Already in a trade this direction, nothing to do.")
        else:
            open_trade(signal)

    return candle_time


def main():
    check_settings()
    once = "--once" in sys.argv
    log(f"Bot running on PRACTICE account, trading {INSTRUMENT}"
        + (" (single check)" if once else ""))
    if once:
        check_once()
        return
    last_candle = None
    while True:
        try:
            last_candle = check_once(last_candle)
        except KeyboardInterrupt:
            raise
        except Exception as e:
            log(f"Problem: {e}. Trying again shortly.")
        time.sleep(CHECK_EVERY_SECONDS)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("Stopped. Open trades still have their stop-loss in place.")
