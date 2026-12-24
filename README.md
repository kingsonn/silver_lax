# SureCart / ClearCart

**Lenskart Vision Hack · Track 04: Agentic Shopping (AI PM)** — turning one request into a verified, on-time, all-in eyewear cart.

[System architecture diagram](docs/diagrams/system-architecture.png) · [Agent, LLM, guardrails & voice diagram](docs/diagrams/agent-llm-guardrails-voice.png) · [Conversation eval report](reports/eval-report.html) · [Latest eval results](evals/results/latest.json)

SureCart is a multi-turn AI shopping agent for eyewear. A shopper can describe what they want in plain English or Hinglish — *"black wide rectangle glasses under ₹2,000 with blue-cut lenses by Friday"* — and the agent finds matching frames, checks the real prescription/lens/stock/offer/PIN-delivery constraints, explains trade-offs when nothing fits perfectly, and places a verified order. It works entirely in text (streamed chat) and by voice, and is paired with a live Mirror try-on that recommends frames from the camera feed and a swipeable picker.

Most turns are handled by fast deterministic rules at almost zero cost. An LLM (Azure GPT-OSS-120B) is called only when the rules cannot understand ambiguous language, and an independent Python guard verifies every price and every commit. Every turn is traced.

## What the system can do

| Capability | What the shopper experiences | Where it lives |
| --- | --- | --- |
| Conversational frame discovery | Ask for shapes, colours, materials, rims, sizes, genders, budgets, occasions, vibes or a look ("John Wick", "for a wedding") in English or Hinglish | `app/intent.py`, `app/skills.py`, `app/style_graph.py` |
| Stacked filters (typed facets) | Say "something for a party", then "show me red frames", then "change colour to blue" — occasion is kept and only colour changes. "Remove the party thing" or "only blue" works too | `app/models.py`, `app/skills.py` |
| Rich, data-driven ontology | 7 occasion nodes with 30 trigger groups, 19 vibe triggers, 25 archetypes, 7 functional needs, 9 avoid rules, Hinglish synonyms, all mapped to real catalog features | `app/ontology_data.py` |
| Honest zero-result recovery | When a stack matches nothing, the agent relaxes facets in a fixed order and tells the shopper which filter it dropped | `app/skills.py` |
| Multi-frame bag | Add several frames to a bag, edit lens or quantity per line, remove one, clear, then check out once — or order one frame in one go | `app/cart.py`, `app/skills.py`, `app/agent.py` |
| Slow and one-shot ordering | Give every detail in one message or one at a time; the agent asks only for the next missing detail and edits any field mid-chat | `app/agent.py`, `app/intent.py` |
| All-in verification | Final price (frame + lens + add-ons + Gold/offers), Rx compatibility, stock, PIN serviceability, delivery ETA, budget and Gold-vs-non-Gold comparison before any commit | `app/skills.py`, `app/guard.py` |
| Live Mirror try-on & ranking | Face/skin/outfit analysis, 622 aligned frame cutouts, try-on simulation, central swipeable picker and a ranked slate | `frontend/src/tryon/` |
| Streaming replies | Lead text appears word-by-word while cards (frames, prices, options) render immediately | `app/main.py`, `frontend/src/chat/` |
| Voice agent | Push-to-talk over `/ws/voice`, live transcript, spoken replies, barge-in, cost metering via Pipecat + Sarvam | `app/voice.py`, `frontend/src/chat/useVoice.ts` |
| Guardrails & fallback | Injection/coupon/privacy/rate-limit blocks, quote veto, confirmation gate, idempotent transactional commit, deterministic fallback when the LLM is down | `app/guard.py`, `app/agent.py` |
| Evals & traceability | 115 scripted conversation evals across 4 layers, a HTML report, 60 pytest API/perf tests and full `trace_logs` per turn | `evals/`, `tests/`, `db/schema.sql` |

### Things you can say to it

