# PLAN — SureCart agent (Track 04, Agentic Shopping)

## Goal and users

SureCart turns one plain-language (English or Hinglish) eyewear request into a verified,
all-in cart across the Lenskart catalog, then places the order only after the shopper confirms.

- **Users:** hackathon judges running the 20 eval conversations and a shopper testing the
  chat UI on phone or desktop.
- **Working means:** a chat message flows through a real Postgres database, returns an
  options / confirm / order / recovery card, and every one of E01–E20 passes with its
  latency, guard, grounding and security checks on live rows.

## Scope

**In scope (shipped in Phase 1)**
- Multi-turn agent orchestrator (`app/agent.py`) with 6 deterministic skills and an
  independent Python guard (`app/guard.py`) that can veto a commit.
- Deterministic Hinglish intent parser (`app/intent.py`), Azure GPT-OSS-120B fallback
  (`app/llm.py`) with 3.5 s timeout, token/cost caps and a circuit breaker.
- Real Supabase Postgres schema + seed (`db/schema.sql`, `db/seed.py`): 757 products,
  synthetic stock, PIN ETA, Gold offers, customers, pricing rules, `commit_cart_tx` RPC.
- FastAPI routes: `/chat`, `/chat/stream` (SSE stage events), `/trace/{id}`, `/healthz`,
  `/eval/reset`, `/eval/breaker`, plus static chat UI at `/`.
- 20-conversation eval runner (`evals/run_evals.py`) scored on Outcome, Skill Execution,
  Trajectory Planning and Security.
- Chat UI (`app/static/`) with live stage rail, latency / LLM / cost / guard readouts,
  skeletons while thinking, actionable error cards and 429 handling.

**Out of scope for now**
- Accounts/sign-in, real payments, voice input, multi-agent swarm, hosted observability.
- Rate limiting is enforced by the API (10 req/min per IP) but bypassed by evals via header.

## Architecture

- **Stack:** Python 3.11 + FastAPI + psycopg 3 (pooled, autocommit, pipeline batching);
  vanilla JS/CSS UI with no build step; Supabase Postgres (pooler port 6543).
- **Data model:** `catalog`, `sku_stock`, `pin_eta`, `offers_gold`, `pricing_rules`,
  `lens_addons`, `customers`, `sessions`, `carts`, `trace_logs`.
- **Rules ownership:** every pricing, stock, Rx, budget and Gold rule lives server-side in
  `app/skills.py` and `app/guard.py`; the UI only renders cards and sends the shopper's reply.
- **Agent loop:** intent compile → bind customer → filter catalog (cached catalog + live
  stock snapshot) → price all-in in integer paise → Rx compatibility → guard quote → card
  (clarify / options / confirm / basket_compare / gold_advice / recover / order / no_match /
  optician_escalation / security_blocked).
- **Commit:** `commit_cart_tx` RPC locks stock, re-checks price/ETA/COD, is idempotent on
  `idempotency_key`, and rolls back with ranked alternatives on drift.
- **Secrets:** `DATABASE_URL` (passwordless pooler URL), `SUPABASE_DB_PASSWORD` and
  `AZURE_API_KEY` come from environment/Vault; `.env.example` lists names only.
- **Deployment:** user owns GitLab CI/CD (`.gitlab-ci.yml`); app reads `DATABASE_URL` from
  the host environment.

### Design brief (UI)

- **Who:** judges and shoppers on a phone at the demo table.
- **Job:** one chat screen that shows what the agent checked and lets the shopper confirm.
- **Mood:** warm paper, crisp ink, trustworthy.
- **Direction:** editorial product-led; Iowan/Palatino display, burnt-sienna accent on warm
  paper, calm neutrals, light and dark themes.
- **Memorable:** the "Live agent" rail lighting Intent → Catalog → Pricing → Rx → Stock & ETA
  → Commit while the answer streams, with latency, LLM calls, cost and guard verdict.

## Risks and assumptions

- Supabase direct host is IPv6-only here; the app uses the ap-south-1 pooler with
  `prepare_threshold=None` (transaction pooling).
- The preview sandbox cannot reach the pooler from the managed preview process, so the
  preview runs against the sandbox's local Postgres seeded from the same CSV; evals and
  tests run against Supabase.
- LLM latency (~1.5 s) is bounded and only used for ambiguous/Hinglish turns; deterministic
  turns make 0 LLM calls.
- Rate limiting is in-memory per process; fine for a single-instance demo.
- Assumed Azure deployment is GPT-OSS-120B behind `AZURE_API_KEY` with endpoint from config.

## Phase 1: Agent core, 20-eval harness and chat UI

Goal: a working multi-turn agent over the real database, proven by E01–E20 and a browser flow.

- [x] Schema, seed and `commit_cart_tx` RPC applied to Supabase (`db/schema.sql`, `db/seed.py`)
- [x] Deterministic intent parser, 6 skills, guard gate, Azure fallback with breaker and cost caps
- [x] Multi-turn orchestrator with clarify, options, confirm, basket compare, Gold advice,
      recovery, escalation and security-block cards
- [x] `/chat`, `/chat/stream` SSE, `/trace/{id}`, UI-only rate limit and 429 envelope
- [x] `evals/run_evals.py` — 20 conversations, L1–L4 checks, latency thresholds from measured RTT
- [x] Chat UI wired to `/chat/stream` with live stage rail, metrics, skeletons and error cards
- [x] Legacy API tests (`tests/test_api.py`) pass against Supabase

Acceptance: all 20 evals pass on the current code, `pytest tests/` passes, and the browser
flow (sample prompt → options → confirm → order placed) works at phone and desktop widths.

## Phase 2: Accounts, history and observability

Goal: a signed-in shopper can return to past chats and operators can inspect every trace.

- [ ] Supabase Auth sign-in with per-user sessions and RLS on `sessions`/`carts`/`trace_logs`
- [ ] Session list and resume in the UI; trace viewer page backed by `GET /trace/{id}`
- [ ] Structured logs and error reporting for guard vetoes and LLM failures

Acceptance: a user signs in, places an order, reloads and sees the same session and cart.

## Phase 3: 40-case labelled eval set and CI gate

Goal: the full 40-case suite (golden, no-match, adversarial) runs on every push.

- [ ] Add 20 more labelled cases (10 impossible, 10 adversarial) with Outcome/Skill/Trajectory/Security scores
- [ ] GitLab CI job runs `evals/run_evals.py` and `pytest` against a seeded test database
- [ ] Publish scorecard and unit-economics summary

Acceptance: pipeline fails when any eval regresses; scorecard is produced as an artifact.

## Phase 4: Production deploy and live payments

Goal: the agent serves real traffic on a public URL with real payments.

- [ ] Deploy FastAPI to the chosen host with `DATABASE_URL` and `AZURE_API_KEY` in host env
- [ ] Replace demo payment state with a real payment provider and webhook confirmation
- [ ] Shared rate limiting (Redis) and alerting on guard/LLM failure rates

Acceptance: a live order is paid and confirmed end to end, with alerts firing on failures.
