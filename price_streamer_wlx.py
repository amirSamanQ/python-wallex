# -*- coding: utf-8 -*-
"""
price_streamer_wlx.py

Real-time Wallex depth streamer.

- Opens a WebSocket connection to Wallex.
- Subscribes to live order-book depth for a set of Toman (TMN) markets.
- Keeps the best bid / ask / mid for each market in an in-memory cache.
- Exposes a small internal HTTP API on 127.0.0.1:9101 to read the cache.
"""

import json
import time
import threading
from typing import Dict, Any

import websocket
from fastapi import FastAPI
from fastapi.responses import JSONResponse
import uvicorn


# ======================================================
# GLOBAL DEPTH CACHE
# ======================================================

WALLEX_CACHE: Dict[str, Dict[str, Any]] = {}

# Toman (TMN) markets to subscribe to.
WALLEX_MARKETS = [
    "BTCTMN", "ETHTMN", "SOLTMN", "XRPTMN", "BNBTMN",
    "TRXTMN", "DOGETMN", "SONICTMN", "TONTMN", "ADATMN",
    "USDTTMN"
]


# ======================================================
# FASTAPI APP
# ======================================================

app = FastAPI()


@app.get("/depth/{market}")
def depth_api(market: str):
    """Return the latest cached Wallex depth for a market.

    Usage:
        GET http://127.0.0.1:9101/depth/BTCTMN
        GET http://127.0.0.1:9101/depth/USDTTMN
    """
    m = market.upper()
    data = WALLEX_CACHE.get(m)
    if not data:
        return JSONResponse({"error": f"No data for {m}"}, status_code=404)
    return JSONResponse(data, status_code=200)


# ======================================================
# Wallex WebSocket logic
# ======================================================

def _wallex_handle(msg: str):
    """Parse a Wallex depth message and update the cache.

    Wallex messages have the shape:

        [
          "BTCTMN@buyDepth",
          [
            {"quantity": ..., "price": ..., "sum": ...},
            ...
          ]
        ]

    Only the best bid/ask (first row of each side) is kept.
    """
    try:
        data = json.loads(msg)
        if not isinstance(data, list) or len(data) < 2:
            return

        channel = data[0]     # e.g. "BTCTMN@buyDepth"
        rows = data[1]        # depth rows

        if not rows:
            return

        market, side = channel.split("@")
        best = rows[0]
        price = float(best["price"])

        entry = WALLEX_CACHE.get(market, {
            "market": market,
            "bid": None,
            "ask": None,
            "mid": None,
            "ts": 0.0
        })

        # Assign to bid or ask depending on the channel side.
        if side == "buyDepth":
            entry["bid"] = price
        elif side == "sellDepth":
            entry["ask"] = price

        # Compute mid once both sides are known.
        if entry.get("bid") is not None and entry.get("ask") is not None:
            entry["mid"] = (entry["bid"] + entry["ask"]) / 2.0
            entry["ts"] = time.time()

        WALLEX_CACHE[market] = entry

    except Exception as e:
        print("[WALLEX] parse error:", e)


def _ws_on_message(ws, msg: str):
    _wallex_handle(msg)


def _ws_on_error(ws, err):
    print("[WALLEX] ws error:", err)


def _ws_on_close(ws, a, b):
    print("\n*** [WALLEX] ws closed ***\n")


def _ws_on_open(ws):
    print("\n*** [WALLEX] ws connected — subscribing... ***\n")
    for m in WALLEX_MARKETS:
        ws.send(json.dumps(["subscribe", {"channel": f"{m}@buyDepth"}]))
        ws.send(json.dumps(["subscribe", {"channel": f"{m}@sellDepth"}]))
        time.sleep(0.05)   # respect rate limits


def _wallex_loop():
    """Stay connected forever, reconnecting after any disconnect."""
    url = "wss://api.wallex.ir/ws"

    while True:
        try:
            ws = websocket.WebSocketApp(
                url,
                on_open=_ws_on_open,
                on_close=_ws_on_close,
                on_error=_ws_on_error,
                on_message=_ws_on_message,
            )
            ws.run_forever()
        except Exception as e:
            print("[WALLEX] run_forever exception:", e)

        print("[WALLEX] reconnecting in 5s...")
        time.sleep(5)


def start_wallex_thread():
    t = threading.Thread(target=_wallex_loop)
    t.daemon = True
    t.start()


# ======================================================
# MAIN ENTRY
# ======================================================

if __name__ == "__main__":
    print("=== price_streamer_wlx started ===")
    print("Wallex markets:", WALLEX_MARKETS)

    start_wallex_thread()

    # Serve the internal API on port 9101.
    uvicorn.run(app, host="127.0.0.1", port=9101)