- *"Show me black rectangular frames under ₹2,000."*
- *"Something to wear at a party"* → *"show me red frames"* → *"change the colour to blue"* → *"remove the party thing"*.
- *"Add the second one to my bag"*, *"add the first one with blue-cut lenses"*, *"remove the round one"*, *"checkout my bag"*.
- *"I'm medium, oval face, dusky complexion, PIN 560001."*
- *"I have a prescription: right -1.5 cylinder -0.75 axis 180."*
- *"The one I'm wearing"* (uses the frame selected on the Mirror), *"something different"* (rotates the picks).
- *"Deliver by Friday"* or *"I need it in 2 days"* — checked against real PIN ETA.

### Frontend experience

- **Live Mirror (`frontend/src/tryon/`)** — full-screen camera with translucent white "porcelain glass" panels and Lenskart lime accents on both desktop and mobile. MediaPipe face/skin analysis, virtual try-on overlay, ranked frame rail, and a central enlarged swipe picker for choosing the worn frame.
- **Chat rail (`frontend/src/chat/`)** — drawer on desktop, sheet on mobile; streamed word-by-word replies, frame cards showing market price (coupon/discount is applied only at checkout), removable facet chips for active filters, bag/checkout cards, thinking indicator while mirror tuning runs, and a voice status/usage bar.
- **Voice controls** — chat and voice buttons sit in the top corners on mobile with the frame rail and info card anchored low, leaving the camera view clear; the voice bar shows live transcript and cost.
- **Shared session (`frontend/src/session/`, `frontend/src/chat/pickSync.ts`)** — one session id shared by Mirror, chat and voice. Mirror context (face shape, size, complexion, worn frame, picks) is synced with a guarded PATCH so chat turns and Mirror updates never overwrite each other.
- **Accessibility** — checked at 390 px and 1280 px for overflow/contrast/clipping; reduced-motion users get instant text reveals.

### Glossary for newcomers

| Term | Meaning here |
| --- | --- |
| Frame / SKU | A sellable frame product; the 622 clean frames are served by SKU id with prices, stock and traits |
| Rx / prescription | Eye power (SPH, CYL, AXIS, PD) entered by the shopper; drives lens compatibility checks |
| Lens / add-on | Lens type (zero power, blue-cut, single vision, bifocal) and optional coatings |
| Gold / offers | Lenskart membership fee/eligibility and coupon/bank offers, validated by the guard |
| PIN | 6-digit Indian postal code used for serviceability and delivery ETA |
| Ontology | Data-driven style concepts (occasions, vibes, archetypes, avoids) mapped to catalog traits |
| Facets | The typed filter stack (colour, shape, occasion, budget, …) that persists across turns |
| Deterministic compiler | Regex/lexicon parser (`intent.py`) that turns most messages into slots/actions without an LLM |
| LLM fallback | Narrow Azure `gpt-oss-120b` call used only to compile ambiguous language into the same schema |
| Guard | Independent Python veto layer that checks security, prices, stock, Rx, PIN/ETA and commits |
| RRF / MMR | Reciprocal Rank Fusion merges ranked signals; Maximal Marginal Relevance diversifies the slate |
| SSE | Server-Sent Events used by `/chat/stream` to push reply text deltas then the card |
| Pipecat / Sarvam | Voice pipeline framework and Sarvam STT/TTS providers behind `/ws/voice` |
| Trace | Per-turn record in `trace_logs` of prompts, tool calls, tokens, latency, cost and guard results |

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

One helper agent with typed checker tools plus an independent rule guard that blocks any wrong, over-budget or unsafe cart before purchase. It is built for three properties at once: **correctness** (nothing is quoted or committed until price, stock, Rx, offers and ETA agree), **speed/price** (deterministic rules do most turns; the LLM is a narrow fallback), and **recovery** (every failure explains the exact blocker and offers the smallest trade-off).

**Economics:** fast deterministic code handles ~75–90% of turns for almost ₹0; Azure **gpt-oss-120b** steps in only for messy or Hinglish requests — about 9 paise per shopper, capped at 25 paise per session. Voice adds Sarvam STT/TTS cost, metered per turn and shown in the session usage footer.

### Model and provider choices

