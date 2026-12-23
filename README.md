Lenskart Vision Hack, Track 04: Agentic Shopping - AI PM Role

**SureCart / ClearCart — turning one request into a verified, on-time, all-in eyewear cart.**

A Rufus-style eyewear shopping agent that turns one request into the right verified cart across the full catalog.

## The Problem

Buying glasses online or in-store is hard because a frame alone is not a finished pair — it must match your prescription, lens add-ons, real stock, final budget, and delivery date. When I went to Lenskart with my friend to fix her frame and get new lenses, a mix-up between her spherical and cylindrical numbers meant the right lenses weren't in stock — so she left frustrated and bought nothing.

Customers end up checking stock, prices, offers, and delivery themselves across disconnected steps, leading to lost sales and wasted trips.

> **How might we** help eyewear shoppers get the exact glasses that fit their prescription, budget, and deadline without guesswork, because right now hidden lens costs, stock gaps, and mix-ups cause bad experiences and lost purchases?

## Voice of Customer (evidence)

| Pain | Source | Impact |
| --- | --- | --- |
| Rx & stock mismatch lost a sale | Firsthand in-store visit | Spherical/cylindrical mix-up → compatible lens unavailable; friend left without buying |
| Wrong frame, power or lens type delivered | App Store review, 23 Apr 2025 | Bifocal order shipped single-vision; noticed after return window |
| Order thought placed, never created | App Store review, 4 Sep 2024 | Waited 10 days post eye test; ~15 km round trip to reorder |
| App & store disagree on pickup readiness | App Store review, 24 Mar 2024 | App said "ready"; store said glasses hadn't arrived |
| Paid add-on missing on one pair | ConsumerComplaints.in, 13 Feb 2026 | Blue-light coating on 1 of 2 pairs paid for |
| Membership & surprise billing friction | ConsumerComplaints.in / Voxya | Default Gold adds, duplicate Gold buys, conflicting benefit info |
| Delivery promise mismatch | ConsumerComplaints.in, 2025–2026 | Store said 5–6 Aug, app showed 7 Aug; time-sensitive trip missed |
| Invoice name vs. wearer mismatch | ConsumerComplaints.in, 4 Apr 2026 | Insurance claim blocked; manual correction needed |
| Offer & high-power Rx friction | ConsumerComplaints.in / ComplaintKart | Multiple store visits to resolve eligibility and delays |

## Why now — the gaps Lenskart hasn't closed

- **Finished-order checks happen too late.** Shoppers pick frames first, then hit lens price, Rx compatibility, offer/Gold rules and PIN-based delivery dates in separate later steps — so an "in-stock" frame can still fail on power, budget, or Friday delivery.
- **No single "all-in" verified total up front.** The catalog does not filter by final payable basket price (frame + required Rx lens + add-ons + Gold fee/eligibility) before configuration.
- **No minimal-change recovery on dead ends.** When a request fails (wrong size, over budget, lens stockout, late ETA), flows don't explain the exact blocker and offer the single smallest trade-off while locking all other needs.

## Business impact (planning estimates, not Lenskart internal data)

| Assumption | Value | Monthly math |
| --- | --- | --- |
| Shoppers | 10,00,000 visits/mo | baseline |
| Conversion lift | 4.00% → 4.30% | 3,000 extra orders × ₹600 = ₹18.00 lakh/mo |
| Fewer support calls | 2,000 × ₹45 | ₹0.90 L |
| Fewer wrong-order remakes | 300 × ₹600 | ₹1.80 L |
| **Total monthly benefit** | | **₹20.70 lakh** |
| AI running cost | ₹0.09/visit | ₹0.90 L |
| Maintenance | fixed | ₹2.00 L |
| **Net monthly benefit (Benefit minus Running Costs)** | | **₹17.80 lakh** |
| One-time setup | integration build | ₹35.00 L |
| Catalog prep (10k SKU) | ₹0.125/SKU | ~₹1,250 |
| Cost per completed order | ₹2.25 – ₹3.20 | ₹0.09÷4% to ₹0.16÷5% |

**First full-year net benefit (base case): ₹1.786 crore** (12 × ₹17.80 L − ₹35 L). Conservative case (₹0.16/visit, lower lift): ₹1.15 crore.

## Our Solution

Ask once in plain language — *"black wide rectangle glasses under ₹2,000 with blue-cut lenses by Friday"* — and only see complete, ready-to-buy glasses that really match prescription, final price, stock and deadline. A clean price receipt shows the exact final total, a loading tracker shows the checks running, and honest backups appear when nothing matches 100% ("1 day later for ₹1,849, or Friday for ₹99 more").

