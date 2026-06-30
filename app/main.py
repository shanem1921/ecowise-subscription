"""FastAPI app — Phase 1 API surface (catalog, enrollment, lifecycle, migration)."""
import os
from datetime import date

from contextlib import asynccontextmanager

from fastapi import FastAPI, Depends, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from .database import get_db, init_db
from . import models, services, schemas, enums

STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="EcoImpact — Phase 1", version="1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
)


@app.get("/", include_in_schema=False)
def dashboard():
    return FileResponse(os.path.join(STATIC_DIR, "dashboard.html"))


def _commit(db):
    db.commit()


def domain(fn):
    try:
        return fn()
    except services.DomainError as e:
        raise HTTPException(status_code=400, detail=str(e))


# --------------------------- serialization helpers ------------------------- #
def sub_out(db, sub: models.Subscription) -> dict:
    events = db.scalars(
        select(models.SubscriptionEvent)
        .where(models.SubscriptionEvent.subscription_id == sub.id)
        .order_by(models.SubscriptionEvent.created_at)
    ).all()
    return {
        "id": sub.id,
        "farmer_id": sub.farmer_id,
        "package_id": sub.package_id,
        "package_version_id": sub.package_version_id,
        "currency": sub.currency,
        "fee_amount": float(sub.fee_amount),
        "frequency": sub.frequency.value,
        "state": sub.state.value,
        "eligible_since": sub.eligible_since.isoformat(),
        "activation_date": sub.activation_date.isoformat() if sub.activation_date else None,
        "at_risk": services.is_at_risk(sub),
        "events": [
            {
                "event_type": e.event_type.value,
                "from_state": e.from_state.value if e.from_state else None,
                "to_state": e.to_state.value if e.to_state else None,
                "from_package_version_id": e.from_package_version_id,
                "to_package_version_id": e.to_package_version_id,
                "effective_date": e.effective_date.isoformat(),
                "actor": e.actor,
                "reason": e.reason,
                "source_ref": e.source_ref,
            }
            for e in events
        ],
    }


# ------------------------------- catalog ----------------------------------- #
@app.post("/vendors", status_code=201)
def create_vendor(body: schemas.VendorIn, db: Session = Depends(get_db)):
    v = models.Vendor(**body.model_dump())
    db.add(v); _commit(db)
    return {"id": v.id}


@app.post("/products", status_code=201)
def create_product(body: schemas.ProductIn, db: Session = Depends(get_db)):
    p = models.Product(**body.model_dump())
    db.add(p); _commit(db)
    return {"id": p.id}


@app.get("/products")
def list_products(db: Session = Depends(get_db)):
    return [{"id": p.id, "name": p.name, "type": p.type.value,
             "impact_category": p.impact_category.value, "match_eligible": p.match_eligible}
            for p in db.scalars(select(models.Product)).all()]


@app.post("/packages", status_code=201)
def create_package(body: schemas.PackageIn, db: Session = Depends(get_db)):
    pkg = models.Package(**body.model_dump())
    db.add(pkg); _commit(db)
    return {"id": pkg.id, "code": pkg.code}


@app.post("/packages/{package_id}/versions", status_code=201)
def create_version(package_id: str, body: schemas.VersionIn, db: Session = Depends(get_db)):
    pkg = db.get(models.Package, package_id)
    if not pkg:
        raise HTTPException(404, "package not found")
    v = domain(lambda: services.create_package_version(
        db, pkg, body.fee_amount, body.frequency, body.label, body.currency))
    _commit(db)
    return {"id": v.id, "version_no": v.version_no, "status": v.status.value}


@app.post("/versions/{version_id}/items", status_code=201)
def add_item(version_id: str, body: schemas.ItemIn, db: Session = Depends(get_db)):
    v = db.get(models.PackageVersion, version_id)
    if not v:
        raise HTTPException(404, "version not found")
    item = domain(lambda: services.add_package_item(db, v, body.product_id, body.quantity))
    _commit(db)
    return {"id": item.id}


@app.post("/versions/{version_id}/publish")
def publish(version_id: str, db: Session = Depends(get_db)):
    v = db.get(models.PackageVersion, version_id)
    if not v:
        raise HTTPException(404, "version not found")
    domain(lambda: services.publish_version(db, v)); _commit(db)
    return {"id": v.id, "status": v.status.value, "published_at": v.published_at.isoformat()}


@app.get("/packages")
def list_packages(db: Session = Depends(get_db)):
    out = []
    for pkg in db.scalars(select(models.Package)).all():
        out.append({
            "id": pkg.id, "code": pkg.code, "name": pkg.name,
            "current_version_id": pkg.current_version_id,
            "versions": [
                {"id": v.id, "version_no": v.version_no, "status": v.status.value,
                 "fee_amount": float(v.fee_amount), "frequency": v.frequency.value}
                for v in sorted(pkg.versions, key=lambda v: v.version_no)
            ],
        })
    return out