- **Intent (primary):** no model — deterministic regex + lexicon compiler (`app/intent.py`).
- **Intent (fallback):** Azure AI Foundry **gpt-oss-120b** (`AZURE_CHAT_ENDPOINT`, `AZURE_CHAT_MODEL`), JSON-only intent compilation, 3.5 s timeout, 420 max tokens, low reasoning effort, result cache, circuit breaker (2 consecutive failures → 20 s open), per-session cost cap 25 paise. Any failure keeps the deterministic result and shows a "fast mode" note — never a raw error.
- **Voice:** Pipecat pipeline with Silero VAD, **Sarvam STT** (`saaras:v4`) and **Sarvam TTS** (`bulbul:v4-flash`, `shubh_en_narration_gentle`, `en-IN`), all called server-side with `SARVAM_API_KEY`.
- **Recommendations:** deterministic hybrid ranker over catalog features and precomputed ontology/embedding factors — no LLM ranker, no per-request model call.
- **Retrieval:** structured SQL filtering on the live catalog + ontology scoring, not document RAG. Answers cite the exact frame SKUs, prices, PIN ETA and dropped-filter reasons they used.

## System architecture

![SureCart system architecture](docs/diagrams/system-architecture.png)

### Request lifecycle (one turn)

1. **Gateway** (`app/main.py`) — `POST /chat/stream` rate-limits the request (product traffic), applies the same session context, and opens an SSE stream. `PATCH /api/sessions/{session_id}/context` syncs Mirror context (face shape, size, complexion, worn frame) with a guarded read-modify-write so a chat turn and a Mirror update never overwrite each other. `GET /api/frames` serves the 622 clean frame assets; `/api/sessions/{session_id}/usage` returns cost totals; `/trace/{session_id}` exposes turn traces.
2. **Input guard** (`app/guard.py`) — pure Python security scan: prompt injection, forged coupon/Gold claims, cross-customer privacy probes, abuse and rate limit. A blocked turn returns a clear, safe card.
3. **Intent understanding** (`app/intent.py`) — deterministic compiler first; the LLM only if `needs_llm`.
4. **State and facet stack** (`app/models.py`) — the turn's slots and facet deltas are merged into `sessions.state`, which persists across turns and survives restarts.
5. **Skills / tools** (`app/skills.py`, `app/cart.py`) — search, price, Rx, stock/ETA, offers/Gold, bag operations and the commit path, all traced.
6. **Guard and decision** (`app/guard.py`, `app/agent.py`) — the response type is chosen deterministically; `verify_quote` vetoes any unsafe draft; commit requires explicit confirmation and runs in one transaction. The lead text is streamed as SSE deltas before the card.

### 1 · Intent understanding

**Deterministic compiler (default).** `app/intent.py` parses ~75–90% of turns with zero model calls: greetings/offers/help, budget (₹/k words, always rupees — never paise), 6-digit PIN and delivery deadlines ("by Friday", "in 2 days", "today"), shape/colour/material/rim/size/gender, occasion/vibe/archetype triggers including Hinglish, prescription values (SPH/CYL/AXIS/PD), lens type (zero power, blue-cut, single vision), confirm/cancel, field edits, "only X"/"remove X"/"change colour to…", ordinal picks, bag add/remove/checkout/clear, "the one I'm wearing", and "something different" rotations. Messages that already deterministically resolve are skipped before any LLM or cache work.

**LLM fallback.** When the message is ambiguous, free-form or mixes several asks, `intent.needs_llm` is set and `app/llm.py` calls `gpt-oss-120b` once with a compacted prompt (~4.6k chars, ~1.3k input tokens, all enums and aliases preserved). The model returns JSON only; it is validated against the user's message, and it **never** sets prices, stock, delivery dates, offers, cart contents or commits. On timeout/error/breaker-open, the deterministic result is used with a fast-mode note. Results are cached in-process by model + prompt + input, and every call logs model, tokens, latency, cost and prompt preview to `trace_logs`.

**Typed facet stack.** `search_filters.facets` is a typed dict in session state:

`{ colors, shapes, rims, materials, sizes, genders, occasions, vibes, archetypes, avoids, budget_paise }`

Semantics: **AND across facets, OR within one facet**. The reducer applies per-field operations: `set` (replace one facet), `add`, `remove`, `clear`, and "only X" (clear the rest). So *"party" → "show me red frames" → "change colour to blue"* keeps `occasion=party`, and *"remove the party thing"* drops only that facet. Legacy flat keys (`frame_color`, `shapes`, `ontology.occasion_nodes`, …) stay in sync so existing skills, the prompt contract, tests and the frontend keep working.

