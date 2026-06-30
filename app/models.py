"""ORM models for Phase 1 (catalog & subscriptions).

Version-pointer references (package.current_version_id, package_version.supersedes_version_id)
are stored as plain UUID columns rather than DB-level FKs to avoid a circular
create-table dependency on SQLite. They are still logical references.
"""
import uuid
from datetime import datetime

from sqlalchemy import (
    String, Integer, Boolean, Date, DateTime, Numeric, ForeignKey,
    Enum as SAEnum,
)
from sqlalchemy.orm import mapped_column, relationship

from .database import Base
from . import enums


def gen_id() -> str:
    return str(uuid.uuid4())


def Enum(e):
    # Store the enum *value* as a VARCHAR for portability.
    return SAEnum(e, native_enum=False, values_callable=lambda x: [m.value for m in x])


class Vendor(Base):
    __tablename__ = "vendor"
    id = mapped_column(String, primary_key=True, default=gen_id)
    name = mapped_column(String, nullable=False)
    scope = mapped_column(Enum(enums.VendorScope), nullable=False)
    default_currency = mapped_column(String(3), default=enums.USD)


class Product(Base):
    __tablename__ = "product"
    id = mapped_column(String, primary_key=True, default=gen_id)
    name = mapped_column(String, nullable=False)
    type = mapped_column(Enum(enums.ProductType), nullable=False)
    unit = mapped_column(String, nullable=True)
    impact_category = mapped_column(Enum(enums.ImpactCategory), default=enums.ImpactCategory.none)
    match_eligible = mapped_column(Boolean, default=False)
    vendor_id = mapped_column(String, ForeignKey("vendor.id"), nullable=True)
    status = mapped_column(Enum(enums.GeneralStatus), default=enums.GeneralStatus.active)


class Package(Base):
    __tablename__ = "package"
    id = mapped_column(String, primary_key=True, default=gen_id)
    code = mapped_column(String, unique=True, nullable=False)
    name = mapped_column(String, nullable=False)
    description = mapped_column(String, nullable=True)
    current_version_id = mapped_column(String, nullable=True)  # logical ref -> package_version.id
    status = mapped_column(Enum(enums.GeneralStatus), default=enums.GeneralStatus.active)

    versions = relationship("PackageVersion", back_populates="package")


class PackageVersion(Base):
    __tablename__ = "package_version"
    id = mapped_column(String, primary_key=True, default=gen_id)
    package_id = mapped_column(String, ForeignKey("package.id"), nullable=False)
    version_no = mapped_column(Integer, nullable=False)
    label = mapped_column(String, nullable=True)
    fee_amount = mapped_column(Numeric(14, 2), nullable=False)
    currency = mapped_column(String(3), default=enums.USD)
    frequency = mapped_column(Enum(enums.Frequency), nullable=False)
    supersedes_version_id = mapped_column(String, nullable=True)  # logical self ref
    status = mapped_column(Enum(enums.VersionStatus), default=enums.VersionStatus.draft)
    published_at = mapped_column(DateTime, nullable=True)

    package = relationship("Package", back_populates="versions")
    items = relationship("PackageItem", back_populates="version")


class PackageItem(Base):
    __tablename__ = "package_item"
    id = mapped_column(String, primary_key=True, default=gen_id)
    package_version_id = mapped_column(String, ForeignKey("package_version.id"), nullable=False)
    product_id = mapped_column(String, ForeignKey("product.id"), nullable=False)
    quantity = mapped_column(Integer, default=1)

    version = relationship("PackageVersion", back_populates="items")


class PackageAssignmentRule(Base):
    __tablename__ = "package_assignment_rule"
    id = mapped_column(String, primary_key=True, default=gen_id)
    region = mapped_column(String, nullable=True)    # null = matches any region
    segment = mapped_column(String, nullable=True)   # null = matches any segment
    package_id = mapped_column(String, ForeignKey("package.id"), nullable=False)
    priority = mapped_column(Integer, nullable=False, default=0)
    status = mapped_column(Enum(enums.GeneralStatus), default=enums.GeneralStatus.active)


class Farmer(Base):
    __tablename__ = "farmer"
    id = mapped_column(String, primary_key=True, default=gen_id)
    dc_farmer_ref = mapped_column(String, unique=True, nullable=False)
    name = mapped_column(String, nullable=True)
    region = mapped_column(String, nullable=True)
    segment = mapped_column(String, nullable=True)
    country = mapped_column(String, nullable=True)
    local_currency = mapped_column(String(3), nullable=True)
    dc_signup_date = mapped_column(Date, nullable=True)
    synced_at = mapped_column(DateTime, default=datetime.utcnow)


