"""Runnable demo: seeds a catalog, enrolls and activates a farmer, then migrates.

    python -m app.seed
"""
from datetime import date

from .database import SessionLocal, init_db
from . import models, services, enums


def run():
    init_db()
    db = SessionLocal()
    try:
        # --- catalog ---
        vendor = models.Vendor(name="AgriSure", scope=enums.VendorScope.international)
        db.add(vendor); db.flush()
        insurance = models.Product(name="Crop insurance", type=enums.ProductType.insurance,
                                   impact_category=enums.ImpactCategory.climate_adaptation,
                                   match_eligible=True, vendor_id=vendor.id)
        nutrition = models.Product(name="Lean-season nutrition", type=enums.ProductType.nutrition,
                                   impact_category=enums.ImpactCategory.livelihood)
        db.add_all([insurance, nutrition]); db.flush()

        pkg = models.Package(code="WAF_STD", name="West Africa Standard")
        db.add(pkg); db.flush()

        v1 = services.create_package_version(db, pkg, fee_amount=30, frequency=enums.Frequency.monthly, label="v1 base")
        services.add_package_item(db, v1, insurance.id)
        services.publish_version(db, v1)

        db.add(models.PackageAssignmentRule(package_id=pkg.id, region="WAF", priority=10))
        db.commit()

        # --- enrollment + activation ---
        sub = services.upsert_farmer_and_enroll(
            db, dc_farmer_ref="DC-1001", region="WAF", segment="smallholder",
            name="Ama K.", country="Ghana", dc_signup_date=date.today())
        db.commit()
        print(f"Enrolled DC-1001 -> state={sub.state.value}, fee=${sub.fee_amount}")

        services.activate_on_first_delivery(db, dc_farmer_ref="DC-1001", source_ref="delivery-1")
        db.commit()
        print(f"After first delivery -> state={sub.state.value}, activated={sub.activation_date}")

        # --- evolve the package and migrate everyone ---
        v2 = services.create_package_version(db, pkg, fee_amount=35, frequency=enums.Frequency.monthly,
                                             label="v2 adds nutrition")
        services.add_package_item(db, v2, insurance.id)
        services.add_package_item(db, v2, nutrition.id)
        services.publish_version(db, v2)
        db.commit()

        run_ = services.create_migration_run(db, from_version_id=v1.id, to_version_id=v2.id)
        services.approve_migration_run(db, run_, approver="pat", approver_role=enums.PRODUCT_MANAGER_ROLE)
        services.execute_migration_run(db, run_)
        db.commit()
        db.refresh(sub)
        print(f"After migration -> version fee=${sub.fee_amount}, affected={run_.affected_count}")

        # --- Phase 2: fund + bill ---
        from . import services_billing as sb
        fin = sb.create_financier(db, "Climate Fund")
        sb.create_commitment(db, fin.id, amount=20, period_start=date(2026, 1, 1),
                             period_end=date(2026, 12, 31), scope_region="WAF")
        sb.record_delivery(db, dc_farmer_ref="DC-1001", credit_amount=100, source_ref="seed-d2")
        db.commit()
        summary = sb.run_billing(db, date(2026, 6, 1))
        db.commit()
        print(f"Billing 2026-06 -> gross=${summary['gross']:.0f} subsidy=${summary['subsidy']:.0f} "
              f"net=${summary['net']:.0f} settled=${summary['settled']:.0f}")

        # --- Phase 3: post to the books + P&L ---
        from . import services_accounting as acc
        acc.post_billing_run(db, summary["run_id"])
        acc.record_commission(db, vendor.id, enums.CommissionBasis.commission, amount=4)
        db.commit()
        st = acc.pnl(db)["statement"]
        print(f"P&L (gross) -> revenue=${st['total_revenue']:.0f} "
              f"cogs=${st['cost_of_services']:.0f} operating=${st['operating_result']:.0f}")

        print(f"SMS notifications sent: {services.NOTIFICATIONS}")
    finally:
        db.close()


if __name__ == "__main__":
    run()
