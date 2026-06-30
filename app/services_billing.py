"""Phase 2 domain logic: funding, billing, settlement, fulfillment.

Direct Connect is mocked by DCCreditAccount (the farmer's margin-credit balance).
record_delivery() credits it; settlement deducts from it.
"""
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import enums, models, services
from .services import DomainError, notify_sms

D = lambda x: Decimal(str(x))


# --------------------------------------------------------------------------- #
# Direct Connect credit account (mock) + deliveries
# --------------------------------------------------------------------------- #
def get_or_create_account(db: Session, farmer: models.Farmer) -> models.DCCreditAccount:
    acct = db.scalars(
        select(models.DCCreditAccount).where(models.DCCreditAccount.farmer_id == farmer.id)
    ).first()
    if acct is None:
        acct = models.DCCreditAccount(farmer_id=farmer.id, dc_credit_ref=f"DCC-{farmer.dc_farmer_ref}", balance=0)
        db.add(acct); db.flush()
    return acct


def record_delivery(db: Session, *, dc_farmer_ref: str, credit_amount=0,
                    delivery_date: date | None = None, source_ref: str | None = None):
    """A monthly cocoa delivery: credits the farmer's margin account, stamps the
    delivery, and activates the subscription on the first one. Idempotent on source_ref."""
    delivery_date = delivery_date or date.today()
    farmer = db.scalars(select(models.Farmer).where(models.Farmer.dc_farmer_ref == dc_farmer_ref)).first()
    if farmer is None:
        raise DomainError("Unknown farmer.")
    sub = db.scalars(select(models.Subscription).where(
        models.Subscription.farmer_id == farmer.id,
        models.Subscription.state.in_([s.value for s in enums.NON_TERMINAL_STATES]),
    )).first()
    if sub is None:
        raise DomainError("No active/eligible subscription for farmer.")
    if source_ref:
        dup = db.scalars(select(models.CocoaDelivery).where(
            models.CocoaDelivery.source_ref == source_ref)).first()
        if dup:
            return sub  # idempotent

    db.add(models.CocoaDelivery(subscription_id=sub.id, farmer_id=farmer.id,
                                source_ref=source_ref, credit_amount=D(credit_amount),
                                delivery_date=delivery_date))
    acct = get_or_create_account(db, farmer)
    acct.balance = D(acct.balance) + D(credit_amount)
    sub.last_delivery_at = delivery_date

    if sub.state == enums.SubscriptionState.eligible:
        sub.state = enums.SubscriptionState.active
        sub.activation_date = delivery_date
        services._log(db, sub, enums.EventType.activated,
                      from_state=enums.SubscriptionState.eligible,
                      to_state=enums.SubscriptionState.active, actor="direct_connect",
                      reason="first_delivery", source_ref=source_ref)
    db.flush()
    return sub


# --------------------------------------------------------------------------- #
# Funding (financiers / commitments)
# --------------------------------------------------------------------------- #
def create_financier(db, name, ftype=enums.FinancierType.foundation):
    f = models.Financier(name=name, type=ftype)
    db.add(f); db.flush()
    return f


def create_commitment(db, financier_id, amount, period_start, period_end,
                      scope_region=None, scope_package_id=None):
    c = models.SupportCommitment(
        financier_id=financier_id, amount=D(amount), period_start=period_start,
        period_end=period_end, scope_region=scope_region, scope_package_id=scope_package_id)
    db.add(c); db.flush()
    return c


# --------------------------------------------------------------------------- #
# Billing (monthly, in advance) + per-scope subsidy (Approach B)
# --------------------------------------------------------------------------- #
def _gross_monthly(sub: models.Subscription) -> Decimal:
    fee = D(sub.fee_amount)
    return fee if sub.frequency == enums.Frequency.monthly else (fee / 3).quantize(D("0.01"))


def _region_of(db, sub) -> str | None:
    farmer = db.get(models.Farmer, sub.farmer_id)
    return farmer.region


def _applicable_pool(db, region, period_month) -> tuple[Decimal, list]:
    commits = db.scalars(select(models.SupportCommitment).where(
        models.SupportCommitment.status == enums.CommitmentStatus.active)).all()
    applicable = [c for c in commits
                  if (c.scope_region is None or c.scope_region == region)
                  and c.period_start <= period_month <= c.period_end]
    pool = sum((D(c.amount) - D(c.amount_drawn) for c in applicable), D(0))
    return pool, applicable