### 2 · Recommendation system and ontology

**Hard filters + in-stock pool.** `app/skills.py` filters the live catalog by shape, colour, material, rim, size, gender, budget and stock. The stock snapshot is cached for 15 s and invalidated when an order commits, cutting repeated DB round trips during a turn. Only the **622 clean, straight-front aligned frames** are served (filtered from 757 product images — angled, rotated, side/temple-only, collaged or contaminated shots were removed).

**Ontology** (`app/ontology_data.py`, consumed by `app/style_graph.py`). All style and functional knowledge is data, not scattered code: 7 occasion nodes driven by 30 trigger groups, 19 vibe triggers, 25 archetypes (e.g. Harry Potter, Steve Jobs, John Wick), 7 functional nodes and 9 avoid rules with Hinglish synonyms. Each node resolves to one deterministic scoring vector over real catalog features (shape, colour family, material, finish, geometry, style tags) so an occasion or archetype always maps to frames the catalog actually has.

**Hybrid ranking.** `style_graph.score_row` combines lexical match, ontology overlap, continuous appearance targets (face shape, complexion/skin tone, Lab colour distance ΔE, chroma), avoid penalties and precomputed embedding similarity. The Mirror builds a personal slate in `frontend/src/tryon/recommend.ts` and `slate.ts`: face/skin/outfit analysis, base ranking with **RRF (k = 60)** fusion across base, affinity, DNA (worn frame) and soft facet signals, then **MMR (λ = 0.8)** for visual diversity — one stable slate that is re-steered only when the shopper asks.

**Relaxation ladder.** If the active facet stack returns zero frames, the agent drops filters in a fixed order (archetype → vibe → occasion → shape → colour → material → rim → size → gender), reports exactly which one it dropped, and offers the closest alternatives instead of an empty list.

### 3 · How we decide the answer

- **Reply type is deterministic:** `options` (frames/cards), `clarify` (one missing detail at a time), `delivery`, `confirm` (order preview), `order` (placed), `cart` (bag), `no_match` (with alternatives) or a safe blocked card.
- **Every rule failure is actionable:** wrong size, budget miss, lens stockout, late ETA or Rx mismatch becomes a card naming the blocker and the smallest trade-off (e.g. "1 day later for ₹1,849, or Friday for ₹99 more").
- **Guard quote is independent:** pure Python, no LLM. It re-checks price drift, stock, serviceable PIN, ETA against the deadline, Rx compatibility, offer/Gold maths and total before any price is shown as final or any order is placed. A `HARD_FAIL` vetoes the draft and returns alternatives.
- **Confirm gate:** no cart write without an explicit confirmation phrase. The commit is **idempotent** (an idempotency key dedupes double taps) and runs inside **one Postgres transaction** (`commit_cart` / bag checkout) that re-checks stock, price, PIN/ETA, Rx and offers — any failure rolls back.
- **Response:** lead text streams first as SSE `text` deltas, then the `card` event. The chat rail buffers deltas and reveals them word-by-word with a caret (~1–1.4 s for a typical reply); cards and frame picks appear immediately. Reduced-motion users get instant reveals.

### 4 · Data layer and catalog

PostgreSQL (Supabase) holds `catalog`, `sku_stock`, `pin_eta`, `offers_gold`, `pricing_rules`, `lens_addons`, `customers`, `sessions`, `carts`, `trace_logs` and the frame metadata (`frame_profiles`, `frame_lenses`, `frame_assets`, `frame_geometry`, `frame_search_factors`, `frame_temples`). `db/schema.sql` defines tables and RPCs; `db/seed.py` seeds them; `db/sync_catalog_json.py` keeps the frontend catalog in sync; frame assets live in `frontend/public/frames/` as WebP cutouts plus lens-mask PNGs. `db.query` removed its per-checkout connection health query to cut a DB round trip (~130 ms RTT in this environment) and keeps one retry on `OperationalError`; a warm turn now takes 2 DB round trips instead of ~8.