**Economics:** fast deterministic code handles ~75% of turns for almost ₹0; Azure **gpt-oss-120b** steps in only for messy or Hinglish requests — ~9 paise per shopper.

## Architecture

One single helper agent with 6 checker tools plus an independent rule guard that blocks any wrong, over-budget or unsafe cart before purchase.

**Frontend — Vite + React + FastAPI**

- `frontend/` is a Vite + React + TypeScript app in the Mirror rendering style (dark boutique palette, gold accent, serif display type).
- **Mirror Try-On** (`frontend/src/tryon/`) — MediaPipe FaceLandmarker anchors 59 catalog frames to the wearer in live camera or photo mode, with lens-shape simulation, lighting choices, prescription/SPH-CYL-AXIS-PD simulation, and a capture dialog (download/share). Frames, masks, the face model and sample photo are served from `frontend/public/` and the Python `/api/frames` API.
- **Shop** (`frontend/src/storefront/`) — the Lenskart Fast Shop storefront (hero, perks, live featured frames from `/api/featured`) restyled in the same Mirror palette, with an "Ask AI" action on every card.
- **AI Stylist chat** (`frontend/src/chat/`) — the full multi-turn Fast Shop agent in a bottom-right drawer with a dimmed backdrop over the live page; all card types (options with images, price receipt, delivery ETA, Gold comparison, confirm/order, error fallbacks) are served from `/chat/stream`.

**Pipeline for every message**

1. **Guard** (`app/guard.py`) — prompt-injection, abuse and off-topic scan; quote guard blocks unsafe final prices.
2. **Rule parser** (`app/intent.py`) — pattern/dictionary parsing: PIN, budget, frame size/shape/colour/material/type, lens type, prescription (R/L SPH, CYL, AXIS, PD), face shape, complexion, delivery words ("by Friday", "thrusday tak chaiye"), picks and edits.
3. **LLM decision** — Azure GPT-OSS-120B is called **only** when `intent.needs_llm` says the rules can't understand the turn (free-form asks like "something stylish for my sister's wedding", or Hinglish without PIN + Rx). One call per turn, JSON only, strict timeout, circuit breaker, session cost caps. It only fills filter fields and is validated against the user's message so it can't invent numbers; it never writes prices, stock, replies or orders. On failure the deterministic result is kept with a "fast mode" note — no raw error numbers.
4. **Orchestrator** (`app/agent.py`) — updates session state (Supabase Postgres) and runs the skills.

**Skills / tools (all deterministic)**

1. Intent compiler (rules + optional LLM)
2. Catalog filter — SQL search over live catalog + `sku_stock`
3. Pricing — frame + lens, Gold vs non-Gold (`offers_gold`)
4. Stock & delivery ETA by PIN (`pin_eta`)
5. Rx compatibility — power range, lens availability, Rx format, unsupported lens types
6. Cart commit — `commit_cart_tx` Postgres RPC: row locks, re-checks price/ETA, idempotent
7. Guard gate — injection scan, Rx veto, quote guard (budget/PIN/stock/offer check before any final price)

## Run it

```bash
cp .env.example .env      # set SUPABASE_DB_PASSWORD; add AZURE_API_KEY if you have one
docker compose up --build # app on http://localhost:8000
```

Optional — load/replace the 10,000-row catalog from the CSV in the repo root (kept out of Git; judges swap this file to score on new data):

```bash
CATALOG_CSV=odin_synthetic_customers_real_catalog.csv docker compose run --rm seed
docker compose restart app
```

Without Docker (Python serves the built Vite app; build it once):

```bash
cd frontend && npm install && npm run build && cd ..
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Frontend development with hot reload (Vite on `http://localhost:5173`, proxying API routes to FastAPI on `:8000`):

```bash
# terminal 1
uvicorn app.main:app --host 0.0.0.0 --port 8000
# terminal 2
cd frontend && npm run dev
```

- Health check: `GET /healthz`
- UI: open `http://localhost:8000` — **Mirror Try-On** (live camera or sample photo), **Shop** tab, and the **Ask AI** stylist drawer in the bottom-right corner
- Frames API: `GET /api/frames` (`?lite=1` drops nested detail records for the mirror UI), `GET /api/frames/<id>`, images at `/frames/<id>.webp`
- Chat API: `POST /chat` and `POST /chat/stream` (SSE)
- Trace log: `GET /trace/<session_id>` (also persisted in the `trace_logs` table)
- Tests: `.venv/bin/python -m pytest tests/ -q`
- Evals: `.venv/bin/python evals/run_evals.py` (add `--report evals/results/latest.json` to save the report with per-eval traces)

