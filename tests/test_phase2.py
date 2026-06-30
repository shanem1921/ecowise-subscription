"""Phase 2 acceptance tests: billing, subsidy, settlement, arrears, fulfillment, costs."""
from datetime import date


def setup_catalog(client, fee=30, region="WAF"):
    vendor = client.post("/vendors", json={"name": "AgriSure", "scope": "international"}).json()
    prod = client.post("/products", json={"name": "Insurance", "type": "insurance"}).json()
    pkg = client.post("/packages", json={"code": "WAF_STD", "name": "WAF"}).json()
    ver = client.post(f"/packages/{pkg['id']}/versions",
                      json={"fee_amount": fee, "frequency": "monthly", "label": "v1"}).json()
    client.post(f"/versions/{ver['id']}/items", json={"product_id": prod["id"]})
    client.post(f"/versions/{ver['id']}/publish")
    client.post("/assignment-rules", json={"package_id": pkg["id"], "region": None, "segment": None, "priority": 0})
    return {"vendor": vendor["id"], "product": prod["id"], "package": pkg["id"], "version": ver["id"]}


def enroll_active(client, ref, credit=100, region="WAF"):
    client.post("/integrations/dc/farmer", json={"dc_farmer_ref": ref, "region": region})
    return client.post("/integrations/dc/delivery-credit",
                       json={"dc_farmer_ref": ref, "credit_amount": credit, "source_ref": ref + "-d1"}).json()


def add_support(client, amount, region=None, start="2026-01-01", end="2026-12-31"):
    fin = client.post("/financiers", json={"name": "Climate Fund"}).json()
    return client.post("/support-commitments", json={
        "financier_id": fin["id"], "amount": amount, "period_start": start,
        "period_end": end, "scope_region": region}).json()


# Approach B: subsidy = pool / population; net = gross - subsidy
def test_subsidy_and_net_fee(client):
    setup_catalog(client, fee=30)
    add_support(client, 40)                       # pool 40
    for r in ("F1", "F2", "F3", "F4"):
        enroll_active(client, r, credit=100)      # 4 active farmers
    s = client.post("/billing/run", json={"period_month": "2026-06-01"}).json()
    region = s["regions"][0]
    assert region["population"] == 4
    assert region["subsidy_per_farmer"] == 10.0    # 40 / 4
    assert s["net"] == 80.0                         # 4 * (30 - 10)
    assert s["gross"] == 120.0 and s["subsidy"] == 40.0


# subsidy is capped at gross; surplus rolls forward; net never negative
def test_subsidy_capped_and_surplus(client):
    setup_catalog(client, fee=30)
    add_support(client, 1000)                       # pool far exceeds need
    enroll_active(client, "F1", credit=100)
    s = client.post("/billing/run", json={"period_month": "2026-06-01"}).json()
    assert s["subsidy"] == 30.0 and s["net"] == 0.0   # capped at gross
    assert s["regions"][0]["surplus"] == 970.0        # 1000 - 30 rolled forward


# settlement deducts from credits; shortfall carries; recovers next month
def test_settlement_carry_and_recovery(client):
    setup_catalog(client, fee=30)
    add_support(client, 0)                           # no subsidy -> net 30
    enroll_active(client, "F1", credit=20)           # only 20 credits available
    s1 = client.post("/billing/run", json={"period_month": "2026-06-01"}).json()
    assert s1["short_count"] == 1
    sub = client.get("/subscriptions").json()[0]
    # 20 of 30 deducted, 10 carried
    latest = client.get("/billing/latest").json()
    row = latest["charges"][0]
    assert row["confirmed"] == 20.0 and row["arrears"] == 10.0 and row["status"] == "short"

    # next month: deliver more credit, arrears recovered with the new net fee
    client.post("/integrations/dc/delivery-credit",
                json={"dc_farmer_ref": "F1", "credit_amount": 100, "source_ref": "F1-d2"})
    client.post("/billing/run", json={"period_month": "2026-07-01"})
    latest2 = client.get("/billing/latest").json()
    row2 = latest2["charges"][0]
    assert row2["arrears"] == 0.0                    # 10 arrears + 30 net = 40 due, covered
    assert row2["confirmed"] == 40.0


# cannot bill the same month twice
def test_billing_idempotent_per_month(client):
    setup_catalog(client)
    add_support(client, 0)
    enroll_active(client, "F1", credit=100)
    client.post("/billing/run", json={"period_month": "2026-06-01"})
    again = client.post("/billing/run", json={"period_month": "2026-06-01"})
    assert again.status_code == 400


# two consecutive missed crop seasons -> cancel + arrears written off
def test_two_missed_seasons_cancels(client):
    setup_catalog(client)
    # activate with a delivery well before the seasons window
    client.post("/integrations/dc/farmer", json={"dc_farmer_ref": "F1", "region": "WAF"})
    client.post("/integrations/dc/delivery-credit",
                json={"dc_farmer_ref": "F1", "credit_amount": 50, "delivery_date": "2025-01-01", "source_ref": "F1-d1"})
    # two completed crop seasons, no delivery within them
    client.post("/crop-seasons", json={"region": "WAF", "type": "maincrop",
                                       "start_date": "2025-09-01", "end_date": "2025-12-31"})
    client.post("/crop-seasons", json={"region": "WAF", "type": "midcrop",
                                       "start_date": "2026-01-01", "end_date": "2026-03-31"})
    res = client.post("/jobs/season-cancellation", params={"as_of": "2026-06-15"}).json()
    assert res["count"] == 1
    assert client.get("/subscriptions").json()[0]["state"] == "cancelled"


# vendor cost capture in both bases; delivery basis needs a fulfillment
def test_fulfillment_and_vendor_costs(client):
    ids = setup_catalog(client)
    enroll_active(client, "F1", credit=100)
    sub = client.get("/subscriptions").json()[0]
    ful = client.post("/fulfillments", json={"subscription_id": sub["id"], "product_id": ids["product"]}).json()
    d = client.post(f"/fulfillments/{ful['id']}/deliver").json()
    assert d["status"] == "delivered"

    period_cost = client.post("/vendor-costs", json={
        "vendor_id": ids["vendor"], "product_id": ids["product"], "basis": "period",
        "amount": 12.5, "currency": "GHS", "period": "2026-06"})
    assert period_cost.status_code == 201
    delivery_cost = client.post("/vendor-costs", json={
        "vendor_id": ids["vendor"], "product_id": ids["product"], "basis": "delivery",
        "amount": 8, "fulfillment_id": ful["id"]})
    assert delivery_cost.status_code == 201
    # delivery basis without a fulfillment is rejected
    bad = client.post("/vendor-costs", json={
        "vendor_id": ids["vendor"], "product_id": ids["product"], "basis": "delivery", "amount": 8})
    assert bad.status_code == 400
