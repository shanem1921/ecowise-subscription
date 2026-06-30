"""Phase 3: double-entry accounting, FX conversion, and the P&L.

Posts Phase 2 events (charges, settlements, vendor costs, support transfers,
commissions, write-offs) to a USD-base journal. Posting is idempotent on
(source_type, source_ref) so re-running a close never double-books.
"""
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import enums, models
from .services import DomainError

D = lambda x: Decimal(str(x))
CENT = Decimal("0.01")


# --------------------------------------------------------------------------- #
# Chart of accounts + FX
# --------------------------------------------------------------------------- #
def ensure_accounts(db: Session):
    have = {a.code for a in db.scalars(select(models.Account)).all()}
    for code, (name, atype) in enums.CHART_OF_ACCOUNTS.items():
        if code not in have:
            db.add(models.Account(code=code, name=name, type=atype))
    db.flush()


def record_fx_rate(db, from_ccy, rate, rate_date=None):
    fx = models.FxRate(from_ccy=from_ccy, to_ccy=enums.USD, rate=D(rate),
                       rate_date=rate_date or date.today())
    db.add(fx); db.flush()
    return fx


def _to_usd(db, currency, amount, on_date):
    """Return (base_amount_usd, fx_rate_id)."""
    amount = D(amount)
    if currency == enums.USD:
        return amount.quantize(CENT), None
    fx = db.scalars(select(models.FxRate).where(
        models.FxRate.from_ccy == currency, models.FxRate.rate_date <= on_date,
    ).order_by(models.FxRate.rate_date.desc())).first()
    if not fx:
        raise DomainError(f"No FX rate for {currency} on or before {on_date}.")
    return (amount * D(fx.rate)).quantize(CENT), fx.id


# --------------------------------------------------------------------------- #
# Generic posting
# --------------------------------------------------------------------------- #
def _post(db, source_type, source_ref, period_month, entry_date, description, lines):
    """lines: list of dicts {code, dir, txn_ccy, txn_amt, base_amt, fx_id?, dims...}.
    Idempotent on (source_type, source_ref)."""
    if source_ref:
        existing = db.scalars(select(models.JournalEntry).where(
            models.JournalEntry.source_type == source_type,
            models.JournalEntry.source_ref == source_ref)).first()
        if existing:
            return existing
    ensure_accounts(db)
    debit = sum((D(l["base_amt"]) for l in lines if l["dir"] == enums.Direction.debit), D(0))
    credit = sum((D(l["base_amt"]) for l in lines if l["dir"] == enums.Direction.credit), D(0))
    if debit != credit:
        raise DomainError(f"Unbalanced entry: debit {debit} != credit {credit}.")
    entry = models.JournalEntry(entry_date=entry_date, period_month=period_month.replace(day=1),
                                source_type=source_type, source_ref=source_ref, description=description)
    db.add(entry); db.flush()
    for l in lines:
        db.add(models.JournalLine(
            journal_entry_id=entry.id, account_code=l["code"], direction=l["dir"],
            txn_currency=l.get("txn_ccy", enums.USD), txn_amount=D(l.get("txn_amt", l["base_amt"])),
            base_amount=D(l["base_amt"]), fx_rate_id=l.get("fx_id"),
            dim_package_id=l.get("package"), dim_region=l.get("region"),
            dim_financier_id=l.get("financier"), dim_vendor_id=l.get("vendor")))
    db.flush()
    return entry


def _line(code, direction, base_amt, **dims):
    return {"code": code, "dir": direction, "base_amt": D(base_amt), **dims}


# --------------------------------------------------------------------------- #
# Support funding (upfront) and commissions
# --------------------------------------------------------------------------- #
def record_support_funding(db, financier_id, amount, received_at=None,
                           commitment_id=None, scope_region=None, scope_package_id=None):
    received_at = received_at or date.today()
    funding = models.SupportFunding(
        financier_id=financier_id, support_commitment_id=commitment_id, amount_received=D(amount),
        received_at=received_at, deferred_balance=D(amount), scope_region=scope_region,
        scope_package_id=scope_package_id)
    db.add(funding); db.flush()
    _post(db, enums.JournalSourceType.support_transfer, funding.id, received_at, received_at,
          "Financier upfront transfer",
          [_line("1100", enums.Direction.debit, amount, financier=financier_id),
           _line("2100", enums.Direction.credit, amount, financier=financier_id, region=scope_region)])
    return funding


