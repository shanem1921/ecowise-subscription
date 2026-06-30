"""Phase 3 acceptance tests: double-entry posting, FX, P&L (gross & net)."""


def setup_billed(client):
    """Catalog + support + one enrolled, funded, billed farmer. Returns ids."""
    vendor = client.post("/vendors", json={"name": "AgriSure", "scope": "international"}).json()
    prod = client.post("/products", json={"name": "Insurance", "type": "insurance"}).json()
    pkg = client.post("/packages", json={"code": "WAF_STD", "name": "WAF"}).json()
    ver = client.post(f"/packages/{pkg['id']}/versions",
                      json={"fee_amount": 30, "frequency": "monthly", "label": "v1"}).json()
    client.post(f"/versions/{ver['id']}/publish")
    client.post("/assignment-rules", json={"package_id": pkg["id"], "priority": 0})
    fin = client.post("/financiers", json={"name": "Climate Fund"}).json()
    # commitment drives the subsidy; funding is the upfront cash (deferred liability)
    client.post("/support-commitments", json={"financier_id": fin["id"], "amount": 20,
                "period_start": "2026-01-01", "period_end": "2026-12-31", "scope_region": "WAF"})
    client.post("/support-funding", json={"financier_id": fin["id"], "amount": 20, "scope_region": "WAF"})
    client.post("/integrations/dc/farmer", json={"dc_farmer_ref": "F1", "region": "WAF"})
    client.post("/integrations/dc/delivery-credit",
                json={"dc_farmer_ref": "F1", "credit_amount": 100, "source_ref": "F1-d1"})
    run = client.post("/billing/run", json={"period_month": "2026-06-01"}).json()
    return {"vendor": vendor["id"], "product": prod["id"], "package": pkg["id"],
            "financier": fin["id"], "run_id": run["run_id"]}


def _journal_balanced(client):
    debit = credit = 0.0
    for e in client.get("/accounting/journal").json():
        for l in e["lines"]:
            if l["dir"] == "debit": debit += l["base"]
            else: credit += l["base"]
    return round(debit, 2) == round(credit, 2)


def test_billing_posts_balanced_revenue(client):
    ids = setup_billed(client)
    r = client.post(f"/accounting/post-billing-run/{ids['run_id']}").json()
    assert r["charges_posted"] == 1
    assert _journal_balanced(client)
    p = client.get("/reports/pnl").json()["statement"]
    assert p["service_revenue"] == 10.0     # net fee 30 - 20 subsidy
    assert p["support_revenue"] == 20.0     # subsidy recognised as support revenue
    # re-posting is idempotent (no double booking)
    client.post(f"/accounting/post-billing-run/{ids['run_id']}")
    p2 = client.get("/reports/pnl").json()["statement"]
    assert p2["service_revenue"] == 10.0


def test_fx_converts_vendor_cost(client):
    ids = setup_billed(client)
    client.post("/fx-rates", json={"from_ccy": "GHS", "rate": 0.08, "rate_date": "2026-06-01"})
    vc = client.post("/vendor-costs", json={"vendor_id": ids["vendor"], "product_id": ids["product"],
                     "basis": "period", "amount": 100, "currency": "GHS", "period": "2026-06",
                     "incurred_at": "2026-06-10"}).json()
    client.post(f"/accounting/post-vendor-cost/{vc['id']}")
    p = client.get("/reports/pnl").json()["statement"]
    assert p["cost_of_services"] == 8.0     # 100 GHS * 0.08
    assert _journal_balanced(client)


def test_missing_fx_rate_rejected(client):
    ids = setup_billed(client)
    vc = client.post("/vendor-costs", json={"vendor_id": ids["vendor"], "product_id": ids["product"],
                     "basis": "period", "amount": 100, "currency": "GHS", "period": "2026-06"}).json()
    resp = client.post(f"/accounting/post-vendor-cost/{vc['id']}")
    assert resp.status_code == 400


def test_commission_revenue(client):
    ids = setup_billed(client)
    client.post(f"/accounting/post-billing-run/{ids['run_id']}")
    client.post("/provider-commissions", json={"vendor_id": ids["vendor"], "basis": "commission",
                "amount": 5, "currency": "USD"})
    p = client.get("/reports/pnl").json()["statement"]
    assert p["commission_revenue"] == 5.0
    assert _journal_balanced(client)


def test_gross_vs_net_same_bottom_line(client):
    ids = setup_billed(client)
    client.post(f"/accounting/post-billing-run/{ids['run_id']}")
    client.post("/provider-commissions", json={"vendor_id": ids["vendor"], "basis": "commission", "amount": 5})
    client.post("/fx-rates", json={"from_ccy": "USD", "rate": 1, "rate_date": "2026-06-01"})
    vc = client.post("/vendor-costs", json={"vendor_id": ids["vendor"], "product_id": ids["product"],
                     "basis": "period", "amount": 8, "currency": "USD", "period": "2026-06"}).json()
    client.post(f"/accounting/post-vendor-cost/{vc['id']}")

    gross = client.get("/reports/pnl", params={"presentation": "gross"}).json()["statement"]
    net = client.get("/reports/pnl", params={"presentation": "net"}).json()["statement"]
    # gross: revenue 10+20+5=35, cogs 8 -> operating 27
    assert gross["total_revenue"] == 35.0 and gross["cost_of_services"] == 8.0
    assert gross["operating_result"] == 27.0
    # net: revenue 10+5=15, support offsets cost (8-20=-12) -> same operating 27
    assert net["total_revenue"] == 15.0 and net["support_offset"] == 20.0
    assert net["operating_result"] == 27.0


def test_deferred_support_drawn_down(client):
    ids = setup_billed(client)
    client.post(f"/accounting/post-billing-run/{ids['run_id']}")
    fin = client.get("/reports/pnl").json()["by_financier_support"]
    assert len(fin) == 1
    assert fin[0]["received"] == 20.0 and fin[0]["delivered"] == 20.0 and fin[0]["remaining"] == 0.0


def test_write_off_posts(client):
    ids = setup_billed(client)
    sub = client.get("/subscriptions").json()[0]
    client.post("/accounting/write-off", json={"subscription_id": sub["id"], "amount": 15})
    p = client.get("/reports/pnl").json()["statement"]
    assert p["arrears_writeoff"] == 15.0
    assert _journal_balanced(client)
