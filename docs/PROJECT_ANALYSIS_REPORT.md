# Project Analysis Report — Adrenalin Deal Desk Calculator

**Date:** 23 November 2026 (second full analysis; the first was 21 November)
**Branch analysed:** `feature/security-hardening` at commit `3575a2a` ("development of APPROVAL and LOGIN page"), plus 39 files with uncommitted changes and 7 new untracked files
**Scope:** the whole repository: backend, frontend, tests, docs and the untracked `HUBSPOT/` folder. Code was read, tests and lint were run, and the database was queried read-only. No code was changed for this report.

---

## 1. Summary

The project has moved a long way since 21 November:

- **Access control:** almost every API endpoint now requires a signed-in user with the right permission. On 21 November about 90 endpoints were open.
- **Approval inbox:** a new inbox, a decision panel and a route timeline are built.
- **Login and branding:** the login page and Adrenalin branding are updated.
- **Frontend permissions:** routes check permissions, and users without access see a 403 page.
- **HubSpot:** the app now reads live HubSpot data, with no invented fallback values.
- **CRM pricing mapping:** a new service maps HubSpot deal fields onto pricing dimensions.

**It is still not ready for production.** Four things block it:

1. **Anyone can still act as any user.** The backend accepts an `X-User-Id` header *without a token*, and this is on by default. Every new permission check can be bypassed by sending `X-User-Id: <admin's id>`.
2. **The JWT secret still falls back to a value written in the code**, so tokens can be forged if `JWT_SECRET_KEY` is not set.
3. **98 backend tests now fail.** They call the API without a user and get *401 Not signed in*. The application isn't broken, but the pricing, export, multi-region and proposal API tests are no longer verifying anything.
4. **`python-multipart` is still missing from `requirements.txt`.** A fresh install fails to start because of the attachment upload endpoint.

| Area | 21 Nov | 23 Nov | Notes |
|---|---|---|---|
| Pricing correctness | Good | Good | Engine unchanged; CRM mapping calls the real engine |
| Access control (API) | Poor | **Fair** | Checks are in place, but the `X-User-Id` header bypasses them |
| Access control (UI) | Poor | Good | Sign-in guard and permission-based route guard with a 403 page |
| HubSpot integration | Poor | Good | Live data, rate-limited, no hardcoded fallbacks |
| Test suite health | Good | **Poor** | 98 backend failures (tests not updated for auth) |
| Lint | Fails (37) | Fails (41) | |
| Maintainability | Fair | Fair | Large files are growing (HubSpotImportPage is now 2,031 lines) |

---

## 2. What the application does

The proposal lifecycle runs across these pages:

| Step | Page | Route |
|---|---|---|
| Masters | Catalogue, Packs, Rate Cards | `/catalogue`, `/packs`, `/rate-cards` |
| ① | Import from HubSpot | `/proposals/import` |
| ② | Configurator (base pricing) | `/calculator` |
| ③ | Pricing & Discounts | `/pricing-discounts` |
| ④ | Proposal Content | `/proposals/content` |
| ⑤ | Summary + DOCX/PDF export | `/proposals` |
| ⑥ | Review & Submit | `/proposals/review` |
| — | Approval Inbox | `/approvals` |
| — | Admin (users, roles, workflow, notifications) | `/admin` |
| — | Sign-in | `/login` |

This matches the flow in the v3.1 prototype ("Pricing & Proposal Studio — Prototype v3.1").

---

## 3. Architecture

### 3.1 Stack

| Layer | Technology |
|---|---|
| Backend | Python 3.12, FastAPI 0.143, SQLAlchemy 2.1, Alembic, psycopg 3, PostgreSQL (Neon) |
| Auth | bcrypt + PyJWT (HS256, 8-hour tokens); role → permission matrix stored in the database |
| Documents | python-docx (DOCX template), PyMuPDF (PDF) |
| CRM | HubSpot private app token; CRM v3 objects, v4 associations, batch reads |
| Frontend | React 19, Vite 8, Tailwind 4, React Router 7, axios, react-hook-form + zod |
| Tests | pytest (44 files), Vitest (26 files), Playwright (6 specs) |

### 3.2 Size

| Item | Count |
|---|---|
| Backend Python (app) | about 27,100 lines |
| Frontend JS/JSX (excluding tests) | about 30,300 lines |
| API endpoints | 155 across 12 routers (new: `/api/approvals`) |
| Database tables | 49 |
| Alembic migrations | 17 |
| Reports in `docs/` | 26 |

