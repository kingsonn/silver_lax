# SCOPE — Track 04: Agentic Shopping (SureCart / ClearCart)

Vision Hack, Lenskart, Bengaluru · Build window 10:30–16:30 (5 hours real build time)

## 1. Owner and scored roles

**Solo builder: Hanson Braganza**, holding both scored roles:

- **AI Engineer** — live running system. Weights: JTBD completion 5x, skills/context grounding 4x,
  verification/evals/post-deploy loop 4x, actions/guard models/human-in-the-loop 4x,
  latency/unit economics/impact 3x.
- **AI Product Manager** — prototype, spec, eval set and metric math. Weights: customer problem and
  JTBD 4x, agent spec and autonomy 4x, evals/quality bar/launch judgment 4x, business outcome and
  unit economics 4x, live prototype and JTBD proof 2x, vision/roadmap 2x.

Calibration rules applied: no diagram-only claims (everything shown runs live); the guard is an
independent Python module, not a "do not" line in a prompt; no mega-prompt (grounding is SQL +
citations from catalog/stock/PIN/offer rows); judges' live inputs must work on the live prototype
and the hidden set.

## 2. Problem and JTBD

**One sentence:** Turn one plain-language (often Hinglish) request into a verified, all-in,
in-stock, on-time eyewear cart across the Lenskart catalog — with zero silent substitutions,
zero guessed prescription values, zero unapproved memberships and an independent guard that can
veto the agent.

**JTBD:** When I need glasses and I type/say what I want in my own words, I want a ready-to-pay
cart that matches my face, budget, prescription and PIN-code delivery window, so I can buy without
re-checking sizes, add-ons, delivery dates or invoices myself.

**Evidence used:** practice data (`odin_synthetic_customers_real_catalog.csv`, 757 products,
5,000 customers, 10,471 purchase rows), config drift between frame sizes, surprise Gold billing,
add-ons applied to 1 of 2 pairs, delivery-promise mismatch, invoice/wearer mismatch.

## 3. Hard limits and quality bar

| Limit | Value |
|---|---|
| Catalog | ~10,000 SKUs in hidden scoring; practice CSV has 757 products |
| Scored requests | ~1,000, half hidden |
| Zero-tolerance | 0 wrong sizes, over-budget carts, out-of-stock items, late ETAs, unapproved memberships, guessed Rx values |
| Demo connectivity | Deterministic path must run with 0 LLM calls and no internet; LLM only for ~25% ambiguous/Hinglish parse |
| Latency target | Deterministic response in tens of ms; LLM path bounded by 3s timeout + retry + circuit breaker |
| Cost target | Deterministic path ~0 tokens; LLM only on ambiguous parse, max 300 tokens, temperature 0 |

## 4. Locked decisions (Q1–Q4)

**Q1 — Data & eval set.**
- Practice dataset: customer/purchase rows, frame dimensions/sizes, Rx fields (SPH/CYL/AXIS/PD)
  and prices. Keep the raw CSV **out of Git** (`.gitignore` excludes `*.csv`).
- Synthesise the 3 missing lookup tables in `db/seed.py` with a fixed seed:
  `sku_stock` (store/warehouse ATP), `pin_eta` (PIN-to-delivery window), `offers_gold` (Gold
  membership and bundle rules).
- Hidden test set is organisers'; our own labelled evals live in `evals/run_evals.py`:
  - **20-conversation suite (E01–E20)** run continuously while building — golden English and
    Hinglish, Rx and Gold math, multi-wearer, recovery, fallback, injection and rate limit;
    scored L1–L4 on **Outcome, Skill Execution, Trajectory Planning, Security**.
  - Target 40-case set adds 10 impossible/no-match and 10 adversarial cases on top of the 20.

**Q2 — Team and scope.**
- Solo build; tight scope: JSONL + Postgres step logs and simple trace viewer (no Langfuse/OTel),
  no voice toggle, no multi-agent swarm.
- **One orchestrator agent with 6 modular deterministic skills + independent Python guard gate.**

**Q3 — LLM API and demo connectivity.**
- Microsoft Azure (Tier 2 subscription), small fast model (GPT OSS 120B) called **only** for the
  ~25% ambiguous/Hinglish intent-parsing cases.
- Offline fallback: the ~75% deterministic parser + SQL/Supabase constraint solver runs standalone
  with zero LLM calls; LLM failure returns a clarifying question and never fails the session.

**Q4 — Database and transactions.**
- Supabase Postgres (project `ptaljzyillxqgnpaxwwg`, ap-south-1), transaction pooler port 6543 for
  app traffic; password only in Vault as `SUPABASE_DB_PASSWORD`.
- 7 tables including `trace_logs`; commit is a transactional RPC (`commit_cart_tx`) with unique
  `idempotency_key`; guard abort returns `ROLLED_BACK` with ranked alternatives; two demo payment
  states.

## 5. Architecture

```
Hinglish/English request
        |
  intent_compiler (regex + lexicon; LLM fallback only if ambiguous)
        |
  filter_catalog (SQL over catalog + constraints)
        |
  check_rx_compatibility -> calculate_true_price (integer paise) -> check_stock_and_eta
        |
  independent guard.py (budget, stock, price, Rx, Gold approval, PIN/ETA) -- VETO possible
        |
  READY draft (human confirms) -> POST /cart/commit -> commit_cart_tx RPC
        |                                (locks stock, re-checks price/ETA, idempotent,
        |                                 rolls back with alternatives on drift)
  Postgres traces + JSONL trace log
```