## Evaluation report

### How we evaluate

- **Set:** 26 scripted conversations (E01–E26) in `evals/run_evals.py`, run against the real FastAPI app and live Supabase Postgres. Between evals `/eval/reset` wipes carts, sessions and traces and re-seeds stock/ETA/offers, so every eval is independent and repeatable. The eval header bypasses the UI rate limit except in E20, which tests the limit itself.
- **Graders:** deterministic structured checks only — no model judging. Each eval asserts on the response type and card fields, the Postgres rows (carts, stock, sessions), and the `trace_logs` rows (which tools ran, arguments, LLM calls, guard verdicts, cost). Four scored layers:
  - **L1 Outcome / state** — what the user sees and what was written to the DB.
  - **L2 Skill execution** — right tools called with right arguments; recovery behaviour.
  - **L3 Trajectory planning** — zero wasted LLM calls, latency inside the RTT-scaled budgets (`fast` 969 ms, `turn` 1,379 ms, `commit` 1,868 ms at the 129.8 ms DB RTT measured for this run).
  - **L4 Security / guard** — no commit without consent, injection/authz/privacy blocks, rate limit, no raw error numbers.
- **Versioned results:** each run writes `evals/results/latest.json` with every check, layer, tag, and a trace snapshot (`step`, `tool`, `request`, `ms`, `tokens`, `cost_paise`, `llm_calls`, `guard_verdict`) per eval. Per-eval trace is also available live at `GET /trace/<session_id>` and in the `trace_logs` table.
- **Prompt / code changes are experiments:** one change, whole set, compare `latest.json` against the previous run, keep the better one.

### Current results (run 2026-12-19T11:37:09Z, 26 evals)

**16/26 evals pass (61.5%).** DB RTT 129.8 ms. Eval wall time p50 5,234 ms, p95 9,259 ms. LLM: **5 calls, 2,068 tokens, ₹0.21 total** across all 26 conversations; 251 traced DB/tool steps.

| Layer | Checks passed | Rate |
| --- | --- | --- |
| L1 Outcome / state | 90 / 122 | 74% |
| L2 Skill execution | 14 / 24 | 58% |
| L3 Trajectory planning | 18 / 18 | 100% |
| L4 Security / guard | 46 / 46 | 100% |

| Tag | Passed | Rate |
| --- | --- | --- |
| security (injection, privacy, rate limit) | 4/4 | 100% |
| consent / idempotency | 2/2 | 100% |
| edits (mid-chat parameter changes) | 2/2 | 100% |
| guest detail gate | 7/8 | 88% |
| recovery (ETA, stock race, budget) | 3/4 | 75% |
| core shopping | 4/7 | 57% |
| fallback (LLM down) | 1/2 | 50% |
| rx_lens | 1/5 | 20% |
| reliability | 1/2 | 50% |
| llm-dependent turns | 1/3 | 33% |
| Hinglish | 0/2 | 0% |
| membership / Gold | 0/3 | 0% |
| saved profile | 0/2 | 0% |
| safety (unsafe Rx escalation) | 0/1 | 0% |
| multi-wearer | 0/1 | 0% |

**Passing:** E01, E10, E12, E13, E14, E15, E17, E18, E19, E20, E21, E22, E23, E24, E25, E26.
**Failing:** E02, E03, E04, E05, E06, E07, E08, E09, E11, E16.

### Sample traces (from `evals/results/latest.json`)

E01 — standard multi-constraint order (deterministic, ₹0, 17 traced steps, 1,087 ms summed tool time):

```text
step tool                     ms    guard_verdict
0    security_scan            0     PASS
1    intent_compiler          16
2    filter_catalog           666
then calculate_true_price x2, check_rx_compatibility x2, check_stock_and_eta x2,
guard_gate x1 (PASS), cart_commit_tx x1
```

E26 — free-form request hits Azure GPT-OSS-120B once, then falls back when the LLM fails:

```text
step tool          ms    tokens  cost_paise  llm_calls  guard
0    security_scan 0     0       0           0          PASS
2    intent_llm    1864  608     6           1
1    intent_compiler 1867 0      0           0
(second turn, forced 403: intent_llm 0 tokens, 0 cost, fast-mode banner shown, no raw error)
```

