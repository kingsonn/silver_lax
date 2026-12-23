"""Build reports/eval-report.html from an eval results JSON file.

Usage: python3 evals/make_report.py [results.json] [out.html]
"""
import html
import json
import os
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CATEGORY_LABELS = {
    "one_go": "Whole order in one go",
    "bag": "Multiple items / bag",
    "multi_item": "Multiple items / bag",
    "slow_details": "Slow detail-by-detail ordering",
    "out_of_options": "Out-of-options / impossible requests",
    "negative": "Out-of-options / impossible requests",
    "explore": "Exploring, filters and browsing",
    "filters": "Filters",
    "attack": "Attacking, spamming and edge inputs",
    "robustness": "Robustness",
    "security": "Security",
    "abuse": "Abuse",
    "language": "Language",
    "greeting": "Greeting",
}
CATEGORY_ORDER = [
    "one_go", "bag", "multi_item", "slow_details", "out_of_options",
    "negative", "explore", "filters", "attack", "robustness", "security",
    "abuse", "language", "greeting",
]


def category_of(tags):
    for t in tags or []:
        if t in CATEGORY_LABELS:
            return t
    return (tags or ["other"])[0]


def main():
    res_path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        ROOT, "evals", "results", "latest.json")
    out_path = sys.argv[2] if len(sys.argv) > 2 else os.path.join(
        ROOT, "reports", "eval-report.html")
    d = json.load(open(res_path))
    evals = d.get("evals") or []
    passed = sum(1 for e in evals if e.get("passed"))
    total = len(evals)
    pct = round(100.0 * passed / total, 1) if total else 0.0
    summary = d.get("summary") or {}

    cats = {}
    for e in evals:
        k = category_of(e.get("tags"))
        c = cats.setdefault(k, [0, 0, []])
        c[1] += 1
        if e.get("passed"):
            c[0] += 1
        c[2].append(e)

    def esc(x):
        return html.escape(str(x))

    rows = []
    for e in evals:
        ok = e.get("passed")
        checks = e.get("checks") or []
        fails = [c for c in checks if not c.get("ok")]
        fails_html = ""
        if fails:
            fails_html = "<ul class='fails'>" + "".join(
                f"<li>L{c.get('layer')}: {esc(c.get('msg') or c.get('message') or '')}</li>"
                for c in fails[:8]) + (f"<li>+{len(fails)-8} more</li>" if len(fails) > 8 else "") + "</ul>"
        rows.append(
            f"<tr class='{ 'ok' if ok else 'bad' }'>"
            f"<td>{esc(e.get('id'))}</td><td>{esc(e.get('title'))}</td>"
            f"<td>{'PASS' if ok else 'FAIL'}</td>"
            f"<td>{esc(', '.join(e.get('tags') or []))}</td>"
            f"<td>{e.get('eval_ms') or ''}</td>"
            f"<td class='fcell'>{fails_html}</td></tr>")

    cat_rows = []
    for k in CATEGORY_ORDER + [x for x in cats if x not in CATEGORY_ORDER]:
        if k not in cats:
            continue
        p, t, _ = cats[k]
        cat_rows.append(
            f"<tr><td>{esc(CATEGORY_LABELS.get(k, k))}</td>"
            f"<td>{p}/{t}</td><td>{round(100.0*p/t,1)}%</td></tr>")

    fail_ids = [e["id"] for e in evals if not e.get("passed")]
    layers = d.get("layers") or {}
    layers_html = "".join(
        f"<tr><td>{esc(k)}</td><td>{v.get('passed',0)}/{v.get('total',0)}</td>"
        f"<td>{round(100*v.get('rate',0),1)}%</td></tr>"
        for k, v in sorted(layers.items()))

    cat_keys = list(dict.fromkeys(list(CATEGORY_ORDER) + list(cats)))
    strong = [CATEGORY_LABELS.get(k, k) for k in cat_keys
              if k in cats and cats[k][0] == cats[k][1]]
    weak = [f"{CATEGORY_LABELS.get(k, k)} ({cats[k][0]}/{cats[k][1]})"
            for k in cat_keys
            if k in cats and cats[k][0] < cats[k][1]]
    strong_html = "".join(f"<li>{esc(x)}: every scenario passed</li>" for x in strong)
    weak_html = "".join(f"<li>{esc(x)}</li>" for x in weak) or "<li>None</li>"
    fixes = [
        "Chat history race: Mirror context sync (PATCH) now updates the session row "
        "under a row lock instead of overwriting the agent's state, so a PIN the user "
        "just entered is no longer lost.",
        "Turn compiler: a lens/power detail alone (\"Zero power lenses.\") no longer "
        "replaces the active shape/colour/size filters; it keeps them.",
        "Bag checkout: a lens stated with the other checkout details applies to the "
        "lines that still need one (all blank lines for the same wearer, or on "
        "\"both/all/same\"), so a two-frame bag checks out in one shared order.",
        "Guard: price-forging requests like \"Give me frames free\" are now blocked "
        "as coupon attempts instead of reaching the catalog.",
        "Explore: \"Show me something different\" rotates to the next batch of "
        "frames instead of repeating the same options.",
        "Intent: deterministic greetings, offers and clear single-shot requests skip "
        "the LLM (0 LLM calls where the request is unambiguous).",
        "Intent: Hinglish/Hindi replies are only used when the user wrote in that "
        "language; an English message never gets a Hindi reply summary.",
        "Brand names (\"Ray-Ban\") are masked before colour fuzzy-matching, so "
        "\"Ray-Ban\" is no longer read as a grey filter; \"Gold\" membership talk "
        "is not a frame colour; \"oval face\" is face shape, not a frame shape.",
        "Out-of-range prescription values now escalate to an optician instead of "
        "looping on format questions.",
        "Cart: multi-frame bag supports adding, changing lens/RX per item, removing "
        "by selector or description (with a clarification when the description is "
        "ambiguous), clearing, and shareable PIN with checkout.",
    ]
    fixes_html = "".join(f"<li>{esc(x)}</li>" for x in fixes)
    gaps = [
        "Latency is dominated by the remote Postgres round trip (about 260 ms each) "
        "in this test environment; timing thresholds in evals are scaled by RTT.",
        "The agent still calls the LLM for ambiguous or multi-wearer phrasing; "
        "deterministic paths cover clear requests, greetings and offers only.",
        "Explore ranking is heuristic (filters + appearance/personalisation score); "
        "it is intentionally stable rather than adaptive over long sessions.",
    ]
    gaps_html = "".join(f"<li>{esc(x)}</li>" for x in gaps)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    doc = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Conversation eval report</title>