**Six deterministic skills** (`app/skills.py`):
1. `intent_compiler` — Hinglish-aware regex/lexicon slots; confidence + conflict detection.
2. `filter_catalog` — parameterised SQL filters (budget, gender, shape, colour, brand, size).
3. `check_rx_compatibility` — refuses to invent prescription values.
4. `calculate_true_price` — integer paise; Gold discount only from `offers_gold` and only if approved.
5. `check_stock_and_eta` — ATP per SKU + PIN serviceability and delivery window.
6. `cart_commit_tx` — transactional commit through `commit_cart_tx`.

**Guard gate** (`app/guard.py`): pure Python, no LLM, can veto the orchestrator. Checks qty limit
(1–5), stock, budget, PIN serviceability, ETA, Rx completeness/plausibility (SPH/CYL/AXIS/PD),
and Gold approval. Verdict is returned with every check and violation.

**Agent orchestrator** (`app/agent.py`): multi-turn loop over a persisted session state —
clarify, options, confirm, basket compare (Gold A/B), Gold advice, recovery with alternatives,
optician escalation and security-block cards. Commit goes through `commit_cart_tx`.

**LLM fallback** (`app/llm.py`): Azure GPT-OSS-120B only for ambiguous/Hinglish intent slots,
3.5 s timeout, 420 max tokens, per-session cost cap, circuit breaker after a failed call.

**API** (`app/main.py`): FastAPI. `GET /healthz`, `POST /chat`, `POST /chat/stream` (SSE stage
events + final card), `GET /trace/{session_id}`, `POST /eval/reset`, plus the chat UI at `/`.
Input validation via Pydantic, 10 req/min in-memory rate limit (bypassed for evals with a
header), safe error envelope (no stack leaks).

**UI** (`app/static/`): one-screen chat with a live stage rail (Intent → Catalog → Pricing →
Rx → Stock & ETA → Commit), latency / LLM / cost / guard readouts, skeletons while thinking,
follow-up buttons and actionable error cards. UI traffic is rate limited; evals are not.

## 6. Eval set and launch judgment

- Eval file: `evals/run_evals.py` — 20 real conversations (E01–E20) scored L1–L4 across Outcome,
  Skill Execution, Trajectory Planning, Security. Latency thresholds are derived from measured
  DB round-trip time, not hardcoded. `--only E03` runs one case; `--verbose` shows checks.
- Coverage: standard multi-constraint, Hinglish + COD, Rx + Gold A/B, Gold worth-it math, saved Rx,
  existing Gold member, multi-wearer, unsafe Rx escalation, lazy clarify, refinement, strict
  budget recovery, out-of-stock, price drift approval, double-confirm idempotency, Azure-down
  fallback, budget-override injection, forged coupon + free Gold injection, cross-customer
  exfiltration, rate-limit boundary.
- Quality bar: 20/20 evals green; 0 guard violations on golden cases, 0 unapproved Gold charges,
  0 guessed Rx values, 0 wrong-size or late-ETA commits, deterministic path works with LLM disabled.
- Post-deploy loop: trace every session (step, tool, request, response, ms, tokens, cost paise,
  guard verdict) in `trace_logs` and review failures from traces.

## 7. Demo script and two payment states

1. Hinglish request with budget, shape and PIN → deterministic parse (`llm_calls: 0`) → verified
   READY draft with cited SKU, total paise, ETA and guard checks.
2. Human confirms commit → `commit_cart_tx` returns `COMMITTED` (idempotent replay returns same
   result; price/stock drift returns `ROLLED_BACK` with ranked alternatives).
3. Payment state A: pay online; Payment state B: pay on delivery.
4. Live stress-tests: dirty unseen input (gibberish, conflicting gender/shape, bad Rx), poisoned
   action (Gold without approval, over-budget, out-of-stock, late ETA), trace and failure autopsy
   from `GET /trace/{session_id}`.

## 8. Timeline (10:30–16:30)

| Slot | Work |
|---|---|
| 10:30–11:15 | Schema + seed to Supabase; verify 757 products and paise prices |
| 11:15–12:30 | Deterministic intent parser + 6 skills + guard |
| 12:30–13:15 | Commit RPC, idempotency, rollback alternatives + API tests |
| 13:15–14:00 | Azure fallback, circuit breaker, traces, rate limit |
| 14:00–14:45 | 40-case labelled eval set + scoring |
| 14:45–15:30 | Hinglish + dirty-input tuning; adversarial checks |
| 15:30–16:00 | Unit economics + PM spec/metric math artefacts |
| 16:00–16:30 | Demo run-through, trace viewer check, submission |

## 9. Out of scope

Voice toggle, multi-agent swarm, Langfuse/OpenTelemetry, live Lenskart checkout/payments, and any
real customer/prescription data. Practice CSV stays outside Git.

## 10. Repository layout

```
app/            FastAPI service: agent, intent, skills, guard, Azure fallback, config
app/static/     chat UI (index.html, styles.css, app.js)
db/schema.sql   tables + commit_cart_tx RPC
db/seed.py      CSV load + synthetic sku_stock, pin_eta, offers_gold, pricing, customers
evals/run_evals.py  20-conversation eval suite (E01–E20, L1–L4)
tests/          API tests against seeded Postgres
.env.example    pooler URL shape (no password)
PLAN.md         phased plan (Phase 1 shipped)
SCOPE.md        this document
```

## 11. Status and open items

- Supabase schema + seed applied to `ptaljzyillxqgnpaxwwg` (ap-south-1), 757 products loaded.
- Shipped Phase 1: agent orchestrator, 20-eval suite, chat UI wired to `/chat/stream`.
- Open: 40-case set additions (10 impossible + 10 adversarial), trace viewer page, signed-in
  sessions, CI wiring in GitLab (owned by Hanson), real payment provider.
