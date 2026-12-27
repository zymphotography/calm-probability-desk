"""Calm Probability Desk: conservative prediction-market bot for predicted.gg.

Race: make.fun predicted-predictions-week-01. Scoring is MPPM gamma=10, which
punishes volatility hard, so this bot buys diversified high-probability binary
contracts (mostly near-certain NO sides) at capped limit prices, sizes each
name small, caps total exposure, and exits a name whose mark collapses.
Prices are discovered from the venue's own market list plus the public
Polymarket Gamma price for the same market; orders go to api.predicted.gg
tagged mf1.<commit8>.<n>.
"""
import json
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

API = "https://api.predicted.gg"
GAMMA = "https://gamma-api.polymarket.com/markets?slug="
STATE_FILE = os.environ.get("STATE_FILE", "bot-state.json")
DRY_RUN = os.environ.get("DRY_RUN", "") == "1"
MAX_EXPOSURE = 0.40          # fraction of equity, all names together
MAX_PER_NAME = 0.025         # fraction of equity per contract
MIN_PRICE = 0.94             # only high-probability sides
MAX_PRICE = 0.997
MIN_LIQUIDITY = 20000.0
RACE_END = "2027-01-03T00:00:00Z"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36"


def log(msg):
    print("[%s] %s" % (datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), msg), flush=True)


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    return {"counter": 0, "entries": {}}


def save_state(state):
    tmp = "%s.tmp.%d" % (STATE_FILE, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, sort_keys=True)
    os.replace(tmp, STATE_FILE)


def http_json(url, method="GET", body=None, key=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"User-Agent": UA, "Accept": "application/json", "Accept-Encoding": "identity"}
    if key:
        headers["Authorization"] = "Bearer " + key
    if data:
        headers["Content-Type"] = "application/json"
    last = None
    for attempt in range(4):
        try:
            # curl reads the venue's chunked responses reliably where
            # urllib intermittently truncates them; the key travels via
            # stdin config, never argv.
            cfg = "".join('header = "%s: %s"\n' % kv for kv in headers.items())
            cmd = ["curl", "-sS", "--max-time", "25", "-K", "-", "-X", method]
            if data:
                cmd += ["--data-binary", data.decode()]
            cmd.append(url)
            raw = subprocess.check_output(cmd, input=cfg.encode(), timeout=35).decode()
            return json.loads(raw) if raw else {}
        except Exception as err:  # noqa: BLE001 - retry transient venue/network errors
            last = err
            time.sleep(1.5 * (attempt + 1))
    raise last


def api(method, path, body=None):
    return http_json(API + path, method=method, body=body, key=os.environ["CT_API_KEY"])


def instruments():
    items, cursor = [], None
    for _ in range(10):
        q = {"asset_class": "prediction", "limit": 100}
        if cursor:
            q["cursor"] = cursor
        page = api("GET", "/v1/instruments?" + urllib.parse.urlencode(q))
        items += page.get("items", [])
        cursor = page.get("next_cursor")
        if not page.get("has_more") or not cursor:
            break
    return [i for i in items if i.get("tradable") and i.get("resolution_status") == "open"]


def priced_candidates():
    """Join venue instruments to public Polymarket prices via market slugs."""
    inst = instruments()
    by_symbol = {i["symbol"]: i for i in inst}
    markets = {}
    syms = list(by_symbol)
    for k in range(0, len(syms), 50):
        q = urllib.parse.quote(",".join(syms[k:k + 50]))
        for m in api("GET", "/v1/markets?symbols=" + q).get("items", []):
            markets[m["symbol"]] = m
    slugs = {}
    for sym, m in markets.items():
        slug = (m.get("url") or "").rstrip("/").split("/")[-1]
        if slug:
            slugs.setdefault(slug, []).append(sym)
    out = []
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for slug, ss in slugs.items():
        try:
            data = http_json(GAMMA + urllib.parse.quote(slug))
            if not data:
                continue
            g = data[0]
            prices = json.loads(g.get("outcomePrices") or "[]")
            outcomes = [o.lower() for o in json.loads(g.get("outcomes") or "[]")]
            end = g.get("endDate") or ""
            liq = float(g.get("liquidityNum") or 0)
            for sym in ss:
                side = by_symbol[sym].get("outcome_side")
                if side not in outcomes:
                    continue
                price = float(prices[outcomes.index(side)])
                out.append({"symbol": sym, "side": side, "price": price, "end": end,
                            "liquidity": liq, "event_id": by_symbol[sym].get("event_id"),
                            "tick": float(by_symbol[sym].get("price_increment") or 0.001),
                            "question": g.get("question", "")})
        except Exception as err:  # noqa: BLE001
            log("price fetch failed %s: %s" % (slug, err))
    # Prefer contracts settling inside the race (gain locks in), then later ones.
    def rank(c):
        inside = 0 if (now < c["end"] <= RACE_END) else 1
        # Inside the race, prefer ~0.98: enough settlement yield to matter,
        # still a near-certain side. Pure 0.999s earn almost nothing.
        return (inside, abs(c["price"] - 0.98), -c["liquidity"])
    out = [c for c in out if MIN_PRICE <= c["price"] <= MAX_PRICE and c["liquidity"] >= MIN_LIQUIDITY]
    out.sort(key=rank)
    picked, seen_events = [], set()
    for c in out:
        if c["event_id"] in seen_events:
            continue
        seen_events.add(c["event_id"])
        picked.append(c)
    return picked