def record_commission(db, vendor_id, basis, amount, currency=enums.USD,
                      reference_type=None, reference_id=None, earned_at=None):
    earned_at = earned_at or date.today()
    base, fx = _to_usd(db, currency, amount, earned_at)
    com = models.ProviderCommission(
        vendor_id=vendor_id, basis=basis, amount=D(amount), currency=currency,
        reference_type=reference_type, reference_id=reference_id, earned_at=earned_at)
    db.add(com); db.flush()
    _post(db, enums.JournalSourceType.commission, com.id, earned_at, earned_at,
          "Provider commission earned",
          [{"code": "1300", "dir": enums.Direction.debit, "txn_ccy": currency,
            "txn_amt": amount, "base_amt": base, "fx_id": fx, "vendor": vendor_id},
           _line("4200", enums.Direction.credit, base, vendor=vendor_id)])
    return com


# --------------------------------------------------------------------------- #
# Posting Phase 2 events
# --------------------------------------------------------------------------- #
def post_billing_run(db, run_id: str) -> dict:
    """Post every charge (revenue, gross) and its settlement (clearing -> cash)."""
    run = db.get(models.BillingRun, run_id)
    if not run:
        raise DomainError("Unknown billing run.")
    posted = 0
    charges = db.scalars(select(models.Charge).where(models.Charge.billing_run_id == run_id)).all()
    for ch in charges:
        sub = db.get(models.Subscription, ch.subscription_id)
        farmer = db.get(models.Farmer, sub.farmer_id)
        net, sub_amt = D(ch.net_fee), D(ch.subsidy_amount)
        lines = [_line("1200", enums.Direction.debit, net, package=sub.package_id, region=farmer.region),
                 _line("4000", enums.Direction.credit, net, package=sub.package_id, region=farmer.region)]
        if sub_amt > 0:
            lines += [_line("2100", enums.Direction.debit, sub_amt, package=sub.package_id, region=farmer.region),
                      _line("4100", enums.Direction.credit, sub_amt, package=sub.package_id, region=farmer.region)]
            _drawdown_support(db, farmer.region, sub_amt)
        _post(db, enums.JournalSourceType.charge, ch.id, ch.period_month, ch.period_month,
              "Monthly charge posted", lines)
        # settlement: confirmed cash clears the receivable in clearing
        stl = db.scalars(select(models.Settlement).where(models.Settlement.charge_id == ch.id)).first()
        if stl and D(stl.amount_confirmed) > 0:
            _post(db, enums.JournalSourceType.settlement, stl.id, ch.period_month, ch.period_month,
                  "Settlement confirmed",
                  [_line("1100", enums.Direction.debit, stl.amount_confirmed, region=farmer.region),
                   _line("1200", enums.Direction.credit, stl.amount_confirmed, region=farmer.region)])
        posted += 1
    return {"run_id": run_id, "charges_posted": posted}


def _drawdown_support(db, region, amount):
    """Reduce deferred funding balances (matching scope) by recognized support."""
    remaining = D(amount)
    fundings = db.scalars(select(models.SupportFunding).where(
        models.SupportFunding.status == enums.FundingStatus.active).order_by(
        models.SupportFunding.received_at)).all()
    for f in fundings:
        if remaining <= 0:
            break
        if f.scope_region not in (None, region):
            continue
        take = min(D(f.deferred_balance), remaining)
        f.deferred_balance = D(f.deferred_balance) - take
        if f.deferred_balance <= 0:
            f.status = enums.FundingStatus.exhausted
        remaining -= take


def post_vendor_cost(db, vendor_cost_id: str):
    vc = db.get(models.VendorCost, vendor_cost_id)
    if not vc:
        raise DomainError("Unknown vendor cost.")
    base, fx = _to_usd(db, vc.currency, vc.amount, vc.incurred_at)
    return _post(db, enums.JournalSourceType.vendor_cost, vc.id, vc.incurred_at, vc.incurred_at,
                 "Vendor cost incurred",
                 [{"code": "5000", "dir": enums.Direction.debit, "txn_ccy": vc.currency,
                   "txn_amt": vc.amount, "base_amt": base, "fx_id": fx, "vendor": vc.vendor_id},
                  {"code": "2000", "dir": enums.Direction.credit, "txn_ccy": vc.currency,
                   "txn_amt": vc.amount, "base_amt": base, "fx_id": fx, "vendor": vc.vendor_id}])