### 3.3 Backend layers

Routes call services, which call models. Domain errors are mapped to HTTP codes in `api/errors.py`. The services that hold the logic:

| Service | Role |
|---|---|
| `pricing_engine.py` | Decimal pricing: subscription, services, discounts, FX, snapshots (unchanged) |
| `proposal_workflow_service.py` | Content, readiness, approval route, submit, decide, recall |
| `approval_inbox_service.py` (new) | Inbox: what waits for the signed-in user; regional Business Head scoping |
| `hubspot_service.py` | Live HubSpot provider (rate limiter, retries, v4 associations, batch reads, label lookup) and import into proposals |
| `hubspot_mapping_service.py` (new) | Maps CRM fields to pricing dimensions and runs the engine with a CRM comparison |
| `permission_service.py` | Permission codes, role grants, `require_permission` / `require_any_permission` |
| `proposal_export_service.py` | DOCX/PDF export (2,130 lines) |

### 3.4 Pricing engine

No changes since the last report. It is still the strongest part of the code:

- All money uses `Decimal`, with explicit named errors.
- Rate-card lookup needs exactly one match across all six dimensions.
- FX uses dated rates, with a flagged fallback to the inverse rate.
- Base pricing (Page 4) is read-only. Discounted pricing (Page 5) saves atomically.

Two remaining notes:

- **FX date:** FX defaults to today's date, so recalculating later can change the converted totals.
- **Missing contract term:** when no term is stored, the engine assumes 12 months (`pricing_engine.py:464`). HubSpot imports now leave the term empty for the user to enter, so a proposal calculated *before* the term is entered is silently priced for one year. The UI requires the term before calculating, but the API does not.

---

## 4. Security

### 4.1 What improved

- **Per-endpoint checks:** all 33 masters, 18 rates, 14 catalogue and 12 packs endpoints have them (read: `proposal.view` or `admin.masters`; write: `admin.masters`). So do customers and deals (`proposal.edit_configurator`) and 27 of the 29 proposal endpoints.
- **Submit, decide and recall** now use the signed-in user only. Request-body `acting_user_id` and the "default to user 1" fallbacks are gone. Recall is limited to the submitter.
- **HubSpot endpoints** require a user who can view proposals or import deals.
- **Frontend:** `RequireAuth` blocks every page without a session, and blocks pages the user's permissions don't cover with a 403 screen.

### 4.2 Remaining findings (most severe first)

| # | Severity | Finding | Where |
|---|---|---|---|
| S1 | **Critical** | `X-User-Id` header accepted without a token by default (`DEALDESK_ALLOW_USER_ID_HEADER` defaults to `true`). Any client can claim any user id, admin included, and pass every permission check. | `permission_service.py:118` |
| S2 | **High** | JWT secret falls back to a value written in the code when `JWT_SECRET_KEY` is unset. Anyone who reads the repo can forge tokens. | `authentication.py:18` |
| S3 | **High** | `allow_bootstrap=True` on non-admin routes (catalogue, masters, rates, packs, customers, deals). Whenever no active admin exists (fresh database, or the last admin deactivated), **all** of those endpoints are open to anyone, including writes. Bootstrap should only open the admin screens. | route files, `permission_service.require_*` |
| S4 | Medium | `proposal.edit_discounts` is defined and shown in the Admin matrix but **never enforced**. Discount changes go through line-item and country PATCH, which check `proposal.edit_configurator`. A role given discounts only cannot change discounts, and a role given configurator only can. | `routes/proposals.py` |
| S5 | Medium | `POST /integrations/hubspot/proposals/{id}/calculate-crm` needs only `proposal.view` (or `import_hubspot`). Yet it **writes**: it sets the customer's tier (customer-wide, so other proposals of the same customer are affected), the primary country's deployment model, pricing model and headcount, then saves a calculation snapshot. There is no draft-status check, so a view-only role (CFO, CCXO) can change an approved proposal's inputs. | `routes/hubspot.py:356`, `hubspot_mapping_service.py:672` |
| S6 | Medium | `GET /integrations/hubspot/proposals/{id}` has **no auth**. It returns the customer name, deal and contact names, emails and phones for any proposal id. | `routes/hubspot.py:205` |
| S7 | Low | `POST /proposals/{id}/calculate` needs only `proposal.view` but saves a snapshot and line amounts. | `routes/proposals.py` |
| S8 | Low | No rate limit or lockout on `/auth/login`. | `routes/auth.py` |
| S9 | Low | Several 500 handlers return `str(exc)` to the client (proposals decision/recall/upload, `calculate-crm`). | routes |
| S10 | Low | `session.js` grants a built-in permission set when `MODE === 'test'`. That's test scaffolding inside production code; tests should mock it instead. | `frontend/src/auth/session.js` |
| S11 | Low | `GET /admin/meta` has no auth (role names and merge fields only). | `routes/admin.py` |
| S12 | Info | `HUBSPOT/HUBSPOT/.env` holds a live HubSpot token. It's git-ignored (verified), but the folder around it isn't. `backend/.env` holds the same token; keep both out of commits. | |

