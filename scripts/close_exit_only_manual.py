"""Off-hours, user-decided liquidation of every remaining exit-only holding at a verified close.

This is not an exit rule. The frozen ExitPlans are not reinterpreted; the operator ends the
simulation by decision, and each sale is labelled `manual_close` so these records never count
as stop-loss or take-profit outcomes. The price is the session's KRX closing-minute bar from
KIS, and it must equal the closing quote the ledger already stored for that session. No order,
account query or model call occurs.
"""
import argparse
import hashlib
import json
import math
import sys
import uuid
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src import exit_only, kis, operating_mode
from src.market_calendar import KST, deployment_blocked, market_session, monitor_due
from src.order_guard import _atomic_bytes
from src.portfolio_store import portfolio_lock
from src.schemas import ExitOnlySale, PortfolioState


def closed_state(state, quotes, *, day, at):
    session = market_session(day)
    if session is None or at < session.close:
        raise ValueError("the closing price is only known after that session's close")
    if at.astimezone(KST).date() != day:
        raise ValueError("run on the same evening so the sale date matches the closing price")
    if at < state.updated_at:
        raise ValueError("simulation clock moved backwards")
    if not state.portfolio.positions:
        raise ValueError("no remaining holdings")
    if state.basis_warnings or state.missing_quotes:
        raise ValueError("a latched basis warning or missing quote needs review before closing")
    updated = state.model_copy(deep=True)
    lines = []
    for position in state.portfolio.positions:
        ticker = position.ticker
        quote, stored = quotes.get(ticker), state.quotes[ticker]
        if (quote is None or quote.provider_at != session.close or quote.market_status != "CLOSE"
                or not exit_only.valid_quote(quote, at=session.close)):
            raise ValueError(f"no verified closing-minute bar: {ticker}")
        if stored.provider_at != session.close or not math.isclose(stored.price, quote.price, abs_tol=.01):
            raise ValueError(f"stored closing quote differs from the provider close: {ticker}")
        quantity = position.quantity
        amount = quote.price * quantity
        fee, tax = amount * state.fee_rate, amount * state.tax_rate
        net = amount - fee - tax - position.entry_price * quantity * (1 + state.fee_rate)
        updated.sales.append(ExitOnlySale(
            id=uuid.uuid5(uuid.NAMESPACE_URL, f"{state.session_id}:{len(updated.sales)}").hex,
            at=at, ticker=ticker, reason="manual_close",
            shares_before=quantity, shares_sold=quantity, shares_after=0,
            entry_price=position.entry_price, exit_price=quote.price, sell_amount=amount,
            fee_amount=fee, tax_amount=tax, net_pnl_amount=net, from_day_range=False,
            quote_source="kis", quote_range_source=quote.range_source, quote_provider_at=quote.provider_at,
        ))
        updated.cash += amount - fee - tax
        lines.append(f"{state.names[ticker]} {quantity}주 × {quote.price:,.0f}원 · {net:+,.0f}원")
    updated.portfolio = PortfolioState(positions=[], cash_weight=1)
    updated.updated_at = updated.completed_at = at
    today = day.isoformat()
    previous = next((r["total"] for r in reversed(state.nav_history) if r["day"] < today), None)
    updated.nav_history = [r for r in state.nav_history if r["day"] != today]
    updated.nav_history.append({"day": today, "total": updated.cash,
                                "daily_return": updated.cash / previous - 1 if previous else None})
    exit_only.notice(updated, at, "기존 보유분 가상 매도 완료 · 사용자 결정 종가 일괄 매도",
                     f"{day:%m/%d} 종가로 남은 {len(lines)}종목 전량을 가상 매도했습니다. 동결 매도 기준에 따른 매도가 아닙니다.\n"
                     + "\n".join(lines) + "\n증권사 주문·체결은 없고 수수료·세금은 추정입니다. 시세 조회를 멈춥니다.", "sell")
    return updated


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--note", required=True, help="the user decision recorded in the audit proof")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    at = datetime.now(KST)
    if not operating_mode.EXIT_ONLY or deployment_blocked(at):
        raise RuntimeError("requires EXIT_ONLY and an off-hours maintenance window")
    path = exit_only.STATE_PATH
    with portfolio_lock(path.with_suffix(".lock"), blocking=False):
        before = path.read_bytes()
        state = exit_only.load(path)
        day = monitor_due(at).date()
        quotes = {p.ticker: kis.fetch_closing_quote(p.ticker, day, policy=kis.FAST_FAIL_POLICY)
                  for p in state.portfolio.positions}
        result = closed_state(state, quotes, day=day, at=at)
        proof = {"at": at.isoformat(), "day": day.isoformat(), "note": args.note,
                 "before_sha256": hashlib.sha256(before).hexdigest(),
                 "quotes": {t: {"price": q.price, "provider_at": q.provider_at.isoformat()} for t, q in quotes.items()},
                 "sales": [s.model_dump(mode="json") for s in result.sales[len(state.sales):]],
                 "cash_before": state.cash, "cash_after": result.cash}
        if args.apply:
            if path.read_bytes() != before:
                raise RuntimeError("ledger changed during review")
            archive = path.parent / "audits" / f"{day:%Y-%m-%d}-manual-close" / at.strftime("%H%M%S%f")
            _atomic_bytes(archive / "before.json", before)
            _atomic_bytes(archive / "proof.json", json.dumps(proof, indent=2, ensure_ascii=False).encode())
            exit_only.save(result, archive / "after.json")
            exit_only.load(archive / "after.json")  # Check invariants before replacing the live ledger.
            exit_only.save(result, path)
            exit_only.flush_outbox(exit_only.load(path), path)  # Push now, not at the next 09:00 cron.
            proof["after_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
            _atomic_bytes(archive / "proof.json", json.dumps(proof, indent=2, ensure_ascii=False).encode())
        print(json.dumps({"applied": args.apply, **proof}, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
