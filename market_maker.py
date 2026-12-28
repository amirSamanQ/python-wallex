# -*- coding: utf-8 -*-
"""
market_maker.py

An inventory-bounded trading bot for a single Wallex market.

Each cycle:

1. Volume limit: if the coins bought during the last `--window-days` days reach
   `--max-buy-volume`, all trading stops until that figure falls to half.
2. Outside [lower, upper]: trade the distance back to the middle of the range,
   selling at the best bid or buying at the best ask.
3. Inside [lower, upper]: buy `--order-size` one tick above the best bid, then
   sell `--order-size` at the best bid.

Every order gets `--wait` seconds to fill. What is left is cancelled and the
balance is read again before the next order. Only one order is ever open, so
the sell can never match the bot's own buy.

Without --live nothing is sent: the bot only prints the orders it would place.

    export WALLEX_API_KEY=...
    python market_maker.py --base TON --quote TMN --lower 10 --upper 20 \\
        --order-size 1 --wait 30 --window-days 1 --max-buy-volume 100
"""

import argparse
import json
import logging
import math
import os
import signal
import time
from decimal import Decimal, ROUND_DOWN

import wallex as wlx

log = logging.getLogger("market_maker")

POLL_SECONDS = 2        # how often an open order is checked
SETTLE_SECONDS = 2      # lets balances and the order book catch up
ERROR_SECONDS = 10      # pause after an error
PAUSED_SECONDS = 60     # pause between checks while the volume limit is active


class BotError(Exception):
    """An unexpected or missing answer from the exchange."""


class State:
    """Bot state kept on disk, so a restart forgets neither volume nor orders."""

    def __init__(self, path):
        self.path = path
        self.buys = []       # [[timestamp, quantity], ...]
        self.paused = False  # True while the volume limit is active
        self.order = None    # the order that is open or being sent
        if path and os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            self.buys, self.paused, self.order = data["buys"], data["paused"], data["order"]

    def save(self):
        if not self.path:
            return
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"buys": self.buys, "paused": self.paused, "order": self.order}, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)


