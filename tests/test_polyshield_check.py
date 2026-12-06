"""Offline unit test suite for polyshield_check.py (100% mocked HTTP, zero network)."""
from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import urllib.error
from urllib.parse import parse_qs, urlparse

import pytest

PACKAGE_DIR = Path(__file__).resolve().parents[1]
if str(PACKAGE_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGE_DIR))

import polyshield_check as pc  # noqa: E402

FIXED_NOW = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)


def _make_book(
    best_bid: float,
    best_ask: float,
    size: float = 200.0,
    tick: float = 0.01,
    min_order_size: float = 5.0,
) -> dict:
    return {
        "bids": [{"price": str(best_bid), "size": str(size)}],
        "asks": [{"price": str(best_ask), "size": str(size)}],
        "tick_size": str(tick),
        "min_order_size": str(min_order_size),
    }


def _make_history(prices: list[float], now: datetime = FIXED_NOW) -> list[dict]:
    start = now - timedelta(hours=len(prices))
    return [
        {"t": int((start + timedelta(hours=i + 1)).timestamp()), "p": p}
        for i, p in enumerate(prices)
    ]


# ---------------------------------------------------------------------------
# 1. Zero-Dependency & Utility Guards
# ---------------------------------------------------------------------------

def test_zero_third_party_dependencies_stdlib_only():
    source = (PACKAGE_DIR / "polyshield_check.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    stdlib = set(sys.stdlib_module_names) | {"__future__"}
    non_stdlib = imported - stdlib
    assert non_stdlib == set(), f"Unexpected non-stdlib imports: {non_stdlib}"


def test_normalize_slug_handles_bare_and_urls():
    assert pc.normalize_slug("h100-average-rental-price-in-march-2027") == (
        "h100-average-rental-price-in-march-2027"
    )
    assert (
        pc.normalize_slug(
            "https://polymarket.com/event/h100-average-rental-price-in-march-2027?tid=123"
        )
        == "h100-average-rental-price-in-march-2027"
    )
    assert (
        pc.normalize_slug("https://polymarket.com/market/some-market-slug/")
        == "some-market-slug"
    )


# ---------------------------------------------------------------------------
# 2. Polymarket Quadratic Scoring & Pool Math
# ---------------------------------------------------------------------------

def test_score_multiplier_and_q_min_math():
    assert pc.score_multiplier(0.04, 0.0) == pytest.approx(1.0)
    assert pc.score_multiplier(0.04, 0.02) == pytest.approx(0.25)
    assert pc.score_multiplier(0.04, 0.04) == 0.0
    assert pc.score_multiplier(0.04, 0.05) == 0.0

    # Mid in [0.10, 0.90] allows 1/3 single-sided fallback
    assert pc.q_min(90.0, 0.0, 0.50) == pytest.approx(30.0)
    assert pc.q_min(90.0, 60.0, 0.50) == pytest.approx(60.0)
    # Extreme mid (<0.10 or >0.90) requires two-sided min(q1, q2)
    assert pc.q_min(90.0, 0.0, 0.05) == 0.0
    assert pc.q_min(90.0, 40.0, 0.95) == pytest.approx(40.0)


def test_pool_per_day_respects_start_and_inclusive_end_dates():
    market = {
        "rewards_config": [
            {"start_date": "2026-12-01", "end_date": "2026-12-06", "rate_per_day": 50},
            {"start_date": "2026-12-07", "end_date": "2026-12-31", "rate_per_day": 100},
            {"start_date": "2026-11-01", "end_date": "2026-12-05", "rate_per_day": 25},
        ]
    }
    assert pc.pool_per_day(market, FIXED_NOW) == pytest.approx(50.0)


def test_snap_resting_bid_on_tick():
    assert pc.snap_resting_bid(0.50, 0.005, 0.51, 0.01) == pytest.approx(0.49)
    assert pc.snap_resting_bid(0.505, 0.005, 0.51, 0.01) == pytest.approx(0.50)
    assert pc.snap_resting_bid(0.01, 0.005, 0.01, 0.01) is None


# ---------------------------------------------------------------------------
# 3. $1.00/Day Midnight UTC Forfeiture Cliff, rewardsMinSize & [ANTI-007]
# ---------------------------------------------------------------------------

def test_forfeiture_cliff_below_1usd_forfeits_to_zero():
    # Deep competitor book -> small bankroll clears min_size (50 sh) but earns < $1.00/day
    res = pc.evaluate_pool_audit(
        condition_id="0x" + "a" * 64,
        slug="crowded-pool",
        event_slug="crowded-event",
        question="Crowded market?",
        pool_usd=10.0,
        rewards_min_size=50.0,
        rewards_max_spread_cents=4.5,
        yes_book=_make_book(0.49, 0.51, size=2500.0),
        no_book=_make_book(0.49, 0.51, size=2500.0),
        history=_make_history([0.50, 0.505, 0.51, 0.50]),
        bankroll=100.0,
        utilization=0.80,
        now=FIXED_NOW,
    )
    assert res["meets_min_size"] is True
    assert res["scoring_active"] is True
    assert 0.0 < res["estimated_daily_usd"] < 1.0
    assert res["forfeited_midnight_utc"] is True
    assert res["effective_daily_usd"] == 0.0
    assert "FORFEITED_LT_1USD" in res["flags"]
    assert res["status"] == "FORFEITED"
    assert res["min_bankroll_for_1usd_daily"] is not None

    # Plugging in the computed min_bankroll_for_1usd_daily MUST clear the $1.00 cliff
    unlocked = pc.evaluate_pool_audit(
        condition_id="0x" + "a" * 64,
        slug="crowded-pool",
        event_slug="crowded-event",
        question="Crowded market?",
        pool_usd=10.0,
        rewards_min_size=50.0,
        rewards_max_spread_cents=4.5,
        yes_book=_make_book(0.49, 0.51, size=2500.0),
        no_book=_make_book(0.49, 0.51, size=2500.0),
        history=_make_history([0.50, 0.505, 0.51, 0.50]),
        bankroll=res["min_bankroll_for_1usd_daily"],
        utilization=0.80,
        now=FIXED_NOW,
    )
    assert unlocked["forfeited_midnight_utc"] is False
    assert unlocked["effective_daily_usd"] >= 1.0
    assert unlocked["status"] == "PASS"


def test_fail_rewards_min_size_marks_scoring_false():
    res = pc.evaluate_pool_audit(
        condition_id="0x" + "b" * 64,
        slug="high-min-size",
        event_slug="high-min-event",
        question="High min size market?",
        pool_usd=100.0,
        rewards_min_size=200.0,
        rewards_max_spread_cents=4.5,
        yes_book=_make_book(0.49, 0.51, size=100.0),
        no_book=_make_book(0.49, 0.51, size=100.0),
        history=_make_history([0.50, 0.50, 0.50]),
        bankroll=100.0,  # quotes ~81 shares < 200 required
        utilization=0.80,
        now=FIXED_NOW,
    )
    assert res["quote_shares"] < 200
    assert res["meets_min_size"] is False
    assert res["scoring_active"] is False
    assert res["forfeited_midnight_utc"] is True
    assert res["effective_daily_usd"] == 0.0
    assert res["status"] == "FAIL_MIN_SIZE"
    assert "FAIL_MIN_SIZE" in res["flags"]


def test_anti007_72h_stability_boundary():
    common = dict(
        condition_id="0x" + "c" * 64,
        slug="stability-test",
        event_slug="stability-ev",
        question="Stability boundary?",
        pool_usd=100.0,
        rewards_min_size=50.0,
        rewards_max_spread_cents=4.5,
        yes_book=_make_book(0.49, 0.51, size=100.0),
        no_book=_make_book(0.49, 0.51, size=100.0),
        bankroll=500.0,
        utilization=0.80,
        now=FIXED_NOW,
    )
    # Exactly 3.0c range -> PASS
    pass_res = pc.evaluate_pool_audit(
        history=_make_history([0.485, 0.50, 0.515, 0.50]),
        **common,
    )
    assert pass_res["range_72h_cents"] == pytest.approx(3.0)
    assert pass_res["stable_72h_anti007"] is True
    assert pass_res["status"] == "PASS"

    # 3.5c range -> WARN_VOLATILE (UNSTABLE_72H)
    warn_res = pc.evaluate_pool_audit(
        history=_make_history([0.48, 0.50, 0.515, 0.50]),
        **common,
    )
    assert warn_res["range_72h_cents"] == pytest.approx(3.5)
    assert warn_res["stable_72h_anti007"] is False
    assert "UNSTABLE_72H" in warn_res["flags"]
    assert warn_res["status"] == "WARN_VOLATILE"


# ---------------------------------------------------------------------------
# 4. Silent Assassin Baseline Diffing
# ---------------------------------------------------------------------------

def test_diff_baselines_detects_hike_cut_halt_and_spread_tighten():
    baseline = {
        "0x1": {
            "condition_id": "0x1",
            "slug": "minsize-hiked",
            "event_slug": "ev1",
            "question": "Q1",
            "pool_per_day": 100.0,
            "min_size": 50.0,
            "max_spread_cents": 4.5,
            "observed_at": "2026-12-05T00:00:00+00:00",
        },
        "0x2": {
            "condition_id": "0x2",
            "slug": "pool-cut-30",
            "event_slug": "ev2",
            "question": "Q2",
            "pool_per_day": 100.0,
            "min_size": 50.0,
            "max_spread_cents": 4.5,
            "observed_at": "2026-12-05T00:00:00+00:00",
        },
        "0x3": {
            "condition_id": "0x3",
            "slug": "pool-cut-29-safe",
            "event_slug": "ev3",
            "question": "Q3",
            "pool_per_day": 100.0,
            "min_size": 50.0,
            "max_spread_cents": 4.5,
            "observed_at": "2026-12-05T00:00:00+00:00",
        },
        "0x4": {
            "condition_id": "0x4",
            "slug": "pool-halted",
            "event_slug": "ev4",
            "question": "Q4",
            "pool_per_day": 200.0,
            "min_size": 20.0,
            "max_spread_cents": 4.5,
            "observed_at": "2026-12-05T00:00:00+00:00",
        },
        "0x5": {
            "condition_id": "0x5",
            "slug": "spread-tightened",
            "event_slug": "ev5",
            "question": "Q5",
            "pool_per_day": 80.0,
            "min_size": 20.0,
            "max_spread_cents": 4.5,
            "observed_at": "2026-12-05T00:00:00+00:00",
        },
    }
    current = {
        "0x1": {
            "condition_id": "0x1",
            "market_slug": "minsize-hiked",
            "_pool_per_day": 100.0,
            "_min_size": 100.0,
            "_max_spread_cents": 4.5,
        },
        "0x2": {
            "condition_id": "0x2",
            "market_slug": "pool-cut-30",
            "_pool_per_day": 70.0,  # exact -30.0%
            "_min_size": 50.0,
            "_max_spread_cents": 4.5,
        },
        "0x3": {
            "condition_id": "0x3",
            "market_slug": "pool-cut-29-safe",
            "_pool_per_day": 71.0,  # -29.0% below threshold
            "_min_size": 50.0,
            "_max_spread_cents": 4.5,
        },
        # 0x4 omitted while catalog_complete=True -> POOL_HALTED (-100%)
        "0x5": {
            "condition_id": "0x5",
            "market_slug": "spread-tightened",
            "_pool_per_day": 80.0,
            "_min_size": 20.0,
            "_max_spread_cents": 3.5,
        },
    }

    detections, stats = pc.diff_baselines(
        current, baseline, now=FIXED_NOW, catalog_complete=True
    )
    by_slug = {d["slug"]: d for d in detections}

    assert set(by_slug.keys()) == {
        "minsize-hiked",
        "pool-cut-30",
        "pool-halted",
        "spread-tightened",
    }
    assert "MIN_SIZE_HIKE" in by_slug["minsize-hiked"]["triggers"]
    assert "scoring=false" in by_slug["minsize-hiked"]["summary"]
    assert "POOL_CUT_30PCT" in by_slug["pool-cut-30"]["triggers"]
    assert "POOL_HALTED" in by_slug["pool-halted"]["triggers"]
    assert by_slug["pool-halted"]["deltas"]["pool_pct_change"] == -100.0
    assert "MAX_SPREAD_TIGHTENED" in by_slug["spread-tightened"]["triggers"]
    assert stats["min_size_hikes"] == 1
    assert stats["pools_cut_30pct"] == 1
    assert stats["pools_halted"] == 1
    assert stats["max_spread_tightened"] == 1


def test_baseline_save_and_load_roundtrip():
    current = {
        "0xabc": {
            "condition_id": "0xabc",
            "market_slug": "alpha-pool",
            "event_slug": "alpha-ev",
            "question": "Alpha?",
            "_pool_per_day": 55.0,
            "_min_size": 50.0,
            "_max_spread_cents": 4.5,
        },
        "0xzero": {
            "condition_id": "0xzero",
            "market_slug": "zero-pool",
            "_pool_per_day": 0.0,
            "_min_size": 20.0,
            "_max_spread_cents": 4.5,
        },
    }
    snap = pc.build_baseline_snapshot(current, FIXED_NOW)
    with tempfile.TemporaryDirectory() as tmp_dir:
        out = pc.atomic_write_json(Path(tmp_dir) / "baseline.json", snap)
        loaded = pc.load_baseline_snapshot(out)
        assert list(loaded.keys()) == ["0xabc"]
        assert loaded["0xabc"]["pool_per_day"] == 55.0
        assert loaded["0xabc"]["min_size"] == 50.0


# ---------------------------------------------------------------------------
# 5. End-to-End Mocked CLI Tests (Scan, Check-Slug, Diff-Baseline, Exit Codes)
# ---------------------------------------------------------------------------

def _build_mock_http():
    cid_pass = "0x" + "1" * 64
    cid_forfeit = "0x" + "2" * 64
    cid_minsize = "0x" + "3" * 64
    cid_halted = "0x" + "4" * 64

    rewards_multi = {
        "data": [
            {
                "condition_id": cid_pass,
                "market_slug": "ornn-h100-above-4pt00",
                "event_slug": "ornn-h100-event",
                "question": "Ornn H100 above $4.00?",
                "rewards_min_size": 50,
                "rewards_max_spread": 4.5,
                "rewards_config": [
                    {"start_date": "2026-12-01", "end_date": "2500-12-31", "rate_per_day": 60}
                ],
                "tokens": [
                    {"token_id": "yes_1", "outcome": "Yes"},
                    {"token_id": "no_1", "outcome": "No"},
                ],
            },
            {
                "condition_id": cid_forfeit,
                "market_slug": "tiny-pool-forfeit",
                "event_slug": "tiny-ev",
                "question": "Tiny crowded pool?",
                "rewards_min_size": 20,
                "rewards_max_spread": 4.5,
                "rewards_config": [
                    {"start_date": "2026-12-01", "end_date": "2500-12-31", "rate_per_day": 5}
                ],
                "tokens": [
                    {"token_id": "yes_2", "outcome": "Yes"},
                    {"token_id": "no_2", "outcome": "No"},
                ],
            },
            {
                "condition_id": cid_minsize,
                "market_slug": "whale-minsize-500",
                "event_slug": "whale-ev",
                "question": "Whale minSize 500?",
                "rewards_min_size": 500,
                "rewards_max_spread": 4.5,
                "rewards_config": [
                    {"start_date": "2026-12-01", "end_date": "2500-12-31", "rate_per_day": 120}
                ],
                "tokens": [
                    {"token_id": "yes_3", "outcome": "Yes"},
                    {"token_id": "no_3", "outcome": "No"},
                ],
            },
        ],
        "next_cursor": "LTE=",
    }

    gamma_by_cid = {
        cid_pass: {
            "conditionId": cid_pass,
            "slug": "ornn-h100-above-4pt00",
            "question": "Ornn H100 above $4.00?",
            "outcomes": '["Yes", "No"]',
            "clobTokenIds": '["yes_1", "no_1"]',
            "endDate": "2027-03-31T00:00:00Z",
            "events": [{"slug": "ornn-h100-event"}],
            "active": True,
            "closed": False,
        },
        cid_forfeit: {
            "conditionId": cid_forfeit,
            "slug": "tiny-pool-forfeit",
            "question": "Tiny crowded pool?",
            "outcomes": '["Yes", "No"]',
            "clobTokenIds": '["yes_2", "no_2"]',
            "endDate": "2027-03-31T00:00:00Z",
            "events": [{"slug": "tiny-ev"}],
            "active": True,
            "closed": False,
        },
        cid_minsize: {
            "conditionId": cid_minsize,
            "slug": "whale-minsize-500",
            "question": "Whale minSize 500?",
            "outcomes": '["Yes", "No"]',
            "clobTokenIds": '["yes_3", "no_3"]',
            "endDate": "2027-03-31T00:00:00Z",
            "events": [{"slug": "whale-ev"}],
            "active": True,
            "closed": False,
        },
    }

    books = {
        "yes_1": _make_book(0.49, 0.51, size=100.0),
        "no_1": _make_book(0.49, 0.51, size=100.0),
        "yes_2": _make_book(0.49, 0.51, size=5000.0),
        "no_2": _make_book(0.49, 0.51, size=5000.0),
        "yes_3": _make_book(0.49, 0.51, size=100.0),
        "no_3": _make_book(0.49, 0.51, size=100.0),
    }

    histories = {
        "yes_1": {"history": _make_history([0.50, 0.505, 0.51, 0.50])},
        "yes_2": {"history": _make_history([0.50, 0.50, 0.50])},
        "yes_3": {"history": _make_history([0.45, 0.55, 0.50])},
    }

    def _http_get(url: str, attempts: int = 3, timeout: float = 15.0):
        parsed = urlparse(url)
        qs = parse_qs(parsed.query)

        if parsed.path == "/rewards/markets/multi":
            return json.dumps(rewards_multi).encode("utf-8"), {}

        if parsed.path.startswith("/rewards/markets/"):
            cid = parsed.path.split("/")[-1].lower()
            for row in rewards_multi["data"]:
                if row["condition_id"] == cid:
                    return json.dumps({"data": [row]}).encode("utf-8"), {}
            if cid == cid_halted:
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            return json.dumps({"data": []}).encode("utf-8"), {}

        if parsed.path == "/markets":
            if "condition_ids" in qs:
                cid = qs["condition_ids"][0].lower()
                item = gamma_by_cid.get(cid)
                return json.dumps([item] if item else []).encode("utf-8"), {}
            if "slug" in qs:
                slug = qs["slug"][0]
                matches = [m for m in gamma_by_cid.values() if m["slug"] == slug]
                return json.dumps(matches).encode("utf-8"), {}

        if parsed.path == "/events":
            if qs.get("slug", [""])[0] == "ornn-h100-event":
                ev = {
                    "slug": "ornn-h100-event",
                    "title": "Ornn H100 Event",
                    "markets": [gamma_by_cid[cid_pass]],
                }
                return json.dumps([ev]).encode("utf-8"), {}
            return b"[]", {}

        if parsed.path == "/book":
            tok = qs["token_id"][0]
            return json.dumps(books[tok]).encode("utf-8"), {}

        if parsed.path == "/prices-history":
            tok = qs["market"][0]
            return json.dumps(histories[tok]).encode("utf-8"), {}

        raise AssertionError(f"Unexpected mocked URL: {url}")

    return _http_get, cid_pass, cid_minsize, cid_halted


def test_cli_scan_mode_text_and_json(capsys):
    mock_http, _, _, _ = _build_mock_http()

    rc = pc.main(
        ["--bankroll", "250", "--limit", "10"],
        http_get=mock_http,
        now_fn=lambda: FIXED_NOW,
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "PASS" in out
    assert "FORFEITED" in out
    assert "FAIL_MIN_SIZE" in out
    assert pc.WEB_TERMINAL_URL in out
    assert pc.TG_CHANNEL_URL in out
    assert pc.TG_PRO_BOT_URL in out

    rc_json = pc.main(
        ["--bankroll", "250", "--limit", "10", "--json"],
        http_get=mock_http,
        now_fn=lambda: FIXED_NOW,
    )
    assert rc_json == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "scan"
    assert payload["summary"]["evaluated"] == 3
    assert payload["summary"]["pass_stable"] == 1
    assert payload["summary"]["forfeited_lt_1usd"] == 1
    assert payload["summary"]["fail_min_size"] == 1


def test_cli_check_slug_direct_and_event_fallback(capsys):
    mock_http, _, _, _ = _build_mock_http()

    # Direct market slug
    rc1 = pc.main(
        ["--check-slug", "ornn-h100-above-4pt00", "--bankroll", "250", "--json"],
        http_get=mock_http,
        now_fn=lambda: FIXED_NOW,
    )
    assert rc1 == 0
    p1 = json.loads(capsys.readouterr().out)
    assert p1["resolved_kind"] == "market"
    assert p1["audits"][0]["status"] == "PASS"
    assert p1["audits"][0]["effective_daily_usd"] >= 1.0

    # Event URL fallback
    rc2 = pc.main(
        [
            "--check-slug",
            "https://polymarket.com/event/ornn-h100-event",
            "--bankroll",
            "250",
        ],
        http_get=mock_http,
        now_fn=lambda: FIXED_NOW,
    )
    assert rc2 == 0
    out2 = capsys.readouterr().out
    assert "Ornn H100 Event" in out2
    assert "ELIGIBLE ->" in out2

    # Missing slug -> exit code 2
    rc3 = pc.main(
        ["--check-slug", "nonexistent-slug-xyz", "--bankroll", "250"],
        http_get=mock_http,
        now_fn=lambda: FIXED_NOW,
    )
    assert rc3 == 2
    assert "No Polymarket market or event found" in capsys.readouterr().err


def test_cli_diff_baseline_and_save_baseline(capsys):
    mock_http, cid_pass, cid_minsize, cid_halted = _build_mock_http()

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        prev_path = tmp_path / "prev.json"
        curr_path = tmp_path / "curr.json"
        prev_payload = {
            "schema_version": 1,
            "generated_utc": "2026-12-05T00:00:00+00:00",
            "markets": {
                cid_pass: {
                    "condition_id": cid_pass,
                    "slug": "ornn-h100-above-4pt00",
                    "pool_per_day": 100.0,  # cut to 60 (-40% -> POOL_CUT_30PCT)
                    "min_size": 50.0,
                    "max_spread_cents": 4.5,
                },
                cid_minsize: {
                    "condition_id": cid_minsize,
                    "slug": "whale-minsize-500",
                    "pool_per_day": 120.0,
                    "min_size": 100.0,  # hiked to 500 -> MIN_SIZE_HIKE
                    "max_spread_cents": 4.5,
                },
                cid_halted: {
                    "condition_id": cid_halted,
                    "slug": "halted-market-404",
                    "pool_per_day": 80.0,  # 404 -> POOL_HALTED (-100%)
                    "min_size": 20.0,
                    "max_spread_cents": 4.5,
                },
            },
        }
        prev_path.write_text(json.dumps(prev_payload), encoding="utf-8")

        rc = pc.main(
            [
                "--diff-baseline",
                str(prev_path),
                "--save-baseline",
                str(curr_path),
                "--json",
            ],
            http_get=mock_http,
            now_fn=lambda: FIXED_NOW,
        )
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["mode"] == "diff_baseline"
        assert payload["summary"]["min_size_hikes"] == 1
        assert payload["summary"]["pools_cut_30pct"] == 1
        assert payload["summary"]["pools_halted"] == 1
        assert curr_path.exists()
        saved = pc.load_baseline_snapshot(curr_path)
        assert cid_pass in saved and cid_minsize in saved


def test_cli_standalone_save_baseline_and_invalid_schema(capsys):
    mock_http, cid_pass, _, _ = _build_mock_http()
    with tempfile.TemporaryDirectory() as tmp_dir:
        out_path = Path(tmp_dir) / "snap.json"
        rc = pc.main(
            ["--save-baseline", str(out_path), "--json"],
            http_get=mock_http,
            now_fn=lambda: FIXED_NOW,
        )
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["mode"] == "save_baseline"
        assert payload["market_count"] == 3
        loaded = pc.load_baseline_snapshot(out_path)
        assert cid_pass in loaded

        bad_path = Path(tmp_dir) / "bad.json"
        bad_path.write_text('{"not_markets": []}', encoding="utf-8")
        assert pc.main(["--diff-baseline", str(bad_path)], http_get=mock_http) == 1
        _ = capsys.readouterr()


def test_inactive_pool_and_crossed_book_validation():
    inactive = pc.evaluate_pool_audit(
        condition_id="0x" + "d" * 64,
        slug="inactive-pool",
        event_slug="inactive-ev",
        question="Inactive?",
        pool_usd=0.0,
        rewards_min_size=50.0,
        rewards_max_spread_cents=4.5,
        yes_book=_make_book(0.49, 0.51, size=100.0),
        no_book=_make_book(0.49, 0.51, size=100.0),
        history=_make_history([0.50, 0.50]),
        bankroll=500.0,
        now=FIXED_NOW,
    )
    assert inactive["status"] == "INACTIVE"
    assert inactive["forfeited_midnight_utc"] is True
    assert inactive["effective_daily_usd"] == 0.0

    with pytest.raises(ValueError, match="locked or crossed"):
        pc.parse_book_levels(
            {
                "bids": [{"price": "0.52", "size": "100"}],
                "asks": [{"price": "0.51", "size": "100"}],
            }
        )


def test_cli_error_exit_codes(capsys):
    mock_http, _, _, _ = _build_mock_http()

    assert pc.main(["--bankroll", "0"], http_get=mock_http) == 2
    assert pc.main(["--utilization", "0.01"], http_get=mock_http) == 2
    assert pc.main(["--limit", "0"], http_get=mock_http) == 2
    with tempfile.TemporaryDirectory() as tmp_dir:
        assert (
            pc.main(
                ["--diff-baseline", str(Path(tmp_dir) / "missing.json")],
                http_get=mock_http,
            )
            == 1
        )

    def _boom(url: str, attempts: int = 3, timeout: float = 15.0):
        raise urllib.error.URLError("offline")

    assert pc.main(["--bankroll", "250"], http_get=_boom) == 1
    _ = capsys.readouterr()