class Subscription(Base):
    __tablename__ = "subscription"
    id = mapped_column(String, primary_key=True, default=gen_id)
    farmer_id = mapped_column(String, ForeignKey("farmer.id"), nullable=False)
    package_id = mapped_column(String, ForeignKey("package.id"), nullable=False)
    package_version_id = mapped_column(String, ForeignKey("package_version.id"), nullable=False)
    currency = mapped_column(String(3), default=enums.USD)
    fee_amount = mapped_column(Numeric(14, 2), nullable=False)
    frequency = mapped_column(Enum(enums.Frequency), nullable=False)
    state = mapped_column(Enum(enums.SubscriptionState), nullable=False)
    eligible_since = mapped_column(Date, nullable=False)
    activation_date = mapped_column(Date, nullable=True)
    arrears_balance = mapped_column(Numeric(14, 2), nullable=False, default=0)   # phase 2
    last_delivery_at = mapped_column(Date, nullable=True)                        # phase 2
    created_at = mapped_column(DateTime, default=datetime.utcnow)
    updated_at = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    events = relationship("SubscriptionEvent", back_populates="subscription")


class SubscriptionEvent(Base):
    __tablename__ = "subscription_event"
    id = mapped_column(String, primary_key=True, default=gen_id)
    subscription_id = mapped_column(String, ForeignKey("subscription.id"), nullable=False)
    event_type = mapped_column(Enum(enums.EventType), nullable=False)
    from_state = mapped_column(Enum(enums.SubscriptionState), nullable=True)
    to_state = mapped_column(Enum(enums.SubscriptionState), nullable=True)
    from_package_version_id = mapped_column(String, nullable=True)
    to_package_version_id = mapped_column(String, nullable=True)
    effective_date = mapped_column(Date, nullable=False)
    reason = mapped_column(String, nullable=True)
    actor = mapped_column(String, nullable=False)
    source_ref = mapped_column(String, nullable=True)
    created_at = mapped_column(DateTime, default=datetime.utcnow)

    subscription = relationship("Subscription", back_populates="events")


class MigrationRun(Base):
    __tablename__ = "migration_run"
    id = mapped_column(String, primary_key=True, default=gen_id)
    from_version_id = mapped_column(String, ForeignKey("package_version.id"), nullable=False)
    to_version_id = mapped_column(String, ForeignKey("package_version.id"), nullable=False)
    status = mapped_column(Enum(enums.MigrationStatus), default=enums.MigrationStatus.draft)
    approved_by = mapped_column(String, nullable=True)
    scheduled_for = mapped_column(DateTime, nullable=True)
    executed_at = mapped_column(DateTime, nullable=True)
    affected_count = mapped_column(Integer, nullable=True)
    created_at = mapped_column(DateTime, default=datetime.utcnow)


# =========================================================================== #
# Phase 2 models
# =========================================================================== #
class DCCreditAccount(Base):
    """Mock of the farmer's margin-credit balance held in Direct Connect."""
    __tablename__ = "dc_credit_account"
    id = mapped_column(String, primary_key=True, default=gen_id)
    farmer_id = mapped_column(String, ForeignKey("farmer.id"), unique=True, nullable=False)
    dc_credit_ref = mapped_column(String, unique=True, nullable=False)
    balance = mapped_column(Numeric(14, 2), nullable=False, default=0)


class CocoaDelivery(Base):
    __tablename__ = "cocoa_delivery"
    id = mapped_column(String, primary_key=True, default=gen_id)
    subscription_id = mapped_column(String, ForeignKey("subscription.id"), nullable=False)
    farmer_id = mapped_column(String, ForeignKey("farmer.id"), nullable=False)
    source_ref = mapped_column(String, nullable=True)
    credit_amount = mapped_column(Numeric(14, 2), nullable=False, default=0)
    delivery_date = mapped_column(Date, nullable=False)
    created_at = mapped_column(DateTime, default=datetime.utcnow)


class Financier(Base):
    __tablename__ = "financier"
    id = mapped_column(String, primary_key=True, default=gen_id)
    name = mapped_column(String, nullable=False)
    type = mapped_column(Enum(enums.FinancierType), default=enums.FinancierType.foundation)
    status = mapped_column(Enum(enums.GeneralStatus), default=enums.GeneralStatus.active)