class MarketMaker:
    def __init__(self, cfg, state):
        self.cfg = cfg
        self.state = state
        self.market = cfg.base + cfg.quote
        self.center = (cfg.lower + cfg.upper) / 2
        precision = wlx.get_quantity_precision(self.market)
        self.qty_step = Decimal(1).scaleb(-int(precision["q"]))
        self.tick = Decimal(1).scaleb(-int(precision["p"]))

    # ---------------------------------------------------------- exchange data

    def balance(self, symbol, free=False):
        return Decimal(str(wlx.get_balance(symbol, free=free)))

    def best_prices(self):
        book = wlx.get_best_bid_ask(self.market, count=1)
        if not isinstance(book, dict):
            raise BotError("order book is unavailable")
        bid = Decimal(str(book["bid"][0]["price"]))
        ask = Decimal(str(book["ask"][0]["price"]))
        if not 0 < bid < ask:
            raise BotError(f"order book is not usable: bid={bid} ask={ask}")
        return bid, ask

    # ----------------------------------------------------------- volume limit

    def volume_limit_active(self):
        """Pause at the limit, resume once volume has fallen to half of it."""
        since = time.time() - self.cfg.window_days * 86400
        self.state.buys = [b for b in self.state.buys if b[0] > since]
        bought = sum(Decimal(b[1]) for b in self.state.buys)
        limit = self.cfg.max_buy_volume
        if not self.state.paused and bought >= limit:
            log.warning("volume limit reached: bought %s of %s, trading paused", bought, limit)
            self.state.paused = True
        elif self.state.paused and bought <= limit / 2:
            log.info("bought volume is down to %s, trading resumes", bought)
            self.state.paused = False
        self.state.save()
        return self.state.paused

    def record_buy(self, qty):
        if qty > 0:
            self.state.buys.append([time.time(), str(qty)])

    # ----------------------------------------------------------------- orders

    def trade(self, side, qty, price):
        """Place one order, wait for it, cancel the rest. False if not possible."""
        if side == "buy":
            qty = min(qty, self.balance(self.cfg.quote, free=True) / price)
        else:
            qty = min(qty, self.balance(self.cfg.base, free=True))
        qty = qty.quantize(self.qty_step, rounding=ROUND_DOWN)
        if qty <= 0:
            log.warning("not enough balance to %s", side)
            return False

        log.info("%s%s %s %s @ %s", "" if self.cfg.live else "[dry run] ",
                 side, qty, self.cfg.base, price)
        if not self.cfg.live:
            return True

        # Saved before sending: if the answer is lost or the bot dies here,
        # settle() still knows that this order may exist.
        self.state.order = {
            "id": None, "side": side, "qty": str(qty), "price": str(price),
            "balance_before": str(self.balance(self.cfg.base)),
        }
        self.state.save()

        # A single attempt: resending after a timeout could buy or sell twice.
        answer = wlx.new_order(side=side, quantity=float(qty), market=self.market,
                               price=float(price), max_attempts=1)
        if not (isinstance(answer, dict) and answer.get("success")):
            log.error("order was not confirmed: %s", answer)
            self.settle()
            return False

        self.state.order["id"] = answer["result"]["clientOrderId"]
        self.state.save()
        self.wait_for_fill()
        self.settle()
        return True

    def wait_for_fill(self):
        deadline = time.time() + self.cfg.wait
        while time.time() < deadline:
            time.sleep(min(POLL_SECONDS, max(0, deadline - time.time())))
            order = self.fetch_order()
            if order and not order["active"]:
                return

    def fetch_order(self):
        answer = wlx.check_order(self.state.order["id"])
        if isinstance(answer, dict) and answer.get("success"):
            return answer["result"]
        return None

    def settle(self):
        """Make sure no order of ours is open, and record what was bought.

        Raises BotError if that cannot be confirmed. The order then stays in
        the state and no new order is placed until a later call succeeds.
        """
        order = self.state.order
        if order is None:
            return
        if order["id"] is None and not self.find_lost_order():
            return

        final = self.fetch_order()
        if final is None or final["active"]:
            wlx.cancel_order_wallex(order["id"])
            final = self.fetch_order()
        if final is None or final["active"]:
            raise BotError(f"could not confirm that order {order['id']} is closed")

        filled = Decimal(str(final["executedQty"]))
        log.info("%s closed: %s of %s filled", order["side"], filled, order["qty"])
        if order["side"] == "buy":
            self.record_buy(filled)
        self.state.order = None
        self.state.save()
        time.sleep(SETTLE_SECONDS)

    def find_lost_order(self):
        """Look for an order whose confirmation never arrived."""
        order = self.state.order
        time.sleep(SETTLE_SECONDS)
        for o in wlx.get_wallex_open_orders(self.market):
            if (o["side"].lower() == order["side"]
                    and math.isclose(float(o["price"]), float(order["price"]))
                    and math.isclose(float(o["origQty"]), float(order["qty"]))):
                order["id"] = o["clientOrderId"]
                self.state.save()
                return True

        # Not open: it was rejected, or it filled at once. The balance tells.
        if order["side"] == "buy":
            gained = self.balance(self.cfg.base) - Decimal(order["balance_before"])
            self.record_buy(gained)
        self.state.order = None
        self.state.save()
        return False

    # --------------------------------------------------------------- strategy

    def rebalance(self, inventory):
        bid, ask = self.best_prices()
        log.info("%s %s is outside [%s, %s], moving to %s", inventory, self.cfg.base,
                 self.cfg.lower, self.cfg.upper, self.center)
        if inventory > self.cfg.upper:
            return self.trade("sell", inventory - self.center, bid)
        return self.trade("buy", self.center - inventory, ask)

    def in_range(self, inventory):
        return self.cfg.lower <= inventory <= self.cfg.upper

    def cycle(self):
        """Run one cycle and return how many seconds to sleep after it."""
        self.settle()
        if self.volume_limit_active():
            return PAUSED_SECONDS

        inventory = self.balance(self.cfg.base)
        if not self.in_range(inventory):
            return 0 if self.rebalance(inventory) else ERROR_SECONDS

        bid, ask = self.best_prices()
        # With a one-tick spread there is no room: join the best bid instead of
        # paying the ask.
        price = bid + self.tick if bid + self.tick < ask else bid
        bought = self.trade("buy", self.cfg.order_size, price)

        # The buy may have used up the volume limit or left the range.
        if self.volume_limit_active():
            return PAUSED_SECONDS
        if not self.in_range(self.balance(self.cfg.base)):
            return 0

        bid, _ = self.best_prices()
        sold = self.trade("sell", self.cfg.order_size, bid)
        return 0 if bought or sold else ERROR_SECONDS

    def run(self):
        log.info("%s started (%s)", self.market, "LIVE" if self.cfg.live else "dry run")
        try:
            while True:
                try:
                    pause = self.cycle()
                except Exception as e:
                    log.error("cycle failed: %s: %s", type(e).__name__, e)
                    pause = ERROR_SECONDS
                if not self.cfg.live:
                    pause = max(pause, self.cfg.wait)
                time.sleep(pause)
        except KeyboardInterrupt:
            log.info("stopping")
        finally:
            self.settle()


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="Inventory-bounded trading bot for one Wallex market.")
    p.add_argument("--base", required=True, help="coin to trade, e.g. TON")
    p.add_argument("--quote", default="TMN", help="TMN or USDT (default: TMN)")
    p.add_argument("--lower", type=Decimal, required=True, help="lower bound of the coin balance")
    p.add_argument("--upper", type=Decimal, required=True, help="upper bound of the coin balance")
    p.add_argument("--order-size", type=Decimal, required=True, help="coins per normal order")
    p.add_argument("--wait", type=float, default=30, help="seconds an order may stay open (default: 30)")
    p.add_argument("--window-days", type=float, required=True, help="length of the volume window in days")
    p.add_argument("--max-buy-volume", type=Decimal, required=True, help="most coins bought in the window")
    p.add_argument("--live", action="store_true", help="send real orders")
    cfg = p.parse_args(argv)
    if not 0 <= cfg.lower < cfg.upper:
        p.error("--lower must be at least 0 and below --upper")
    if min(cfg.order_size, cfg.max_buy_volume) <= 0 or min(cfg.wait, cfg.window_days) <= 0:
        p.error("--order-size, --wait, --window-days and --max-buy-volume must be positive")
    return cfg


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = parse_args()
    wlx.wallex_api_key = os.environ.get("WALLEX_API_KEY")
    if not wlx.wallex_api_key:
        raise SystemExit("Set the WALLEX_API_KEY environment variable first.")
    # Stop cleanly, cancelling the open order, on `kill` as well as on Ctrl+C.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    state = State(f"state_{cfg.base}{cfg.quote}.json" if cfg.live else None)
    MarketMaker(cfg, state).run()


if __name__ == "__main__":
    main()
