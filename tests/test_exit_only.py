"""The liquidation ledger must conserve shares/cash without reaching a broker order."""
import asyncio
import hashlib
import json
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from src import app_notifications, collectors, exit_only, kis, mobile_data, operating_mode, sell
from src.mobile_app import create_app
from src.mobile_store import Store
from src.schemas import PortfolioState, Position

START = datetime(2026, 11, 9, 16, 15, tzinfo=exit_only.KST)
NEXT = datetime(2026, 11, 10, 9, 1, tzinfo=exit_only.KST)


@pytest.fixture(autouse=True)
def mode(monkeypatch):
    monkeypatch.setattr(operating_mode, "EXIT_ONLY", True)


def quote(price=100, high=None, low=None, at=NEXT):
    return kis.Quote(price=price, day_high=high or price, day_low=low or price,
                     open_price=100, prev_close=100, provider_at=at, listed_shares=1000, par_value=500)


def initialized(path, *, quantity=9, start=START, stage=0):
    portfolio = PortfolioState(positions=[Position(
        ticker="005930", sector="반도체", weight=.1, entry_price=100, peak_price=100,
        entry_day=date(2026, 11, 2), quantity=quantity, take_profit_stage=stage,
        exit_plan=sell.DEFAULT_EXIT_PLAN)], cash_weight=.9)
    raw = portfolio.model_dump_json().encode()
    account = dict(total=2000, cash=50, securities=100 * quantity, observed_at=start.isoformat(),
                   holdings=[dict(pdno="005930", prdt_name="삼성전자", hldg_qty=quantity, prpr=100)])
    state = exit_only.initialize(raw, account, at=start, path=path)
    state.share_basis = {"005930": {"listed_shares": 1000, "par_value": 500, "day": NEXT.date().isoformat()}}
    exit_only.save(state, path)
    return state, raw, account


def test_transition_freezes_positions_and_includes_unsettled_cash(tmp_path):
    path = tmp_path / "ledger.json"
    state, raw, account = initialized(path)
    assert state.portfolio == PortfolioState.model_validate_json(raw)
    assert state.cash == state.initial_cash == 1100  # Not the broker's 50 cash field.
    assert state.source_portfolio_sha256 == hashlib.sha256(raw).hexdigest()
    assert exit_only.load(path) == state
    with pytest.raises(FileExistsError):
        exit_only.initialize(raw, account, at=START, path=path)
    account["holdings"][0]["hldg_qty"] = 8
    with pytest.raises(ValueError, match="quantities differ"):
        exit_only.initialize(raw, account, at=START, path=tmp_path / "wrong.json")


def test_first_partial_trailing_reset_and_cash_are_preserved(tmp_path):
    path = tmp_path / "ledger.json"
    state, raw, _ = initialized(path)
    frozen = state.portfolio.positions[0].exit_plan.model_copy()
    exit_only.apply_quotes(state, {"005930": (quote(120), "kis")}, at=NEXT)
    p = state.portfolio.positions[0]
    assert (p.quantity, p.take_profit_stage, p.peak_price, p.peak_reset_day) == (6, 1, 120, NEXT.date())
    sale = state.sales[0]
    assert sale.reason == "take_profit_first"
    assert state.cash == pytest.approx(1100 + 360 * (1 - state.fee_rate - state.tax_rate))
    assert sale.net_pnl_amount == pytest.approx(360 * (1 - state.fee_rate - state.tax_rate) - 300 * (1 + state.fee_rate))
    exit_only.apply_quotes(state, {"005930": (quote(119, high=140), "kis")}, at=NEXT + timedelta(minutes=1))
    assert len(state.sales) == 1  # Daily high from before reset cannot create repeat sales.
    exit_only.apply_quotes(state, {"005930": (quote(110, high=140), "kis")}, at=NEXT + timedelta(minutes=2))
    assert state.portfolio.positions[0].quantity == 4
    assert state.sales[-1].reason == "take_profit_trail"
    assert state.portfolio.positions[0].exit_plan == frozen
    assert state.source_portfolio == PortfolioState.model_validate_json(raw)
    exit_only.save(state, path)
    assert exit_only.load(path) == state


