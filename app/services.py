"""Domain logic for Phase 1.

All state changes write an append-only SubscriptionEvent. SMS notifications are
stubbed into NOTIFICATIONS (Direct Connect would deliver these in production).
"""
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import enums, models

# SMS stub — in production these go out via Direct Connect's messaging channel.
NOTIFICATIONS: list[dict] = []


class DomainError(Exception):
    """Raised for invalid domain operations (maps to HTTP 400/409)."""


def notify_sms(farmer_ref: str, message: str):
    NOTIFICATIONS.append({"to": farmer_ref, "message": message, "at": datetime.utcnow().isoformat()})


# --------------------------------------------------------------------------- #
# Catalog
# --------------------------------------------------------------------------- #
def create_package_version(
    db: Session, package: models.Package, fee_amount, frequency: enums.Frequency,
    label: str | None = None, currency: str = enums.USD,
) -> models.PackageVersion:
    if currency != enums.USD:
        raise DomainError("Subscriptions are USD-only; package version currency must be USD.")
    if Decimal(str(fee_amount)) < 0:
        raise DomainError("fee_amount must be >= 0.")
    existing = db.scalars(
        select(models.PackageVersion).where(models.PackageVersion.package_id == package.id)
    ).all()
    next_no = (max((v.version_no for v in existing), default=0)) + 1
    supersedes = None
    if existing:
        # supersede the highest published version, if any
        published = [v for v in existing if v.status == enums.VersionStatus.published]
        if published:
            supersedes = max(published, key=lambda v: v.version_no).id
    version = models.PackageVersion(
        package_id=package.id, version_no=next_no, label=label,
        fee_amount=fee_amount, currency=currency, frequency=frequency,
        supersedes_version_id=supersedes, status=enums.VersionStatus.draft,
    )
    db.add(version)
    db.flush()
    return version


def add_package_item(db: Session, version: models.PackageVersion, product_id: str, quantity: int = 1):
    if version.status == enums.VersionStatus.published:
        raise DomainError("Cannot modify a published package version; publish a new version instead.")
    item = models.PackageItem(package_version_id=version.id, product_id=product_id, quantity=quantity)
    db.add(item)
    db.flush()
    return item


def publish_version(db: Session, version: models.PackageVersion) -> models.PackageVersion:
    if version.status != enums.VersionStatus.draft:
        raise DomainError("Only draft versions can be published.")
    version.status = enums.VersionStatus.published
    version.published_at = datetime.utcnow()
    # Newest published version becomes the package's current (offered to new enrollees).
    pkg = db.get(models.Package, version.package_id)
    pkg.current_version_id = version.id
    db.flush()
    return version


# --------------------------------------------------------------------------- #
# Enrollment & package resolution
# --------------------------------------------------------------------------- #
def resolve_package(db: Session, region: str | None, segment: str | None) -> models.Package:
    rules = db.scalars(
        select(models.PackageAssignmentRule).where(
            models.PackageAssignmentRule.status == enums.GeneralStatus.active
        )
    ).all()
    matches = [
        r for r in rules
        if (r.region is None or r.region == region) and (r.segment is None or r.segment == segment)
    ]
    if not matches:
        raise DomainError(f"No active assignment rule matches region={region!r}, segment={segment!r}.")
    best = max(matches, key=lambda r: r.priority)
    return db.get(models.Package, best.package_id)


def _active_subscription_for(db: Session, farmer_id: str) -> models.Subscription | None:
    return db.scalars(
        select(models.Subscription).where(
            models.Subscription.farmer_id == farmer_id,
            models.Subscription.state.in_([s.value for s in enums.NON_TERMINAL_STATES]),
        )
    ).first()


