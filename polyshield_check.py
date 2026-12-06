#!/usr/bin/env python3
"""PolyShield Check — Free Local Polymarket LP Risk, Silent Assassin & $1/Day Forfeiture Checker.

100% Python 3.10+ standard library only (zero third-party dependencies).
Strictly public, unauthenticated, read-only HTTP GET requests to Polymarket CLOB & Gamma APIs.
Zero wallet connections. Zero private keys. Zero order submission.

Modes:
  1. Live LP Pool Scan (--bankroll 250 --limit 60):
     Scans top live Polymarket LP reward pools and flags pools that:
       - Forfeit to $0.00 at 00:00 UTC (< $1.00/day midnight UTC forfeiture cliff)
       - Fail rewardsMinSize (resting bids silently drop to scoring=false)
       - Fail [ANTI-007] 72h price range <= 3.0c stability filter
  2. Single-Market / Event Deep Audit (--check-slug <slug> --bankroll 250):
     Audits live rewardsMinSize, rewardsMaxSpread, active daily pool, quadratic
     score share, exact estimated daily reward vs $1.00 cliff, 72h range, and
     live YES/NO orderbook spreads.
  3. Local Silent Assassin Detector (--diff-baseline prev.json --save-baseline curr.json):
     Detects pools that silently hiked rewardsMinSize (scoring=false), cut daily
     rewards >= 30%, halted rewards (-100%), or tightened rewardsMaxSpread.

License: MIT
"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from typing import Any, Callable
import urllib.error
from urllib.parse import urlencode, urlparse
import urllib.request
import uuid

__version__ = "1.0.0"

CLOB_BASE = "https://clob.polymarket.com"
GAMMA_BASE = "https://gamma-api.polymarket.com"
REWARD_MULTI_BASE = (
    f"{CLOB_BASE}/rewards/markets/multi?page_size=500&position=DESC&order_by=rate_per_day"
)

WEB_TERMINAL_URL = "https://polyshield-radar.mazhouyi0.workers.dev"
TG_CHANNEL_URL = "https://t.me/PolyShieldRadar"
TG_PRO_BOT_URL = "https://t.me/PolyShieldRadarAlertBot?start=pro"

USER_AGENT = f"polyshield-check/{__version__} (+https://polyshield-radar.mazhouyi0.workers.dev)"

FORFEITURE_CLIFF_USD = 1.00
ANTI007_MAX_RANGE_72H_CENTS = 3.0
SILENT_CUT_THRESHOLD = 0.30
SPREAD_TIGHTEN_CENTS = 0.05
DEFAULT_MIN_GAP = 0.005
DAY_SECONDS = 86400.0

HttpGetFn = Callable[[str, int, float], tuple[bytes, dict[str, str]]]
JsonGetFn = Callable[[str], Any]

FOOTER_LINKS = {
    "web_terminal": WEB_TERMINAL_URL,
    "telegram_free_channel": TG_CHANNEL_URL,
    "telegram_pro_alerts": TG_PRO_BOT_URL,
}

FOOTER_TEXT = (
    "------------------------------------------------------------------------\n"
    f"PolyShield Check v{__version__} (MIT | 100% Local | Zero Wallet | Zero Keys)\n"
    f"Live Web Terminal : {WEB_TERMINAL_URL}\n"
    f"Free Daily Alerts : {TG_CHANNEL_URL}\n"
    f"15m Auto Pro Bot  : {TG_PRO_BOT_URL}\n"
    "------------------------------------------------------------------------"
)


class PolyShieldError(Exception):
    """Base error for PolyShield Check."""


class MarketNotFoundError(PolyShieldError):
    """Raised when a requested market or event slug cannot be resolved."""


class BaselineError(PolyShieldError):
    """Raised when a baseline JSON file cannot be loaded or parsed."""


def reconfigure_stdio_utf8() -> None:
    """Ensure UTF-8 stdout/stderr on Windows terminals without crashing."""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def finite(value: Any) -> float:
    if isinstance(value, bool) or value is None:
        raise ValueError("boolean or None is not a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("nonfinite number")
    return result


def parse_iso_utc(value: Any) -> datetime:
    text = str(value or "").strip()
    if not text:
        raise ValueError("empty timestamp")
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def parse_json_array(raw: Any) -> list[Any]:
    values = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(values, list):
        raise ValueError("expected JSON array")
    return values


def atomic_write_json(path: Path | str, payload: dict[str, Any]) -> Path:
    """Atomically write UTF-8 JSON via temp sibling + os.replace."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".{target.name}.{uuid.uuid4().hex}.tmp"
    content = json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    try:
        tmp.write_text(content, encoding="utf-8", newline="\n")
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return target


def market_url(event_slug: str | None, market_slug: str | None) -> str:
    ev = str(event_slug or "").strip().strip("/")
    mk = str(market_slug or "").strip().strip("/")
    if ev:
        return f"https://polymarket.com/event/{ev}"
    if mk:
        return f"https://polymarket.com/market/{mk}"
    return "https://polymarket.com"


def normalize_slug(raw: str) -> str:
    """Accept a bare Polymarket slug or a full polymarket.com URL and extract the slug."""
    text = str(raw or "").strip()
    if not text:
        return ""
    if "://" in text:
        parsed = urlparse(text)
        parts = [p for p in (parsed.path or "").split("/") if p]
        if len(parts) >= 2 and parts[0].lower() in ("event", "market"):
            slug = parts[-1]
        elif parts:
            slug = parts[-1]
        else:
            slug = ""
    else:
        slug = text.split("?", 1)[0].split("#", 1)[0].strip("/")
    return re.sub(r"[^A-Za-z0-9._-]", "", slug)


# ---------------------------------------------------------------------------
# Public Read-Only HTTP Client (Zero Auth / Zero Keys)
# ---------------------------------------------------------------------------

def build_http_get(proxy: str | None = None, timeout: float = 15.0) -> HttpGetFn:
    """Create a read-only public HTTP GET callable honoring optional proxy."""
    opener = (
        urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy})
        )
        if proxy
        else urllib.request.build_opener()
    )

    def _http_get(
        url: str,
        attempts: int = 3,
        req_timeout: float = timeout,
    ) -> tuple[bytes, dict[str, str]]:
        for attempt in range(max(1, attempts)):
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept": "application/json",
                },
                method="GET",
            )
            try:
                with opener.open(req, timeout=req_timeout) as resp:
                    body = resp.read()
                    headers = {k.lower(): v for k, v in resp.headers.items()}
                    return body, headers
            except urllib.error.HTTPError as exc:
                if exc.code not in (408, 429) and exc.code < 500:
                    raise
                if attempt == attempts - 1:
                    raise
            except (urllib.error.URLError, TimeoutError, OSError):
                if attempt == attempts - 1:
                    raise
            time.sleep(0.35 * (2 ** attempt))
        raise RuntimeError("unreachable retry loop")

    return _http_get


def make_get_json(http_get: HttpGetFn, timeout: float = 15.0) -> JsonGetFn:
    def _get_json(url: str) -> Any:
        body, _ = http_get(url, 3, timeout)
        return json.loads(body.decode("utf-8"))

    return _get_json


# ---------------------------------------------------------------------------
# Polymarket LP Microstructure & Quadratic Reward Scoring Math
# ---------------------------------------------------------------------------