### 5 · Voice architecture

Voice reuses the exact same `chat_turn` agent, session and guardrails. `/ws/voice` opens one Pipecat pipeline per connection: microphone PCM16 16 kHz → Silero VAD → **speech-gated audio filter** (only detected speech frames reach STT, so silence is not sent and not billed) → Sarvam STT (`saaras:v4`) → `chat_turn` → `speech_text_for` (the main line only, max 260 chars, markdown/emoji/rupee normalisation) → Sarvam TTS (`bulbul:v4-flash`) → hot-line cache → speaker. Barge-in cancels TTS and starts a fresh turn; an echo guard drops the bot's own speech heard back; a "thinking" filler is spoken only if the agent has not answered after a short delay. STT seconds and TTS characters are priced per turn from configurable Sarvam rates, added to session usage totals, and emitted as usage events plus a `voice_sarvam` trace row.

## Agent internals: LLM, guardrails, deterministic patterns & voice

![Agent internals — LLM boundary, guardrails, deterministic patterns & voice](docs/diagrams/agent-llm-guardrails-voice.png)

### Where the LLM is used — and where it is not

| Stage | Deterministic / guarded | LLM allowed |
| --- | --- | --- |
| Input security | Yes (`guard.py`) | No |
| Language understanding | Slots, facets, budget, PIN, Rx, actions (`intent.py`) | Only when `needs_llm` |
| Catalog filter & ranking | Yes (`skills.py`, `style_graph.py`) | No |
| Pricing, offers, Gold | Yes (`skills.py`, `pricing_rules`) | No |
| Stock, PIN ETA, Rx compatibility | Yes (`skills.py`) | No |
| Bag operations | Yes (`cart.py`, session state) | No |
| Final quote check | Yes (`guard.py`) | No |
| Order commit | Yes — explicit confirmation + transaction | No |
| Spoken/streamed wording | Templates from reply type | No (LLM only compiles intent) |

The LLM prompt contains the compacted schema, allowed enums, aliases and the current facets; it cannot write carts, prices, stock or replies, and its output is validated against the user's message before use.

### Guardrails at every layer

| Guardrail | Where | What it blocks / does |
| --- | --- | --- |
| Input security scan | `guard.py`, start of every turn | Prompt injection, forged coupon/Gold claims, cross-customer privacy probes, abuse; returns a safe card |
| Rate limit | `main.py` + `guard.py` | Caps turns per minute for product traffic (evals bypass via a header) |
| LLM boundary | `llm.py` | JSON-only, schema-validated, message-checked, token/timeout/cost-capped, circuit-broken; failure → deterministic fast mode |
| Quote guard | `guard.py` | Price drift, stock, serviceable PIN, ETA vs deadline, Rx compatibility, offer/Gold maths, total; `HARD_FAIL` vetoes |
| Confirm gate + idempotency | `agent.py`, `skills.py` | No commit without explicit yes; repeated taps return the same order |
| Transaction rollback | Postgres RPC | Re-checks stock/price/ETA/Rx/offers; rolls back on any failure |
| Voice echo/barge-in guard | `voice.py` | Drops the bot's own audio, cancels stale TTS on interruption |
| Cost caps | `llm.py`, `agent.py`, `voice.py` | 25 paise LLM/session cap; voice cost metered per turn and totalled |

### Deterministic patterns — when the shopper speaks or types

Handled with zero LLM calls (from `app/intent.py`):

- Greetings, offers, help, small talk, show-me requests.
- Budget: "under ₹2,000", "3k", "budget 3000" — parsed to paise correctly and displayed as rupees (never a PIN).
- Delivery PIN (6 digits), serviceable check, deadlines ("by Friday", "in 2 days", "today", "fast", Hinglish "thursday tak").
- Frame facets: shape, colour, material, rim type, size, gender; occasion/vibe/archetype triggers ("party", "wedding", "shaadi", "office", "John Wick") and avoid rules ("avoid black").
- Prescription: right/left SPH, CYL, AXIS, PD; lens type (zero power, blue-cut, single vision, bifocal).
- Cart actions: add to bag, add one more, remove, clear, checkout, edit a line's lens/quantity.
- Refinements: "only blue", "remove the party thing", "change colour to blue", ordinal pick ("second one"), "the one I'm wearing", "something different".
- Confirm / cancel, and context sync from the Mirror (face shape, size, complexion, worn frame).