def upsert_farmer_and_enroll(db: Session, *, dc_farmer_ref: str, region: str | None,
                             segment: str | None, name: str | None = None,
                             country: str | None = None, local_currency: str | None = None,
                             dc_signup_date: date | None = None) -> models.Subscription:
    """Handle a Direct Connect signup: sync farmer, resolve package, create an
    eligible subscription. Idempotent on dc_farmer_ref."""
    farmer = db.scalars(
        select(models.Farmer).where(models.Farmer.dc_farmer_ref == dc_farmer_ref)
    ).first()
    if farmer is None:
        farmer = models.Farmer(
            dc_farmer_ref=dc_farmer_ref, region=region, segment=segment, name=name,
            country=country, local_currency=local_currency,
            dc_signup_date=dc_signup_date or date.today(),
        )
        db.add(farmer)
        db.flush()

    existing = _active_subscription_for(db, farmer.id)
    if existing:
        return existing  # idempotent: already enrolled

    package = resolve_package(db, farmer.region, farmer.segment)
    if not package.current_version_id:
        raise DomainError(f"Package {package.code} has no published current version.")
    version = db.get(models.PackageVersion, package.current_version_id)

    sub = models.Subscription(
        farmer_id=farmer.id, package_id=package.id, package_version_id=version.id,
        currency=enums.USD, fee_amount=version.fee_amount, frequency=version.frequency,
        state=enums.SubscriptionState.eligible,
        eligible_since=farmer.dc_signup_date or date.today(),
    )
    db.add(sub)
    db.flush()
    _log(db, sub, enums.EventType.created_eligible, to_state=enums.SubscriptionState.eligible,
         actor="direct_connect", reason="signup")
    db.flush()
    return sub


def activate_on_first_delivery(db: Session, *, dc_farmer_ref: str,
                               delivery_date: date | None = None,
                               source_ref: str | None = None) -> models.Subscription:
    """First cocoa delivery flips eligible -> active. Idempotent."""
    farmer = db.scalars(
        select(models.Farmer).where(models.Farmer.dc_farmer_ref == dc_farmer_ref)
    ).first()
    if farmer is None:
        raise DomainError("Unknown farmer; no signup on record.")
    sub = _active_subscription_for(db, farmer.id)
    if sub is None:
        raise DomainError("No eligible/active subscription for farmer.")
    if sub.state == enums.SubscriptionState.active:
        return sub  # already activated — idempotent
    if sub.state != enums.SubscriptionState.eligible:
        raise DomainError(f"Cannot activate from state {sub.state.value}.")
    sub.state = enums.SubscriptionState.active
    sub.activation_date = delivery_date or date.today()
    _log(db, sub, enums.EventType.activated, from_state=enums.SubscriptionState.eligible,
         to_state=enums.SubscriptionState.active, actor="direct_connect",
         reason="first_delivery", source_ref=source_ref)
    db.flush()
    return sub


# --------------------------------------------------------------------------- #
# Lifecycle transitions
# --------------------------------------------------------------------------- #
def _log(db, sub, event_type, *, from_state=None, to_state=None, from_pv=None,
         to_pv=None, actor="system", reason=None, source_ref=None, effective=None):
    db.add(models.SubscriptionEvent(
        subscription_id=sub.id, event_type=event_type,
        from_state=from_state, to_state=to_state,
        from_package_version_id=from_pv, to_package_version_id=to_pv,
        effective_date=effective or date.today(), reason=reason,
        actor=actor, source_ref=source_ref,
    ))


def suspend(db, sub, actor="ops", reason=None):
    if sub.state != enums.SubscriptionState.active:
        raise DomainError("Only active subscriptions can be suspended.")
    sub.state = enums.SubscriptionState.suspended
    _log(db, sub, enums.EventType.suspended, from_state=enums.SubscriptionState.active,
         to_state=enums.SubscriptionState.suspended, actor=actor, reason=reason)
    db.flush()
    return sub


def resume(db, sub, actor="ops", reason=None):
    if sub.state != enums.SubscriptionState.suspended:
        raise DomainError("Only suspended subscriptions can be resumed.")
    sub.state = enums.SubscriptionState.active
    _log(db, sub, enums.EventType.resumed, from_state=enums.SubscriptionState.suspended,
         to_state=enums.SubscriptionState.active, actor=actor, reason=reason)
    db.flush()
    return sub


