"""Calm Probability Desk — conservative prediction-market trading bot.

Built for the predicted.gg venue in the make.fun predicted-predictions-week-01
bounty race. Because MPPM with gamma=10 heavily penalizes equity volatility and
drawdowns, the bot takes a deliberately quiet posture: it discovers contracts
from the venue market list joined against public Polymarket Gamma prices, buys
diversified high-probability binary contracts using capped limit prices, limits
each individual name to a small fraction of equity, caps aggregate portfolio
exposure, and exits positions whose mark collapses. Every submitted order is
tagged with a deterministic client identifier of the form mf1.<commit8>.<n>.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urlencode, urlparse

# Venue and market-data endpoints
API_BASE = "https://api.predicted.gg"
GAMMA_BASE = "https://gamma-api.polymarket.com/markets?slug="

# Runtime configuration from environment
STATE_FILE = os.environ.get("STATE_FILE", "bot-state.json")
DRY_RUN = os.environ.get("DRY_RUN", "") == "1"

# Risk, pricing, and race-window parameters
MAX_TOTAL_EXPOSURE = 0.40
MAX_PER_NAME_EXPOSURE = 0.025
EXIT_STOP_FRACTION = 0.55
MIN_BUDGET_FRACTION = 0.005
MIN_ORDER_SPEND_FRACTION = 0.003
MIN_ENTRY_PRICE = 0.94
MAX_ENTRY_PRICE = 0.997
TARGET_ENTRY_PRICE = 0.98
LIMIT_PRICE_BUFFER = 0.003
DEFAULT_TICK_SIZE = 0.001
MIN_ORDER_QTY = 5.0
MIN_MARKET_LIQUIDITY = 20000.0
RACE_END = "2027-01-03T00:00:00Z"
INSTRUMENT_PAGE_LIMIT = 100
INSTRUMENT_MAX_PAGES = 10
MARKET_BATCH_SIZE = 50
ORDER_SLEEP_SECONDS = 2
CYCLE_SLEEP_SECONDS = 1800

# HTTP transport settings
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
CURL_MAX_TIME = 25
SUBPROCESS_TIMEOUT = 32
HTTP_MAX_ATTEMPTS = 4


def log(message: str) -> None:
    """Print a log line prefixed with a UTC ISO-8601 timestamp and flush."""
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"{timestamp} {message}", flush=True)


def load_state(path: Optional[str | Path] = None) -> Dict[str, Any]:
    """Load persisted bot state from disk, returning defaults if absent."""
    target = Path(STATE_FILE if path is None else path)
    if not target.exists():
        return {"counter": 0, "entries": {}}

    with target.open("r", encoding="utf-8") as fh:
        data = json.load(fh)

    if not isinstance(data, dict):
        return {"counter": 0, "entries": {}}

    counter = data.get("counter", 0)
    entries = data.get("entries", {})
    return {
        "counter": int(counter) if isinstance(counter, (int, float)) else 0,
        "entries": entries if isinstance(entries, dict) else {},
    }


def save_state(state: Dict[str, Any], path: Optional[str | Path] = None) -> None:
    """Atomically write bot state using a temporary file in the same directory."""
    target = Path(STATE_FILE if path is None else path)
    parent = target.parent if str(target.parent) else Path(".")
    parent.mkdir(parents=True, exist_ok=True)

    fd, tmp_name = tempfile.mkstemp(
        dir=str(parent),
        prefix=f".{target.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _curl_quote(value: str) -> str:
    """Quote a header value safely for curl's -K stdin config format."""
    cleaned = value.replace("\r", "").replace("\n", "")
    escaped = cleaned.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def http_json(
    url: str,
    method: str = "GET",
    body: Optional[Any] = None,
    api_key: Optional[str] = None,
) -> Any:
    """Perform an HTTP JSON request via curl with stdin header config and retries.

    Uses curl instead of urllib because chunked responses from the venue
    intermittently truncate under urllib. All headers (including any bearer
    token) are passed through curl's -K - stdin config so secrets never appear
    in process arguments.
    """
    method_upper = method.upper()
    headers = [
        "Accept: application/json",
        "Accept-Encoding: identity",
        f"User-Agent: {USER_AGENT}",
    ]
    if body is not None:
        headers.append("Content-Type: application/json")
    if api_key:
        headers.append(f"Authorization: Bearer {api_key}")

    config_text = "".join(f"header = {_curl_quote(h)}\n" for h in headers)

    cmd = [
        "curl",
        "-sS",
        "--max-time",
        str(CURL_MAX_TIME),
        "-X",
        method_upper,
        "-K",
        "-",
        "-w",
        "\n%{http_code}",
    ]
    if body is not None:
        cmd.extend(["--data-raw", json.dumps(body, separators=(",", ":"))])
    cmd.append(url)

    last_error: Optional[BaseException] = None
    for attempt in range(1, HTTP_MAX_ATTEMPTS + 1):
        try:
            proc = subprocess.run(
                cmd,
                input=config_text,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=SUBPROCESS_TIMEOUT,
            )
            if proc.returncode != 0:
                stderr = (proc.stderr or "").strip()
                raise RuntimeError(
                    f"curl exit {proc.returncode} for {method_upper} {url}: {stderr}"
                )

            raw_output = proc.stdout or ""
            if "\n" in raw_output:
                raw_body, status_str = raw_output.rsplit("\n", 1)
            else:
                raw_body, status_str = "", raw_output

            try:
                status_code = int(status_str.strip())
            except ValueError as exc:
                raise RuntimeError(
                    f"invalid HTTP status {status_str!r} for {method_upper} {url}"
                ) from exc

            body_text = raw_body.strip()
            if 200 <= status_code < 300:
                if not body_text:
                    return {}
                return json.loads(body_text)

            snippet = body_text[:300]
            if status_code in (408, 429) or status_code >= 500:
                raise RuntimeError(
                    f"transient HTTP {status_code} for {method_upper} {url}: {snippet}"
                )

            # Non-transient 4xx error: fail immediately without retrying.
            raise ValueError(
                f"HTTP {status_code} for {method_upper} {url}: {snippet}"
            )
        except ValueError as exc:
            # JSONDecodeError is a subclass of ValueError and may stem from
            # truncated responses, so retry it; re-raise non-transient HTTP 4xx.
            if not isinstance(exc, json.JSONDecodeError):
                raise
            last_error = exc
        except (subprocess.TimeoutExpired, OSError, RuntimeError) as exc:
            last_error = exc

        if attempt < HTTP_MAX_ATTEMPTS:
            time.sleep(float(2 ** (attempt - 1)))

    assert last_error is not None
    raise last_error