Ambiguous/free-form Hinglish and multi-intent phrases fall through to the LLM compiler, after which the same deterministic path runs.

### Voice pipeline detail

- **Transport:** one WebSocket per connection at `/ws/voice` (PCM16 16 kHz uplink, PCM16 downlink plus JSON control frames: `user_speech_start/stop`, `transcript`, `thinking`, `stage`, `card`, `usage`, `session`, `bot_stop`, `bot_done`, `error`).
- **VAD & gating:** Silero VAD detects speech; `SpeechGatedAudioFilter` forwards only speech frames to STT while keeping detection, barge-in and transcripts unchanged — silence is not uploaded or billed.
- **Turn handling:** the transcript enters `chat_turn` on the shared session id; the card is sent to the UI immediately and `speech_text_for` speaks the lead sentence only. Repeat lines (thinking/failure) are cached as audio bytes and replayed without another TTS call.
- **Cost reporting:** `usage` events carry `turn_stt_seconds`, `turn_stt_paise`, `turn_tts_chars`, `turn_tts_paise`, `turn_voice_paise` and session totals; `voice_sarvam` rows go to `trace_logs`.

## Research and design decisions

These are the ideas that shaped the current build (the full rationale is in `decks/recommendation-engine.deck.json` and the measurements below were taken in this workspace):

- **One stable slate for every shopper.** The mirror combines three signals — face/appearance fit, interaction affinity (swipes, likes, worn frame "DNA") and soft chat facets — into one ranking, then diversifies it. RRF (k = 60) fuses ranked lists robustly; MMR (λ = 0.8) keeps the first picks diverse; the slate is recomputed only when the shopper asks. This avoids the "recommendation jitter" of re-rank-per-scroll systems. The judged-query test in `frontend/tests/recommend.test.mjs` reports mean nDCG@10 improving from 0.080 to 0.993 and recall@10 = 1.000 across 7 constraint queries (`node --test tests/recommend.test.mjs`).
- **Ontology as data, grounded in the catalog.** Style concepts (occasions, vibes, archetypes, avoids) are declarative tables resolved to deterministic feature vectors, not prompt prose. That makes them testable, fast, cheap and consistent across chat, voice and Mirror. The ontology was expanded with Hinglish synonyms and coverage checks against the real catalog.
- **Typed facet stack instead of one-shot searches.** Research on conversational filtering points to per-facet deltas: every facet is independently replaceable, with AND across facets and OR inside one. The implementation keeps a single persistent structure ("maintain a frame search data structure with all options") and derives the legacy fields so the existing system is unchanged.
- **Deterministic-first NLU with a narrow LLM fallback.** The measured economics: deterministic parsing handles ~75–90% of turns at ~₹0, while the LLM costs ~9 paise per shopper and only needs to translate free-form language into the same schema. The LLM never touches prices, stock, orders or cart state.
- **Relax-and-tell instead of empty results.** When constraints conflict, relaxing one facet at a time in a stated order and saying which one was dropped is better than silently returning nothing; paragraphs above list the ladder.
- **Latency and cost engineering without behaviour change.** Earlier in this project we measured: DB RTT ~130 ms and 2 round trips per helper position (fixed by removing the pool health query and adding one retry); fixed prompt 7600 → 4568 chars (~2180 → ~1310 estimated tokens); stock snapshot cache (15 s, invalidated on order); LLM result cache; deterministic skip before the LLM call; speech-gated STT (silence not billed); TTS hot-line cache. Voice and LLM usage are surfaced in the UI.
- **Streaming UX.** Instead of making users wait for the full card, the server emits `text` deltas before the card and the chat rail reveals them word-by-word; the card appears immediately. Frontend tests and pytest verify deltas concatenate exactly to the lead and arrive before the card.
- **Evaluation-driven development.** 115 scripted scenarios cover happy paths, slow detail-by-detail orders, multi-item bags, impossible asks, browsing/filters, abuse/injection, ontology stacking and relaxation. Graders are deterministic (response type, card fields, actual Postgres rows, trace cost/latency budgets) — no LLM judge. The report is generated from JSON, so numbers are reproducible.