class SupportCommitment(Base):
    __tablename__ = "support_commitment"
    id = mapped_column(String, primary_key=True, default=gen_id)
    financier_id = mapped_column(String, ForeignKey("financier.id"), nullable=False)
    amount = mapped_column(Numeric(14, 2), nullable=False)
    period_start = mapped_column(Date, nullable=False)
    period_end = mapped_column(Date, nullable=False)
    scope_region = mapped_column(String, nullable=True)        # null = all regions
    scope_package_id = mapped_column(String, nullable=True)    # null = all packages
    amount_drawn = mapped_column(Numeric(14, 2), nullable=False, default=0)
    status = mapped_column(Enum(enums.CommitmentStatus), default=enums.CommitmentStatus.active)


class SubsidyCalculation(Base):
    __tablename__ = "subsidy_calculation"
    id = mapped_column(String, primary_key=True, default=gen_id)
    period_month = mapped_column(Date, nullable=False)
    scope_region = mapped_column(String, nullable=True)
    support_pool = mapped_column(Numeric(14, 2), nullable=False)
    active_population = mapped_column(Integer, nullable=False)
    subsidy_per_farmer = mapped_column(Numeric(14, 2), nullable=False)
    surplus_rolled = mapped_column(Numeric(14, 2), nullable=False, default=0)
    computed_at = mapped_column(DateTime, default=datetime.utcnow)


class BillingRun(Base):
    __tablename__ = "billing_run"
    id = mapped_column(String, primary_key=True, default=gen_id)
    period_month = mapped_column(Date, unique=True, nullable=False)
    status = mapped_column(Enum(enums.BillingStatus), default=enums.BillingStatus.running)
    created_at = mapped_column(DateTime, default=datetime.utcnow)
    completed_at = mapped_column(DateTime, nullable=True)


class Charge(Base):
    __tablename__ = "charge"
    id = mapped_column(String, primary_key=True, default=gen_id)
    subscription_id = mapped_column(String, ForeignKey("subscription.id"), nullable=False)
    billing_run_id = mapped_column(String, ForeignKey("billing_run.id"), nullable=False)
    period_month = mapped_column(Date, nullable=False)
    gross_fee = mapped_column(Numeric(14, 2), nullable=False)
    subsidy_amount = mapped_column(Numeric(14, 2), nullable=False)
    net_fee = mapped_column(Numeric(14, 2), nullable=False)
    currency = mapped_column(String(3), default=enums.USD)
    status = mapped_column(Enum(enums.ChargeStatus), default=enums.ChargeStatus.posted)


class Settlement(Base):
    __tablename__ = "settlement"
    id = mapped_column(String, primary_key=True, default=gen_id)
    charge_id = mapped_column(String, ForeignKey("charge.id"), unique=True, nullable=False)
    subscription_id = mapped_column(String, ForeignKey("subscription.id"), nullable=False)
    dc_credit_ref = mapped_column(String, nullable=False)
    credit_balance_observed = mapped_column(Numeric(14, 2), nullable=True)
    amount_due = mapped_column(Numeric(14, 2), nullable=False)
    amount_confirmed = mapped_column(Numeric(14, 2), nullable=False)
    amount_short = mapped_column(Numeric(14, 2), nullable=False, default=0)
    status = mapped_column(Enum(enums.SettlementStatus), nullable=False)
    settled_at = mapped_column(DateTime, default=datetime.utcnow)


class Fulfillment(Base):
    __tablename__ = "fulfillment"
    id = mapped_column(String, primary_key=True, default=gen_id)
    subscription_id = mapped_column(String, ForeignKey("subscription.id"), nullable=False)
    product_id = mapped_column(String, ForeignKey("product.id"), nullable=False)
    scheduled_date = mapped_column(Date, nullable=True)
    delivered_date = mapped_column(Date, nullable=True)
    quantity = mapped_column(Integer, default=1)
    status = mapped_column(Enum(enums.FulfillmentStatus), default=enums.FulfillmentStatus.scheduled)


class VendorCost(Base):
    __tablename__ = "vendor_cost"
    id = mapped_column(String, primary_key=True, default=gen_id)
    vendor_id = mapped_column(String, ForeignKey("vendor.id"), nullable=False)
    product_id = mapped_column(String, ForeignKey("product.id"), nullable=False)
    basis = mapped_column(Enum(enums.CostBasis), nullable=False)
    fulfillment_id = mapped_column(String, ForeignKey("fulfillment.id"), nullable=True)
    period = mapped_column(String, nullable=True)
    amount = mapped_column(Numeric(14, 2), nullable=False)
    currency = mapped_column(String(3), default=enums.USD)
    incurred_at = mapped_column(Date, nullable=False)