@app.get("/packages/{package_id}")
def get_package(package_id: str, db: Session = Depends(get_db)):
    pkg = db.get(models.Package, package_id)
    if not pkg:
        raise HTTPException(404, "package not found")
    return {
        "id": pkg.id, "code": pkg.code, "name": pkg.name,
        "current_version_id": pkg.current_version_id,
        "versions": [{"id": v.id, "version_no": v.version_no, "status": v.status.value,
                      "fee_amount": float(v.fee_amount), "frequency": v.frequency.value,
                      "supersedes_version_id": v.supersedes_version_id} for v in pkg.versions],
    }


@app.post("/assignment-rules", status_code=201)
def create_rule(body: schemas.AssignmentRuleIn, db: Session = Depends(get_db)):
    r = models.PackageAssignmentRule(**body.model_dump())
    db.add(r); _commit(db)
    return {"id": r.id}


@app.get("/assignment-rules")
def list_rules(db: Session = Depends(get_db)):
    return [{"id": r.id, "region": r.region, "segment": r.segment,
             "package_id": r.package_id, "priority": r.priority, "status": r.status.value}
            for r in db.scalars(select(models.PackageAssignmentRule)).all()]


# --------------------- Direct Connect inbound webhooks ---------------------- #
@app.post("/integrations/dc/farmer", status_code=201)
def dc_signup(body: schemas.SignupIn, db: Session = Depends(get_db)):
    sub = domain(lambda: services.upsert_farmer_and_enroll(db, **body.model_dump()))
    _commit(db)
    return sub_out(db, sub)


@app.post("/integrations/dc/delivery")
def dc_delivery(body: schemas.DeliveryIn, db: Session = Depends(get_db)):
    sub = domain(lambda: services.activate_on_first_delivery(
        db, dc_farmer_ref=body.dc_farmer_ref, delivery_date=body.delivery_date,
        source_ref=body.source_ref))
    _commit(db)
    return sub_out(db, sub)


# ------------------------------ subscriptions ------------------------------ #
@app.get("/subscriptions")
def list_subscriptions(state: str | None = None, db: Session = Depends(get_db)):
    q = select(models.Subscription)
    if state:
        q = q.where(models.Subscription.state == state)
    return [sub_out(db, s) for s in db.scalars(q).all()]


@app.get("/subscriptions/{sub_id}")
def get_subscription(sub_id: str, db: Session = Depends(get_db)):
    s = db.get(models.Subscription, sub_id)
    if not s:
        raise HTTPException(404, "subscription not found")
    return sub_out(db, s)


def _action(sub_id, body, db, fn):
    s = db.get(models.Subscription, sub_id)
    if not s:
        raise HTTPException(404, "subscription not found")
    domain(lambda: fn(db, s, actor=body.actor, reason=body.reason)); _commit(db)
    return sub_out(db, s)


@app.post("/subscriptions/{sub_id}/suspend")
def suspend_sub(sub_id: str, body: schemas.ActionIn, db: Session = Depends(get_db)):
    return _action(sub_id, body, db, services.suspend)


@app.post("/subscriptions/{sub_id}/resume")
def resume_sub(sub_id: str, body: schemas.ActionIn, db: Session = Depends(get_db)):
    return _action(sub_id, body, db, services.resume)


@app.post("/subscriptions/{sub_id}/cancel")
def cancel_sub(sub_id: str, body: schemas.ActionIn, db: Session = Depends(get_db)):
    return _action(sub_id, body, db, services.cancel)


# --------------------------------- jobs ------------------------------------ #
@app.post("/jobs/lapse-check")
def lapse_check(as_of: date | None = None, db: Session = Depends(get_db)):
    lapsed = services.run_lapse_check(db, as_of=as_of); _commit(db)
    return {"lapsed": [s.id for s in lapsed], "count": len(lapsed)}


# ------------------------------- migration --------------------------------- #
@app.post("/migration-runs", status_code=201)
def create_run(body: schemas.MigrationRunIn, db: Session = Depends(get_db)):
    run = domain(lambda: services.create_migration_run(db, body.from_version_id, body.to_version_id))
    _commit(db)
    return {"id": run.id, "status": run.status.value}


@app.post("/migration-runs/{run_id}/approve")
def approve_run(run_id: str, body: schemas.ApproveIn, db: Session = Depends(get_db)):
    run = db.get(models.MigrationRun, run_id)
    if not run:
        raise HTTPException(404, "run not found")
    domain(lambda: services.approve_migration_run(db, run, body.approver, body.approver_role))
    _commit(db)
    return {"id": run.id, "status": run.status.value, "approved_by": run.approved_by}


