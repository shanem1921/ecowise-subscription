"""End-to-end tests mapping to the Phase 1 acceptance criteria."""
from datetime import date, timedelta


def _make_package(client, code, fee, label="v1", region=None, segment=None, priority=0):
    """Create a package with one published version and an assignment rule. Returns ids."""
    prod = client.post("/products", json={"name": "Crop insurance", "type": "insurance",
                                           "impact_category": "climate_adaptation",
                                           "match_eligible": True}).json()
    pkg = client.post("/packages", json={"code": code, "name": code}).json()
    ver = client.post(f"/packages/{pkg['id']}/versions",
                      json={"fee_amount": fee, "frequency": "monthly", "label": label}).json()
    client.post(f"/versions/{ver['id']}/items", json={"product_id": prod["id"], "quantity": 1})
    client.post(f"/versions/{ver['id']}/publish")
    client.post("/assignment-rules", json={"package_id": pkg["id"], "region": region,
                                           "segment": segment, "priority": priority})
    return {"product": prod["id"], "package": pkg["id"], "version": ver["id"]}


# 1 & 3 — catalog + assignment-rule resolution by region/segment
def test_enrollment_resolves_by_region_segment(client):
    # specific rule (region=WAF, segment=smallholder) and a wildcard default
    specific = _make_package(client, "WAF_SMALL", 30, region="WAF", segment="smallholder", priority=10)
    default = _make_package(client, "GLOBAL_STD", 25, region=None, segment=None, priority=0)

    sub = client.post("/integrations/dc/farmer", json={
        "dc_farmer_ref": "F1", "region": "WAF", "segment": "smallholder"}).json()
    assert sub["state"] == "eligible"
    assert sub["package_id"] == specific["package"]   # highest-priority match wins
    assert sub["fee_amount"] == 30.0
    assert sub["currency"] == "USD"

    # a farmer matching no specific rule falls back to the wildcard default
    sub2 = client.post("/integrations/dc/farmer", json={
        "dc_farmer_ref": "F2", "region": "LATAM", "segment": "coop"}).json()
    assert sub2["package_id"] == default["package"]


# 4 — first delivery activates; replay is idempotent
def test_first_delivery_activates_idempotent(client):
    _make_package(client, "STD", 20)
    client.post("/integrations/dc/farmer", json={"dc_farmer_ref": "F1"})
    out = client.post("/integrations/dc/delivery",
                      json={"dc_farmer_ref": "F1", "source_ref": "evt-1"}).json()
    assert out["state"] == "active"
    assert out["activation_date"] is not None
    activations = [e for e in out["events"] if e["event_type"] == "activated"]
    assert len(activations) == 1
    # replay same event -> still one activation
    out2 = client.post("/integrations/dc/delivery",
                       json={"dc_farmer_ref": "F1", "source_ref": "evt-1"}).json()
    assert out2["state"] == "active"
    assert len([e for e in out2["events"] if e["event_type"] == "activated"]) == 1


# 5 — lapse at 6 months; at-risk at 3 months
def test_lapse_and_at_risk(client):
    _make_package(client, "STD", 20)
    old_signup = (date.today() - timedelta(days=200)).isoformat()
    client.post("/integrations/dc/farmer", json={"dc_farmer_ref": "F1", "dc_signup_date": old_signup})
    # at-risk well before lapse
    risky_signup = (date.today() - timedelta(days=100)).isoformat()
    sub2 = client.post("/integrations/dc/farmer",
                       json={"dc_farmer_ref": "F2", "dc_signup_date": risky_signup}).json()
    assert sub2["at_risk"] is True

    res = client.post("/jobs/lapse-check").json()
    assert res["count"] == 1                  # only F1 (200 days) lapses
    f1 = client.get("/subscriptions").json()
    states = {s["farmer_id"]: s["state"] for s in f1}
    lapsed = [s for s in f1 if s["state"] == "lapsed"]
    assert len(lapsed) == 1


# 2 — USD-only and published-version immutability
def test_usd_only_and_immutability(client):
    pkg = client.post("/packages", json={"code": "X", "name": "X"}).json()
    bad = client.post(f"/packages/{pkg['id']}/versions",
                      json={"fee_amount": 30, "frequency": "monthly", "currency": "EUR"})
    assert bad.status_code == 400

    ver = client.post(f"/packages/{pkg['id']}/versions",
                      json={"fee_amount": 30, "frequency": "monthly"}).json()
    prod = client.post("/products", json={"name": "p", "type": "other"}).json()
    client.post(f"/versions/{ver['id']}/publish")
    # adding an item to a published version is rejected
    resp = client.post(f"/versions/{ver['id']}/items", json={"product_id": prod["id"]})
    assert resp.status_code == 400


# 6 — migration advances all active subs; PM approval enforced; events logged
def test_migration_advances_all_active(client):
    ids = _make_package(client, "STD", 20, label="v1")
    pkg_id, v1 = ids["package"], ids["version"]

    # enroll + activate two farmers on v1
    for ref in ("F1", "F2"):
        client.post("/integrations/dc/farmer", json={"dc_farmer_ref": ref})
        client.post("/integrations/dc/delivery", json={"dc_farmer_ref": ref})

    # publish a richer v2 (added service, higher fee)
    v2 = client.post(f"/packages/{pkg_id}/versions",
                     json={"fee_amount": 35, "frequency": "monthly", "label": "v2"}).json()
    client.post(f"/versions/{v2['id']}/publish")

    run = client.post("/migration-runs",
                      json={"from_version_id": v1, "to_version_id": v2["id"]}).json()

    # non-PM cannot approve
    bad = client.post(f"/migration-runs/{run['id']}/approve",
                      json={"approver": "alice", "approver_role": "analyst"})
    assert bad.status_code == 400
    # execute before approval is rejected
    assert client.post(f"/migration-runs/{run['id']}/execute").status_code == 400

    client.post(f"/migration-runs/{run['id']}/approve",
                json={"approver": "pat", "approver_role": "product_manager"})
    done = client.post(f"/migration-runs/{run['id']}/execute").json()
    assert done["affected_count"] == 2
    assert done["status"] == "completed"

    for s in client.get("/subscriptions", params={"state": "active"}).json():
        assert s["package_version_id"] == v2["id"]
        assert s["fee_amount"] == 35.0
        assert any(e["event_type"] == "migrated" and e["to_package_version_id"] == v2["id"]
                   for e in s["events"])


# 7 — one active subscription per farmer (signup is idempotent)
def test_signup_idempotent_one_subscription(client):
    _make_package(client, "STD", 20)
    a = client.post("/integrations/dc/farmer", json={"dc_farmer_ref": "F1"}).json()
    b = client.post("/integrations/dc/farmer", json={"dc_farmer_ref": "F1"}).json()
    assert a["id"] == b["id"]
    assert len(client.get("/subscriptions").json()) == 1