@pytest.mark.parametrize("quantity", [1, 2])
def test_fraction_rounding_liquidates_dust_like_existing_execution(tmp_path, quantity):
    state, _, _ = initialized(tmp_path / "ledger.json", quantity=quantity)
    exit_only.apply_quotes(state, {"005930": (quote(120), "kis")}, at=NEXT)
    assert state.sales[0].shares_sold == quantity
    assert not state.portfolio.positions
    assert state.completed_at == NEXT


def test_stop_and_range_use_observed_price_never_invent_threshold_fill(tmp_path):
    state, _, _ = initialized(tmp_path / "ledger.json")
    exit_only.apply_quotes(state, {"005930": (quote(95, low=80), "naver")}, at=NEXT)
    assert not state.portfolio.positions
    assert state.sales[0].shares_sold == 9
    assert state.sales[0].exit_price == 95
    assert state.sales[0].from_day_range
    assert state.sales[0].quote_source == "naver"


def test_transition_does_not_replay_prior_intraday_stop(tmp_path):
    at = START.replace(hour=13)
    state, _, _ = initialized(tmp_path / "ledger.json", start=at)
    exit_only.apply_quotes(state, {"005930": (quote(100, high=140, low=80, at=at + timedelta(minutes=1)), "kis")}, at=at + timedelta(minutes=1))
    assert state.portfolio.positions[0].peak_price == 100
    assert not state.sales


def test_closing_price_updates_nav_but_never_executes(tmp_path):
    state, _, _ = initialized(tmp_path / "ledger.json")
    exit_only.apply_quotes(state, {"005930": (quote(70, at=NEXT.replace(hour=15, minute=30)), "kis")}, at=NEXT.replace(hour=15, minute=35))
    assert not state.sales
    assert state.nav_history[-1]["total"] == 1730


@pytest.mark.parametrize("bad", [None, quote(0), kis.Quote(price=100), quote(100, high=float("nan")), quote(100, low=101)])
def test_missing_or_invalid_quote_keeps_old_price_and_position(tmp_path, bad):
    state, _, _ = initialized(tmp_path / "ledger.json")
    quotes = {} if bad is None else {"005930": (bad, "kis")}
    exit_only.apply_quotes(state, quotes, at=NEXT)
    assert state.quotes["005930"].observed_at == START
    assert state.missing_quotes == ["005930"]
    assert not state.sales