@app.post("/migration-runs/{run_id}/execute")
def execute_run(run_id: str, db: Session = Depends(get_db)):
    run = db.get(models.MigrationRun, run_id)
    if not run:
        raise HTTPException(404, "run not found")
    domain(lambda: services.execute_migration_run(db, run)); _commit(db)
    return {"id": run.id, "status": run.status.value, "affected_count": run.affected_count}


# =========================================================================== #
# Phase 2 routes: funding, billing, settlement, fulfillment
# =========================================================================== #
from . import services_billing as sb  # noqa: E402


@app.post("/financiers", status_code=201)
def create_financier(body: schemas.FinancierIn, db: Session = Depends(get_db)):
    f = domain(lambda: sb.create_financier(db, body.name, body.type)); _commit(db)
    return {"id": f.id, "name": f.name}


@app.post("/support-commitments", status_code=201)
def create_commitment(body: schemas.CommitmentIn, db: Session = Depends(get_db)):
    c = domain(lambda: sb.create_commitment(db, body.financier_id, body.amount, body.period_start,
                                            body.period_end, body.scope_region, body.scope_package_id))
    _commit(db)
    return {"id": c.id, "amount": float(c.amount), "scope_region": c.scope_region}


@app.post("/integrations/dc/delivery-credit")
def delivery_credit(body: schemas.DeliveryCreditIn, db: Session = Depends(get_db)):
    """Monthly cocoa delivery: credits the farmer's margin account (and activates on first)."""
    sub = domain(lambda: sb.record_delivery(
        db, dc_farmer_ref=body.dc_farmer_ref, credit_amount=body.credit_amount,
        delivery_date=body.delivery_date, source_ref=body.source_ref))
    _commit(db)
    return sub_out(db, sub)


@app.get("/credit-accounts")
def list_credit_accounts(db: Session = Depends(get_db)):
    rows = []
    for a in db.scalars(select(models.DCCreditAccount)).all():
        f = db.get(models.Farmer, a.farmer_id)
        rows.append({"farmer": f.dc_farmer_ref, "dc_credit_ref": a.dc_credit_ref, "balance": float(a.balance)})
    return rows


@app.post("/billing/run")
def billing_run(body: schemas.BillingRunIn, db: Session = Depends(get_db)):
    summary = domain(lambda: sb.run_billing(db, body.period_month)); _commit(db)
    return summary


@app.get("/billing/latest")
def billing_latest(db: Session = Depends(get_db)):
    run = db.scalars(select(models.BillingRun).order_by(models.BillingRun.period_month.desc())).first()
    if not run:
        return {"run": None}
    charges = db.scalars(select(models.Charge).where(models.Charge.billing_run_id == run.id)).all()
    calcs = db.scalars(select(models.SubsidyCalculation).where(
        models.SubsidyCalculation.period_month == run.period_month)).all()
    rows = []
    for ch in charges:
        sub = db.get(models.Subscription, ch.subscription_id)
        farmer = db.get(models.Farmer, sub.farmer_id)
        stl = db.scalars(select(models.Settlement).where(models.Settlement.charge_id == ch.id)).first()
        rows.append({
            "farmer": farmer.dc_farmer_ref, "gross": float(ch.gross_fee),
            "subsidy": float(ch.subsidy_amount), "net": float(ch.net_fee),
            "status": ch.status.value, "confirmed": float(stl.amount_confirmed) if stl else 0,
            "short": float(stl.amount_short) if stl else 0, "arrears": float(sub.arrears_balance)})
    totals = {
        "gross": sum(r["gross"] for r in rows), "subsidy": sum(r["subsidy"] for r in rows),
        "net": sum(r["net"] for r in rows), "confirmed": sum(r["confirmed"] for r in rows),
        "arrears": sum(r["arrears"] for r in rows), "short_count": sum(1 for r in rows if r["short"] > 0)}
    return {
        "run": {"id": run.id, "period": run.period_month.isoformat(), "status": run.status.value},
        "totals": totals,
        "regions": [{"region": c.scope_region or "(all)", "support_pool": float(c.support_pool),
                     "population": c.active_population, "subsidy_per_farmer": float(c.subsidy_per_farmer),
                     "surplus": float(c.surplus_rolled)} for c in calcs],
        "charges": rows}


@app.post("/jobs/season-cancellation")
def season_cancellation(as_of: date | None = None, db: Session = Depends(get_db)):
    cancelled = domain(lambda: sb.run_season_cancellation(db, as_of=as_of)); _commit(db)
    return {"cancelled": cancelled, "count": len(cancelled)}


@app.post("/crop-seasons", status_code=201)
def create_crop_season(body: schemas.CropSeasonIn, db: Session = Depends(get_db)):
    cs = domain(lambda: sb.create_crop_season(db, body.region, body.type, body.start_date,
                                              body.end_date, body.expected_volume_share))
    _commit(db)
    return {"id": cs.id}


