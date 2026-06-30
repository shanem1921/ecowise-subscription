"""Request schemas (Pydantic v2)."""
from datetime import date
from pydantic import BaseModel
from . import enums


class VendorIn(BaseModel):
    name: str
    scope: enums.VendorScope
    default_currency: str = enums.USD


class ProductIn(BaseModel):
    name: str
    type: enums.ProductType
    unit: str | None = None
    impact_category: enums.ImpactCategory = enums.ImpactCategory.none
    match_eligible: bool = False
    vendor_id: str | None = None


class PackageIn(BaseModel):
    code: str
    name: str
    description: str | None = None


class VersionIn(BaseModel):
    fee_amount: float
    frequency: enums.Frequency
    label: str | None = None
    currency: str = enums.USD


class ItemIn(BaseModel):
    product_id: str
    quantity: int = 1


class AssignmentRuleIn(BaseModel):
    package_id: str
    region: str | None = None
    segment: str | None = None
    priority: int = 0


class SignupIn(BaseModel):
    dc_farmer_ref: str
    region: str | None = None
    segment: str | None = None
    name: str | None = None
    country: str | None = None
    local_currency: str | None = None
    dc_signup_date: date | None = None


class DeliveryIn(BaseModel):
    dc_farmer_ref: str
    delivery_date: date | None = None
    source_ref: str | None = None


class ActionIn(BaseModel):
    actor: str = "ops"
    reason: str | None = None


class MigrationRunIn(BaseModel):
    from_version_id: str
    to_version_id: str


class ApproveIn(BaseModel):
    approver: str
    approver_role: str


# --- Phase 2 ---
class FinancierIn(BaseModel):
    name: str
    type: enums.FinancierType = enums.FinancierType.foundation


class CommitmentIn(BaseModel):
    financier_id: str
    amount: float
    period_start: date
    period_end: date
    scope_region: str | None = None
    scope_package_id: str | None = None


class DeliveryCreditIn(BaseModel):
    dc_farmer_ref: str
    credit_amount: float = 0
    delivery_date: date | None = None
    source_ref: str | None = None


class BillingRunIn(BaseModel):
    period_month: date


class FulfillmentIn(BaseModel):
    subscription_id: str
    product_id: str
    scheduled_date: date | None = None
    quantity: int = 1


class VendorCostIn(BaseModel):
    vendor_id: str
    product_id: str
    basis: enums.CostBasis
    amount: float
    currency: str = enums.USD
    period: str | None = None
    fulfillment_id: str | None = None
    incurred_at: date | None = None


class CropSeasonIn(BaseModel):
    region: str
    type: enums.CropType
    start_date: date
    end_date: date
    expected_volume_share: float | None = None


# --- Phase 3 ---
class FxRateIn(BaseModel):
    from_ccy: str
    rate: float
    rate_date: date | None = None


class SupportFundingIn(BaseModel):
    financier_id: str
    amount: float
    received_at: date | None = None
    commitment_id: str | None = None
    scope_region: str | None = None
    scope_package_id: str | None = None


class CommissionIn(BaseModel):
    vendor_id: str
    basis: enums.CommissionBasis
    amount: float
    currency: str = enums.USD
    reference_type: str | None = None
    reference_id: str | None = None
    earned_at: date | None = None


class WriteOffIn(BaseModel):
    subscription_id: str
    amount: float
    on_date: date | None = None


class PresentationIn(BaseModel):
    mode: enums.PresentationMode
    effective_from: date | None = None
    notes: str | None = None