def test_atomic_ledger_save_failure_keeps_previous_positions_and_cash(tmp_path, monkeypatch):
    path = tmp_path / "ledger.json"
    state, _, _ = initialized(path)
    old = path.read_bytes()
    exit_only.apply_quotes(state, {"005930": (quote(80), "kis")}, at=NEXT)
    monkeypatch.setattr(exit_only.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        exit_only.save(state, path)
    assert path.read_bytes() == old
    assert exit_only.load(path).portfolio.positions[0].quantity == 9


def test_outbox_crash_retry_has_stable_id_and_store_deduplicates(tmp_path, monkeypatch):
    path = tmp_path / "ledger.json"
    state, _, _ = initialized(path)
    original_save = exit_only.save
    received = []
    monkeypatch.setattr(app_notifications, "enqueue_alert", lambda alert: received.append(alert) or True)
    monkeypatch.setattr(exit_only, "save", lambda *a: (_ for _ in ()).throw(OSError("crash")))
    with pytest.raises(OSError):
        exit_only.flush_outbox(state, path)
    monkeypatch.setattr(exit_only, "save", original_save)
    exit_only.flush_outbox(exit_only.load(path), path)
    assert len(received) == 2 and received[0].id == received[1].id
    store = Store(tmp_path / "app.sqlite3")
    for alert in received:
        store.add_alert(alert)
    assert len(store.alerts()) == 1
    assert not exit_only.load(path).outbox


def test_monitor_uses_only_held_quotes_falls_back_then_stops_when_empty(tmp_path, monkeypatch):
    path = tmp_path / "ledger.json"
    initialized(path)
    calls = []
    monkeypatch.setattr(kis, "fetch_quote", lambda t, **kw: calls.append(t))
    monkeypatch.setattr(collectors, "fetch_naver_quotes", lambda ts: {t: quote(80) for t in ts})
    monkeypatch.setattr(app_notifications, "enqueue_alert", lambda a: True)
    asyncio.run(exit_only.monitor(at=START, path=path))
    assert not calls
    asyncio.run(exit_only.monitor(at=NEXT, path=path))
    assert calls == ["005930"]
    state = exit_only.load(path)
    assert len(state.sales) == 1 and state.completed_at == NEXT
    asyncio.run(exit_only.monitor(at=NEXT + timedelta(minutes=1), path=path))
    assert calls == ["005930"]
    assert len(exit_only.load(path).sales) == 1


def test_one_preopen_quote_does_not_abort_other_holdings(tmp_path, monkeypatch):
    path = tmp_path / "ledger.json"
    state, _, _ = initialized(path)
    second = state.portfolio.positions[0].model_copy(deep=True, update={"ticker": "000660"})
    state.portfolio.positions.append(second)
    state.source_portfolio.positions.append(second.model_copy(deep=True))
    state.share_basis[second.ticker] = dict(state.share_basis["005930"])
    state.names[second.ticker] = "SK하이닉스"
    state.quotes[second.ticker] = state.quotes["005930"].model_copy()
    state.cash = state.initial_cash = 200
    exit_only.save(state, path)
    fallback_requests = []
    monkeypatch.setattr(kis, "fetch_quote", lambda t, **kw: kis.Quote(price=100) if t == "005930" else quote(80))
    monkeypatch.setattr(collectors, "fetch_naver_quotes", lambda ts: fallback_requests.extend(ts) or {})
    monkeypatch.setattr(app_notifications, "enqueue_alert", lambda a: True)
    asyncio.run(exit_only.monitor(at=NEXT, path=path))
    state = exit_only.load(path)
    assert fallback_requests == ["005930"]
    assert state.missing_quotes == ["005930"]
    assert [s.ticker for s in state.sales] == ["000660"]
    assert [p.ticker for p in state.portfolio.positions] == ["005930"]


@pytest.mark.parametrize("mutate", ["cash", "quantity", "plan", "quote"])
def test_damaged_ledger_fails_closed_without_broker_resurrection(tmp_path, mutate):
    path = tmp_path / "exit_only_state.json"
    state, _, _ = initialized(path)
    if mutate == "cash":
        state.cash += 1
    elif mutate == "quantity":
        state.portfolio.positions[0].quantity -= 1
    elif mutate == "plan":
        state.portfolio.positions[0].exit_plan.stop_loss_pct = -.15
    else:
        state.quotes.clear()
    exit_only.save(state, path)
    with pytest.raises(ValueError):
        exit_only.load(path)
    result = mobile_data.snapshot(tmp_path, now=NEXT)
    assert result.account is None and result.holdings == []
    assert result.operation["status"] == "failed"


def test_app_values_remaining_simulated_shares_and_refresh_never_opens_socket(tmp_path, monkeypatch):
    path = tmp_path / "data/exit_only_state.json"
    state, _, _ = initialized(path)
    exit_only.apply_quotes(state, {"005930": (quote(120), "kis")}, at=NEXT)
    exit_only.save(state, path)
    result = mobile_data.snapshot(path.parent, now=NEXT)
    assert result.holdings[0]["quantity"] == 6
    assert result.account["total"] == pytest.approx(state.cash + 720)
    assert result.trades[0]["simulated"] is True
    assert result.operation["mode"] == "exit_only"
    later = mobile_data.snapshot(path.parent, now=NEXT + timedelta(days=20))
    assert later.monitoring["days"] == result.monitoring["days"]
    app = create_app({"TESTING": True, "ORIGIN": "https://sima.test", "STATE_DIR": tmp_path / "app", "DATA_DIR": path.parent})
    client = app.test_client()
    headers = {"Origin": "https://sima.test", "X-SIMA-Request": "1"}
    client.post("/api/login", base_url="https://sima.test", headers=headers,
                json={"code": app.extensions["sima_store"].pairing_code()})
    import socket
    monkeypatch.setattr(socket, "socket", lambda *a, **k: pytest.fail("broker refresh socket used"))
    response = client.post("/api/account/refresh", base_url="https://sima.test", headers=headers, json={})
    assert response.status_code == 200
    assert response.json["holdings"][0]["quantity"] == 6


def test_broker_boundary_blocks_orders_accounts_and_history_before_auth(monkeypatch):
    monkeypatch.setattr(kis, "get_access_token", lambda: pytest.fail("authentication attempted"))
    for method, path in [("POST", kis.ORDER_CASH_PATH), ("GET", kis.BALANCE_PATH), ("GET", kis.DAILY_CHART_PATH)]:
        with pytest.raises(RuntimeError, match="exit_only"):
            kis._kis_request(method, path, "test")


def test_current_price_http_still_allowed(monkeypatch):
    calls = []
    monkeypatch.setattr(kis, "get_access_token", lambda: "test")
    monkeypatch.setattr(kis, "_throttle", lambda: None)
    class Response:
        def json(self):
            return {"rt_cd": "0", "output": {}}
    monkeypatch.setattr(kis.requests, "get", lambda url, **kw: calls.append(url) or Response())
    assert kis._kis_get(kis.CURRENT_PRICE_PATH, "test", {}) == {"rt_cd": "0", "output": {}}
    assert len(calls) == 1


def test_disabled_analysis_entry_points_do_no_work():
    from scripts import check_claude_plan, decide_buys, decide_llm_sell, execute_open, run_daily
    for module in [check_claude_plan, decide_buys, decide_llm_sell, execute_open, run_daily]:
        asyncio.run(module.main())


def test_missing_state_never_initializes_itself(tmp_path):
    path = tmp_path / "missing.json"
    with pytest.raises(FileNotFoundError):
        asyncio.run(exit_only.monitor(at=NEXT, path=path))
    assert not path.exists()


def test_reviewed_share_count_release_resumes_tracking_without_touching_position(tmp_path):
    from scripts.release_exit_only_basis import released_state
    state, _, _ = initialized(tmp_path / "ledger.json")
    issued = replace(quote(100), listed_shares=1001)
    exit_only.apply_quotes(state, {"005930": (issued, "kis")}, at=NEXT)
    assert state.basis_warnings == ["005930"] and state.missing_quotes == ["005930"]
    before = state.model_dump(mode="json")
    at = NEXT + timedelta(hours=20)
    for wrong, match in [(replace(issued, listed_shares=1002), "reviewed"),
                         (replace(issued, par_value=100), "par value"), (None, "reviewed")]:
        with pytest.raises(ValueError, match=match):
            released_state(state, "005930", wrong, reviewed_listed_shares=1001, at=at)
    result = released_state(state, "005930", issued, reviewed_listed_shares=1001, at=at)
    assert state.model_dump(mode="json") == before  # Input is never mutated.
    assert result.basis_warnings == [] and result.share_basis["005930"]["listed_shares"] == 1001
    assert result.portfolio == state.portfolio and result.quotes == state.quotes
    assert (result.sales, result.cash, result.nav_history) == (state.sales, state.cash, state.nav_history)
    assert "추적 재개" in result.outbox[-1].title
    path = tmp_path / "released.json"
    exit_only.save(result, path)
    exit_only.load(path)
    later = at.replace(hour=9, minute=1) + timedelta(days=1)
    exit_only.apply_quotes(result, {"005930": (replace(issued, provider_at=later), "kis")}, at=later)
    assert result.missing_quotes == [] and result.nav_history[-1]["day"] == later.date().isoformat()
    with pytest.raises(ValueError, match="no latched"):
        released_state(result, "005930", issued, reviewed_listed_shares=1001, at=later)


def test_price_mismatch_warning_is_not_released_as_share_count_change(tmp_path):
    from scripts.release_exit_only_basis import released_state
    state, _, _ = initialized(tmp_path / "ledger.json")
    state.basis_warnings = ["005930"]
    with pytest.raises(ValueError, match="unchanged"):
        released_state(state, "005930", quote(100), reviewed_listed_shares=1000, at=NEXT + timedelta(hours=20))


def test_app_shows_liquidation_progress_and_frozen_exit_levels(tmp_path):
    path = tmp_path / "data/exit_only_state.json"
    state, _, _ = initialized(path)
    exit_only.apply_quotes(state, {"005930": (quote(120), "kis")}, at=NEXT)
    exit_only.save(state, path)
    result = mobile_data.snapshot(path.parent, now=NEXT)
    plan = sell.DEFAULT_EXIT_PLAN
    levels = result.holdings[0]["exit"]
    assert levels["stage"] == 1 and levels["take_profit_price"] is None
    assert levels["stop_price"] == pytest.approx(100 * (1 + plan.stop_loss_pct))
    assert levels["trail_price"] == pytest.approx(120 * (1 + plan.trail_pct))
    assert levels["original_quantity"] == 9 and levels["suspended"] is False
    progress = result.operation["liquidation"]
    assert (progress["original"], progress["remaining"], progress["sales"]) == (1, 1, 1)
    assert progress["closed"] == [] and progress["partial"] == ["삼성전자"]
    assert progress["realized_net_pnl"] == pytest.approx(state.sales[0].net_pnl_amount)
    fresh, _, _ = initialized(tmp_path / "fresh/exit_only_state.json")
    untouched = mobile_data.snapshot(tmp_path / "fresh", now=NEXT).holdings[0]["exit"]
    assert untouched["take_profit_price"] == pytest.approx(100 * (1 + plan.take_profit_pct))
    assert untouched["trail_price"] is None


def test_watchdog_waits_for_the_opening_and_valuation_checks_to_finish(tmp_path):
    # 11/24 09:00:04: the watchdog read yesterday's valuation time while the 09:00 check
    # was still running (it saved at 09:00:15) and raised a false delay alert.
    path = tmp_path / "exit_only_state.json"
    state, _, _ = initialized(path)
    day = datetime(2026, 11, 11, tzinfo=exit_only.KST)
    state.last_checked_at = datetime(2026, 11, 10, 15, 35, 12, tzinfo=exit_only.KST)
    assert not exit_only.monitor_overdue(state, day.replace(hour=9, second=4))
    assert exit_only.monitor_overdue(state, day.replace(hour=9, minute=1, second=31))
    state.last_checked_at = day.replace(hour=9, second=15)
    assert not exit_only.monitor_overdue(state, day.replace(hour=9, minute=1, second=31))
    state.last_checked_at = day.replace(hour=15, minute=30, second=14)
    assert not exit_only.monitor_overdue(state, day.replace(hour=15, minute=35, second=4))
    assert exit_only.monitor_overdue(state, day.replace(hour=15, minute=36, second=31))
    exit_only.save(state, path)
    opening = mobile_data.snapshot(tmp_path, now=day.replace(hour=15, minute=35, second=4))
    assert not any("놓쳤습니다" in w for w in opening.warnings)
    late = mobile_data.snapshot(tmp_path, now=day.replace(hour=15, minute=36, second=31))
    assert any("놓쳤습니다" in w for w in late.warnings)


@pytest.mark.parametrize("second_quote, alerted", [(None, ["삼성전자"]), ("valid", [])])
def test_missing_quote_alerts_only_when_it_persists_past_one_check(tmp_path, monkeypatch, second_quote, alerted):
    # Every open since 11/17, 1-5 holdings lacked a stamped first minute at 09:00 and
    # were valid at 09:01. One unconfirmed minute is not an error; a repeat is.
    path = tmp_path / "ledger.json"
    initialized(path)
    opening = NEXT.replace(minute=0)
    responses = iter([kis.Quote(price=100), kis.Quote(price=100) if second_quote is None else quote(100)])
    monkeypatch.setattr(kis, "fetch_quote", lambda t, **kw: next(responses))
    monkeypatch.setattr(collectors, "fetch_naver_quotes", lambda ts: {})
    monkeypatch.setattr(app_notifications, "enqueue_alert", lambda a: True)
    alerts = []
    monkeypatch.setattr(exit_only.notify, "alert_once_per_day", lambda key, msg, today=None: alerts.append(msg))
    asyncio.run(exit_only.monitor(at=opening, path=path))
    assert exit_only.load(path).missing_quotes == ["005930"] and not alerts
    asyncio.run(exit_only.monitor(at=NEXT, path=path))
    assert [name for name in ["삼성전자"] if any(name in m for m in alerts)] == alerted


def test_user_decided_close_sells_everything_at_the_verified_close_only(tmp_path):
    from scripts.close_exit_only_manual import closed_state
    state, raw, _ = initialized(tmp_path / "ledger.json")
    close = datetime(2026, 11, 10, 15, 30, tzinfo=exit_only.KST)
    exit_only.apply_quotes(state, {"005930": (quote(110, at=close), "naver")}, at=close + timedelta(minutes=5))
    assert state.portfolio.positions[0].quantity == 9 and not state.sales  # No rule fired.
    stamped = replace(quote(110, at=close), market_status="CLOSE", range_source="minute")
    at, day = close + timedelta(hours=3), close.date()
    before = state.model_dump(mode="json")
    for quotes, kwargs, match in [
            ({"005930": replace(stamped, price=111, day_high=111)}, {}, "differs"),
            ({"005930": replace(stamped, market_status=None)}, {}, "verified"),
            ({}, {}, "verified"),
            ({"005930": stamped}, {"at": close - timedelta(minutes=1)}, "after"),
            ({"005930": stamped}, {"day": day + timedelta(days=1)}, "after"),
            ({"005930": stamped}, {"at": close + timedelta(hours=9)}, "same evening")]:
        with pytest.raises(ValueError, match=match):
            closed_state(state, quotes, **({"day": day, "at": at} | kwargs))
    result = closed_state(state, {"005930": stamped}, day=day, at=at)
    assert state.model_dump(mode="json") == before  # Input is never mutated.
    sale = result.sales[-1]
    assert (sale.reason, sale.shares_sold, sale.shares_after, sale.exit_price) == ("manual_close", 9, 0, 110)
    assert sale.quote_provider_at == close and sale.from_day_range is False
    assert result.cash == pytest.approx(state.cash + 990 * (1 - state.fee_rate - state.tax_rate))
    assert result.portfolio.positions == [] and result.completed_at == at
    assert result.nav_history[-1] == {"day": day.isoformat(), "total": result.cash,
                                      "daily_return": result.cash / state.nav_history[0]["total"] - 1}
    assert result.source_portfolio == PortfolioState.model_validate_json(raw)
    assert "사용자 결정" in result.outbox[-1].title
    path = tmp_path / "closed/exit_only_state.json"
    exit_only.save(result, path)
    assert exit_only.load(path) == result
    asyncio.run(exit_only.monitor(at=NEXT + timedelta(days=1), path=path))  # Completed: no quote call.
    assert exit_only.load(path).sales == result.sales
    with pytest.raises(ValueError, match="no remaining"):
        closed_state(result, {}, day=day, at=at)
    snapshot = mobile_data.snapshot(path.parent, now=at)
    assert snapshot.trades[0]["reason"] == "manual_close"
    assert snapshot.operation["liquidation"]["remaining"] == 0


def test_user_decided_close_refuses_a_ledger_with_unresolved_quotes(tmp_path):
    from scripts.close_exit_only_manual import closed_state
    state, _, _ = initialized(tmp_path / "ledger.json")
    state.missing_quotes = ["005930"]
    close = datetime(2026, 11, 10, 15, 30, tzinfo=exit_only.KST)
    with pytest.raises(ValueError, match="review"):
        closed_state(state, {}, day=close.date(), at=close + timedelta(hours=1))