def _prior_surplus(db, region, period_month) -> Decimal:
    prior = db.scalars(select(models.SubsidyCalculation).where(
        models.SubsidyCalculation.scope_region == region,
        models.SubsidyCalculation.period_month < period_month,
    ).order_by(models.SubsidyCalculation.period_month.desc())).first()
    return D(prior.surplus_rolled) if prior else D(0)


def run_billing(db: Session, period_month: date) -> dict:
    """Charge every active subscription its monthly net fee and settle it."""
    period_month = period_month.replace(day=1)
    if db.scalars(select(models.BillingRun).where(models.BillingRun.period_month == period_month)).first():
        raise DomainError(f"Billing already run for {period_month.isoformat()[:7]}.")

    run = models.BillingRun(period_month=period_month, status=enums.BillingStatus.running)
    db.add(run); db.flush()

    actives = db.scalars(select(models.Subscription).where(
        models.Subscription.state == enums.SubscriptionState.active.value)).all()

    # group active subs by region (scope)
    by_region: dict[str | None, list] = {}
    for s in actives:
        by_region.setdefault(_region_of(db, s), []).append(s)

    summary = {"period": period_month.isoformat(), "regions": [], "charges": 0,
               "gross": 0.0, "subsidy": 0.0, "net": 0.0, "settled": 0.0, "arrears": 0.0, "short_count": 0}

    for region, subs in by_region.items():
        pool, applicable = _applicable_pool(db, region, period_month)
        pool += _prior_surplus(db, region, period_month)
        pop = len(subs)
        per_farmer = (pool / pop).quantize(D("0.01")) if pop else D(0)

        applied_total = D(0)
        for sub in subs:
            gross = _gross_monthly(sub)
            subsidy = min(per_farmer, gross)
            net = gross - subsidy
            applied_total += subsidy
            charge = models.Charge(subscription_id=sub.id, billing_run_id=run.id,
                                   period_month=period_month, gross_fee=gross,
                                   subsidy_amount=subsidy, net_fee=net)
            db.add(charge); db.flush()
            stl = _settle(db, charge, sub)
            summary["charges"] += 1
            summary["gross"] += float(gross); summary["subsidy"] += float(subsidy)
            summary["net"] += float(net); summary["settled"] += float(stl.amount_confirmed)
            if stl.amount_short > 0:
                summary["short_count"] += 1

        surplus = pool - applied_total
        db.add(models.SubsidyCalculation(
            period_month=period_month, scope_region=region, support_pool=pool,
            active_population=pop, subsidy_per_farmer=per_farmer,
            surplus_rolled=surplus if surplus > 0 else D(0)))
        # draw down commitments by what was applied
        remaining = applied_total
        for c in applicable:
            if remaining <= 0:
                break
            avail = D(c.amount) - D(c.amount_drawn)
            take = min(avail, remaining)
            c.amount_drawn = D(c.amount_drawn) + take
            remaining -= take
        summary["regions"].append({
            "region": region or "(all)", "support_pool": float(pool), "population": pop,
            "subsidy_per_farmer": float(per_farmer), "surplus": float(max(surplus, D(0)))})

    summary["arrears"] = float(sum(D(s.arrears_balance) for s in actives))
    run.status = enums.BillingStatus.completed
    run.completed_at = datetime.utcnow()
    db.flush()
    summary["run_id"] = run.id
    return summary


def _settle(db, charge: models.Charge, sub: models.Subscription) -> models.Settlement:
    farmer = db.get(models.Farmer, sub.farmer_id)
    acct = get_or_create_account(db, farmer)
    due = D(charge.net_fee) + D(sub.arrears_balance)
    balance = D(acct.balance)
    confirmed = max(D(0), min(due, balance))
    acct.balance = balance - confirmed
    short = due - confirmed
    sub.arrears_balance = short
    charge.status = enums.ChargeStatus.settled if short == 0 else enums.ChargeStatus.short
    status = (enums.SettlementStatus.confirmed if short == 0
              else (enums.SettlementStatus.failed if confirmed == 0 else enums.SettlementStatus.partial))
    stl = models.Settlement(charge_id=charge.id, subscription_id=sub.id,
                            dc_credit_ref=acct.dc_credit_ref, credit_balance_observed=balance,
                            amount_due=due, amount_confirmed=confirmed, amount_short=short, status=status)
    db.add(stl); db.flush()
    return stl