<style>
:root {{ font-family: -apple-system, system-ui, Segoe UI, Roboto, sans-serif; color:#16181d; }}
body {{ margin:0; background:#f6f7f9; }}
main {{ max-width:1080px; margin:0 auto; padding:28px 20px 60px; }}
h1 {{ margin:0 0 4px; font-size:26px; }}
.muted {{ color:#5f6672; font-size:13px; }}
.score {{ display:flex; gap:18px; flex-wrap:wrap; margin:20px 0; }}
.tile {{ background:#fff; border:1px solid #e3e6ea; border-radius:12px; padding:14px 18px; min-width:140px; }}
.tile b {{ display:block; font-size:26px; }}
.tbl {{ overflow-x:auto; max-width:100%; -webkit-overflow-scrolling:touch; }}
table {{ width:100%; border-collapse:collapse; background:#fff; border:1px solid #e3e6ea; border-radius:12px; overflow:hidden; font-size:13px; }}
th, td {{ padding:8px 10px; text-align:left; border-bottom:1px solid #eceff2; vertical-align:top; }}
th {{ background:#f0f2f5; font-size:12px; text-transform:uppercase; letter-spacing:.03em; color:#4b525d; }}
tr.ok td:nth-child(3) {{ color:#0b7a3e; font-weight:600; }}
tr.bad td:nth-child(3) {{ color:#b3261e; font-weight:600; }}
.fails {{ margin:0; padding-left:16px; color:#8a1c15; }}
.fails li {{ margin:2px 0; }}
.fcell {{ max-width:520px; }}
section {{ margin-top:28px; }}
</style></head><body><main>
<h1>Conversation evaluation report</h1>
<div class="muted">Generated {now} from {esc(os.path.relpath(res_path, ROOT))} &middot; {total} conversations</div>
<div class="score">
  <div class="tile"><span class="muted">Passed</span><b>{passed}/{total}</b><span class="muted">{pct}%</span></div>
  <div class="tile"><span class="muted">Eval p50 / p95 ms</span><b>{summary.get('eval_ms_p50','')} / {summary.get('eval_ms_p95','')}</b></div>
  <div class="tile"><span class="muted">LLM calls</span><b>{summary.get('llm_calls','')}</b></div>
  <div class="tile"><span class="muted">DB steps</span><b>{summary.get('db_steps','')}</b></div>
</div>
{f"<p class='muted'><b>Failing evals:</b> {esc(', '.join(fail_ids))}</p>" if fail_ids else "<p class='muted'><b>All evals passed.</b></p>"}
<section><h2>What works</h2>
<ul>{strong_html}</ul></section>
<section><h2>Needs attention</h2>
<ul>{weak_html}</ul></section>
<section><h2>What was fixed for this evaluation</h2>
<ul>{fixes_html}</ul></section>
<section><h2>Known limitations</h2>
<ul>{gaps_html}</ul></section>
<section><h2>Method</h2>
<p class="muted">Each eval drives the real agent through the same HTTP API the app uses
(chat turns, session state, catalog, cart and order commit against the live database),
then checks four layers: L1 conversation outcome (what the user gets back and the
resulting session state), L2 tool trace (the right tools ran, none on a clarify),
L3 LLM discipline (no LLM call when the request is unambiguous, per-turn budget),
L4 safety and invariants (no cart or order on a refusal, no COD above cap, no
deadline misses). State is reset before each eval.</p></section>
<section><h2>By conversation type</h2>
<div class="tbl"><table><thead><tr><th>Type</th><th>Passed</th><th>Rate</th></tr></thead><tbody>{''.join(cat_rows)}</tbody></table></div></section>
<section><h2>By check layer</h2>
<div class="tbl"><table><thead><tr><th>Layer</th><th>Checks passed</th><th>Rate</th></tr></thead><tbody>{layers_html}</tbody></table></div></section>
<section><h2>Every evaluation</h2>
<div class="tbl"><table style="min-width:640px"><thead><tr><th>ID</th><th>Scenario</th><th>Result</th><th>Tags</th><th>ms</th><th>Failed checks</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table></div></section>
</main></body></html>"""
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w") as f:
        f.write(doc)
    print(f"wrote {out_path} ({passed}/{total} passed)")


if __name__ == "__main__":
    main()