---

## 5. Correctness findings

### 5.1 New CRM → pricing mapping (`hubspot_mapping_service.py`)

Its docstring promises "no silent defaulting", but several code paths guess:

| # | Finding | Impact |
|---|---|---|
| M1 | `HEADCOUNT_SEGMENT_MAP` is hardcoded and **its ranges don't match HubSpot**. HubSpot's options (read live) are `M1 (upto 1000)`, `M2 (1001 to 5000)`, `M3 (5001 to 10000)`, `M4 (10000+)`; the map says 1001–2500, 2501–5000, 5000+. It also maps **M1 (smallest) → "Tier 1"**. In the v3.1 prototype Tier 1 is *Enterprise* (largest). There is no "Tier 4" in the database (only Tier 1–3). | Wrong customer tier, so wrong rate card row and wrong price |
| M2 | If no tier matches, it falls back to "any tier whose name contains the first 4 characters of the segment". | Arbitrary tier chosen silently |
| M3 | Tier by employee count uses `employee_min`/`employee_max`, but the database has Tier 1 = 0–unbounded and Tier 2/3 = 0–0. Every headcount matches **Tier 1**. | The tier masters need real ranges, or this path should be removed |
| M4 | `map_pricing_model` falls back to **the first active pricing model** allowed for the deployment model when none is given. | Silent guess of the pricing model |
| M5 | `HOSTING_MODEL_MAP` is hardcoded with substring matching ("public" inside any label → shared cloud). HubSpot's own option values (`Public Cloud`, `Private Cloud`, `On-Premise`) are stable keys and could be mapped as configuration. | Fragile; conflicts with the no-hardcode rule |
| M6 | The comparison block falls back to `"USD"` when the proposal has no currency. | Minor |

### 5.2 Still open from the first report

| # | Finding |
|---|---|
| C1 | FX uses today's date by default (see 3.4). |
| C2 | `contract_term_months` empty → engine assumes 12 months (see 3.4). |
| C3 | The attachment upload endpoint is `async` but uses a synchronous DB session, which blocks the event loop during the upload. |

### 5.3 Resolved since the first report

- **HubSpot fallbacks removed:** no country/currency/user fallbacks, no 36-month/500-headcount defaults, no fake contact emails.
- **Approved proposals protected:** an import can no longer overwrite a submitted or approved proposal.
- **Exact country matching:** a search for "US" no longer matches Australia.
- **No more acting user 1:** submit, decide and recall no longer default to user 1.

---

## 6. Tests, lint and build (run 23 November 2026)

| Suite | Result |
|---|---|
| Backend pytest | **671 passed, 98 failed, 67 skipped** (3 min 12 s) |
| Frontend Vitest (`--maxWorkers=2`) | **26 files, 219 tests, all passed** |
| Frontend ESLint | **41 errors, 2 warnings** (was 37) |
| Production build / Playwright | Not run |

**Backend failures by file**, all with the same cause (`401 Not signed in`: the tests send no user and the routes now require one):

| File | Failed |
|---|---|
| `test_workbook_pricing.py` | 32 |
| `test_proposal_export.py` | 19 |
| `test_proposal_apis.py` | 17 |
| `test_multi_region_pricing.py` | 9 |
| `test_base_pricing_and_contract_term.py` | 8 |
| `test_country_overall_discounts.py` | 6 |
| `test_pricing_engine.py` | 3 |
| `test_phase_e_engine_rules.py` | 3 |
| `test_hubspot_and_workflow.py` | 1 |

**Fix:** give the shared test client a signed-in user with the needed permissions in `tests/conftest.py`. One fixture would make these 98 tests meaningful again. The 67 skipped tests are PostgreSQL integration tests, which need `TEST_DATABASE_URL`.