## Evaluations

The `evals/` suite drives the real FastAPI app and the seeded Postgres database. Between evals it resets the DB and stock; it asserts on reply type, card fields, cart/session rows, trace steps, tokens, cost and latency budgets.

- **E01–E27** (`evals/run_evals.py`): baseline curated flows — standard multi-constraint order, ambiguous Hinglish, offers/Gold, Rx/lens gates, stock/ETA recovery, idempotent commit, LLM fallback.
- **E28–E100** (`evals/extended_evals.py`): 73 scenarios across one-go orders, multi-frame bags, slow detail-by-detail flows, impossible asks, filters/browsing, abuse/spam/injection and edge inputs.
- **E101–E115** (`evals/extended_evals.py`): stacked facets — party then red frames, field-only changes, remove-one-filter, "only X", avoid rules, Hinglish stacking and zero-result relaxation.

**Latest run:** see the summary below and the rendered [report](reports/eval-report.html) (source: `evals/results/latest.json`).

**Latest run** (2026-12-24, `evals/results/latest.json`, rendered into [reports/eval-report.html](reports/eval-report.html)):

| Metric | Result |
| --- | --- |
| Conversations passed | **115 / 115 (100%)** |
| Check layers L1 / L2 / L3 / L4 | 100% / 100% / 100% / 100% |
| Eval latency p50 / p95 | 198 ms / 1,944 ms |
| LLM calls across the suite | 25 (deterministic turns make 0) |
| LLM tokens / cost | 36,180 tokens / ₹3.64 total |

Scenario coverage by tag:

- **Conversation flows:** core (9), one-go orders (11), multi-frame bag (10), slow detail-by-detail (10), out-of-options (10), explore/filters (19), stacked facets (15), robustness/edge (8)
- **Safety and abuse:** attack/injection/spam (23), security invariants (11), guest detail gate (11)

How to run:

```bash
.venv/bin/python evals/run_evals.py --report evals/results/latest.json
.venv/bin/python evals/make_report.py evals/results/latest.json reports/eval-report.html
```

Targeted reruns: `evals/run_evals.py --only E101,E102,E110 --verbose`.

### Quality bar and launch judgment

- **Bar:** all 115 evals pass (runner exits non-zero on any failure), 100% of L4 security checks, 100% of L3 latency/LLM-budget checks, no raw error numbers, and deterministic fallback proven with the LLM forced down on every eval tagged `llm_forced_fail` / fallback.
- **Regression gate:** run the full suite before every merge and compare per-tag pass rate, LLM calls, tokens, cost and p50/p95 latency with `latest.json`.
- **After launch:** keep `trace_logs` for review, sample real conversations weekly and turn disagreements into new eval rows; monitor error/429 rate, breaker-open and fast-mode rate, LLM calls and cost per session, p95 latency, cart-commit failure and `PRICE_DRIFT` rate; roll out 5% → 25% → 100% with an LLM-off kill switch and a rollback to the previous parser/prompt.

## Run it

```bash
cp .env.example .env      # set SUPABASE_DB_PASSWORD; add AZURE_API_KEY and SARVAM_API_KEY if you have them
docker compose up --build # app on http://localhost:8000
```

Optional — load/replace the catalog from a CSV (kept out of Git; judges swap this file to score on new data):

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

For development run `cd frontend && npm run dev` (Vite) alongside the FastAPI server.

Checks used in this repo:

```bash
.venv/bin/python -m pytest tests/ -q
cd frontend && npx tsc --noEmit && npx vite build
cd frontend && node --test tests/recommend.test.mjs
```

`tests/test_api.py` covers the API, streaming deltas, voice usage, stacking, guard and idempotency; `tests/test_perf_budget.py` pins the latency/cost budgets (prompt length, DB round trips, cache behaviour).

## Configuration