def api_request(
    path: str,
    method: str = "GET",
    body: Optional[Any] = None,
) -> Any:
    """Call a predicted.gg venue API path using CT_API_KEY from the environment."""
    api_key = os.environ.get("CT_API_KEY", "").strip() or None
    url = f"{API_BASE}/{path.lstrip('/')}"
    return http_json(url, method=method, body=body, api_key=api_key)


def _normalize_iso_utc(raw: Any) -> str:
    """Normalize a timestamp string to canonical UTC ISO-8601 (YYYY-MM-DDTHH:MM:SSZ)."""
    if not isinstance(raw, str):
        return ""
    text = raw.strip()
    if not text:
        return ""
    try:
        parsed_input = text[:-1] + "+00:00" if text.endswith("Z") else text
        dt = datetime.fromisoformat(parsed_input)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return ""


def _extract_slug(market_url: Any) -> str:
    """Extract the Polymarket slug from the last path segment of a market URL."""
    if not isinstance(market_url, str):
        return ""
    path = urlparse(market_url.strip()).path.rstrip("/")
    if not path:
        return ""
    return path.rsplit("/", 1)[-1].strip()


def _parse_json_list(raw: Any) -> List[Any]:
    """Decode a JSON-encoded list string (or return an existing list)."""
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str):
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return parsed
    return []