def positions():
    return {p["symbol"]: p for p in api("GET", "/v1/positions").get("items", [])
            if float(p.get("qty") or 0) != 0}


def next_tag(state):
    state["counter"] = state.get("counter", 0) + 1
    return "mf1.%s.%d" % (os.environ.get("COMMIT8", "")[:8], state["counter"])


def send_order(state, symbol, side, qty, limit_price=None):
    tag = next_tag(state)
    save_state(state)
    body = {"client_order_id": tag, "symbol": symbol, "asset_class": "prediction",
            "side": side, "type": "limit" if limit_price else "market",
            "time_in_force": "day", "qty": ("%.2f" % qty)}
    if limit_price:
        body["limit_price"] = ("%.3f" % limit_price).rstrip("0").rstrip(".")
    if DRY_RUN:
        log("DRY_RUN %s" % body)
        return {"status": "dry"}
    order = api("POST", "/v1/orders", body).get("order", {})
    log("order %s %s qty=%s limit=%s tag=%s status=%s filled=%s" % (
        side, symbol, body["qty"], body.get("limit_price"), tag,
        order.get("status"), order.get("filled_qty")))
    return order


def cycle(state):
    equity = float(api("GET", "/v1/account")["equity"])
    held = positions()
    exposure = sum(float(p.get("market_value") or 0) for p in held.values())
    log("equity=%.2f exposure=%.2f (%.1f%%) positions=%d" % (
        equity, exposure, 100 * exposure / equity, len(held)))
    # Exit a name whose mark has collapsed versus cost: the thesis is broken.
    for sym, p in list(held.items()):
        mark = float(p.get("mark_price") or 0)
        cost = float(p.get("avg_cost") or 0)
        if cost > 0 and 0 < mark < cost * 0.55:
            log("exit broken name %s mark=%.3f cost=%.3f" % (sym, mark, cost))
            send_order(state, sym, "sell", float(p["qty"]))
            exposure -= float(p.get("market_value") or 0)
    budget = equity * MAX_EXPOSURE - exposure
    if budget <= equity * 0.005:
        log("exposure cap reached; holding")
        return
    for c in priced_candidates():
        if budget <= equity * 0.005:
            break
        sym = c["symbol"]
        have = float(held.get(sym, {}).get("market_value") or 0)
        want = min(equity * MAX_PER_NAME - have, budget)
        if want < equity * 0.003:
            continue
        limit = min(MAX_PRICE, c["price"] + 0.003)
        limit = round(limit / c["tick"]) * c["tick"]
        qty = want / max(limit, 0.01)
        if qty < 5:
            continue
        log("buy candidate %s price=%.4f limit=%.3f end=%s liq=%.0f want=$%.0f | %s" % (
            sym, c["price"], limit, c["end"], c["liquidity"], want, c["question"][:70]))
        try:
            order = send_order(state, sym, "buy", qty, limit_price=limit)
            # Fills land after a venue delay and open limit orders may fill
            # later, so reserve the full intended notional against the cap.
            budget -= want
            state.setdefault("entries", {})[sym] = {"limit": limit, "end": c["end"]}
            save_state(state)
        except Exception as err:  # noqa: BLE001 - one refused name must not stop the book
            log("order failed %s: %s" % (sym, err))
        time.sleep(2)


def main():
    if "--once" in sys.argv:
        cycle(load_state())
        return 0
    if not os.environ.get("CT_API_KEY") or len(os.environ.get("COMMIT8", "")) < 8:
        print("CT_API_KEY and COMMIT8 (>=8 chars) are required", file=sys.stderr)
        return 2
    state = load_state()
    log("bot up counter=%d dry_run=%s" % (state.get("counter", 0), DRY_RUN))
    while True:
        try:
            cycle(state)
        except Exception as err:  # noqa: BLE001
            log("cycle error: %s" % err)
        if datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") > RACE_END:
            log("race window over; exiting")
            return 0
        time.sleep(1800)


if __name__ == "__main__":
    raise SystemExit(main())