def cancel(db, sub, actor="ops", reason=None):
    if sub.state not in (enums.SubscriptionState.active, enums.SubscriptionState.suspended):
        raise DomainError("Only active or suspended subscriptions can be cancelled.")
    prev = sub.state
    sub.state = enums.SubscriptionState.cancelled
    _log(db, sub, enums.EventType.cancelled, from_state=prev,
         to_state=enums.SubscriptionState.cancelled, actor=actor, reason=reason)
    db.flush()
    return sub


def run_lapse_check(db: Session, as_of: date | None = None) -> list[models.Subscription]:
    """Lapse eligible subscriptions with no delivery after LAPSE_DAYS."""
    as_of = as_of or date.today()
    eligible = db.scalars(
        select(models.Subscription).where(
            models.Subscription.state == enums.SubscriptionState.eligible.value
        )
    ).all()
    lapsed = []
    for sub in eligible:
        if sub.activation_date is None and (as_of - sub.eligible_since).days > enums.LAPSE_DAYS:
            sub.state = enums.SubscriptionState.lapsed
            _log(db, sub, enums.EventType.lapsed, from_state=enums.SubscriptionState.eligible,
                 to_state=enums.SubscriptionState.lapsed, actor="system",
                 reason="no_first_delivery", effective=as_of)
            lapsed.append(sub)
    db.flush()
    return lapsed


def is_at_risk(sub: models.Subscription, as_of: date | None = None) -> bool:
    as_of = as_of or date.today()
    return (
        sub.state == enums.SubscriptionState.eligible
        and sub.activation_date is None
        and (as_of - sub.eligible_since).days > enums.AT_RISK_DAYS
    )


# --------------------------------------------------------------------------- #
# Migration
# --------------------------------------------------------------------------- #
def create_migration_run(db, from_version_id: str, to_version_id: str) -> models.MigrationRun:
    fv = db.get(models.PackageVersion, from_version_id)
    tv = db.get(models.PackageVersion, to_version_id)
    if fv is None or tv is None:
        raise DomainError("Unknown package version.")
    if fv.package_id != tv.package_id:
        raise DomainError("Migration must stay within a single package lineage.")
    if tv.status != enums.VersionStatus.published:
        raise DomainError("Target version must be published.")
    run = models.MigrationRun(from_version_id=from_version_id, to_version_id=to_version_id,
                              status=enums.MigrationStatus.draft)
    db.add(run)
    db.flush()
    return run


def approve_migration_run(db, run: models.MigrationRun, approver: str, approver_role: str):
    if run.status != enums.MigrationStatus.draft:
        raise DomainError("Only draft runs can be approved.")
    if approver_role != enums.PRODUCT_MANAGER_ROLE:
        raise DomainError("Only a Product Manager may approve a migration run.")
    run.status = enums.MigrationStatus.approved
    run.approved_by = approver
    db.flush()
    return run


def execute_migration_run(db, run: models.MigrationRun) -> models.MigrationRun:
    if run.status != enums.MigrationStatus.approved:
        raise DomainError("Migration run must be approved before execution.")
    run.status = enums.MigrationStatus.executing
    tv = db.get(models.PackageVersion, run.to_version_id)
    subs = db.scalars(
        select(models.Subscription).where(
            models.Subscription.package_version_id == run.from_version_id,
            models.Subscription.state.in_([
                enums.SubscriptionState.active.value, enums.SubscriptionState.suspended.value,
            ]),
        )
    ).all()
    for sub in subs:
        from_pv = sub.package_version_id
        sub.package_version_id = tv.id
        sub.fee_amount = tv.fee_amount
        sub.frequency = tv.frequency
        _log(db, sub, enums.EventType.migrated, from_pv=from_pv, to_pv=tv.id,
             actor="product_manager", reason=f"migration_run:{run.id}")
        farmer = db.get(models.Farmer, sub.farmer_id)
        notify_sms(farmer.dc_farmer_ref,
                   f"Your EcoImpact package has been upgraded to {tv.label or ('v' + str(tv.version_no))}.")
    run.affected_count = len(subs)
    run.executed_at = datetime.utcnow()
    run.status = enums.MigrationStatus.completed
    db.flush()
    return run