def fetch_instruments() -> List[Dict[str, Any]]:
    """Fetch tradable, open prediction instruments from the venue via cursor pagination."""
    instruments: List[Dict[str, Any]] = []
    cursor: Optional[str] = None

    for _ in range(INSTRUMENT_MAX_PAGES):
        params: Dict[str, Any] = {
            "asset_class": "prediction",
            "limit": INSTRUMENT_PAGE_LIMIT,
        }
        if cursor:
            params["cursor"] = cursor

        response = api_request(f"/v1/instruments?{urlencode(params)}")
        if not isinstance(response, dict):
            break

        items = response.get("items") or []
        if not isinstance(items, list):
            break

        for item in items:
            if not isinstance(item, dict):
                continue
            if item.get("tradable") is not True:
                continue
            if str(item.get("resolution_status", "")).lower() != "open":
                continue
            symbol = item.get("symbol")
            if not symbol:
                continue
            instruments.append(
                {
                    "symbol": str(symbol),
                    "outcome_side": str(item.get("outcome_side", "")).strip().lower(),
                    "event_id": item.get("event_id"),
                    "price_increment": item.get("price_increment"),
                }
            )

        has_more = bool(response.get("has_more"))
        next_cursor = response.get("next_cursor")
        if not has_more or not next_cursor:
            break
        cursor = str(next_cursor)

    return instruments