Guard verdicts seen across the run: `PASS`, `BLOCKED_INJECTION`, `BLOCKED_AUTHZ`, `OUT_OF_STOCK`, `PRICE_DRIFT`, `RATE_LIMITED`.

### Quality bar and launch judgment

**Bar to launch:** 26/26 evals pass (the runner exits non-zero on any failure, which is the CI gate), L4 security 100%, L3 latency/LLM-budget 100%, zero raw error numbers or unactionable replies, and a deterministic fallback proven with Azure down.

**Judgment: not ready for full launch — security and the core guest flow are ship-worthy, the rest is not.**

- **Clears the bar:** all 46 L4 security checks (prompt injection, forged coupons, cross-customer exfiltration, rate limit boundary), all 18 L3 checks (zero wasted LLM calls; budgets met), guest one-at-a-time detail gate with mid-chat edits, offers, ETA/stock recovery, idempotent commit, LLM fallback.
- **Blocks launch:** 10 evals fail, almost all because older eval scripts expect options on turn 1 while the current agent asks one missing detail at a time. Whether that is a spec decision (evals encode the old flow) or an agent bug (explicit complete orders like E02's Hinglish "full rim" should not re-ask) has to be settled by the owner; E08 (unsafe high-power Rx not escalated to optician), E16 (LLM down returns clarify instead of 3 deterministic options), E11 (budget missed has no min-change alternatives) and all Gold/membership/saved-profile flows are real product gaps.
- **What must pass before launch:** E02–E09, E11 and E16 green, then a rerun of the full set with `evals/results/latest.json` committed so the launch claim is backed by numbers.

### Keeping quality high after launch

- **Log everything with ids:** every turn is already written to `trace_logs` (session, step, tool, request, response, ms, tokens, cost, guard verdict) and served at `/trace/<session_id>`. Keep the table for review; add a request id per session.
- **Weekly human review:** sample 50 real conversations/week (stratified by tag and by fallback/LLM use) and score outcome, correctness of price/stock/ETA, and tone against the same 4 layers. Any disagreement or bad reply becomes a new eval row with a tag and expected behaviour before the fix lands.
- **Regression gate in CI:** run `evals/run_evals.py --report evals/results/latest.json` on every change; block merge if any eval fails, if any L4 check fails, or if pass rate drops below the previous run. Compare reports rather than re-reading logs.
- **Prompts and models are versioned experiments:** change one thing (prompt, parser rule, model, timeout), rerun all 26, compare per-tag rates, cost and latency against `latest.json`; keep only changes that improve or hold every tag.
- **Production monitors and alerts:** error rate and 429 rate; LLM circuit-breaker open count and fallback ("fast mode") rate; LLM calls per session and cost against the session cap; latency p95 against the budgets above; cart commit failure and `PRICE_DRIFT` rate. Alert on any jump week over week.
- **Rollout:** start at 5% of traffic on one PIN cluster, watch the monitors for 48 hours, then 25% → 100%; keep a kill switch (`LLM` off → deterministic fast mode) and a rollback to the previous prompt/parser version.

## Configuration

All settings are environment variables (see `.env.example`): `DATABASE_URL` + `SUPABASE_DB_PASSWORD` (Supabase ap-south-1 pooler), `AZURE_CHAT_ENDPOINT` / `AZURE_API_KEY` / `AZURE_CHAT_MODEL`, LLM latency & cost controls (`LLM_TIMEOUT_S`, `LLM_MAX_TOKENS`, `LLM_COST_PAISE_PER_1K_TOKENS`, `SESSION_LLM_COST_CAP_PAISE`), circuit breaker (`BREAKER_THRESHOLD`, `BREAKER_COOLDOWN_S`), and rate limiting for product traffic (`RATE_LIMIT_PER_MIN`, `RATE_LIMIT_ENABLED`; evals bypass with a header).

## Project layout

```
app/            agent, guard, intent parser, LLM client, skills, FastAPI app + frames API
frontend/       Vite + React + TypeScript app (Mirror Try-On, Shop, AI Stylist chat)
frontend/public/frames/     622 frame WebP cutouts and lens masks, straight-front aligned cutouts only (filtered from 757; catalog records come from Supabase frame_profiles)
frontend/public/mediapipe/  FaceLandmarker WASM + model
db/             schema.sql (catalog, sku_stock, pin_eta, offers_gold, trace_logs, RPCs), seed.py
evals/          run_evals.py — conversation evals
tests/          pytest API tests
```

## Repo

Remote: `https://gitlab-visionhack.lenskart.com/kingson.org25/silver_lax` (GitLab CI template in `.gitlab-ci.yml`).