class CropSeason(Base):
    __tablename__ = "crop_season"
    id = mapped_column(String, primary_key=True, default=gen_id)
    region = mapped_column(String, nullable=False)
    type = mapped_column(Enum(enums.CropType), nullable=False)
    start_date = mapped_column(Date, nullable=False)
    end_date = mapped_column(Date, nullable=False)
    expected_volume_share = mapped_column(Numeric(4, 3), nullable=True)


# =========================================================================== #
# Phase 3 models
# =========================================================================== #
class Account(Base):
    __tablename__ = "account"
    id = mapped_column(String, primary_key=True, default=gen_id)
    code = mapped_column(String, unique=True, nullable=False)
    name = mapped_column(String, nullable=False)
    type = mapped_column(Enum(enums.AccountType), nullable=False)


class FxRate(Base):
    __tablename__ = "fx_rate"
    id = mapped_column(String, primary_key=True, default=gen_id)
    from_ccy = mapped_column(String(3), nullable=False)
    to_ccy = mapped_column(String(3), default=enums.USD)
    rate = mapped_column(Numeric(18, 8), nullable=False)   # from -> USD
    rate_date = mapped_column(Date, nullable=False)


class JournalEntry(Base):
    __tablename__ = "journal_entry"
    id = mapped_column(String, primary_key=True, default=gen_id)
    entry_date = mapped_column(Date, nullable=False)
    period_month = mapped_column(Date, nullable=False)
    source_type = mapped_column(Enum(enums.JournalSourceType), nullable=False)
    source_ref = mapped_column(String, nullable=True)
    description = mapped_column(String, nullable=True)
    base_currency = mapped_column(String(3), default=enums.USD)
    created_at = mapped_column(DateTime, default=datetime.utcnow)

    lines = relationship("JournalLine", back_populates="entry")


class JournalLine(Base):
    __tablename__ = "journal_line"
    id = mapped_column(String, primary_key=True, default=gen_id)
    journal_entry_id = mapped_column(String, ForeignKey("journal_entry.id"), nullable=False)
    account_code = mapped_column(String, nullable=False)
    direction = mapped_column(Enum(enums.Direction), nullable=False)
    txn_currency = mapped_column(String(3), default=enums.USD)
    txn_amount = mapped_column(Numeric(14, 2), nullable=False)
    fx_rate_id = mapped_column(String, ForeignKey("fx_rate.id"), nullable=True)
    base_amount = mapped_column(Numeric(14, 2), nullable=False)
    dim_package_id = mapped_column(String, nullable=True)
    dim_region = mapped_column(String, nullable=True)
    dim_financier_id = mapped_column(String, nullable=True)
    dim_vendor_id = mapped_column(String, nullable=True)

    entry = relationship("JournalEntry", back_populates="lines")


class SupportFunding(Base):
    __tablename__ = "support_funding"
    id = mapped_column(String, primary_key=True, default=gen_id)
    financier_id = mapped_column(String, ForeignKey("financier.id"), nullable=False)
    support_commitment_id = mapped_column(String, ForeignKey("support_commitment.id"), nullable=True)
    amount_received = mapped_column(Numeric(14, 2), nullable=False)
    received_at = mapped_column(Date, nullable=False)
    deferred_balance = mapped_column(Numeric(14, 2), nullable=False)
    scope_region = mapped_column(String, nullable=True)
    scope_package_id = mapped_column(String, nullable=True)
    status = mapped_column(Enum(enums.FundingStatus), default=enums.FundingStatus.active)


class ProviderCommission(Base):
    __tablename__ = "provider_commission"
    id = mapped_column(String, primary_key=True, default=gen_id)
    vendor_id = mapped_column(String, ForeignKey("vendor.id"), nullable=False)
    basis = mapped_column(Enum(enums.CommissionBasis), nullable=False)
    reference_type = mapped_column(String, nullable=True)
    reference_id = mapped_column(String, nullable=True)
    amount = mapped_column(Numeric(14, 2), nullable=False)
    currency = mapped_column(String(3), default=enums.USD)
    earned_at = mapped_column(Date, nullable=False)
    status = mapped_column(Enum(enums.CommissionStatus), default=enums.CommissionStatus.accrued)


class RevenuePresentationPolicy(Base):
    __tablename__ = "revenue_presentation_policy"
    id = mapped_column(String, primary_key=True, default=gen_id)
    effective_from = mapped_column(Date, nullable=False)
    mode = mapped_column(Enum(enums.PresentationMode), default=enums.PresentationMode.gross)
    notes = mapped_column(String, nullable=True)
