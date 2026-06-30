"""Domain enums and constants (Phase 1)."""
import enum

# --- Business constants ---
USD = "USD"
LAPSE_DAYS = 180        # 6 months with no first delivery -> lapsed
AT_RISK_DAYS = 90       # 3 months with no first delivery -> at-risk flag (derived)
PRODUCT_MANAGER_ROLE = "product_manager"


class ProductType(str, enum.Enum):
    insurance = "insurance"
    nutrition = "nutrition"
    equipment_rental = "equipment_rental"
    other = "other"


class ImpactCategory(str, enum.Enum):
    climate_adaptation = "climate_adaptation"
    climate_mitigation = "climate_mitigation"
    livelihood = "livelihood"
    none = "none"


class VendorScope(str, enum.Enum):
    local = "local"
    international = "international"


class Frequency(str, enum.Enum):
    monthly = "monthly"
    quarterly = "quarterly"


class VersionStatus(str, enum.Enum):
    draft = "draft"
    published = "published"
    retired = "retired"


class GeneralStatus(str, enum.Enum):
    active = "active"
    inactive = "inactive"
    retired = "retired"


class SubscriptionState(str, enum.Enum):
    eligible = "eligible"
    active = "active"
    suspended = "suspended"
    lapsed = "lapsed"
    cancelled = "cancelled"


TERMINAL_STATES = {SubscriptionState.lapsed, SubscriptionState.cancelled}
NON_TERMINAL_STATES = {
    SubscriptionState.eligible,
    SubscriptionState.active,
    SubscriptionState.suspended,
}


class EventType(str, enum.Enum):
    created_eligible = "created_eligible"
    activated = "activated"
    suspended = "suspended"
    resumed = "resumed"
    cancelled = "cancelled"
    lapsed = "lapsed"
    migrated = "migrated"


class MigrationStatus(str, enum.Enum):
    draft = "draft"
    approved = "approved"
    executing = "executing"
    completed = "completed"
    failed = "failed"


# --- Phase 2: billing, funding, settlement, fulfillment ---
MISSED_SEASONS_TO_CANCEL = 2   # no delivery across two consecutive crop seasons -> cancel


class FinancierType(str, enum.Enum):
    foundation = "foundation"
    dfi = "dfi"
    corporate = "corporate"
    other = "other"


class CommitmentStatus(str, enum.Enum):
    committed = "committed"
    active = "active"
    exhausted = "exhausted"
    closed = "closed"


class BillingStatus(str, enum.Enum):
    running = "running"
    completed = "completed"
    failed = "failed"


class ChargeStatus(str, enum.Enum):
    posted = "posted"
    settled = "settled"
    short = "short"


class SettlementStatus(str, enum.Enum):
    confirmed = "confirmed"
    partial = "partial"
    failed = "failed"


class FulfillmentStatus(str, enum.Enum):
    scheduled = "scheduled"
    delivered = "delivered"
    skipped = "skipped"
    failed = "failed"


class CostBasis(str, enum.Enum):
    period = "period"
    delivery = "delivery"


class CropType(str, enum.Enum):
    maincrop = "maincrop"
    midcrop = "midcrop"


# --- Phase 3: accounting, FX & P&L ---
class AccountType(str, enum.Enum):
    asset = "asset"
    liability = "liability"
    revenue = "revenue"
    cogs = "cogs"
    expense = "expense"
    other = "other"


class Direction(str, enum.Enum):
    debit = "debit"
    credit = "credit"


class JournalSourceType(str, enum.Enum):
    charge = "charge"
    settlement = "settlement"
    vendor_cost = "vendor_cost"
    support_transfer = "support_transfer"
    commission = "commission"
    write_off = "write_off"
    manual = "manual"


class CommissionBasis(str, enum.Enum):
    rev_share = "rev_share"
    commission = "commission"
    lead_gen = "lead_gen"


class CommissionStatus(str, enum.Enum):
    accrued = "accrued"
    invoiced = "invoiced"
    received = "received"


class FundingStatus(str, enum.Enum):
    active = "active"
    exhausted = "exhausted"
    closed = "closed"


class PresentationMode(str, enum.Enum):
    gross = "gross"
    net = "net"


# Chart of accounts: code -> (name, type)
CHART_OF_ACCOUNTS = {
    "1100": ("Cash / Bank", AccountType.asset),
    "1200": ("DC credit clearing", AccountType.asset),
    "1300": ("Provider receivable", AccountType.asset),
    "2000": ("Vendor payable", AccountType.liability),
    "2100": ("Deferred support", AccountType.liability),
    "4000": ("Service revenue - farmer", AccountType.revenue),
    "4100": ("Support revenue - financier", AccountType.revenue),
    "4200": ("Commission / rev-share", AccountType.revenue),
    "5000": ("Cost of services", AccountType.cogs),
    "6000": ("Arrears write-off", AccountType.expense),
    "7000": ("FX gain / loss", AccountType.other),
}