def pool_per_day(market: dict[str, Any], now: datetime) -> float:
    """Sum currently active daily reward rates (date-only end_date is inclusive)."""
    total = 0.0
    for cfg in market.get("rewards_config") or []:
        if not isinstance(cfg, dict):
            continue
        start, end = cfg.get("start_date"), cfg.get("end_date")
        if start and parse_iso_utc(start) > now:
            continue
        if end:
            finish = parse_iso_utc(end)
            if len(str(end).strip()) == 10:
                if finish.date() < now.date():
                    continue
            elif finish <= now:
                continue
        rate = finite(cfg.get("rate_per_day", 0.0))
        if rate < 0:
            raise ValueError("negative reward rate_per_day")
        total += rate
    return total


def score_multiplier(v: float, gap: float) -> float:
    """Polymarket quadratic spread multiplier S(v, s) = ((v - s) / v)^2 for 0 <= s < v."""
    if v <= 0 or gap < 0 or gap >= v:
        return 0.0
    return ((v - gap) / v) ** 2


def q_min(q_one: float, q_two: float, mid: float) -> float:
    """Polymarket two-sided minimum score rule (single-sided 1/3 penalty in [0.10, 0.90])."""
    both = min(q_one, q_two)
    if 0.10 <= mid <= 0.90:
        return max(both, q_one / 3.0, q_two / 3.0)
    return both


def competitor_q(
    bids_yes: list[tuple[float, float]],
    asks_yes: list[tuple[float, float]],
    bids_no: list[tuple[float, float]],
    asks_no: list[tuple[float, float]],
    mid: float,
    v: float,
) -> tuple[float, float]:
    """Aggregate quadratic orderbook score across both YES and NO books."""
    def _side(levels: list[tuple[float, float]], center: float) -> float:
        return sum(
            score_multiplier(v, abs(center - price)) * size
            for price, size in levels
        )

    q_one = _side(bids_yes, mid) + _side(asks_no, 1.0 - mid)
    q_two = _side(asks_yes, mid) + _side(bids_no, 1.0 - mid)
    return q_one, q_two


def snap_resting_bid(
    center: float,
    min_gap: float,
    best_ask: float,
    tick: float,
) -> float | None:
    """Snap to highest valid on-tick resting bid <= min(center - min_gap, best_ask - tick)."""
    if tick <= 0 or best_ask <= tick:
        return None
    ceiling = min(center - min_gap, best_ask - tick)
    steps = math.floor((ceiling + 1e-12) / tick)
    price = round(steps * tick, 6)
    if not (0.0 < price < best_ask):
        return None
    if not math.isclose(price / tick, round(price / tick), abs_tol=1e-6):
        return None
    return price


def parse_book_levels(
    payload: dict[str, Any],
) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    """Parse CLOB /book bids & asks and validate non-crossed levels."""
    sides: list[list[tuple[float, float]]] = []
    for side in ("bids", "asks"):
        levels = [
            (finite(row["price"]), finite(row["size"]))
            for row in (payload.get(side) or [])
        ]
        if not levels or any(not (0.0 < p < 1.0) or s <= 0.0 for p, s in levels):
            raise ValueError(f"empty or invalid {side}")
        sides.append(levels)
    if max(p for p, _ in sides[0]) >= min(p for p, _ in sides[1]):
        raise ValueError("locked or crossed orderbook")
    return sides[0], sides[1]