# --------------------------------------------------------------------------- #
# Fulfillment & vendor cost
# --------------------------------------------------------------------------- #
def schedule_fulfillment(db, subscription_id, product_id, scheduled_date=None, quantity=1):
    f = models.Fulfillment(subscription_id=subscription_id, product_id=product_id,
                           scheduled_date=scheduled_date, quantity=quantity)
    db.add(f); db.flush()
    return f


def mark_delivered(db, fulfillment: models.Fulfillment, delivered_date=None):
    fulfillment.delivered_date = delivered_date or date.today()
    fulfillment.status = enums.FulfillmentStatus.delivered
    db.flush()
    return fulfillment


def record_vendor_cost(db, vendor_id, product_id, basis: enums.CostBasis, amount,
                       currency=enums.USD, period=None, fulfillment_id=None, incurred_at=None):
    if basis == enums.CostBasis.delivery and not fulfillment_id:
        raise DomainError("delivery-basis cost requires a fulfillment_id.")
    if basis == enums.CostBasis.period and not period:
        raise DomainError("period-basis cost requires a period.")
    vc = models.VendorCost(vendor_id=vendor_id, product_id=product_id, basis=basis,
                           fulfillment_id=fulfillment_id, period=period, amount=D(amount),
                           currency=currency, incurred_at=incurred_at or date.today())
    db.add(vc); db.flush()
    return vc


# --------------------------------------------------------------------------- #
# Crop seasons & missed-season cancellation
# --------------------------------------------------------------------------- #
def create_crop_season(db, region, ctype: enums.CropType, start_date, end_date, share=None):
    cs = models.CropSeason(region=region, type=ctype, start_date=start_date,
                           end_date=end_date, expected_volume_share=share)
    db.add(cs); db.flush()
    return cs


def run_season_cancellation(db: Session, as_of: date | None = None) -> list[dict]:
    """Cancel active subscriptions with no delivery across the last two completed
    crop seasons for their region; write off any arrears (EcoImpact cost)."""
    as_of = as_of or date.today()
    cancelled = []
    actives = db.scalars(select(models.Subscription).where(
        models.Subscription.state == enums.SubscriptionState.active.value)).all()
    for sub in actives:
        region = _region_of(db, sub)
        seasons = db.scalars(select(models.CropSeason).where(
            models.CropSeason.region == region,
            models.CropSeason.end_date <= as_of,
        ).order_by(models.CropSeason.end_date.desc())).all()
        if len(seasons) < enums.MISSED_SEASONS_TO_CANCEL:
            continue
        window_start = seasons[enums.MISSED_SEASONS_TO_CANCEL - 1].start_date
        window_end = seasons[0].end_date
        delivered = db.scalars(select(models.CocoaDelivery).where(
            models.CocoaDelivery.subscription_id == sub.id,
            models.CocoaDelivery.delivery_date >= window_start,
            models.CocoaDelivery.delivery_date <= window_end,
        )).first()
        if delivered:
            continue
        write_off = D(sub.arrears_balance)
        sub.arrears_balance = D(0)
        sub.state = enums.SubscriptionState.cancelled
        services._log(db, sub, enums.EventType.cancelled,
                      from_state=enums.SubscriptionState.active,
                      to_state=enums.SubscriptionState.cancelled, actor="system",
                      reason=f"two_missed_seasons; arrears_written_off={write_off}", effective=as_of)
        farmer = db.get(models.Farmer, sub.farmer_id)
        notify_sms(farmer.dc_farmer_ref, "Your EcoImpact subscription has ended after two seasons without delivery.")
        cancelled.append({"subscription_id": sub.id, "farmer": farmer.dc_farmer_ref,
                          "arrears_written_off": float(write_off)})
    db.flush()
    return cancelled
