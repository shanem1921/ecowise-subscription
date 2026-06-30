# EcoImpact — Phase 1 Reference Implementation

A runnable backend for **Phase 1 (Catalog & Subscriptions)** of the EcoImpact
Products & Services platform: the offerings catalog, versioned region/segment
packages, the farmer registry, the eligible→active subscription lifecycle, and
Product-Manager-approved package migration. Built to the Phase 1 spec, with the
structure to extend into Phase 2 (billing/settlement) and Phase 3 (accounting).

**No money moves in Phase 1** — this layer defines what is offered and who is
enrolled.

## Stack
- **FastAPI** — HTTP API
- **SQLAlchemy 2.0** — ORM
- **SQLite** — zero-setup default (swap via `ECOIMPACT_DB`, e.g. a Postgres URL)
- **Pydantic v2** — request validation
- **pytest** — acceptance tests

## Run

```bash
pip install -r requirements.txt
uvicorn app.main:app --reload      # API at http://127.0.0.1:8000  (docs at /docs)
python -m app.seed                 # seed a catalog + run a full enrol→activate→migrate demo
pytest -q                          # run the acceptance suite
```

**Dashboard:** with the server running, open `http://127.0.0.1:8000/` for the Ops Console —
an enrollment-funnel overview (eligible → active → dropped, with at-risk flagged), a
filterable subscriptions table with lifecycle actions, the package/version catalog, a
migration runner (create → PM-approve → migrate all), and a Simulate panel to generate
Direct Connect signup/delivery events. The dashboard calls the live API and falls back to
sample data if the API isn't reachable, so the file also previews standalone.

## Layout

```
app/
  database.py   engine/session/Base (SQLite by default)
  enums.py      domain enums + constants (USD-only, 180d lapse, 90d at-risk, PM role)
  models.py     ORM models for all Phase 1 entities
  schemas.py    Pydantic request bodies
  services.py   domain logic — enrolment, lifecycle, lapse, migration (the core)
  main.py       FastAPI routes (the API surface)
  seed.py       runnable demo
tests/
  test_phase1.py  end-to-end tests mapped to the spec acceptance criteria
```

## Domain rules enforced
- **USD only** for package fees and subscriptions (non-USD rejected).
- **Immutable published versions** — items cannot be added once published; evolve by publishing a new version.
- **Enrolment by region/segment** — a Direct Connect signup resolves a package via the highest-priority matching `package_assignment_rule` (null fields are wildcards), creating an `eligible` subscription on the package's current version. Signup is idempotent (one active subscription per farmer).
- **Activation on first delivery** — the delivery webhook flips `eligible → active` and stamps the activation date; replays are idempotent.
- **Lapse / at-risk** — eligible-and-undelivered lapses after 180 days; an `at_risk` flag (derived) appears after 90 days.
- **Migration** — a `migration_run` advances all active subscriptions from one version to the next, updates the fee, logs a `migrated` event per subscription, and fires an SMS stub. Approval is restricted to the Product Manager role; execution requires approval.
- **Append-only audit** — every lifecycle change and migration writes a `subscription_event`.

## API surface (summary)
- `POST /vendors`, `POST /products`, `GET /products`
- `POST /packages`, `POST /packages/{id}/versions`, `POST /versions/{id}/items`, `POST /versions/{id}/publish`, `GET /packages/{id}`
- `POST /assignment-rules`, `GET /assignment-rules`
- `POST /integrations/dc/farmer` (signup), `POST /integrations/dc/delivery` (first delivery)
- `GET /subscriptions`, `GET /subscriptions/{id}`, `POST /subscriptions/{id}/{suspend|resume|cancel}`
- `POST /jobs/lapse-check`
- `POST /migration-runs`, `POST /migration-runs/{id}/approve`, `POST /migration-runs/{id}/execute`

## Notes for Phases 2 & 3
- The `subscription_event` log is designed to also feed Phase 3's accounting amendments.
- SMS notifications are stubbed in `services.NOTIFICATIONS`; Phase 2/3 route these through Direct Connect.
- Version-pointer fields (`package.current_version_id`, `package_version.supersedes_version_id`) are stored as logical UUID references to keep SQLite create-table ordering simple; add DB-level FKs if moving to Postgres.
- Phase 2 adds billing/subsidy/settlement against Direct Connect credits; Phase 3 adds the double-entry books and P&L. Both extend these models rather than replace them.

## Phase 2 — Billing, funding, settlement & fulfillment

Phase 2 extends the same models and adds the money flow. Direct Connect is mocked by
`DCCreditAccount` (the farmer's margin-credit balance) so the flow runs end to end.

Rules enforced:
- **Monthly billing, in advance** — `POST /billing/run` charges every active subscription once per month (idempotent per month).
- **Per-scope subsidy (Approach B)** — `subsidy_per_farmer = support_pool ÷ active_population`, computed per region; equal dollar buy-down; capped at gross (net never negative); surplus rolls forward.
- **Settlement against credits** — deducts `net_fee + arrears` from the farmer's credit balance; shortfalls carry as `arrears_balance` and recover from later credits.
- **Two missed seasons cancels** — `POST /jobs/season-cancellation` cancels actives with no delivery across two consecutive completed crop seasons and writes off arrears (an EcoImpact cost).
- **Vendor costs** — captured per-period or per-delivery (delivery basis requires a fulfillment).

New endpoints: `/financiers`, `/support-commitments`, `/integrations/dc/delivery-credit`,
`/credit-accounts`, `/billing/run`, `/billing/latest`, `/jobs/season-cancellation`,
`/crop-seasons`, `/fulfillments`, `/fulfillments/{id}/deliver`, `/vendor-costs`.

The dashboard gains a **Billing & settlement** panel (gross/subsidy/net/settled/arrears,
per-scope subsidy, and a charges table) plus Simulate controls to add sponsor support,
deliver cocoa with credit, and run a monthly billing cycle. Tests: `tests/test_phase2.py`.

## Phase 3 — Accounting, FX & P&L

Phase 3 turns Phase 2 events into a USD double-entry journal and produces the P&L.

Rules enforced:
- **Component-level double-entry** — every posting balances (debits = credits); posting is idempotent per source so a re-run never double-books.
- **Posting rules** — charge → Dr DC credit clearing + Dr Deferred support / Cr Service revenue + Cr Support revenue; settlement → Dr Cash / Cr DC credit clearing; vendor cost → Dr Cost of services (FX-converted) / Cr Vendor payable; commission → Dr Provider receivable / Cr Commission revenue; write-off → Dr Arrears write-off / Cr DC credit clearing; financier transfer → Dr Cash / Cr Deferred support.
- **FX on the cost side** — local-currency vendor costs convert to USD at the rate on the incurred date (`/fx-rates`); a missing rate is rejected.
- **Deferred support** — financier funds arrive upfront as a liability and are drawn down to support revenue as subsidy is recognised.
- **Gross / net presentation** — same operating result; gross shows support as revenue, net offsets it against cost. Switchable via `/revenue-presentation` or a `presentation` query param — a reporting transform, not a re-posting.

New endpoints: `/fx-rates`, `/support-funding`, `/provider-commissions`,
`/accounting/post-billing-run/{id}`, `/accounting/post-vendor-cost/{id}`,
`/accounting/write-off`, `/revenue-presentation`, `/reports/pnl`, `/accounting/journal`.

The dashboard gains a **Profit & loss** panel with a gross/net toggle, the statement,
per-financier support utilisation, and a "Post billing to books" button. Tests: `tests/test_phase3.py`.