def post_write_off(db, subscription_id: str, amount, on_date=None):
    on_date = on_date or date.today()
    if D(amount) <= 0:
        return None
    sub = db.get(models.Subscription, subscription_id)
    farmer = db.get(models.Farmer, sub.farmer_id)
    return _post(db, enums.JournalSourceType.write_off, f"writeoff:{subscription_id}:{on_date}",
                 on_date, on_date, "Arrears written off on cancellation",
                 [_line("6000", enums.Direction.debit, amount, package=sub.package_id, region=farmer.region),
                  _line("1200", enums.Direction.credit, amount, region=farmer.region)])


# --------------------------------------------------------------------------- #
# Revenue presentation + P&L
# --------------------------------------------------------------------------- #
def set_presentation(db, mode: enums.PresentationMode, effective_from=None, notes=None):
    p = models.RevenuePresentationPolicy(mode=mode, effective_from=effective_from or date.today(), notes=notes)
    db.add(p); db.flush()
    return p


def _current_mode(db) -> enums.PresentationMode:
    p = db.scalars(select(models.RevenuePresentationPolicy).order_by(
        models.RevenuePresentationPolicy.effective_from.desc())).first()
    return p.mode if p else enums.PresentationMode.gross


def _bal(db, code, period_month=None):
    """Signed balance = credits - debits (base USD) for an account."""
    q = select(models.JournalLine).where(models.JournalLine.account_code == code)
    lines = db.scalars(q).all()
    if period_month:
        pm = period_month.replace(day=1)
        ids = {e.id for e in db.scalars(select(models.JournalEntry).where(
            models.JournalEntry.period_month == pm)).all()}
        lines = [l for l in lines if l.journal_entry_id in ids]
    credit = sum((D(l.base_amount) for l in lines if l.direction == enums.Direction.credit), D(0))
    debit = sum((D(l.base_amount) for l in lines if l.direction == enums.Direction.debit), D(0))
    return credit - debit


def pnl(db, period_month=None, presentation=None) -> dict:
    mode = presentation or _current_mode(db)
    service = _bal(db, "4000", period_month)
    support = _bal(db, "4100", period_month)
    commission = _bal(db, "4200", period_month)
    cogs = -_bal(db, "5000", period_month)        # natural debit -> positive cost
    writeoff = -_bal(db, "6000", period_month)
    fx = _bal(db, "7000", period_month)           # positive = gain

    if mode == enums.PresentationMode.gross:
        revenue = service + support + commission
        cost = cogs
        statement = {
            "service_revenue": float(service), "support_revenue": float(support),
            "commission_revenue": float(commission), "total_revenue": float(revenue),
            "cost_of_services": float(cogs)}
    else:  # net: support offsets cost
        revenue = service + commission
        cost = cogs - support
        statement = {
            "service_revenue": float(service), "commission_revenue": float(commission),
            "total_revenue": float(revenue), "cost_of_services_net_of_support": float(cost),
            "support_offset": float(support)}
    operating = revenue - cost - writeoff + fx
    statement.update({"arrears_writeoff": float(writeoff), "fx_gain_loss": float(fx),
                      "operating_result": float(operating)})

    # per-package revenue (service + support tagged to package)
    pkg_rev: dict = {}
    for code in ("4000", "4100"):
        for l in db.scalars(select(models.JournalLine).where(
                models.JournalLine.account_code == code,
                models.JournalLine.direction == enums.Direction.credit)).all():
            if l.dim_package_id:
                pkg_rev[l.dim_package_id] = pkg_rev.get(l.dim_package_id, D(0)) + D(l.base_amount)
    # per-vendor cogs
    vend_cost: dict = {}
    for l in db.scalars(select(models.JournalLine).where(
            models.JournalLine.account_code == "5000",
            models.JournalLine.direction == enums.Direction.debit)).all():
        if l.dim_vendor_id:
            vend_cost[l.dim_vendor_id] = vend_cost.get(l.dim_vendor_id, D(0)) + D(l.base_amount)
    # per-financier support utilisation
    fin_support = []
    for f in db.scalars(select(models.SupportFunding)).all():
        fin_support.append({"financier_id": f.financier_id, "received": float(f.amount_received),
                            "delivered": float(D(f.amount_received) - D(f.deferred_balance)),
                            "remaining": float(f.deferred_balance), "scope_region": f.scope_region})

    return {
        "presentation": mode.value,
        "period": period_month.isoformat()[:7] if period_month else "all",
        "statement": statement,
        "by_package_revenue": {k: float(v) for k, v in pkg_rev.items()},
        "by_vendor_cogs": {k: float(v) for k, v in vend_cost.items()},
        "by_financier_support": fin_support,
    }