def compute_history_metrics(
    history: Any,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Compute 72h & 7d price ranges (cents) for [ANTI-007] stability gating."""
    result: dict[str, Any] = {
        "history_status": "unrated",
        "history_reason": "missing_or_insufficient",
        "history_points": 0,
        "range_72h_cents": None,
        "range_7d_cents": None,
        "max_1h_move_cents": None,
    }
    if not isinstance(history, list) or len(history) < 2:
        return result
    try:
        points: dict[float, float] = {}
        for pt in history:
            ts = finite(pt["t"])
            price = finite(pt["p"])
            if ts <= 0 or not (0.0 <= price <= 1.0):
                raise ValueError("invalid history point")
            points[ts] = price
        ordered = sorted(points.items())
    except (KeyError, TypeError, ValueError):
        result["history_reason"] = "invalid_history"
        return result

    if len(ordered) < 2:
        return result
    times = [t for t, _ in ordered]
    prices = [p for _, p in ordered]
    if now is not None:
        now_ts = now.timestamp()
        if times[-1] > now_ts + 300 or now_ts - times[-1] > 180 * 60:
            result["history_reason"] = "stale_or_future"
            return result

    moves = [abs(b - a) for a, b in zip(prices, prices[1:])]
    cutoff_72h = times[-1] - 72.0 * 3600.0
    prices_72h = [p for t, p in ordered if t >= cutoff_72h] or prices
    result.update(
        history_status="rated",
        history_reason=None,
        history_points=len(ordered),
        range_72h_cents=round((max(prices_72h) - min(prices_72h)) * 100.0, 3),
        range_7d_cents=round((max(prices) - min(prices)) * 100.0, 3),
        max_1h_move_cents=round(max(moves) * 100.0, 3),
    )
    return result


def extract_binary_tokens(
    gamma_market: dict[str, Any] | None,
    reward_item: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Extract ordered (yes_token_id, no_token_id) from Gamma or CLOB reward metadata."""
    if isinstance(gamma_market, dict):
        raw_ids = gamma_market.get("clobTokenIds")
        raw_outcomes = gamma_market.get("outcomes")
        if raw_ids is not None and raw_outcomes is not None:
            ids = parse_json_array(raw_ids)
            outcomes = [str(o).strip().lower() for o in parse_json_array(raw_outcomes)]
            if len(ids) == 2 and len(outcomes) == 2 and set(outcomes) == {"yes", "no"}:
                yes_id = str(ids[outcomes.index("yes")]).strip()
                no_id = str(ids[outcomes.index("no")]).strip()
                if yes_id and no_id and yes_id != no_id:
                    return yes_id, no_id

    if isinstance(reward_item, dict) and isinstance(reward_item.get("tokens"), list):
        tok_map: dict[str, str] = {}
        for tok in reward_item["tokens"]:
            if isinstance(tok, dict):
                out = str(tok.get("outcome") or "").strip().lower()
                tid = str(tok.get("token_id") or "").strip()
                if out in ("yes", "no") and tid:
                    tok_map[out] = tid
        if "yes" in tok_map and "no" in tok_map and tok_map["yes"] != tok_map["no"]:
            return tok_map["yes"], tok_map["no"]

    raise ValueError("requires binary YES/NO token mapping")


def evaluate_pool_audit(
    *,
    condition_id: str,
    slug: str,
    event_slug: str,
    question: str,
    pool_usd: float,
    rewards_min_size: float,
    rewards_max_spread_cents: float,
    yes_book: dict[str, Any],
    no_book: dict[str, Any],
    history: Any,
    bankroll: float,
    utilization: float = 0.80,
    min_gap: float = DEFAULT_MIN_GAP,
    days_to_end: float | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Pure audit of one binary market's LP scoring, $1/day cliff, and 72h stability."""
    bids_yes, asks_yes = parse_book_levels(yes_book)
    bids_no, asks_no = parse_book_levels(no_book)

    yes_best_bid = max(p for p, _ in bids_yes)
    yes_best_ask = min(p for p, _ in asks_yes)
    no_best_bid = max(p for p, _ in bids_no)
    no_best_ask = min(p for p, _ in asks_no)

    yes_spread_cents = round((yes_best_ask - yes_best_bid) * 100.0, 2)
    no_spread_cents = round((no_best_ask - no_best_bid) * 100.0, 2)
    mid_yes = 0.5 * (yes_best_bid + yes_best_ask)

    tick_yes = finite(yes_book.get("tick_size", 0.01))
    tick_no = finite(no_book.get("tick_size", 0.01))
    tick_size = max(tick_yes, tick_no)
    ord_min_yes = finite(yes_book.get("min_order_size", 0.0))
    ord_min_no = finite(no_book.get("min_order_size", 0.0))
    order_min_size = max(ord_min_yes, ord_min_no)

    v = rewards_max_spread_cents / 100.0
    q_bid_yes = snap_resting_bid(mid_yes, min_gap, yes_best_ask, tick_yes)
    q_bid_no = snap_resting_bid(1.0 - mid_yes, min_gap, no_best_ask, tick_no)

    hist = compute_history_metrics(history, now=now)
    range_72h = hist["range_72h_cents"]
    stable_72h = bool(
        range_72h is not None and range_72h <= ANTI007_MAX_RANGE_72H_CENTS + 1e-9
    )

    comp_q1, comp_q2 = competitor_q(bids_yes, asks_yes, bids_no, asks_no, mid_yes, v)
    their_q = q_min(comp_q1, comp_q2, mid_yes)

    required_min_shares = max(rewards_min_size, order_min_size)
    flags: list[str] = []

    if pool_usd <= 0:
        flags.append("POOL_INACTIVE")

    mult_yes = 0.0
    mult_no = 0.0
    unit_collateral = None
    quote_shares = 0
    capital_deployed_usd = 0.0
    our_q = 0.0
    share_pct = 0.0
    raw_daily_usd = 0.0
    effective_daily_usd = 0.0
    min_bankroll_for_1usd = None
    meets_min_size = False
    scoring_active = False
    forfeited_midnight_utc = True

    if q_bid_yes is None or q_bid_no is None:
        flags.append("OUTSIDE_SPREAD_BAND")
    else:
        gap_yes = abs(mid_yes - q_bid_yes)
        gap_no = abs((1.0 - mid_yes) - q_bid_no)
        mult_yes = score_multiplier(v, gap_yes)
        mult_no = score_multiplier(v, gap_no)
        unit_collateral = q_bid_yes + q_bid_no
        budget_usd = max(0.0, bankroll * utilization)
        quote_shares = int(math.floor(budget_usd / unit_collateral)) if unit_collateral > 0 else 0
        capital_deployed_usd = round(quote_shares * unit_collateral, 2)
        meets_min_size = quote_shares >= required_min_shares

        if not meets_min_size:
            flags.append("FAIL_MIN_SIZE")

        if mult_yes <= 0 or mult_no <= 0:
            flags.append("OUTSIDE_SPREAD_BAND")
        else:
            our_q = q_min(quote_shares * mult_yes, quote_shares * mult_no, mid_yes)
            denom = our_q + their_q
            share = (our_q / denom) if denom > 0 else 0.0
            share_pct = share * 100.0
            raw_daily_usd = pool_usd * share if pool_usd > 0 else 0.0

            q_unit = q_min(mult_yes, mult_no, mid_yes)
            if q_unit > 0 and unit_collateral > 0 and pool_usd > FORFEITURE_CLIFF_USD:
                needed_q = their_q * FORFEITURE_CLIFF_USD / (pool_usd - FORFEITURE_CLIFF_USD)
                needed_shares = max(
                    math.ceil(required_min_shares),
                    math.ceil(needed_q / q_unit),
                )
                min_bankroll_for_1usd = round(
                    (needed_shares * unit_collateral) / utilization, 2
                )

            scoring_active = bool(pool_usd > 0 and meets_min_size)
            if scoring_active:
                if raw_daily_usd < FORFEITURE_CLIFF_USD - 1e-12:
                    flags.append("FORFEITED_LT_1USD")
                    forfeited_midnight_utc = True
                    effective_daily_usd = 0.0
                else:
                    forfeited_midnight_utc = False
                    effective_daily_usd = raw_daily_usd
            else:
                forfeited_midnight_utc = True
                effective_daily_usd = 0.0

    if range_72h is None:
        flags.append("UNRATED_72H")
    elif not stable_72h:
        flags.append("UNSTABLE_72H")

    if "POOL_INACTIVE" in flags:
        status = "INACTIVE"
    elif "FAIL_MIN_SIZE" in flags:
        status = "FAIL_MIN_SIZE"
    elif "OUTSIDE_SPREAD_BAND" in flags:
        status = "OUT_OF_BAND"
    elif "FORFEITED_LT_1USD" in flags:
        status = "FORFEITED"
    elif "UNSTABLE_72H" in flags or "UNRATED_72H" in flags:
        status = "WARN_VOLATILE"
    else:
        status = "PASS"

    return {
        "condition_id": condition_id.lower(),
        "slug": slug,
        "event_slug": event_slug,
        "question": question,
        "url": market_url(event_slug, slug),
        "status": status,
        "flags": flags,
        "bankroll_usd": round(bankroll, 2),
        "utilization": round(utilization, 4),
        "pool_per_day_usd": round(pool_usd, 4),
        "rewards_min_size": rewards_min_size,
        "order_min_size": order_min_size,
        "required_min_shares": round(required_min_shares, 2),
        "rewards_max_spread_cents": round(rewards_max_spread_cents, 4),
        "tick_size": tick_size,
        "days_to_end": round(days_to_end, 2) if days_to_end is not None else None,
        "mid_yes": round(mid_yes, 4),
        "yes_best_bid": round(yes_best_bid, 4),
        "yes_best_ask": round(yes_best_ask, 4),
        "yes_spread_cents": yes_spread_cents,
        "no_best_bid": round(no_best_bid, 4),
        "no_best_ask": round(no_best_ask, 4),
        "no_spread_cents": no_spread_cents,
        "yes_quote_bid": q_bid_yes,
        "no_quote_bid": q_bid_no,
        "quote_shares": quote_shares,
        "capital_deployed_usd": capital_deployed_usd,
        "meets_min_size": meets_min_size,
        "scoring_active": scoring_active,
        "mult_yes": round(mult_yes, 6),
        "mult_no": round(mult_no, 6),
        "our_q": round(our_q, 4),
        "competitor_q": round(their_q, 4),
        "share_pct": round(share_pct, 4),
        "estimated_daily_usd": round(raw_daily_usd, 4),
        "effective_daily_usd": round(effective_daily_usd, 4),
        "forfeited_midnight_utc": forfeited_midnight_utc,
        "min_bankroll_for_1usd_daily": min_bankroll_for_1usd,
        "range_72h_cents": range_72h,
        "range_7d_cents": hist["range_7d_cents"],
        "max_1h_move_cents": hist["max_1h_move_cents"],
        "stable_72h_anti007": stable_72h,
        "history_status": hist["history_status"],
    }


# ---------------------------------------------------------------------------
# Polymarket Public API Discovery & Live Evaluation
# ---------------------------------------------------------------------------

def discover_reward_markets(
    get_json: JsonGetFn,
    now: datetime,
    max_pages: int = 2,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Paginate CLOB /rewards/markets/multi (sorted DESC by rate_per_day)."""
    by_cid: dict[str, dict[str, Any]] = {}
    seen_cursors: set[str] = set()
    cursor: str | None = None
    meta: dict[str, Any] = {
        "pages_fetched": 0,
        "rows_seen": 0,
        "positive_pools": 0,
        "complete": False,
        "errors": [],
    }
    while meta["pages_fetched"] < max_pages:
        url = REWARD_MULTI_BASE + (
            "&" + urlencode({"next_cursor": cursor}) if cursor else ""
        )
        try:
            payload = get_json(url)
            if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
                raise ValueError("invalid reward page payload")
            meta["pages_fetched"] += 1
            positive_in_page = 0
            for item in payload["data"]:
                meta["rows_seen"] += 1
                try:
                    cid = str(item["condition_id"]).strip().lower()
                    if not cid or cid in by_cid:
                        continue
                    pool = pool_per_day(item, now)
                    min_sz = finite(item["rewards_min_size"])
                    v_cents = finite(item["rewards_max_spread"])
                except (KeyError, TypeError, ValueError):
                    continue
                entry = dict(item)
                entry["_pool_per_day"] = pool
                entry["_min_size"] = min_sz
                entry["_max_spread_cents"] = v_cents
                by_cid[cid] = entry
                if pool > 0:
                    meta["positive_pools"] += 1
                    positive_in_page += 1
            if payload["data"] and positive_in_page == 0 and meta["positive_pools"] > 0:
                meta["complete"] = True
                break
            next_cursor = payload.get("next_cursor")
            if not isinstance(next_cursor, str) or not next_cursor:
                break
            if next_cursor == "LTE=":
                meta["complete"] = True
                break
            if next_cursor in seen_cursors or not payload["data"]:
                break
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        except Exception as exc:
            meta["errors"].append(f"{type(exc).__name__}: {exc}")
            break
    return by_cid, meta


def fetch_single_reward(
    get_json: JsonGetFn,
    condition_id: str,
    now: datetime,
) -> dict[str, Any]:
    """Query CLOB /rewards/markets/<cid>?sponsored=true for live reward config."""
    cid = condition_id.strip().lower()
    url = f"{CLOB_BASE}/rewards/markets/{cid}?sponsored=true"
    try:
        payload = get_json(url)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {
                "condition_id": cid,
                "rewards_config": [],
                "_pool_per_day": 0.0,
                "_min_size": 0.0,
                "_max_spread_cents": 0.0,
                "_halted_or_unlisted": True,
            }
        raise
    rows = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(rows, list) and rows and isinstance(rows[0], dict):
        item = dict(rows[0])
        item["_pool_per_day"] = pool_per_day(item, now)
        item["_min_size"] = finite(item.get("rewards_min_size", 0.0))
        item["_max_spread_cents"] = finite(item.get("rewards_max_spread", 0.0))
        return item
    return {
        "condition_id": cid,
        "rewards_config": [],
        "_pool_per_day": 0.0,
        "_min_size": 0.0,
        "_max_spread_cents": 0.0,
        "_halted_or_unlisted": True,
    }


def evaluate_live_market(
    reward_item: dict[str, Any],
    *,
    gamma_market: dict[str, Any] | None,
    get_json: JsonGetFn,
    bankroll: float,
    utilization: float,
    now: datetime,
) -> dict[str, Any]:
    """Fetch live Gamma (if needed), YES/NO CLOB /book, and /prices-history, then audit."""
    cid = str(
        reward_item.get("condition_id")
        or (gamma_market or {}).get("conditionId")
        or ""
    ).strip().lower()
    slug = str(
        (gamma_market or {}).get("slug")
        or reward_item.get("market_slug")
        or "unknown"
    )
    event_slug = str(reward_item.get("event_slug") or "")
    question = str(
        (gamma_market or {}).get("question")
        or reward_item.get("question")
        or slug
    )

    try:
        if gamma_market is None:
            g_url = f"{GAMMA_BASE}/markets?" + urlencode({"condition_ids": cid})
            g_payload = get_json(g_url)
            if isinstance(g_payload, list):
                matches = [
                    m for m in g_payload
                    if isinstance(m, dict)
                    and str(m.get("conditionId") or "").strip().lower() == cid
                ]
                if matches:
                    gamma_market = matches[0]

        if isinstance(gamma_market, dict):
            ev_list = gamma_market.get("events")
            if isinstance(ev_list, list) and ev_list and isinstance(ev_list[0], dict):
                if ev_list[0].get("slug"):
                    event_slug = str(ev_list[0]["slug"])
            slug = str(gamma_market.get("slug") or slug)
            question = str(gamma_market.get("question") or question)

        yes_tok, no_tok = extract_binary_tokens(gamma_market, reward_item)

        days_to_end = None
        if isinstance(gamma_market, dict) and gamma_market.get("endDate"):
            try:
                days_to_end = (
                    parse_iso_utc(gamma_market["endDate"]) - now
                ).total_seconds() / DAY_SECONDS
            except ValueError:
                days_to_end = None

        yes_book = get_json(f"{CLOB_BASE}/book?" + urlencode({"token_id": yes_tok}))
        no_book = get_json(f"{CLOB_BASE}/book?" + urlencode({"token_id": no_tok}))

        hist_data = None
        try:
            hist_payload = get_json(
                f"{CLOB_BASE}/prices-history?"
                + urlencode({"market": yes_tok, "interval": "1w", "fidelity": 60})
            )
            if isinstance(hist_payload, dict):
                hist_data = hist_payload.get("history")
        except Exception:
            hist_data = None

        pool_usd = float(
            reward_item["_pool_per_day"]
            if "_pool_per_day" in reward_item
            else pool_per_day(reward_item, now)
        )
        min_sz = float(
            reward_item["_min_size"]
            if "_min_size" in reward_item
            else finite(
                reward_item.get("rewards_min_size")
                or (gamma_market or {}).get("rewardsMinSize")
                or 0.0
            )
        )
        max_sp = float(
            reward_item["_max_spread_cents"]
            if "_max_spread_cents" in reward_item
            else finite(
                reward_item.get("rewards_max_spread")
                or (gamma_market or {}).get("rewardsMaxSpread")
                or 0.0
            )
        )

        return evaluate_pool_audit(
            condition_id=cid,
            slug=slug,
            event_slug=event_slug,
            question=question,
            pool_usd=pool_usd,
            rewards_min_size=min_sz,
            rewards_max_spread_cents=max_sp,
            yes_book=yes_book,
            no_book=no_book,
            history=hist_data,
            bankroll=bankroll,
            utilization=utilization,
            days_to_end=days_to_end,
            now=now,
        )
    except Exception as exc:
        return {
            "condition_id": cid,
            "slug": slug,
            "event_slug": event_slug,
            "question": question,
            "url": market_url(event_slug, slug),
            "status": "ERROR",
            "flags": ["EVALUATION_ERROR"],
            "error": f"{type(exc).__name__}: {exc}",
            "bankroll_usd": round(bankroll, 2),
            "pool_per_day_usd": round(float(reward_item.get("_pool_per_day", 0.0)), 4),
            "rewards_min_size": reward_item.get("_min_size"),
            "rewards_max_spread_cents": reward_item.get("_max_spread_cents"),
            "estimated_daily_usd": 0.0,
            "effective_daily_usd": 0.0,
            "forfeited_midnight_utc": True,
            "stable_72h_anti007": False,
        }


def run_live_scan(
    *,
    get_json: JsonGetFn,
    bankroll: float,
    utilization: float,
    limit: int,
    max_pages: int,
    workers: int,
    now: datetime,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Mode 1: Scan top live Polymarket LP reward pools for a given bankroll."""
    current_by_cid, discovery = discover_reward_markets(
        get_json, now=now, max_pages=max_pages
    )
    if not current_by_cid and discovery["errors"]:
        raise PolyShieldError(
            "Failed to fetch Polymarket rewards catalog: " + "; ".join(discovery["errors"])
        )

    ranked = sorted(
        (m for m in current_by_cid.values() if float(m.get("_pool_per_day", 0.0)) > 0),
        key=lambda m: (-float(m.get("_pool_per_day", 0.0)), str(m.get("market_slug") or "")),
    )[:limit]

    results: list[dict[str, Any]] = []
    if ranked:
        with ThreadPoolExecutor(max_workers=max(1, min(workers, len(ranked)))) as ex:
            futs = [
                ex.submit(
                    evaluate_live_market,
                    item,
                    gamma_market=None,
                    get_json=get_json,
                    bankroll=bankroll,
                    utilization=utilization,
                    now=now,
                )
                for item in ranked
            ]
            for fut in as_completed(futs):
                results.append(fut.result())

    status_rank = {
        "PASS": 0,
        "WARN_VOLATILE": 1,
        "FORFEITED": 2,
        "FAIL_MIN_SIZE": 3,
        "OUT_OF_BAND": 4,
        "INACTIVE": 5,
        "ERROR": 6,
    }
    results.sort(
        key=lambda r: (
            status_rank.get(r["status"], 9),
            -float(r.get("effective_daily_usd") or 0.0),
            -float(r.get("estimated_daily_usd") or 0.0),
            -float(r.get("pool_per_day_usd") or 0.0),
            r.get("slug") or "",
        )
    )

    counts = Counter(r["status"] for r in results)
    summary = {
        "evaluated": len(results),
        "pass_stable": counts["PASS"],
        "warn_volatile": counts["WARN_VOLATILE"],
        "forfeited_lt_1usd": counts["FORFEITED"],
        "fail_min_size": counts["FAIL_MIN_SIZE"],
        "out_of_band_or_inactive": counts["OUT_OF_BAND"] + counts["INACTIVE"],
        "errors": counts["ERROR"],
        "total_forfeiting_to_zero": sum(
            1 for r in results if r.get("forfeited_midnight_utc") is True
        ),
        "failed_anti007_72h": sum(
            1 for r in results if r.get("stable_72h_anti007") is False and r["status"] != "ERROR"
        ),
    }

    report = {
        "tool": "polyshield-check",
        "version": __version__,
        "mode": "scan",
        "generated_utc": now.isoformat(),
        "bankroll_usd": round(bankroll, 2),
        "utilization": round(utilization, 4),
        "forfeiture_cliff_usd": FORFEITURE_CLIFF_USD,
        "anti007_max_72h_range_cents": ANTI007_MAX_RANGE_72H_CENTS,
        "discovery": discovery,
        "summary": summary,
        "pools": results,
        "links": FOOTER_LINKS,
    }
    return report, current_by_cid


def run_check_slug(
    *,
    slug: str,
    get_json: JsonGetFn,
    bankroll: float,
    utilization: float,
    limit: int,
    workers: int,
    now: datetime,
) -> dict[str, Any]:
    """Mode 2: Deep audit of a single Polymarket market slug or multi-market event slug."""
    clean_slug = normalize_slug(slug)
    if not clean_slug:
        raise MarketNotFoundError(f"Invalid or empty slug: {slug!r}")

    gamma_markets: list[dict[str, Any]] = []
    resolved_kind = "market"
    event_title = ""
    event_slug = ""

    m_payload = get_json(f"{GAMMA_BASE}/markets?" + urlencode({"slug": clean_slug}))
    if isinstance(m_payload, list) and m_payload:
        gamma_markets = [m for m in m_payload if isinstance(m, dict)]
    else:
        e_payload = get_json(f"{GAMMA_BASE}/events?" + urlencode({"slug": clean_slug}))
        if isinstance(e_payload, list) and e_payload and isinstance(e_payload[0], dict):
            ev = e_payload[0]
            resolved_kind = "event"
            event_title = str(ev.get("title") or clean_slug)
            event_slug = str(ev.get("slug") or clean_slug)
            raw_mkts = ev.get("markets") if isinstance(ev.get("markets"), list) else []
            open_mkts = [
                m for m in raw_mkts
                if isinstance(m, dict)
                and m.get("closed") is not True
                and m.get("active") is not False
            ]
            gamma_markets = (open_mkts or [m for m in raw_mkts if isinstance(m, dict)])[:limit]

    if not gamma_markets:
        raise MarketNotFoundError(
            f"No Polymarket market or event found for slug {clean_slug!r}"
        )

    def _audit_one(gm: dict[str, Any]) -> dict[str, Any]:
        cid = str(gm.get("conditionId") or "").strip().lower()
        rew = fetch_single_reward(get_json, cid, now) if cid else {}
        if event_slug and not rew.get("event_slug"):
            rew["event_slug"] = event_slug
        return evaluate_live_market(
            rew,
            gamma_market=gm,
            get_json=get_json,
            bankroll=bankroll,
            utilization=utilization,
            now=now,
        )

    audits: list[dict[str, Any]] = []
    if len(gamma_markets) == 1:
        audits.append(_audit_one(gamma_markets[0]))
    else:
        with ThreadPoolExecutor(max_workers=max(1, min(workers, len(gamma_markets)))) as ex:
            futs = [ex.submit(_audit_one, gm) for gm in gamma_markets]
            for fut in as_completed(futs):
                audits.append(fut.result())

    audits.sort(
        key=lambda r: (
            -float(r.get("effective_daily_usd") or 0.0),
            -float(r.get("pool_per_day_usd") or 0.0),
            r.get("slug") or "",
        )
    )

    return {
        "tool": "polyshield-check",
        "version": __version__,
        "mode": "check_slug",
        "generated_utc": now.isoformat(),
        "requested_slug": clean_slug,
        "resolved_kind": resolved_kind,
        "event_title": event_title,
        "event_slug": event_slug,
        "bankroll_usd": round(bankroll, 2),
        "utilization": round(utilization, 4),
        "markets_audited": len(audits),
        "audits": audits,
        "links": FOOTER_LINKS,
    }


# ---------------------------------------------------------------------------
# Baseline Snapshots & Silent Assassin Diffing (Mode 3)
# ---------------------------------------------------------------------------

def build_baseline_snapshot(
    current_by_cid: dict[str, dict[str, Any]],
    now: datetime,
) -> dict[str, Any]:
    """Serialize live positive-reward catalog to a compact baseline JSON file."""
    markets: dict[str, dict[str, Any]] = {}
    for cid, item in sorted(current_by_cid.items()):
        pool = float(item.get("_pool_per_day", 0.0))
        if pool <= 0:
            continue
        markets[cid] = {
            "condition_id": cid,
            "slug": str(item.get("market_slug") or "unknown"),
            "event_slug": str(item.get("event_slug") or ""),
            "question": str(item.get("question") or item.get("market_slug") or ""),
            "pool_per_day": round(pool, 4),
            "min_size": float(item.get("_min_size", 0.0)),
            "max_spread_cents": round(float(item.get("_max_spread_cents", 0.0)), 4),
            "observed_at": now.isoformat(),
        }
    return {
        "schema_version": 1,
        "tool": "polyshield-check",
        "generated_utc": now.isoformat(),
        "market_count": len(markets),
        "markets": markets,
    }


def load_baseline_snapshot(path: Path | str) -> dict[str, dict[str, Any]]:
    """Load a previously saved polyshield-check baseline JSON file."""
    p = Path(path)
    if not p.exists() or not p.is_file():
        raise BaselineError(f"Baseline file does not exist: {p}")
    try:
        payload = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        raise BaselineError(f"Failed to parse baseline JSON {p}: {exc}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("markets"), dict):
        raise BaselineError(f"Invalid baseline schema in {p}: expected object with 'markets' dict")

    records: dict[str, dict[str, Any]] = {}
    for raw_cid, row in payload["markets"].items():
        if not isinstance(row, dict):
            continue
        cid = str(raw_cid or row.get("condition_id") or "").strip().lower()
        if not cid:
            continue
        try:
            records[cid] = {
                "condition_id": cid,
                "slug": str(row.get("slug") or "unknown"),
                "event_slug": str(row.get("event_slug") or ""),
                "question": str(row.get("question") or row.get("slug") or ""),
                "pool_per_day": finite(row["pool_per_day"]),
                "min_size": finite(row["min_size"]),
                "max_spread_cents": round(finite(row["max_spread_cents"]), 4),
                "observed_at": str(row.get("observed_at") or payload.get("generated_utc") or ""),
            }
        except (KeyError, TypeError, ValueError):
            continue
    return records


def diff_baselines(
    current_by_cid: dict[str, dict[str, Any]],
    baseline_by_cid: dict[str, dict[str, Any]],
    *,
    now: datetime,
    catalog_complete: bool = False,
    pool_cut_threshold: float = SILENT_CUT_THRESHOLD,
    spread_tighten_cents: float = SPREAD_TIGHTEN_CENTS,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Detect Silent Assassins: minSize hikes, >=30% cuts, -100% halts, spread tightening."""
    detections: list[dict[str, Any]] = []
    compared = 0
    unseen = 0
    trigger_counts: Counter[str] = Counter()

    for cid, base in baseline_by_cid.items():
        curr = current_by_cid.get(cid)
        if curr is None:
            if catalog_complete and float(base["pool_per_day"]) > 0:
                curr = {
                    "condition_id": cid,
                    "market_slug": base.get("slug"),
                    "event_slug": base.get("event_slug"),
                    "question": base.get("question"),
                    "_pool_per_day": 0.0,
                    "_min_size": 0.0,
                    "_max_spread_cents": 0.0,
                }
            else:
                unseen += 1
                continue

        compared += 1
        base_pool = float(base["pool_per_day"])
        base_min = float(base["min_size"])
        base_spread = float(base["max_spread_cents"])

        curr_pool = float(curr.get("_pool_per_day", 0.0))
        curr_min = float(curr.get("_min_size", 0.0))
        curr_spread = float(curr.get("_max_spread_cents", 0.0))

        triggers: list[str] = []
        notes: list[str] = []

        if curr_min > base_min + 1e-9:
            triggers.append("MIN_SIZE_HIKE")
            notes.append(
                f"rewardsMinSize {base_min:g}->{curr_min:g} sh (smaller resting orders silently drop to scoring=false)"
            )

        pool_pct_change = ((curr_pool - base_pool) / base_pool * 100.0) if base_pool > 0 else 0.0
        if base_pool > 0 and curr_pool <= 0:
            triggers.append("POOL_HALTED")
            notes.append(f"Daily reward pool halted ${base_pool:.2f}->$0.00 (-100%)")
        elif base_pool > 0 and (base_pool - curr_pool) / base_pool >= pool_cut_threshold - 1e-9:
            triggers.append("POOL_CUT_30PCT")
            cut_pct = (base_pool - curr_pool) / base_pool * 100.0
            notes.append(
                f"Daily reward pool cut -{cut_pct:.1f}% (${base_pool:.2f}->${curr_pool:.2f}/day)"
            )

        if (
            curr_pool > 0
            and curr_spread > 0
            and (base_spread - curr_spread) >= spread_tighten_cents - 1e-9
        ):
            triggers.append("MAX_SPREAD_TIGHTENED")
            notes.append(
                f"rewardsMaxSpread tightened {base_spread:.2f}c->{curr_spread:.2f}c"
            )

        if not triggers:
            continue

        for t in triggers:
            trigger_counts[t] += 1

        slug = str(curr.get("market_slug") or base.get("slug") or "unknown")
        event_slug = str(curr.get("event_slug") or base.get("event_slug") or "")
        question = str(curr.get("question") or base.get("question") or slug)

        severity = (
            (50.0 if "MIN_SIZE_HIKE" in triggers else 0.0)
            + (35.0 if "POOL_HALTED" in triggers else 0.0)
            + (30.0 if "POOL_CUT_30PCT" in triggers else 0.0)
            + (20.0 if "MAX_SPREAD_TIGHTENED" in triggers else 0.0)
            + min(25.0, math.log1p(max(0.0, base_pool)) * 4.0)
        )

        detections.append(
            {
                "condition_id": cid,
                "slug": slug,
                "event_slug": event_slug,
                "question": question,
                "url": market_url(event_slug, slug),
                "triggers": triggers,
                "severity_score": round(severity, 2),
                "summary": "; ".join(notes),
                "baseline": {
                    "pool_per_day": round(base_pool, 4),
                    "min_size": base_min,
                    "max_spread_cents": round(base_spread, 4),
                    "observed_at": base.get("observed_at"),
                },
                "current": {
                    "pool_per_day": round(curr_pool, 4),
                    "min_size": curr_min,
                    "max_spread_cents": round(curr_spread, 4),
                    "observed_at": now.isoformat(),
                },
                "deltas": {
                    "pool_usd_delta": round(curr_pool - base_pool, 4),
                    "pool_pct_change": round(pool_pct_change, 2),
                    "min_size_delta": round(curr_min - base_min, 4),
                    "max_spread_cents_delta": round(curr_spread - base_spread, 4),
                },
            }
        )

    detections.sort(
        key=lambda r: (-r["severity_score"], -r["baseline"]["pool_per_day"], r["slug"])
    )
    stats = {
        "baseline_markets": len(baseline_by_cid),
        "compared": compared,
        "unseen_not_probed": unseen,
        "silent_assassins_found": len(detections),
        "min_size_hikes": trigger_counts["MIN_SIZE_HIKE"],
        "pools_halted": trigger_counts["POOL_HALTED"],
        "pools_cut_30pct": trigger_counts["POOL_CUT_30PCT"],
        "max_spread_tightened": trigger_counts["MAX_SPREAD_TIGHTENED"],
    }
    return detections, stats


def run_diff_baseline(
    *,
    baseline_path: str,
    get_json: JsonGetFn,
    max_pages: int,
    workers: int,
    now: datetime,
    max_missing_probes: int = 25,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Mode 3: Fetch live reward catalog and diff against a saved baseline JSON."""
    baseline_by_cid = load_baseline_snapshot(baseline_path)
    current_by_cid, discovery = discover_reward_markets(
        get_json, now=now, max_pages=max_pages
    )
    if not current_by_cid and discovery["errors"]:
        raise PolyShieldError(
            "Failed to fetch Polymarket rewards catalog: " + "; ".join(discovery["errors"])
        )

    missing_cids = sorted(cid for cid in baseline_by_cid if cid not in current_by_cid)
    probed = 0
    if missing_cids and max_missing_probes > 0:
        targets = missing_cids[:max_missing_probes]
        with ThreadPoolExecutor(max_workers=max(1, min(workers, len(targets)))) as ex:
            futs = {ex.submit(fetch_single_reward, get_json, cid, now): cid for cid in targets}
            for fut in as_completed(futs):
                cid = futs[fut]
                try:
                    current_by_cid[cid] = fut.result()
                    probed += 1
                except Exception:
                    pass

    detections, stats = diff_baselines(
        current_by_cid,
        baseline_by_cid,
        now=now,
        catalog_complete=bool(discovery.get("complete")),
    )
    stats["missing_baseline_probed"] = probed

    report = {
        "tool": "polyshield-check",
        "version": __version__,
        "mode": "diff_baseline",
        "generated_utc": now.isoformat(),
        "baseline_file": str(Path(baseline_path).name),
        "discovery": discovery,
        "summary": stats,
        "silent_assassins": detections,
        "links": FOOTER_LINKS,
    }
    return report, current_by_cid


# ---------------------------------------------------------------------------
# Clean Terminal Formatters
# ---------------------------------------------------------------------------

def _trunc(text: str, width: int) -> str:
    if len(text) <= width:
        return text
    return text[: max(1, width - 3)] + "..."


def _fmt_usd(val: float | None) -> str:
    return "-" if val is None else f"${val:,.2f}"


def _fmt_cents(val: float | None) -> str:
    return "-" if val is None else f"{val:.1f}c"


def format_scan_table(report: dict[str, Any]) -> str:
    s = report["summary"]
    lines = [
        f"PolyShield Check v{__version__} — Live Polymarket LP Scan",
        (
            f"UTC: {report['generated_utc'][:19]}Z | Bankroll: ${report['bankroll_usd']:,.2f} "
            f"(util {int(round(report['utilization'] * 100))}%) | "
            f"Evaluated: {s['evaluated']} pools"
        ),
        (
            f"Summary: PASS(72h<=3c)={s['pass_stable']} | WARN_VOLATILE={s['warn_volatile']} | "
            f"FORFEITED(<$1/d)={s['forfeited_lt_1usd']} | FAIL_MIN_SIZE={s['fail_min_size']} | "
            f"Forfeiting->$0.00={s['total_forfeiting_to_zero']}/{s['evaluated']}"
        ),
        "",
        (
            f"{'STATUS':<13} {'POOL/D':>9} {'MINSH':>6} {'QSH':>6} {'EST/D':>9} "
            f"{'PAYOUT':>9} {'72H':>6} {'MINBK$1':>10}  MARKET SLUG"
        ),
        "-" * 112,
    ]
    for r in report["pools"]:
        min_sh = f"{r['rewards_min_size']:g}" if r.get("rewards_min_size") is not None else "-"
        q_sh = str(r.get("quote_shares", "-"))
        est = _fmt_usd(r.get("estimated_daily_usd"))
        eff = _fmt_usd(r.get("effective_daily_usd"))
        r72 = _fmt_cents(r.get("range_72h_cents"))
        min_bk = _fmt_usd(r.get("min_bankroll_for_1usd_daily"))
        lines.append(
            f"{r['status']:<13} {_fmt_usd(r.get('pool_per_day_usd')):>9} "
            f"{min_sh:>6} {q_sh:>6} {est:>9} {eff:>9} {r72:>6} {min_bk:>10}  "
            f"{_trunc(str(r.get('slug') or ''), 36)}"
        )
    lines.append("")
    lines.append(FOOTER_TEXT)
    return "\n".join(lines)


def format_slug_audit(report: dict[str, Any]) -> str:
    lines = [
        f"PolyShield Check v{__version__} — Single-Market Deep Audit",
        (
            f"UTC: {report['generated_utc'][:19]}Z | Query: {report['requested_slug']} "
            f"({report['resolved_kind']}) | Bankroll: ${report['bankroll_usd']:,.2f}"
        ),
    ]
    if report.get("event_title"):
        lines.append(
            f"Event: {report['event_title']} ({report['markets_audited']} sub-market(s) audited)"
        )
    lines.append("")

    for idx, r in enumerate(report["audits"], 1):
        if len(report["audits"]) > 1:
            lines.append(f"[{idx}/{len(report['audits'])}] {r['question']}")
        else:
            lines.append(f"Market          : {r['question']}")
        lines.append(f"Slug            : {r['slug']}")
        lines.append(f"URL             : {r['url']}")
        if r["status"] == "ERROR":
            lines.append(f"Status          : ERROR ({r.get('error', 'unknown')})")
            lines.append("")
            continue
        verdict = (
            f"FORFEITED -> $0.00 at 00:00 UTC ({', '.join(r['flags'])})"
            if r["forfeited_midnight_utc"]
            else f"ELIGIBLE -> ${_safe_num(r['effective_daily_usd']):.2f}/day"
        )
        lines.extend(
            [
                f"Status          : {r['status']} | Flags: {', '.join(r['flags']) if r['flags'] else 'NONE'}",
                f"Verdict         : {verdict}",
                (
                    f"Reward Config   : Pool=${r['pool_per_day_usd']:,.2f}/day | "
                    f"rewardsMinSize={r['rewards_min_size']:g} sh | "
                    f"rewardsMaxSpread={r['rewards_max_spread_cents']:.2f}c"
                ),
                (
                    f"Live Orderbook  : YES {r['yes_best_bid']:.3f}/{r['yes_best_ask']:.3f} "
                    f"(spread {r['yes_spread_cents']:.2f}c) | "
                    f"NO {r['no_best_bid']:.3f}/{r['no_best_ask']:.3f} "
                    f"(spread {r['no_spread_cents']:.2f}c) | mid={r['mid_yes']:.4f}"
                ),
                (
                    f"Quadratic Score : Quote={r['quote_shares']} sh "
                    f"(scoring={'TRUE' if r['scoring_active'] else 'FALSE'}, "
                    f"req>={r['required_min_shares']:g} sh) | "
                    f"our_Q={r['our_q']:.2f} vs book_Q={r['competitor_q']:.2f} "
                    f"(share={r['share_pct']:.2f}%)"
                ),
                (
                    f"Daily Reward    : Est=${r['estimated_daily_usd']:.2f}/day vs "
                    f"$1.00 cliff -> Effective=${r['effective_daily_usd']:.2f}/day | "
                    f"Min Bankroll for $1/d={_fmt_usd(r['min_bankroll_for_1usd_daily'])}"
                ),
                (
                    f"Stability [A007]: 72h range={_fmt_cents(r['range_72h_cents'])} "
                    f"(limit <=3.0c -> {'PASS' if r['stable_72h_anti007'] else 'FAIL'}) | "
                    f"7d range={_fmt_cents(r['range_7d_cents'])}"
                ),
                "",
            ]
        )

    lines.append(FOOTER_TEXT)
    return "\n".join(lines)


def _safe_num(val: float | None) -> float:
    return 0.0 if val is None else float(val)


def format_diff_report(report: dict[str, Any], saved_path: str | None = None) -> str:
    s = report["summary"]
    lines = [
        f"PolyShield Check v{__version__} — Silent Assassin Baseline Diff",
        (
            f"UTC: {report['generated_utc'][:19]}Z | Baseline: {report['baseline_file']} | "
            f"Compared: {s['compared']}/{s['baseline_markets']}"
        ),
        (
            f"Silent Assassins: {s['silent_assassins_found']} | "
            f"minSize Hikes={s['min_size_hikes']} | "
            f"Pool Cuts(>=30%)={s['pools_cut_30pct']} | "
            f"Halted(-100%)={s['pools_halted']} | "
            f"Spread Tightened={s['max_spread_tightened']}"
        ),
    ]
    if saved_path:
        lines.append(f"Saved new baseline: {saved_path}")
    lines.append("")

    if not report["silent_assassins"]:
        lines.append("No Silent Assassin drifts detected since baseline.")
    else:
        lines.append(
            f"{'TRIGGERS':<26} {'POOL BASE->NOW':>18} {'MINSH':>11}  MARKET SLUG"
        )
        lines.append("-" * 102)
        for d in report["silent_assassins"]:
            trig = ",".join(d["triggers"])
            bp = d["baseline"]["pool_per_day"]
            cp = d["current"]["pool_per_day"]
            bm = d["baseline"]["min_size"]
            cm = d["current"]["min_size"]
            pool_str = f"${bp:.0f}->${cp:.0f}"
            min_str = f"{bm:g}->{cm:g}"
            lines.append(
                f"{_trunc(trig, 26):<26} {pool_str:>18} {min_str:>11}  "
                f"{_trunc(d['slug'], 42)}"
            )
    lines.append("")
    lines.append(FOOTER_TEXT)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    epilog = (
        "Examples:\n"
        "  python polyshield_check.py --bankroll 250 --limit 60\n"
        "  python polyshield_check.py --check-slug h100-average-rental-price-in-march-2027 --bankroll 500\n"
        "  python polyshield_check.py --save-baseline baseline-today.json\n"
        "  python polyshield_check.py --diff-baseline baseline-prev.json --save-baseline baseline-curr.json\n\n"
        + FOOTER_TEXT
    )
    parser = argparse.ArgumentParser(
        prog="polyshield_check.py",
        description=(
            "PolyShield Check — Free Local Polymarket LP Risk, Silent Assassin "
            "& $1/Day Forfeiture Checker (Zero Wallet · Zero Keys · Zero Deps)."
        ),
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--bankroll",
        type=float,
        default=500.0,
        help="LP bankroll in USD for quadratic score & $1/day cliff check (default: 500).",
    )
    parser.add_argument(
        "--utilization",
        type=float,
        default=0.80,
        help="Fraction of bankroll quoted across YES+NO resting bids (default: 0.80).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=60,
        help="Number of top live LP reward pools to evaluate (default: 60).",
    )
    parser.add_argument(
        "--check-slug",
        type=str,
        default="",
        help="Instant deep audit of a single Polymarket market or event slug (or URL).",
    )
    parser.add_argument(
        "--diff-baseline",
        type=str,
        default="",
        help="Path to a previous baseline JSON snapshot for Silent Assassin drift diffing.",
    )
    parser.add_argument(
        "--save-baseline",
        type=str,
        default="",
        help="Atomically save the live Polymarket reward catalog baseline to JSON.",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=0,
        help="Max CLOB /rewards/markets/multi pages (default: 2 for scan, 22 for baseline/diff).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=8,
        help="Concurrent read-only HTTP workers (default: 8).",
    )
    parser.add_argument(
        "--proxy",
        type=str,
        default="",
        help="Optional HTTP/HTTPS proxy URL (defaults to system HTTP_PROXY/HTTPS_PROXY).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=15.0,
        help="HTTP GET timeout in seconds (default: 15.0).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output machine-readable JSON instead of formatted terminal tables.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"polyshield-check {__version__}",
    )
    return parser


def main(
    argv: list[str] | None = None,
    *,
    http_get: HttpGetFn | None = None,
    now_fn: Callable[[], datetime] = utc_now,
) -> int:
    reconfigure_stdio_utf8()
    parser = build_parser()
    args = parser.parse_args(argv)

    if not math.isfinite(args.bankroll) or args.bankroll <= 0:
        print("Error: --bankroll must be a positive finite number.", file=sys.stderr)
        return 2
    if not math.isfinite(args.utilization) or not (0.05 <= args.utilization <= 1.0):
        print("Error: --utilization must be between 0.05 and 1.0.", file=sys.stderr)
        return 2
    if args.limit <= 0 or args.limit > 500:
        print("Error: --limit must be between 1 and 500.", file=sys.stderr)
        return 2
    if args.workers <= 0 or args.workers > 32:
        print("Error: --workers must be between 1 and 32.", file=sys.stderr)
        return 2

    client = http_get or build_http_get(
        proxy=args.proxy.strip() or None,
        timeout=args.timeout,
    )
    get_json = make_get_json(client, timeout=args.timeout)
    now = now_fn()

    try:
        # Mode 2: Single-market / event deep audit
        if args.check_slug.strip():
            report = run_check_slug(
                slug=args.check_slug.strip(),
                get_json=get_json,
                bankroll=args.bankroll,
                utilization=args.utilization,
                limit=args.limit,
                workers=args.workers,
                now=now,
            )
            if args.json:
                print(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False))
            else:
                print(format_slug_audit(report))
            return 0

        # Mode 3: Silent Assassin baseline diff
        if args.diff_baseline.strip():
            max_pages = args.max_pages if args.max_pages > 0 else 22
            report, current_by_cid = run_diff_baseline(
                baseline_path=args.diff_baseline.strip(),
                get_json=get_json,
                max_pages=max_pages,
                workers=args.workers,
                now=now,
            )
            saved_path = None
            if args.save_baseline.strip():
                snap = build_baseline_snapshot(current_by_cid, now)
                saved = atomic_write_json(args.save_baseline.strip(), snap)
                saved_path = str(saved)
                report["saved_baseline"] = {
                    "path": saved.name,
                    "market_count": snap["market_count"],
                }
            if args.json:
                print(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False))
            else:
                print(format_diff_report(report, saved_path=saved_path))
            return 0

        # Standalone --save-baseline saves the full live catalog without running a bankroll scan
        raw_argv = sys.argv[1:] if argv is None else list(argv)
        explicit_scan_flag = any(
            tok == flag or tok.startswith(flag + "=")
            for tok in raw_argv
            for flag in ("--bankroll", "--limit")
        )
        if args.save_baseline.strip() and not explicit_scan_flag:
            max_pages = args.max_pages if args.max_pages > 0 else 22
            current_by_cid, discovery = discover_reward_markets(
                get_json, now=now, max_pages=max_pages
            )
            if not current_by_cid and discovery["errors"]:
                raise PolyShieldError(
                    "Failed to fetch Polymarket rewards catalog: "
                    + "; ".join(discovery["errors"])
                )
            snap = build_baseline_snapshot(current_by_cid, now)
            saved = atomic_write_json(args.save_baseline.strip(), snap)
            payload = {
                "tool": "polyshield-check",
                "version": __version__,
                "mode": "save_baseline",
                "generated_utc": now.isoformat(),
                "baseline_file": saved.name,
                "market_count": snap["market_count"],
                "discovery": discovery,
                "links": FOOTER_LINKS,
            }
            if args.json:
                print(json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False))
            else:
                print(
                    f"Saved Polymarket LP baseline ({snap['market_count']} active pools) -> {saved}\n\n"
                    + FOOTER_TEXT
                )
            return 0

        # Mode 1: Live LP Pool Scan
        max_pages = args.max_pages if args.max_pages > 0 else (22 if args.save_baseline.strip() else 2)
        report, current_by_cid = run_live_scan(
            get_json=get_json,
            bankroll=args.bankroll,
            utilization=args.utilization,
            limit=args.limit,
            max_pages=max_pages,
            workers=args.workers,
            now=now,
        )
        if args.save_baseline.strip():
            snap = build_baseline_snapshot(current_by_cid, now)
            saved = atomic_write_json(args.save_baseline.strip(), snap)
            report["saved_baseline"] = {
                "path": saved.name,
                "market_count": snap["market_count"],
            }
        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False))
        else:
            print(format_scan_table(report))
        return 0

    except MarketNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except (BaselineError, PolyShieldError, urllib.error.URLError, OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