def build_candidates(instruments: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Join venue instruments with Polymarket Gamma prices, filter, rank, and deduplicate."""
    by_symbol: Dict[str, Dict[str, Any]] = {
        inst["symbol"]: inst for inst in instruments if inst.get("symbol")
    }
    symbols = list(by_symbol.keys())
    slug_groups: Dict[str, List[Dict[str, Any]]] = {}

    for start in range(0, len(symbols), MARKET_BATCH_SIZE):
        batch = symbols[start : start + MARKET_BATCH_SIZE]
        quoted_symbols = ",".join(quote(sym, safe="") for sym in batch)
        try:
            resp = api_request(f"/v1/markets?symbols={quoted_symbols}")
        except Exception as exc:
            log(
                f"market metadata batch failed (offset={start} size={len(batch)}): {exc}"
            )
            continue

        if isinstance(resp, dict):
            market_items = resp.get("items") or resp.get("markets") or []
        elif isinstance(resp, list):
            market_items = resp
        else:
            market_items = []

        for market in market_items:
            if not isinstance(market, dict):
                continue
            symbol = str(market.get("symbol", ""))
            if symbol not in by_symbol:
                continue
            slug = _extract_slug(market.get("url"))
            if not slug:
                continue
            slug_groups.setdefault(slug, []).append(by_symbol[symbol])

    raw_candidates: List[Dict[str, Any]] = []
    for slug, group in slug_groups.items():
        try:
            gamma_resp = http_json(f"{GAMMA_BASE}{quote(slug, safe='')}", method="GET")
            if not isinstance(gamma_resp, list) or not gamma_resp:
                continue
            market_data = gamma_resp[0]
            if not isinstance(market_data, dict):
                continue

            outcomes = [
                str(o).strip().lower()
                for o in _parse_json_list(market_data.get("outcomes"))
            ]
            outcome_prices = _parse_json_list(market_data.get("outcomePrices"))
            if not outcomes or len(outcomes) != len(outcome_prices):
                continue

            end_date = _normalize_iso_utc(market_data.get("endDate"))
            liquidity_raw = market_data.get("liquidityNum")
            liquidity = float(liquidity_raw) if liquidity_raw is not None else 0.0
            question = str(market_data.get("question") or "")

            for inst in group:
                side = str(inst.get("outcome_side", "")).strip().lower()
                if side not in outcomes:
                    continue
                idx = outcomes.index(side)
                price = float(outcome_prices[idx])

                if not (MIN_ENTRY_PRICE <= price <= MAX_ENTRY_PRICE):
                    continue
                if liquidity < MIN_MARKET_LIQUIDITY:
                    continue

                inc_raw = inst.get("price_increment")
                try:
                    tick_size = float(inc_raw) if inc_raw is not None else DEFAULT_TICK_SIZE
                    if tick_size <= 0:
                        tick_size = DEFAULT_TICK_SIZE
                except (TypeError, ValueError):
                    tick_size = DEFAULT_TICK_SIZE

                raw_candidates.append(
                    {
                        "symbol": inst["symbol"],
                        "side": side,
                        "price": price,
                        "end_date": end_date,
                        "liquidity": liquidity,
                        "event_id": inst.get("event_id"),
                        "tick_size": tick_size,
                        "question": question,
                    }
                )
        except Exception as exc:
            log(f"gamma lookup failed for slug={slug!r}: {exc}")
            continue

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _rank_key(cand: Dict[str, Any]) -> tuple[int, float, float, str]:
        end_iso = cand.get("end_date") or ""
        in_race_window = bool(end_iso) and (now_iso < end_iso <= RACE_END)
        return (
            0 if in_race_window else 1,
            abs(cand["price"] - TARGET_ENTRY_PRICE),
            -cand["liquidity"],
            cand["symbol"],
        )

    raw_candidates.sort(key=_rank_key)

    deduped: List[Dict[str, Any]] = []
    seen_events: set[str] = set()
    for cand in raw_candidates:
        event_id = cand.get("event_id")
        if event_id is not None and str(event_id) != "":
            event_key = str(event_id)
            if event_key in seen_events:
                continue
            seen_events.add(event_key)
        deduped.append(cand)

    return deduped


def _to_float(value: Any, default: float = 0.0) -> float:
    """Safely parse a numeric value from JSON fields."""
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _format_limit_price(price: float) -> str:
    """Format a limit price with up to 3 decimals and trailing zeros trimmed."""
    formatted = f"{price:.3f}".rstrip("0").rstrip(".")
    return formatted or "0"


def _round_to_tick(price: float, tick_size: float) -> float:
    """Round price to the nearest tick and clamp so it never exceeds MAX_ENTRY_PRICE."""
    tick = tick_size if tick_size > 0 else DEFAULT_TICK_SIZE
    rounded = round(round(price / tick) * tick, 6)
    if rounded > MAX_ENTRY_PRICE:
        rounded = round(math.floor(MAX_ENTRY_PRICE / tick + 1e-9) * tick, 6)
    return min(rounded, MAX_ENTRY_PRICE)


def fetch_positions() -> Dict[str, Dict[str, Any]]:
    """Fetch open venue positions keyed by symbol, keeping only nonzero qty."""
    response = api_request("/v1/positions")
    if isinstance(response, dict):
        items = response.get("items") or []
    elif isinstance(response, list):
        items = response
    else:
        items = []

    positions: Dict[str, Dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        symbol = str(item.get("symbol") or "").strip()
        if not symbol:
            continue
        qty = _to_float(item.get("qty"))
        if qty == 0.0:
            continue
        positions[symbol] = {
            "symbol": symbol,
            "qty": qty,
            "market_value": _to_float(item.get("market_value")),
            "mark_price": _to_float(item.get("mark_price")),
            "avg_cost": _to_float(item.get("avg_cost")),
        }
    return positions


def next_order_tag(state: Dict[str, Any]) -> str:
    """Increment the persisted order counter and return mf1.<commit8>.<counter>."""
    commit8 = os.environ.get("COMMIT8", "").strip()
    if len(commit8) < 8:
        raise RuntimeError("COMMIT8 must be at least 8 characters")
    counter = int(state.get("counter", 0)) + 1
    state["counter"] = counter
    return f"mf1.{commit8[:8]}.{counter}"


def send_order(
    state: Dict[str, Any],
    symbol: str,
    side: str,
    qty: float,
    limit_price: Optional[float] = None,
) -> Dict[str, Any]:
    """Persist a fresh client order tag, then submit (or dry-run) an order."""
    tag = next_order_tag(state)
    save_state(state)

    body: Dict[str, Any] = {
        "client_order_id": tag,
        "symbol": symbol,
        "asset_class": "prediction",
        "side": side,
        "type": "limit" if limit_price is not None else "market",
        "time_in_force": "day",
        "qty": f"{qty:.2f}",
    }
    if limit_price is not None:
        body["limit_price"] = _format_limit_price(limit_price)

    if DRY_RUN:
        log(f"dry-run order body={json.dumps(body, sort_keys=True)}")
        return {"status": "dry_run", "client_order_id": tag, "filled_qty": "0"}

    response = api_request("/v1/orders", method="POST", body=body)
    if isinstance(response, dict) and isinstance(response.get("order"), dict):
        order = response["order"]
    elif isinstance(response, dict):
        order = response
    else:
        order = {}

    limit_desc = body.get("limit_price", "market")
    log(
        f"order side={side} symbol={symbol} qty={body['qty']} "
        f"limit={limit_desc} tag={tag} status={order.get('status', 'unknown')} "
        f"filled_qty={order.get('filled_qty', '0')}"
    )
    return order


def run_cycle(state: Dict[str, Any]) -> None:
    """Execute one risk-check, exit, discovery, and entry cycle."""
    account = api_request("/v1/account")
    raw_equity = account.get("equity") if isinstance(account, dict) else None
    equity = _to_float(raw_equity, default=0.0)
    if raw_equity is None or not math.isfinite(equity) or equity <= 0.0:
        log(f"missing or non-positive equity ({raw_equity!r}); skipping cycle")
        return

    positions = fetch_positions()
    exposure = sum(pos["market_value"] for pos in positions.values())
    exposure_pct = exposure / equity * 100.0
    log(
        f"account equity={equity:.2f} exposure={exposure:.2f} "
        f"({exposure_pct:.2f}%) positions={len(positions)}"
    )

    # Exit collapsed names before deploying any new capital.
    for symbol, pos in list(positions.items()):
        avg_cost = pos["avg_cost"]
        mark_price = pos["mark_price"]
        qty = pos["qty"]
        market_value = pos["market_value"]
        if avg_cost > 0 and 0 < mark_price < (EXIT_STOP_FRACTION * avg_cost):
            log(
                f"broken thesis exit symbol={symbol} qty={qty:.2f} "
                f"mark={mark_price:.4f} avg_cost={avg_cost:.4f}"
            )
            try:
                send_order(state, symbol, "sell", abs(qty), limit_price=None)
                exposure = max(0.0, exposure - market_value)
            except Exception as exc:
                log(f"exit order failed symbol={symbol}: {exc}")

    min_budget = MIN_BUDGET_FRACTION * equity
    budget = (MAX_TOTAL_EXPOSURE * equity) - exposure
    if budget <= min_budget:
        log(
            f"exposure cap reached: budget={budget:.2f} "
            f"(min_budget={min_budget:.2f}); stopping entries"
        )
        return

    instruments = fetch_instruments()
    candidates = build_candidates(instruments)
    log(f"scan instruments={len(instruments)} candidates={len(candidates)}")

    min_spend = MIN_ORDER_SPEND_FRACTION * equity
    max_name_value = MAX_PER_NAME_EXPOSURE * equity

    for cand in candidates:
        if budget <= min_budget:
            break

        symbol = cand["symbol"]
        held_value = positions[symbol]["market_value"] if symbol in positions else 0.0
        desired_spend = min(max_name_value - held_value, budget)
        if desired_spend < min_spend:
            continue

        raw_limit = min(cand["price"] + LIMIT_PRICE_BUFFER, MAX_ENTRY_PRICE)
        limit_price = min(_round_to_tick(raw_limit, cand["tick_size"]), MAX_ENTRY_PRICE)
        if limit_price <= 0:
            continue

        qty = desired_spend / limit_price
        if qty < MIN_ORDER_QTY:
            continue

        question_short = cand["question"][:60]
        log(
            f"candidate symbol={symbol} price={cand['price']:.4f} "
            f"limit={_format_limit_price(limit_price)} end={cand['end_date']} "
            f"liq={cand['liquidity']:.0f} spend={desired_spend:.2f} "
            f"q={question_short!r}"
        )

        try:
            send_order(state, symbol, "buy", qty, limit_price=limit_price)
        except Exception as exc:
            log(f"order refused symbol={symbol}: {exc}")
        else:
            # Reserve the full desired spend immediately; fills may arrive later.
            budget -= desired_spend
            entries = state.setdefault("entries", {})
            entries[symbol] = {
                "limit": limit_price,
                "end": cand["end_date"],
            }
            save_state(state)

        time.sleep(ORDER_SLEEP_SECONDS)


def main() -> int:
    """Entrypoint supporting single-cycle (--once) and continuous race loops."""
    once = "--once" in sys.argv[1:]
    api_key = os.environ.get("CT_API_KEY", "").strip()
    commit8 = os.environ.get("COMMIT8", "").strip()
    if not api_key or len(commit8) < 8:
        print(
            "Error: CT_API_KEY must be set and COMMIT8 must be at least 8 characters.",
            file=sys.stderr,
        )
        return 2

    state = load_state()
    log(f"startup counter={state['counter']} dry_run={DRY_RUN}")

    if once:
        run_cycle(state)
        return 0

    while True:
        try:
            run_cycle(state)
        except Exception as exc:
            log(f"cycle error: {exc}")

        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if now_iso >= RACE_END:
            log(f"race end {RACE_END} reached; exiting")
            return 0

        time.sleep(CYCLE_SLEEP_SECONDS)


if __name__ == "__main__":
    raise SystemExit(main())