**Lint (41 errors):** 28 `no-unused-vars`, 7 `react-refresh/only-export-components`, 4 `react-hooks/set-state-in-effect`, 1 `react-hooks/immutability`, 1 `no-empty`, plus 2 `exhaustive-deps` warnings.

**Dependencies:** `python-multipart` is still missing from `requirements.txt` (it's installed in the local `backend/env` only).

**Frontend test note:** the full Vitest run at default parallelism produces random timeouts (a different handful of tests each run); with `--maxWorkers=2` it passes consistently.

---

## 7. HubSpot integration (current state)

| Aspect | State |
|---|---|
| Mode | Live (`HUBSPOT_ACCESS_TOKEN` set in `backend/.env`); built-in demo deals when the token is absent |
| Reads | Deal search (deal name, deal id, company name), deal + company + contacts + line items, pipeline/stage labels, owner names, option labels, region/sub-region lists |
| Robustness | Rate limiter (default 8/s), Retry-After on 429, backoff on 5xx and network errors, metadata cache (10 min) |
| Import | Exact country/currency match against masters; draft or returned proposals only; contacts need name and email |
| Stage rule | `HUBSPOT_IMPORT_STAGE_IDS=decisionmakerboughtin,3425479383` (P3 of both pipelines) in `.env` |
| Live data | 3 deals; country/region/sub-region are empty on all of them, so the user picks the country on the review screen |
| Open | `calculate-crm` permission and write behaviour (S5); unauthenticated status endpoint (S6); mapping guesses (M1–M5) |

---

## 8. Maintainability

- **Large files are growing:** `RateCardPage.jsx` (2,793 lines), `ProposalContentPage.jsx` (about 2,200), `proposal_export_service.py` (2,130), `HubSpotImportPage.jsx` (2,031, up from 1,879) and `hubspot_service.py` (1,554).
- **Duplicated permission rules:** the frontend route rules list (`RequireAuth.jsx`) repeats the backend's route-to-permission choices by hand. The two can drift apart.
- **Dead code:** `services/authorization.py` (unused six-role matrix) is still present.
- **Models changed for tests:** IDs now use `Integer().with_variant(BigInteger, "postgresql")` so the tests can use SQLite. That doesn't change PostgreSQL (no migration needed), but it's test convenience inside the models.
- **Two contributors:** commits come from two authors and the working tree holds large uncommitted changes from both. A stash named "Backup HubSpot development before ui-font integration" also exists. Committing in smaller pieces would reduce the risk of losing work.

---

## 9. Recommendations (prioritised)

### Priority 1 — blockers
1. Default `DEALDESK_ALLOW_USER_ID_HEADER` to **false**, and enable it only in local development (S1).
2. Make `JWT_SECRET_KEY` required at startup (S2).
3. Limit bootstrap mode to the Admin routes (S3).
4. Add a signed-in test user to `conftest.py` so the 98 failing tests verify pricing again.
5. Add `python-multipart` to `requirements.txt`.

### Priority 2 — correctness and access
6. Enforce `proposal.edit_discounts` on discount edits (S4).
7. `calculate-crm`: require `proposal.edit_configurator`, refuse non-draft proposals, and don't change the customer-wide tier (S5).
8. Protect `GET /integrations/hubspot/proposals/{id}` with `proposal.view` (S6).
9. Replace the CRM mapping guesses (M1–M5) with configuration: map HubSpot option values to tier, deployment and pricing model in Admin. Fix the tier employee ranges in the masters.
10. Make the API reject a calculation when the contract term is empty, instead of assuming 12 months.

### Priority 3 — quality
11. Fix the 41 lint errors, and add CI (pytest + vitest + eslint + build).
12. Rate-limit `/auth/login`, and stop returning exception text in 500 responses.
13. Move the test-only permission set out of `session.js`.
14. Split the largest pages and services. Delete `authorization.py`.
15. Commit the current work in reviewed pieces.

---

## 10. Strengths

- **Pricing engine:** careful, Decimal-based and well tested, at least when the tests can sign in.
- **Permissions as data:** the matrix is stored in the database, editable in Admin, and now applied across the API and the UI.
- **Approval workflow:** a complete route (commercial breaches, then BH L1, then Legal, then CFO) with regional scoping, an inbox, a timeline and notifications.
- **HubSpot integration:** robust and honest about missing data.
- **Frontend tests:** a broad suite with good fixtures.