@app.post("/fulfillments", status_code=201)
def create_fulfillment(body: schemas.FulfillmentIn, db: Session = Depends(get_db)):
    f = sb.schedule_fulfillment(db, body.subscription_id, body.product_id,
                                body.scheduled_date, body.quantity); _commit(db)
    return {"id": f.id, "status": f.status.value}


@app.post("/fulfillments/{fid}/deliver")
def deliver_fulfillment(fid: str, db: Session = Depends(get_db)):
    f = db.get(models.Fulfillment, fid)
    if not f:
        raise HTTPException(404, "fulfillment not found")
    sb.mark_delivered(db, f); _commit(db)
    return {"id": f.id, "status": f.status.value, "delivered_date": f.delivered_date.isoformat()}


@app.post("/vendor-costs", status_code=201)
def create_vendor_cost(body: schemas.VendorCostIn, db: Session = Depends(get_db)):
    vc = domain(lambda: sb.record_vendor_cost(
        db, body.vendor_id, body.product_id, body.basis, body.amount, body.currency,
        body.period, body.fulfillment_id, body.incurred_at)); _commit(db)
    return {"id": vc.id, "amount": float(vc.amount), "basis": vc.basis.value}


# =========================================================================== #
# Phase 3 routes: accounting, FX & P&L
# =========================================================================== #
from . import services_accounting as acc  # noqa: E402


@app.post("/fx-rates", status_code=201)
def create_fx_rate(body: schemas.FxRateIn, db: Session = Depends(get_db)):
    fx = acc.record_fx_rate(db, body.from_ccy, body.rate, body.rate_date); _commit(db)
    return {"id": fx.id, "from_ccy": fx.from_ccy, "rate": float(fx.rate)}


@app.post("/support-funding", status_code=201)
def create_support_funding(body: schemas.SupportFundingIn, db: Session = Depends(get_db)):
    f = domain(lambda: acc.record_support_funding(
        db, body.financier_id, body.amount, body.received_at, body.commitment_id,
        body.scope_region, body.scope_package_id)); _commit(db)
    return {"id": f.id, "deferred_balance": float(f.deferred_balance)}


@app.post("/provider-commissions", status_code=201)
def create_commission(body: schemas.CommissionIn, db: Session = Depends(get_db)):
    c = domain(lambda: acc.record_commission(
        db, body.vendor_id, body.basis, body.amount, body.currency,
        body.reference_type, body.reference_id, body.earned_at)); _commit(db)
    return {"id": c.id, "amount": float(c.amount)}


@app.post("/accounting/post-billing-run/{run_id}")
def post_billing_run(run_id: str, db: Session = Depends(get_db)):
    r = domain(lambda: acc.post_billing_run(db, run_id)); _commit(db)
    return r


@app.post("/accounting/post-vendor-cost/{vc_id}")
def post_vendor_cost(vc_id: str, db: Session = Depends(get_db)):
    e = domain(lambda: acc.post_vendor_cost(db, vc_id)); _commit(db)
    return {"journal_entry_id": e.id}


@app.post("/accounting/write-off")
def write_off(body: schemas.WriteOffIn, db: Session = Depends(get_db)):
    e = domain(lambda: acc.post_write_off(db, body.subscription_id, body.amount, body.on_date))
    _commit(db)
    return {"journal_entry_id": e.id if e else None}


@app.post("/revenue-presentation", status_code=201)
def set_presentation(body: schemas.PresentationIn, db: Session = Depends(get_db)):
    p = acc.set_presentation(db, body.mode, body.effective_from, body.notes); _commit(db)
    return {"id": p.id, "mode": p.mode.value}


@app.get("/reports/pnl")
def pnl_report(period: str | None = None, presentation: str | None = None,
               db: Session = Depends(get_db)):
    pm = date.fromisoformat(period + "-01") if period else None
    mode = enums.PresentationMode(presentation) if presentation else None
    return acc.pnl(db, period_month=pm, presentation=mode)


@app.get("/accounting/journal")
def journal(db: Session = Depends(get_db)):
    out = []
    for e in db.scalars(select(models.JournalEntry).order_by(models.JournalEntry.entry_date)).all():
        lines = db.scalars(select(models.JournalLine).where(
            models.JournalLine.journal_entry_id == e.id)).all()
        out.append({"date": e.entry_date.isoformat(), "type": e.source_type.value,
                    "description": e.description,
                    "lines": [{"account": l.account_code, "dir": l.direction.value,
                               "base": float(l.base_amount), "ccy": l.txn_currency,
                               "txn": float(l.txn_amount)} for l in lines]})
    return out