All settings are environment variables (see `.env.example`): `DATABASE_URL` + `SUPABASE_DB_PASSWORD` (Supabase pooler), `AZURE_CHAT_ENDPOINT` / `AZURE_API_KEY` / `AZURE_CHAT_MODEL`, LLM latency and cost controls (`LLM_TIMEOUT_S`, `LLM_MAX_TOKENS`, `LLM_REASONING_EFFORT`, `LLM_COST_PAISE_PER_1K_TOKENS`, `SESSION_LLM_COST_CAP_PAISE`), circuit breaker (`BREAKER_THRESHOLD`, `BREAKER_COOLDOWN_S`), rate limiting (`RATE_LIMIT_PER_MIN`, `RATE_LIMIT_ENABLED`) and voice (`SARVAM_API_KEY`, `VOICE_STT_MODEL`, `VOICE_TTS_MODEL`, `VOICE_TTS_VOICE`, `VOICE_TTS_LANGUAGE`, `VOICE_MAX_SPEAK_CHARS`, `SARVAM_STT_PAISE_PER_HOUR`, `SARVAM_TTS_PAISE_PER_10K_CHARS`).

## Deployment

- GitHub Actions `.github/workflows/deploy-azure.yml` builds the Docker image from the repo, pushes it to Azure Container Registry `meghnacr1.azurecr.io/silver-lax`, and updates the Azure Container App `silver-lax` (resource group `meghna-rg`, Central India).
- Live deployment: https://silver-lax.calmbay-9cc88429.centralindia.azurecontainerapps.io
- Repository remote: `https://github.com/kingsonn/silver_lax.git` (`main`).
- The app health endpoint is `/healthz`; the smoke test in the workflow checks it before updating the Container App.

## Project layout

```
app/                 FastAPI app, agent loop, intent compiler, facet model, guard, LLM client, skills, cart, voice, ontology data
  main.py            HTTP/SSE/WebSocket routes, frames API, session context, rate limit
  agent.py           chat_turn orchestrator + 115-eval-compatible card/reply decisions
  intent.py          deterministic regex/lexicon compiler (Hinglish aware)
  models.py          Pydantic state, typed facet schema + reducer, legacy sync
  skills.py          catalog filter, semantic search, pricing, Rx, stock/ETA, offers, commits
  style_graph.py     ontology resolver, hybrid score_row, continuous appearance scoring
  ontology_data.py   occasion/vibe/archetype/avoid tables and triggers
  guard.py           pure-Python security scan, quote verifier, rate limit
  llm.py             Azure GPT-OSS-120B fallback: cache, breaker, cost cap, traces
  cart.py            multi-frame bag operations
  voice.py           Pipecat + Sarvam voice pipeline, gating, barge-in, metering
  db.py              Postgres pool helper (retry, no per-checkout health query)
frontend/            Vite + React + TypeScript: Mirror try-on, swipe picker, chat rail, voice client
  src/tryon/         face/skin/outfit analysis, recommendation.ts, slate.ts (RRF + MMR), TryOn UI
  src/chat/          useChat.ts (SSE + word reveal), ChatRail.tsx, useVoice.ts, voiceClient.ts
  src/session/       shared session/mirror/chat state
  public/frames/     622 frame WebP cutouts + mask PNGs
  public/mediapipe/  FaceLandmarker WASM + model
db/                  schema.sql, seed.py, frame catalog builders/sync
evals/               run_evals.py (E01–E27), extended_evals.py (E28–E115), make_report.py, results/
tests/               pytest API + perf-budget tests
docs/diagrams/       architecture diagrams used in this README
reports/             generated eval-report.html
decks/               recommendation-engine.deck.json (research rationale)
```

## Known limits and next steps

- The deterministic compiler needs the LLM fallback (or a clearer rephrase) for novel Hinglish and mixed asks; when Azure is unavailable the agent says so via fast-mode and keeps going deterministically.
- Voice requires `SARVAM_API_KEY`; without it `/ws/voice` returns a clear unavailable message and text chat is unaffected.
- The catalog in this repo is the 622-frame clean set (from 757 images); frame assets are straight-front cutouts only by design.
- Evals are scripted, deterministic scenarios, not human conversations; use the weekly-review loop above to keep adding real cases and monitor quality after launch.
- Mirror personalisation is computed client-side per session; moving the slate/event store server-side would let preferences survive device changes and feed the chat across sessions.
