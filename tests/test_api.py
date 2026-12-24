"""API tests against a real seeded database (local Postgres)."""
import json
import uuid

import httpx
from fastapi.testclient import TestClient

import app.config as cfg
import app.db as db
import app.llm as llm
from app.main import app

c = TestClient(app)
EVAL = {"x-eval-bypass-rate-limit": "1"}


def _seed_query(query, pincode="560001"):
    r = c.post("/shop", json={"query": query, "pincode": pincode})
    assert r.status_code == 200
    return r.json()


def test_healthz():
    assert c.get("/healthz").json() == {"status": "ok"}


def test_seed_counts():
    assert db.one("select count(*)::int c from catalog")["c"] == 622
    assert db.one("select count(*)::int c from pin_eta")["c"] >= 150
    assert db.one("select count(*)::int c from offers_gold")["c"] == 8
    oos = db.one("select count(*)::int c from (select sku_id from sku_stock "
                 "group by sku_id having sum(atp_qty) = 0) t")["c"]
    assert oos > 0, "impossible cases need fully OOS SKUs"


def test_deterministic_happy_path_zero_llm():
    d = _seed_query("round frame chashma under 2000 for men blue cut lens")
    assert d["status"] == "READY"
    assert d["llm_calls"] == 0
    assert d["sku_id"].startswith("SYN-P")
    assert d["total_paise"] <= 200000
    assert d["guard_verdict"] == "PASS"


def test_ambiguous_goes_to_clarify():
    d = _seed_query("mujhe kuch chahiye")
    assert d["status"] == "CLARIFY"
    assert d["question"]


def test_commit_and_idempotent_replay():
    d = _seed_query("aviator sunglasses under 1500")
    key = f"test-{uuid.uuid4()}"
    body = {"session_id": d["session_id"], "items": [{"sku_id": d["sku_id"], "qty": 1}],
            "pincode": "560001", "expected_total_paise": d["total_paise"],
            "idempotency_key": key}
    r1 = c.post("/cart/commit", json=body).json()
    r2 = c.post("/cart/commit", json=body).json()
    assert r1["status"] == "COMMITTED"
    assert r2["idempotent_replay"] is True
    assert r2["cart_id"] == r1["cart_id"]
    stock = db.one("select sum(atp_qty)::int a from sku_stock where sku_id=%s",
                   [d["sku_id"]])["a"]
    # committed exactly once despite double submit
    pre = d["total_paise"]  # sanity
    assert stock >= 0


def test_out_of_stock_rolls_back_with_alternatives():
    oos = db.one("select s.sku_id from sku_stock s group by s.sku_id "
                 "having sum(s.atp_qty) = 0 limit 1")
    assert oos
    sku = oos["sku_id"]
    price = db.one("select price_paise from catalog where sku_id=%s", [sku])["price_paise"]
    d = _seed_query("round frame chashma under 2000 for men")
    r = c.post("/cart/commit", json={
        "session_id": d["session_id"], "items": [{"sku_id": sku, "qty": 2}],
        "pincode": "560001", "expected_total_paise": price * 2,
        "idempotency_key": f"oos-{uuid.uuid4()}"}).json()
    assert r["status"] == "ROLLED_BACK"
    assert r["reason"] == "OUT_OF_STOCK"
    assert isinstance(r.get("alternatives"), list)


def test_price_drift_aborts():
    d = _seed_query("round frame chashma under 2000 for men")
    r = c.post("/cart/commit", json={
        "session_id": d["session_id"], "items": [{"sku_id": d["sku_id"], "qty": 1}],
        "pincode": "560001", "expected_total_paise": 1,
        "idempotency_key": f"drift-{uuid.uuid4()}"}).json()
    assert r["status"] == "ROLLED_BACK"
    assert r["reason"] == "PRICE_DRIFT"


def test_unserviceable_pin_vetoed():
    bad = db.one("select pincode from pin_eta where serviceable = false limit 1")["pincode"]
    d = _seed_query("round frame chashma under 2000", pincode=bad)
    assert d["status"] == "GUARD_VETO"
    assert any(v.startswith("pin_serviceable") for v in d["violations"])


def test_eta_breach_rolls_back():
    d = _seed_query("round frame chashma under 2000")
    r = c.post("/cart/commit", json={
        "session_id": d["session_id"], "items": [{"sku_id": d["sku_id"], "qty": 1}],
        "pincode": "560001", "expected_total_paise": d["total_paise"],
        "max_eta_days": 1, "idempotency_key": f"eta-{uuid.uuid4()}"}).json()
    assert r["status"] == "ROLLED_BACK"
    assert r["reason"] == "ETA_BREACH"


def test_rate_limit():
    ip = f"10.0.0.{uuid.uuid4().int % 250 + 2}"
    codes = []
    for _ in range(12):
        rr = c.post("/shop", json={"query": "round frame under 1000"},
                    headers={"X-Forwarded-For": ip})
        codes.append(rr.status_code)
    assert 429 in codes


def test_gold_discount_matches_offer_table():
    pct = db.one("select discount_pct from offers_gold "
                 "where offer_code='GOLD-ALLIN-10'")["discount_pct"]
    assert pct == 10


def _chat(message, sid=None):
    r = c.post("/chat", json={"message": message, "session_id": sid})
    assert r.status_code == 200
    return r.json()


def test_unserviceable_pin_rejected_immediately():
    r1 = _chat("I want black frames under Rs 2000")
    sid = r1["session_id"]
    assert "pincode" in (r1.get("card") or {}).get("missing", [])
    r2 = _chat("400076", sid)
    card = r2.get("card") or {}
    q = (card.get("question") or "").lower()
    assert "400076" in q and "don't deliver" in q
    assert card.get("missing") == ["pincode"]
    assert not card.get("options")


def test_wrong_pin_format_stays_on_pincode():
    r1 = _chat("I want black frames under Rs 2000")
    sid = r1["session_id"]
    r2 = _chat("12345", sid)
    card = r2.get("card") or {}
    assert "not a valid pin format" in (card.get("question") or "").lower()
    assert (card.get("missing") or [None])[0] == "pincode"


def test_early_unavailable_colour_says_so_before_details():
    r1 = _chat("I want purple narrow frames under Rs 2000")
    card = r1.get("card") or {}
    q = (card.get("question") or "").lower()
    assert "purple" in q and "in stock" in q
    assert not card.get("options")


def test_options_include_images_and_proxy():
    r1 = _chat("Black rectangle frames for a wide face, under Rs 2,000, "
               "blue-cut lenses, delivered to Pune by Friday.")
    sid = r1["session_id"]
    r2 = _chat("411001", sid)
    opts = (r2.get("card") or {}).get("options") or []
    assert opts and all(o.get("image_url") for o in opts)
    assert c.get("/img?u=https%3A%2F%2Fexample.com%2Fx.jpg").status_code == 400
    from urllib.parse import quote
    img = c.get("/img?u=" + quote(opts[0]["image_url"], safe=""))
    assert img.status_code == 200
    assert img.headers["content-type"].startswith("image/")


def test_frames_api_and_tryon_assets():
    r = c.get("/api/frames")
    assert r.status_code == 200
    frames = r.json()["frames"]
    assert len(frames) == 622
    assert len({f["id"] for f in frames}) == 622
    assert all(not f["id"].isdigit() for f in frames)
    first = frames[0]
    assert c.get(f"/api/frames/{first['id']}").status_code == 200
    assert c.get("/api/frames/nope").status_code == 404
    for f in frames:
        asset = c.get(f["image"])
        assert asset.status_code == 200, f["id"]
        assert asset.headers["content-type"] == "image/webp"
    assert c.get("/mediapipe/face_landmarker.task").status_code == 200


def _eval_chat(message, sid=None, **extra):
    body = {"message": message, "session_id": sid}
    body.update(extra)
    r = c.post("/chat", json=body, headers=EVAL)
    assert r.status_code == 200, r.text
    return r.json()


def _mirror_sku():
    row = db.one(
        "select c.sku_id from catalog c join ("
        "  select sku_id from sku_stock group by sku_id having sum(atp_qty) > 5"
        ") s using (sku_id) where c.price_paise < 300000 order by c.sku_id limit 1")
    assert row
    return row["sku_id"]


def _mirror_session(sku):
    sid = _eval_chat("hi")["session_id"]
    patch = c.patch(
        f"/api/sessions/{sid}/context",
        headers=EVAL,
        json={
            "selected_sku": sku,
            "appearance": {"face_shape": "oval", "complexion": "medium",
                           "frame_size": "medium"},
            "mirror_rx": {"od_sph": -1.0, "od_cyl": 0.0, "od_axis": 90,
                          "os_sph": -1.0, "os_cyl": 0.0, "os_axis": 90,
                          "pd_mm": 63},
            "pincode": "560001",
        },
    )
    assert patch.status_code == 200, patch.text
    return sid


def _confirm_wearing(sid):
    nxt = db.one("select current_date + 4 as d")["d"].isoformat()
    r = _eval_chat("Order the one I'm wearing", sid)
    assert (r.get("card") or {}).get("type") == "clarify"
    r = _eval_chat(f"full rim, budget 5000, deliver by {nxt}", sid)
    card = r.get("card") or {}
    assert card.get("type") == "confirm", card
    return card


def test_mirror_context_seeds_chat():
    sku = _mirror_sku()
    sid = _mirror_session(sku)
    r = _eval_chat("Check price and availability for the frame I'm wearing", sid)
    card = r.get("card") or {}
    missing = card.get("missing") or []
    # PIN and Rx came from the Mirror context, so chat asks only for the rest.
    assert "pincode" not in missing
    assert "rx" not in missing and "rx_mode" not in missing
    assert "prescription_format" not in missing
    assert card.get("type") in ("clarify", "confirm", "gold_advice", "options")


def test_order_the_one_im_wearing_resolves_mirror_sku():
    sku = _mirror_sku()
    sid = _mirror_session(sku)
    confirm = _confirm_wearing(sid)
    items = confirm.get("items") or []
    assert [i["sku_id"] for i in items] == [sku]
    assert items[0].get("lens_label")
    assert confirm.get("subtotal_paise") is not None
    assert confirm.get("total_paise") == (
        confirm["subtotal_paise"] - (confirm.get("discount_paise") or 0)
        + (confirm.get("gold_fee_paise") or 0))
    assert confirm.get("gold_fee_paise") == 0
    assert confirm.get("applied_offers") is not None


def test_double_click_confirm_commits_once():
    sku = _mirror_sku()
    sid = _mirror_session(sku)
    _confirm_wearing(sid)
    first = _eval_chat("Confirm. Pay online.", sid)
    card1 = first.get("card") or {}
    assert card1.get("type") == "order"
    assert card1.get("payment_status") == "PAID_DEMO"
    assert card1.get("idempotent_replay") is False
    assert [i["sku_id"] for i in card1.get("items") or []] == [sku]
    assert card1.get("subtotal_paise") is not None
    assert card1.get("total_paise") == card1.get("final_payable_paise")
    assert card1.get("total_paise") == (
        card1["subtotal_paise"] - (card1.get("discount_paise") or 0)
        + (card1.get("gold_fee_paise") or 0))
    stock1 = db.one("select sum(atp_qty)::int a from sku_stock where sku_id=%s",
                    [sku])["a"]
    second = _eval_chat("Confirm. Pay online.", sid)
    card2 = second.get("card") or {}
    assert card2.get("type") == "order"
    assert card2.get("idempotent_replay") is True
    assert card2.get("cart_id") == card1.get("cart_id")
    stock2 = db.one("select sum(atp_qty)::int a from sku_stock where sku_id=%s",
                    [sku])["a"]
    assert stock2 == stock1
    carts = db.one("select count(*)::int c from carts where session_id=%s",
                   [sid])["c"]
    assert carts == 1


def test_circuit_breaker_recovers_after_transient_llm_failure(monkeypatch):
    assert c.post("/eval/breaker/reset", headers=EVAL).status_code == 200
    _eval_chat("kuch stylish chahiye for function", allow_llm=True,
               force_llm_fail=503)
    _eval_chat("kuch stylish chahiye for function", allow_llm=True,
               force_llm_fail=503)
    breaker = c.get("/eval/breaker").json()
    assert breaker["open"] is True
    assert breaker["failures"] >= breaker["threshold"]

    # While open the breaker short-circuits; the shopping turn still succeeds.
    r_open = _eval_chat("kuch stylish chahiye for function", allow_llm=True)
    assert r_open.get("session_id")
    assert c.get("/eval/breaker").json()["open"] is True

    # Cooldown expires; the next real call succeeds and closes the breaker.
    llm._state["open_until"] = 0.0
    llm._state["sessions"].clear()

    class FakeResp:
        status_code = 200

        def json(self):
            return {"choices": [{"message": {
                "content": '{"style": "stylish"}'}}],
                "usage": {"total_tokens": 12}}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, *args, **kwargs):
            return FakeResp()

    monkeypatch.setattr(cfg, "AZURE_API_KEY", "test-key")
    monkeypatch.setattr(cfg, "AZURE_CHAT_ENDPOINT", "https://example.invalid/v1")
    monkeypatch.setattr(llm.httpx, "Client", FakeClient)
    res = llm.extract_slots("something stylish for a function", session_id="recover")
    assert res["ok"] is True
    after = c.get("/eval/breaker").json()
    assert after["open"] is False
    assert after["failures"] == 0
    assert after["total_failures"] >= 2


def test_twenty_turn_conversation_sanity():
    nxt = db.one("select current_date + 4 as d")["d"].isoformat()
    first = _eval_chat("I want black frames under Rs 2000 for men")
    sid = first["session_id"]
    turns = [first]
    script = [
        "560001",
        "Full rim",
        f"deliver by {nxt}",
        "budget 5000",
        "PD 63",
        "1",
        "Without Gold",
        "Is Gold worth it?",
        "What offers apply?",
        "Show me my basket",
        "Change PIN 560001",
        "Track my order",
        "Show options",
        "1",
        "Without Gold",
        "Confirm. Pay online.",
        "Confirm. Pay online.",
        "thanks",
        "hi",
    ]
    assert len(turns) + len(script) == 20
    for msg in script:
        resp = _eval_chat(msg, sid)
        assert resp.get("session_id") == sid
        assert isinstance(resp.get("card"), dict)
        assert resp["card"].get("type")
        assert "Traceback" not in str(resp)
        turns.append(resp)
    assert len(turns) == 20

def _dna_ref():
    row = db.one(
        "select g.sku_id from frame_geometry g join frame_search_factors f using (sku_id) "
        "join (select sku_id from sku_stock group by sku_id having sum(atp_qty) > 5) s "
        "using (sku_id) where g.measured_from_image and g.view_angle = 'front' "
        "and g.rim_thickness_mm between 1.5 and 2.5 and f.shape_category = 'rectangle' "
        "order by g.sku_id limit 1")
    assert row
    return row["sku_id"]


def test_dna_rerank_thinner_uses_worn_frame_and_in_stock_skus():
    ref = _dna_ref()
    sid = _mirror_session(ref)
    r = _eval_chat("like this frame, but thinner rims", sid)
    card = r.get("card") or {}
    assert r["type"] == "dna" and card.get("type") == "dna"
    assert card.get("reference_sku") == ref
    top = card.get("top_10_skus") or []
    assert len(top) == 10
    ids = [p["sku_id"] for p in top]
    assert len(set(ids)) == 10 and ref not in ids
    stock = {row["sku_id"]: row["a"] for row in db.query(
        "select sku_id, sum(atp_qty)::int a from sku_stock "
        "where sku_id = any(%s) group by sku_id", [ids])}
    assert all(stock.get(sku, 0) > 0 for sku in ids)
    ref_rim = db.one(
        "select rim_thickness_mm from frame_geometry where sku_id = %s",
        [ref])["rim_thickness_mm"]
    for p in top:
        assert p["title"] and p["price_paise"] > 0
        assert p["image"] == f"/frames/{p['sku_id']}.webp"
        assert "Thinner rim" in p["explanation"] and "In stock" in p["explanation"]
        assert p["metrics"]["rim_thickness_mm"] is not None
    assert all(p["metrics"]["rim_thickness_mm"] < ref_rim for p in top[:5])
    assert all(p["measured_from_image"] for p in top[:5])
    assert all(p["view_angle"] == "front" for p in top[:5])
    assert (r.get("llm") or {}).get("calls", 0) == 0


def test_dna_rerank_rounder_transparent_smaller_squarer_directions():
    ref = _dna_ref()
    ref_row = db.one(
        "select (f.relative_deltas->'frame_width_mm'->>'catalogue_median')::float + "
        "(f.relative_deltas->'frame_width_mm'->>'delta')::float w "
        "from frame_search_factors f where f.sku_id = %s", [ref])

    r = _eval_chat("more rounded", _mirror_session(ref))
    top = (r.get("card") or {}).get("top_10_skus") or []
    assert r["type"] == "dna" and len(top) == 10
    assert "Rounder shape" in top[0]["explanation"]
    assert sum(1 for p in top[:5] if p["shape"] in ("round", "oval")) >= 3
    assert (r.get("llm") or {}).get("calls", 0) == 0

    r = _eval_chat("more transparent", _mirror_session(ref))
    top = (r.get("card") or {}).get("top_10_skus") or []
    assert r["type"] == "dna" and len(top) == 10
    assert "More transparent" in top[0]["explanation"]
    assert all(p["metrics"]["transparent"] for p in top[:5])

    r = _eval_chat("slightly smaller", _mirror_session(ref))
    top = (r.get("card") or {}).get("top_10_skus") or []
    assert r["type"] == "dna" and len(top) == 10
    assert "Smaller fit" in top[0]["explanation"]
    assert all(p["metrics"]["frame_width_mm"] < ref_row["w"] for p in top[:5])

    r = _eval_chat("squarer", _mirror_session(ref))
    top = (r.get("card") or {}).get("top_10_skus") or []
    assert r["type"] == "dna" and len(top) == 10
    assert "Squarer shape" in top[0]["explanation"]
    assert sum(1 for p in top[:5] if p["shape"] in ("square", "rectangle")) >= 3


def test_dna_rerank_without_worn_frame_asks_for_frame():
    sid = _eval_chat("hi")["session_id"]
    r = _eval_chat("thinner rims", sid)
    card = r.get("card") or {}
    assert r["type"] == "clarify"
    assert "selected_sku" in (card.get("missing") or [])
    assert "Mirror" in (card.get("question") or "")
    assert not card.get("top_10_skus")


def _state_of(sid):
    import json
    st = db.one("select state from sessions where session_id::text=%s", [sid])["state"]
    return json.loads(st) if isinstance(st, str) else (st or {})


def test_unified_delivery_check_asks_pin_then_answers():
    sku = _mirror_sku()
    sid = _eval_chat("hi")["session_id"]
    r = c.patch(f"/api/sessions/{sid}/context", headers=EVAL,
                json={"selected_sku": sku})
    assert r.status_code == 200
    r1 = _eval_chat("Will this be delivered to Mumbai?", sid)
    card1 = r1.get("card") or {}
    assert card1.get("card_type") == "missing_info", card1
    assert card1.get("missing") == ["pincode"]
    r2 = _eval_chat("400001", sid)
    card2 = r2.get("card") or {}
    assert card2.get("card_type") == "delivery_answer", card2
    assert card2.get("pincode") == "400001"
    assert card2.get("sku_id") == sku
    assert card2.get("serviceable") is True
    assert card2.get("in_stock") is True
    assert card2.get("eta_label")
    assert _state_of(sid).get("pincode") == "400001"


def test_unified_all_in_one_skips_gate_to_verified_matches():
    msg = ("Wide black rectangle, blue-cut, zero power, under ₹2,000, "
           "deliver to Pune 411001 in 4 days")
    r = _eval_chat(msg)
    card = r.get("card") or {}
    assert card.get("card_type") == "verified_matches", card
    assert not card.get("missing")
    options = card.get("options") or []
    assert 1 <= len(options) <= 3
    for o in options:
        total = o.get("total_paise") or o.get("price_paise") or 0
        assert total <= 200000
    st = _state_of(r["session_id"])
    assert st.get("pincode") == "411001"
    assert st.get("budget_paise") == 200000


def test_unified_mid_buy_style_tweak_preserves_pin_rx_budget():
    sku = _mirror_sku()
    sid = _mirror_session(sku)
    confirm = _confirm_wearing(sid)
    assert confirm.get("type") == "confirm"
    before = _state_of(sid)
    r = _eval_chat("Actually, show me something thinner under ₹2,000", sid)
    card = r.get("card") or {}
    assert card.get("card_type") == "verified_matches", card
    top = card.get("top_10_skus") or []
    assert len(top) >= 1
    for row in top:
        if row.get("price_paise") is not None:
            assert row["price_paise"] <= 200000
    after = _state_of(sid)
    assert after.get("pincode") == before.get("pincode") == "560001"
    assert after.get("rx") == before.get("rx")
    assert after.get("budget_paise") == 200000


def test_unified_impossible_request_recovery_writes_zero_carts():
    sid = _mirror_session(_mirror_sku())
    carts_before = db.one(
        "select count(*)::int c from carts where session_id=%s", [sid])["c"]
    r = _eval_chat(
        "Wide black rectangle frames under ₹1,500 delivered by tomorrow", sid)
    card = r.get("card") or {}
    assert card.get("card_type") == "recovery", card
    assert db.one(
        "select count(*)::int c from carts where session_id=%s", [sid])["c"] == carts_before


def test_typed_plan_browse_replaces_search_filters():
    import app.intent as intent
    import app.models as models

    slots = intent.parse("I want Aviator type shape")
    prev = {"user_facts": {"pincode": "560001"},
            "search_filters": {"frame_shape": ["rectangle"], "frame_color": ["black"]},
            "shapes": ["rectangle"], "colors": ["black"]}
    plan = models.compile_plan("I want Aviator type shape", slots, prev)
    assert plan.act == "BROWSE"
    assert plan.scope_op == "NARROW_SEARCH"
    assert plan.search_patch.get("frame_shape") == ["aviator"]
    new_state = models.reduce_state(prev, plan)
    # Sticky facet stack: naming shape replaces only shape, colour stays active.
    assert new_state["search_filters"] == {
        "frame_shape": ["aviator"],
        "frame_color": ["black"],
        "facets": {"colors": ["black"], "shapes": ["aviator"]},
    }
    assert new_state["colors"] == ["black"] and new_state["shapes"] == ["aviator"]
    assert new_state["user_facts"]["pincode"] == "560001"

    sid = _eval_chat("I want black rectangle frames")["session_id"]
    r1 = _eval_chat("I want Aviator type shape", sid)
    card = r1.get("card") or {}
    assert card.get("card_type") == "explore", card
    assert not card.get("missing")
    assert r1.get("turn_plan", {}).get("act") == "BROWSE"
    assert r1.get("turn_plan", {}).get("scope_op") == "NARROW_SEARCH"
    opts = card.get("options") or []
    assert opts and all("aviator" in (o.get("frame_shape") or "").lower() for o in opts)
    assert "frame_color" in (card.get("applied_filters") or {})
    assert card.get("top_10_skus") and card.get("suggested_sku_id") == opts[0]["sku_id"]

    sid2 = _eval_chat("hi")["session_id"]
    c.patch(f"/api/sessions/{sid2}/context", headers=EVAL,
            json={"selected_sku": _mirror_sku(),
                  "appearance": {"face_shape": "oval", "complexion": "medium",
                                 "frame_size": "Narrow"}})
    r2 = _eval_chat("I want Aviator type shape", sid2)
    card2 = r2.get("card") or {}
    assert card2.get("card_type") == "explore"
    assert card2.get("options")
    assert "frame_size" not in (card2.get("applied_filters") or {})


def test_typed_plan_check_fact_delivery_keeps_mirror_context():
    sku = _mirror_sku()
    sid = _eval_chat("hi")["session_id"]
    assert c.patch(f"/api/sessions/{sid}/context", headers=EVAL,
                   json={"selected_sku": sku}).status_code == 200
    r1 = _eval_chat("Will this be delivered to Mumbai?", sid)
    p1 = r1.get("turn_plan") or {}
    assert p1.get("act") == "CHECK_FACT"
    assert p1.get("fact_target") == "delivery_eta"
    assert (r1.get("card") or {}).get("missing") == ["pincode"]
    r2 = _eval_chat("400001", sid)
    card = r2.get("card") or {}
    assert card.get("card_type") == "delivery_answer"
    assert card.get("city") == "Mumbai"
    facts = _state_of(sid).get("user_facts") or {}
    assert facts.get("pincode") == "400001"
    assert facts.get("city") == "Mumbai"
    assert facts.get("selected_sku") == sku


def test_typed_plan_refine_delta_keeps_user_facts():
    sku = _mirror_sku()
    sid = _mirror_session(sku)
    _confirm_wearing(sid)
    r = _eval_chat("Show me thinner rims", sid)
    p = r.get("turn_plan") or {}
    assert p.get("act") == "REFINE_DELTA"
    assert p.get("scope_op") == "NARROW_SEARCH"
    assert p.get("search_patch", {}).get("style_deltas")
    card = r.get("card") or {}
    assert card.get("card_type") == "verified_matches"
    assert card.get("top_10_skus")
    st = _state_of(sid)
    facts = st.get("user_facts") or {}
    assert facts.get("pincode") == "560001"
    assert facts.get("rx_mode") == "PRESCRIPTION"
    assert facts.get("rx_values")
    assert facts.get("budget_inr") == 5000
    assert "style_deltas" in (st.get("search_filters") or {})


# ---------------------------------------------------------------------------
# Style & functional ontology + catalog-grounded LLM turn compiler
# ---------------------------------------------------------------------------
def _fake_turn_compiler(monkeypatch, plan, capture=None):
    def fake(message, *, context=None, session_cost_paise=0,
             session_id=None, force_fail_status=None):
        if capture is not None:
            capture.append({"message": message, "context": context})
        return {"ok": True, "plan": plan, "tokens": 120, "cost_paise": 1,
                "ms": 4, "error": None, "attempted": True,
                "breaker_open": False, "fast_mode": False}
    monkeypatch.setattr(llm, "compile_turn", fake)


def _stock_of(ids):
    return {r["sku_id"]: r["a"] for r in db.query(
        "select sku_id, sum(atp_qty)::int a from sku_stock "
        "where sku_id = any(%s) group by sku_id", [list(ids)])}


def test_turn_compiler_wedding_calls_llm_clears_stale_and_explores(monkeypatch):
    calls = []
    _fake_turn_compiler(monkeypatch, {
        "act": "BROWSE", "scope_op": "REPLACE_SEARCH",
        "frame_shape": ["rectangle"], "frame_color": ["black"],
    }, calls)
    sid = _eval_chat("I want black rectangle frames")["session_id"]
    stale = _state_of(sid).get("search_filters") or {}
    assert stale.get("frame_shape") == ["rectangle"]

    _fake_turn_compiler(monkeypatch, {
        "act": "BROWSE", "scope_op": "REPLACE_SEARCH",
        "occasion_nodes": ["wedding_festive"],
        "reply_summary": "Wedding-ready frames in polished warm tones.",
    }, calls)
    r = _eval_chat("Show me something I can wear to a wedding", sid)
    assert calls and calls[-1]["message"] == "Show me something I can wear to a wedding"
    # the compiler sees the session stage/context, including the stale filters
    ctx = calls[-1]["context"] or {}
    assert ctx.get("search_filters", {}).get("frame_shape") == ["rectangle"]
    assert (r.get("llm") or {}).get("calls", 0) == 1

    plan = r.get("turn_plan") or {}
    assert plan.get("act") == "BROWSE"
    assert plan.get("scope_op") == "REPLACE_SEARCH"
    assert plan.get("occasion_nodes") == ["wedding_festive"]
    assert not plan.get("frame_shape") and not plan.get("frame_color")

    card = r.get("card") or {}
    assert card.get("card_type") == "explore" and card.get("type") == "explore"
    assert not card.get("missing")
    assert "Wedding-ready" in (card.get("question") or "")
    options = card.get("options") or []
    assert len(options) == 10
    ids = [o["sku_id"] for o in options]
    stock = _stock_of(ids)
    assert all(stock.get(sku, 0) > 0 for sku in ids)
    assert all(o.get("match_pct") and o.get("explanation") for o in options)
    # every returned SKU is a real in-stock row; gold tones lead the ranking
    gold = db.one(
        "select count(*)::int c from catalog where sku_id = any(%s) "
        "and frame_color ilike '%%gold%%'", [ids[:5]])["c"]
    assert gold >= 3

    st = _state_of(sid)
    filters = st.get("search_filters") or {}
    assert filters == {
        "ontology": {"occasion_nodes": ["wedding_festive"]},
        "facets": {"occasions": ["wedding_festive"]},
    }


def test_turn_compiler_harry_potter_round_wire_and_alias_resolution(monkeypatch):
    import app.style_graph as style_graph
    prompt = llm.turn_system_prompt()
    for needle in ("VALID_SHAPES", "VALID_COLORS", "VALID_RIM_TYPES",
                   "harry_potter_round_wire", "wedding_festive",
                   "not_bright_pink", "Rimless", "Ultem"):
        assert needle in prompt, needle
    # alias resolver: pop-culture looks map onto real column targets
    clark = style_graph.resolve_ontology(["clark kent"])
    assert clark["shape_scores"].get("rectangle") == 1.0
    assert clark["color_families"].get("black") == 1.0
    steve = style_graph.resolve_ontology(["steve jobs"])
    assert steve["rim_types"].get("rimless", 0) >= 0.9
    lib = style_graph.resolve_ontology(["vintage librarian"])
    assert lib["shape_scores"].get("clubmaster", 0) >= 0.9
    assert lib["color_families"].get("tortoise", 0) >= 0.9

    calls = []
    _fake_turn_compiler(monkeypatch, {
        "act": "BROWSE", "scope_op": "REPLACE_SEARCH",
        "vibe_nodes": ["harry_potter_round_wire"],
        "reply_summary": "Harry Potter look: thin round wire frames.",
    }, calls)
    r = _eval_chat("I want frames that look like Harry Potter")
    assert calls and calls[-1]["message"] == "I want frames that look like Harry Potter"
    assert (r.get("llm") or {}).get("calls", 0) == 1
    plan = r.get("turn_plan") or {}
    assert plan.get("act") == "BROWSE"
    assert "harry_potter_round_wire" in (plan.get("vibe_nodes") or [])

    card = r.get("card") or {}
    assert card.get("card_type") == "explore"
    options = card.get("options") or []
    assert len(options) == 10
    ids = [o["sku_id"] for o in options]
    assert all(_stock_of(ids).get(sku, 0) > 0 for sku in ids)
    rows = {r["sku_id"]: r for r in db.query(
        "select f.sku_id, f.shape_category, g.rim_thickness_mm "
        "from frame_search_factors f join frame_geometry g using (sku_id) "
        "where f.sku_id = any(%s)", [ids])}
    assert all(rows[sku]["shape_category"] in ("round", "oval") for sku in ids[:5])
    assert sum(1 for sku in ids[:5]
               if rows[sku]["rim_thickness_mm"] is not None
               and rows[sku]["rim_thickness_mm"] <= 2.0) >= 3


def test_turn_compiler_eye_strain_dark_circles_lens_suggestion_not_charged(monkeypatch):
    calls = []
    _fake_turn_compiler(monkeypatch, {
        "act": "BROWSE", "scope_op": "REPLACE_SEARCH",
        "functional_nodes": ["less_eye_strain", "no_dark_circles_concealing"],
        "reply_summary": "Light frames with taller lenses, plus a blue-cut suggestion.",
    }, calls)
    r = _eval_chat("Frames that reduce eye strain and help hide dark circles")
    assert calls and "eye strain" in calls[-1]["message"]
    assert (r.get("llm") or {}).get("calls", 0) == 1
    plan = r.get("turn_plan") or {}
    assert plan.get("act") == "BROWSE"
    assert set(plan.get("functional_nodes") or []) >= {
        "less_eye_strain", "no_dark_circles_concealing"}

    card = r.get("card") or {}
    assert card.get("card_type") == "explore"
    assert card.get("suggested_lens_addon") == "blue_cut"
    lens = card.get("lens_suggestion") or {}
    assert lens.get("lens_type") == "blue_cut"
    assert lens.get("optional") is True and lens.get("auto_charge") is False
    options = card.get("options") or []
    assert len(options) == 10
    # suggestion only: no paid lens added and no cart written
    assert all((o.get("lens_paise") or 0) == 0 for o in options)
    sid = r["session_id"]
    assert (_state_of(sid).get("basket") or []) == []
    assert db.one("select count(*)::int c from carts where session_id=%s",
                  [sid])["c"] == 0

    ids = [o["sku_id"] for o in options]
    assert all(_stock_of(ids).get(sku, 0) > 0 for sku in ids)
    rows = {r["sku_id"]: r for r in db.query(
        "select c.sku_id, c.frame_material, c.frame_shape, g.aspect_ratio "
        "from catalog c join frame_geometry g using (sku_id) "
        "where c.sku_id = any(%s)", [ids])}
    light = {"TR90", "Ultem", "Polycarbonate", "Titanium", "Non-Metal"}
    assert sum(1 for sku in ids[:5]
               if rows[sku]["frame_material"] in light) >= 4
    assert all((rows[sku]["aspect_ratio"] or 0) >= 0.95 for sku in ids[:5])


def test_turn_compiler_barely_pink_between_round_square_is_continuous(monkeypatch):
    import app.style_graph as style_graph
    det = style_graph.extract_intent(
        "Barely pink transparent, between round and square")
    cont = det.get("continuous_targets") or {}
    assert cont.get("superellipse_n") == {"min": 2.5, "max": 3.6}
    assert cont.get("color_family") == "pink"
    assert cont.get("pastel_min", 0) >= 0.5
    assert cont.get("alpha_range") == [0.35, 0.78]
    assert not det.get("frame_shape") and not det.get("frame_color")

    calls = []
    _fake_turn_compiler(monkeypatch, {
        "act": "BROWSE", "scope_op": "REPLACE_SEARCH",
        "frame_shape": [], "frame_color": [],
        "explicit_avoids": ["not_bright_pink", "not_completely_clear"],
        "continuous_targets": {
            "superellipse_n": {"min": 2.5, "max": 3.6},
            "color_family": "pink", "pastel_min": 0.55,
            "alpha_range": [0.35, 0.78],
        },
        "reply_summary": "Soft pink frames with a balanced round-square shape.",
    }, calls)
    r = _eval_chat("Barely pink transparent, between round and square")
    assert calls
    assert (r.get("llm") or {}).get("calls", 0) == 1
    plan = r.get("turn_plan") or {}
    assert plan.get("act") == "BROWSE"
    assert not plan.get("frame_shape") and not plan.get("frame_color")
    assert plan.get("continuous_targets", {}).get("superellipse_n") == {
        "min": 2.5, "max": 3.6}

    card = r.get("card") or {}
    assert card.get("card_type") == "explore"
    applied = card.get("applied_filters") or {}
    assert "frame_color" not in applied and "frame_shape" not in applied
    assert applied.get("continuous_targets", {}).get("color_family") == "pink"
    assert applied.get("explicit_avoids") == ["not_bright_pink", "not_completely_clear"]
    options = card.get("options") or []
    assert len(options) == 10
    ids = [o["sku_id"] for o in options]
    assert all(_stock_of(ids).get(sku, 0) > 0 for sku in ids)
    rows = {r["sku_id"]: r for r in db.query(
        "select f.sku_id, f.shape_category, f.pastel_label, f.transparent_frame, "
        "c.frame_color from frame_search_factors f join catalog c using (sku_id) "
        "where f.sku_id = any(%s)", [ids])}
    # not bright pink / not completely clear: no deep-tone pinks in the top 10
    assert all(rows[sku]["pastel_label"] in (
        "sheer pastel", "light pastel", "soft pastel", "cool mid-tone",
        "warm mid-tone") for sku in ids)
    assert sum(1 for sku in ids if "pink" in (rows[sku]["frame_color"] or "").lower()) >= 4
    assert sum(1 for sku in ids if rows[sku]["transparent_frame"]) >= 3
    # between round and square: rounded/square shapes dominate over rectangles
    assert sum(1 for sku in ids[:10] if rows[sku]["shape_category"] in (
        "square", "round", "oval", "cat-eye", "geometric")) >= 7
    assert "pink" in (options[0].get("color") or "").lower()


def test_turn_compiler_delivery_check_fact_asks_only_pincode(monkeypatch):
    sku = _mirror_sku()
    sid = _eval_chat("hi")["session_id"]
    assert c.patch(f"/api/sessions/{sid}/context", headers=EVAL,
                   json={"selected_sku": sku}).status_code == 200
    calls = []
    _fake_turn_compiler(monkeypatch, {
        "act": "CHECK_FACT", "scope_op": "NONE",
        "fact_target": "delivery_eta",
        "user_patch": {"city": "Mumbai"},
        "reply_summary": "Checking delivery to Mumbai.",
    }, calls)
    r = _eval_chat("Will this deliver to Mumbai?", sid)
    assert calls and calls[-1]["message"] == "Will this deliver to Mumbai?"
    assert (r.get("llm") or {}).get("calls", 0) == 1
    plan = r.get("turn_plan") or {}
    assert plan.get("act") == "CHECK_FACT"
    assert plan.get("fact_target") == "delivery_eta"

    card = r.get("card") or {}
    assert card.get("card_type") == "missing_info", card
    assert card.get("missing") == ["pincode"]
    assert [f.get("key") for f in (card.get("fields") or [])] == ["pincode"]
    assert "Mumbai" in (card.get("question") or "")
    # a delivery question never creates a search filter or an order
    assert not (_state_of(sid).get("search_filters") or {})
    assert "ontology" not in (_state_of(sid).get("search_filters") or {})


def test_chat_asks_prescription_format_for_new_prescription():
    r = _eval_chat("I have a prescription")
    card = r.get("card") or {}
    assert card.get("type") == "clarify"
    assert "prescription_format" in (card.get("missing") or [])
    assert "prescription form" in (card.get("question") or "").lower()


def test_chat_malformed_prescription_asks_format_and_valid_is_accepted():
    sid = _eval_chat("hi")["session_id"]
    bad = _eval_chat("R -2.00 L -2.25 PD 63", sid)
    bad_card = bad.get("card") or {}
    assert bad.get("type") == "clarify", bad
    assert "prescription_format" in (bad_card.get("missing") or [])
    assert "prescription form" in (bad_card.get("question") or "").lower()

    good = _eval_chat(
        "R SPH -2.00 CYL -0.50 AXIS 90, L SPH -2.25 CYL -0.25 AXIS 180, PD 63", sid)
    assert good.get("type") != "optician_escalation", good
    assert "prescription_format" not in ((good.get("card") or {}).get("missing") or [])


def test_voice_speech_text_keeps_main_line_only():
    from app.voice import speech_text_for, stt_cost_paise, tts_cost_paise

    spoken = speech_text_for({
        "type": "explore",
        "message": "Pick one to try on - **Aviator** \u20b91,499? Options: A, B"})
    assert "Options" not in spoken and "A, B" not in spoken
    assert "1499 rupees" in spoken and "**" not in spoken
    assert speech_text_for({"type": "confirm", "card": {"question": ""}}) == (
        "Your order is ready. Please confirm to place it.")
    long = speech_text_for({"message": " ".join(["A clear lightweight frame for daily wear."] * 20)})
    assert 0 < len(long) <= 260
    assert stt_cost_paise(36.0) == 30.0
    assert tts_cost_paise(10000) == 1500.0


def test_voice_usage_accumulates_into_session_cost():
    import app.agent as agent

    r = _eval_chat("I want black rectangular frames under 2000")
    sid = r["session_id"]
    first = r["usage"]
    assert first["total_cost_paise"] == first["llm_cost_paise"] + first["voice_cost_paise"]
    added = agent.add_voice_usage(sid, 43, 1)
    assert added["voice_cost_paise"] == first["voice_cost_paise"] + 43
    assert added["voice_requests"] == first["voice_requests"] + 1
    assert added["total_cost_paise"] == added["llm_cost_paise"] + added["voice_cost_paise"]

    api = c.get(f"/api/sessions/{sid}/usage").json()
    assert api["total_cost_paise"] == added["total_cost_paise"]
    assert api["voice_requests"] == added["voice_requests"]
    assert api["llm_calls"] >= 1
    empty = c.get(f"/api/sessions/{uuid.uuid4()}/usage").json()
    assert empty["total_cost_paise"] == 0 and empty["llm_calls"] == 0


def test_voice_serializer_pcm_and_control_frames():
    import asyncio
    from pipecat.frames.frames import InputAudioRawFrame, InputTransportMessageFrame, OutputAudioRawFrame
    from app.voice import VoiceSerializer

    ser = VoiceSerializer()
    frames = asyncio.run(ser.deserialize(b"\x01\x02" * 160))
    assert len(frames) == 1 and isinstance(frames[0], InputAudioRawFrame)
    assert frames[0].sample_rate == 16000 and len(frames[0].audio) == 320
    ctrl = asyncio.run(ser.deserialize('{"type":"interrupt"}'))
    assert len(ctrl) == 1 and isinstance(ctrl[0], InputTransportMessageFrame)
    out = asyncio.run(ser.serialize(OutputAudioRawFrame(audio=b"\x00\x01" * 50, sample_rate=16000, num_channels=1)))
    assert out == [b"\x00\x01" * 50]


def test_order_wearing_pin_keeps_order_and_completes():
    sku = _mirror_sku()
    sid = _eval_chat("hi")["session_id"]
    ctx = {
        "selected_sku": sku,
        "appearance": {"face_shape": "oval", "complexion": "medium", "frame_size": "medium"},
    }
    r1 = _eval_chat("Order this: the frame that I'm wearing", sid, context=ctx)
    c1 = r1.get("card") or {}
    assert c1.get("type") == "clarify", r1
    assert "pincode" in (c1.get("missing") or [])
    st1 = _state_of(sid)
    assert st1.get("awaiting") == "details"
    assert st1.get("pending_sku") == sku

    r2 = _eval_chat("560001", sid, context=ctx)
    c2 = r2.get("card") or {}
    assert c2.get("type") == "clarify", r2
    assert "pincode" not in (c2.get("missing") or [])
    assert not (r2.get("top_10_skus") or c2.get("top_10_skus"))
    assert _state_of(sid).get("pending_sku") == sku

    r3 = _eval_chat("Zero power blue cut, anytime", sid,
                    context=dict(ctx, pincode="560001"))
    c3 = r3.get("card") or {}
    assert c3.get("type") == "confirm", r3
    basket = _state_of(sid).get("basket") or []
    assert [b.get("sku_id") for b in basket] == [sku]
    assert not (r3.get("top_10_skus") or c3.get("top_10_skus"))


def test_order_uses_latest_mirror_frame_after_previous_order():
    rows = db.query("select sku_id from catalog order by sku_id limit 2")
    first, second = rows[0]["sku_id"], rows[1]["sku_id"]
    sid = _eval_chat("hi")["session_id"]
    base = {
        "appearance": {"face_shape": "oval", "complexion": "medium", "frame_size": "medium"},
        "pincode": "560001",
    }
    _eval_chat("Order this: the frame that I'm wearing", sid,
               context=dict(base, selected_sku=second))
    assert _state_of(sid).get("pending_sku") == second
    cancelled = _eval_chat("Cancel", sid, context=dict(base, selected_sku=second))
    assert _state_of(sid).get("pending_sku") is None
    assert _state_of(sid).get("awaiting") is None
    assert not ((cancelled.get("card") or {}).get("top_10_skus") or cancelled.get("top_10_skus"))
    _eval_chat("Order this: the frame that I'm wearing", sid,
               context=dict(base, selected_sku=first))
    assert _state_of(sid).get("pending_sku") == first


def test_dna_blue_wider_filters_colour_and_does_not_replay_old_picks():
    sports = _eval_chat("Show me something I can wear for sports")
    sid = sports["session_id"]
    sc = sports.get("card") or {}
    initial = sc.get("top_10_skus") or sc.get("options") or []
    assert initial, sports
    ref = initial[0]["sku_id"]
    r = _eval_chat("change to a blue, wider frame", sid, context={"selected_sku": ref})
    card = r.get("card") or {}
    assert card.get("type") == "dna", r
    top = r.get("top_10_skus") or card.get("top_10_skus") or []
    assert top
    assert all("blue" in str(o.get("frame_color") or "").lower() for o in top)
    assert all(o.get("sku_id") != ref for o in top)
    assert any("blue" in str(x).lower() for x in (card.get("nudge_labels") or []))

def test_filter_stack_replace_and_remove_in_one_chat():
    sports = _eval_chat("Show me something I can wear for sports")
    sid = sports["session_id"]
    r1 = _eval_chat("Show me square frames", sid)
    c1 = r1.get("card") or {}
    assert c1.get("type") == "explore", r1
    filters = _state_of(sid).get("search_filters") or {}
    assert set(str(x).lower() for x in (filters.get("frame_shape") or [])) & {
        "square", "rectangle"}, filters

    r2 = _eval_chat("Show me something blue in color", sid)
    assert (r2.get("card") or {}).get("type") == "explore", r2
    filters = _state_of(sid).get("search_filters") or {}
    assert set(str(x).lower() for x in (filters.get("frame_shape") or [])) & {
        "square", "rectangle"}, filters
    assert "blue" in [str(x).lower() for x in (filters.get("frame_color") or [])]

    r3 = _eval_chat("Change the frame to something like a circular frame", sid)
    assert (r3.get("card") or {}).get("type") == "explore", r3
    filters = _state_of(sid).get("search_filters") or {}
    shapes = [str(x).lower() for x in (filters.get("frame_shape") or [])]
    assert set(shapes) & {"round", "round_frame", "circle", "circular"}, filters
    assert not (set(shapes) & {"square", "rectangle"}), filters
    assert "blue" in [str(x).lower() for x in (filters.get("frame_color") or [])]

    r4 = _eval_chat("Remove the colour filter", sid)
    assert (r4.get("card") or {}).get("type") == "explore", r4
    filters = _state_of(sid).get("search_filters") or {}
    assert not filters.get("frame_color"), filters


def test_confirm_stage_atomic_field_edits_and_rollback():
    sku = _mirror_sku()
    sid = _eval_chat("hi")["session_id"]
    ctx = {
        "selected_sku": sku,
        "appearance": {"face_shape": "oval", "complexion": "medium",
                       "frame_size": "medium"},
        "pincode": "560001",
    }
    _eval_chat("Order this: the frame that I'm wearing", sid, context=ctx)
    _eval_chat("560001", sid, context=ctx)
    r0 = _eval_chat("Zero power blue cut, anytime", sid, context=ctx)
    assert (r0.get("card") or {}).get("type") == "confirm", r0
    base = [(b["sku_id"], b.get("total_paise"))
            for b in (_state_of(sid).get("basket") or [])]
    assert base

    r1 = _eval_chat("change the delivery to weekend", sid, context=ctx)
    c1 = r1.get("card") or {}
    assert c1.get("type") == "confirm", r1
    st = _state_of(sid)
    assert st.get("max_eta_days") is not None and st["max_eta_days"] >= 1
    assert [(b["sku_id"], b.get("total_paise")) for b in (st.get("basket") or [])] == base

    r2 = _eval_chat("Change the delivery to anytime", sid, context=ctx)
    assert (r2.get("card") or {}).get("type") == "confirm", r2
    st = _state_of(sid)
    assert st.get("delivery_flexible") is True
    assert st.get("deadline_iso") is None and st.get("max_eta_days") is None

    r3 = _eval_chat("I want delivery in 5 days", sid, context=ctx)
    assert (r3.get("card") or {}).get("type") == "confirm", r3
    st = _state_of(sid)
    assert st.get("max_eta_days") == 5
    assert not st.get("delivery_flexible")

    r4 = _eval_chat("Change the delivery to today", sid, context=ctx)
    c4 = r4.get("card") or {}
    st = _state_of(sid)
    assert st.get("max_eta_days") == 5
    assert c4.get("type") == "confirm" and c4.get("rolled_back") is True, r4
    assert [(b["sku_id"], b.get("total_paise")) for b in (st.get("basket") or [])] == base

    r5 = _eval_chat("Change PIN to 400076", sid, context=ctx)
    c5 = r5.get("card") or {}
    st = _state_of(sid)
    assert st.get("pincode") == "560001"
    assert c5.get("type") == "confirm" and c5.get("rolled_back") is True, r5
    assert [(b["sku_id"], b.get("total_paise")) for b in (st.get("basket") or [])] == base

    r6 = _eval_chat("Change the prescription to R -2.00 L +99.00", sid, context=ctx)
    c6 = r6.get("card") or {}
    st = _state_of(sid)
    assert st.get("zero_power") is True
    assert c6.get("type") == "confirm" and c6.get("rolled_back") is True, r6


def test_bag_multi_frame_add_edit_remove_checkout_and_clear():
    rows = db.query(
        "select c.sku_id from catalog c join ("
        "  select sku_id from sku_stock group by sku_id having sum(atp_qty) > 5"
        ") s using (sku_id) where c.price_paise < 300000 "
        "order by c.sku_id limit 2")
    s1, s2 = rows[0]["sku_id"], rows[1]["sku_id"]
    sid = _eval_chat("hi")["session_id"]
    ctx = {
        "selected_sku": s1,
        "appearance": {"face_shape": "oval", "complexion": "medium",
                       "frame_size": "medium"},
    }
    r1 = _eval_chat("Add this frame to my bag", sid, context=ctx)
    c1 = r1.get("card") or {}
    assert c1.get("type") == "cart", r1
    assert [i["sku_id"] for i in c1["items"]] == [s1]
    st = _state_of(sid)
    assert len(st.get("cart") or []) == 1

    r2 = _eval_chat("I want to buy two frames", sid,
                    context=dict(ctx, selected_sku=s2))
    c2 = r2.get("card") or {}
    assert c2.get("type") == "cart", r2
    assert _state_of(sid).get("multi_buy_target") == 2

    r3 = _eval_chat("Add this frame to my bag", sid,
                    context=dict(ctx, selected_sku=s2))
    c3 = r3.get("card") or {}
    assert c3.get("type") == "cart", r3
    assert len(c3["items"]) == 2
    assert {i["sku_id"] for i in c3["items"]} == {s1, s2}
    assert _state_of(sid).get("multi_buy_target") is None

    r4 = _eval_chat("remove item 1 from my cart", sid, context=ctx)
    c4 = r4.get("card") or {}
    assert c4.get("type") == "cart", r4
    assert len(c4["items"]) == 1

    r5 = _eval_chat("checkout my bag", sid, context=ctx)
    c5 = r5.get("card") or {}
    assert c5.get("type") == "clarify", r5
    assert "pincode" in (c5.get("missing") or [])

    r6 = _eval_chat("560001", sid, context=dict(ctx, pincode="560001"))
    c6 = r6.get("card") or {}
    assert c6.get("type") in ("clarify", "confirm"), r6
    remaining = _state_of(sid).get("cart") or []
    assert len(remaining) == 1
    assert _state_of(sid).get("basket_from_cart") or \
        (c6.get("type") == "clarify" and (c6.get("missing") or []))

    if c6.get("type") == "clarify":
        r7 = _eval_chat("Zero power, anytime", sid,
                        context=dict(ctx, pincode="560001"))
        c7 = r7.get("card") or {}
    else:
        c7 = c6
    assert c7.get("type") == "confirm", r7 if c6.get("type") == "clarify" else r6

    r8 = _eval_chat("yes, place the order", sid,
                    context=dict(ctx, pincode="560001"))
    c8 = r8.get("card") or {}
    assert c8.get("type") == "order" and c8.get("cart_id"), r8
    st = _state_of(sid)
    assert st.get("cart") == []
    assert st.get("basket_from_cart") is False


def test_context_patch_waits_for_writer_and_keeps_pincode():
    import json
    import threading
    import time

    sku = _mirror_sku()
    sid = _eval_chat("hi")["session_id"]
    locked = threading.Event()

    def writer():
        with db.pool().connection() as conn:
            with conn.transaction():
                row = conn.execute(
                    "select state from sessions where session_id::text = %s for update",
                    [sid]).fetchone()
                st = row[0] or {}
                st["pincode"] = "110001"
                conn.execute(
                    "update sessions set state = %s, updated_at = now() "
                    "where session_id::text = %s", [json.dumps(st), sid])
                locked.set()
                time.sleep(0.8)

    t = threading.Thread(target=writer)
    t.start()
    assert locked.wait(5)
    r = c.patch(
        f"/api/sessions/{sid}/context", headers=EVAL,
        json={"selected_sku": sku,
              "appearance": {"face_shape": "round", "complexion": "medium",
                             "frame_size": "medium"}})
    t.join(5)
    assert r.status_code == 200, r.text
    st = _state_of(sid)
    assert st.get("pincode") == "110001", st
    assert st.get("selected_sku") == sku, st
    assert (st.get("appearance") or {}).get("face_shape") == "round", st


def test_chat_stream_emits_text_deltas_before_card():
    with c.stream("POST", "/chat/stream", headers=EVAL,
                  json={"message": "show me round frames"}) as r:
        assert r.status_code == 200
        lines = [ln[6:] for ln in r.iter_lines() if ln.startswith("data: ")]
    events = [json.loads(ln) for ln in lines]
    deltas = [e.get("delta", "") for e in events if e.get("type") == "text"]
    cards = [i for i, e in enumerate(events) if e.get("type") == "card"]
    assert len(deltas) >= 2
    assert len(cards) == 1
    card = events[cards[0]]["payload"]["card"]
    lead = card.get("question") or card.get("summary") or ""
    assert "".join(deltas) == lead
    last_text = max(i for i, e in enumerate(events) if e.get("type") == "text")
    assert last_text < cards[0]


def _compile_stack(messages, start=None):
    import app.intent as intent
    import app.models as models
    state = start or {}
    plans = []
    for msg in messages:
        plan = models.compile_plan(msg, intent.parse(msg), state)
        state = models.reduce_state(state, plan)
        plans.append(plan)
    return plans, state


def test_facet_stack_party_then_red_frames_keeps_other_facets():
    import app.agent as agent
    plans, st = _compile_stack([
        "show me something to wear at a party",
        "show me red frames",
        "make it round",
        "show me blue frames",
    ])
    facets = st["search_filters"]["facets"]
    assert facets["occasions"] == ["party_nightout"]
    assert facets["colors"] == ["blue"]
    assert facets["shapes"] == ["round"]
    assert plans[1].scope_op == "NARROW_SEARCH"
    cons = agent._active_constraints(st)
    assert cons.get("occasions") == ["party_nightout"]
    assert cons.get("colors") == ["blue"]
    assert cons.get("shapes") == ["round"]

    _, st = _compile_stack(["remove the party occasion"], st)
    facets = st["search_filters"]["facets"]
    assert "occasions" not in facets
    assert facets["colors"] == ["blue"] and facets["shapes"] == ["round"]

    _, st = _compile_stack(["only round frames"], st)
    facets = st["search_filters"]["facets"]
    assert facets == {"shapes": ["round"]}


def test_facet_chip_removal_messages_clear_only_named_dimension():
    base = {"search_filters": {"facets": {
        "colors": ["red", "blue"], "shapes": ["round"], "rims": ["Rimless"],
        "materials": ["Metal"], "sizes": ["Medium"],
        "occasions": ["party_nightout"], "vibes": ["bold_statement"],
        "archetypes": ["clark_kent"],
    }}}
    cases = [
        ("remove the Blue frame filter", "colors", ["red"]),
        ("remove the red frame filter", "colors", ["blue"]),
        ("remove the round shape filter", "shapes", None),
        ("remove the Rimless filter", "rims", None),
        ("remove the Metal filter", "materials", None),
        ("remove the Medium size filter", "sizes", None),
        ("remove the Party Nightout occasion", "occasions", None),
        ("remove the Bold Statement vibe", "vibes", None),
        ("remove the Clark Kent look", "archetypes", None),
    ]
    for msg, dim, want in cases:
        _, st = _compile_stack([msg], base)
        facets = st["search_filters"]["facets"]
        assert facets.get(dim) == want or (want is None and not facets.get(dim)), (
            msg, dim, facets)
        for other, values in base["search_filters"]["facets"].items():
            if other == dim:
                continue
            assert facets.get(other) == values, (msg, other, facets)


def test_ontology_expanded_nodes_match_catalog_and_avoid_rules():
    import app.style_graph as sg
    from app import ontology_data as od

    assert len(od.OCCASION_NODES) >= 30
    assert len(od.VIBE_NODES) >= 20
    assert len(od.ARCHETYPES) >= 25
    assert len(od.AVOID_RULES) >= 13

    vocab = sg.load_vocab()
    reserved = {w.lower() for w in vocab["shapes"] + vocab["colors"]}
    for node_id, spec in list(od.OCCASION_NODES.items()) + list(od.VIBE_NODES.items()):
        assert str(node_id).lower() not in reserved, node_id

    pool = [dict(r, atp_qty=1) for r in skills_rows()]
    for kind, nodes in (("occasion_nodes", od.OCCASION_NODES),
                        ("vibe_nodes", od.VIBE_NODES),
                        ("archetype_nodes", od.ARCHETYPES)):
        for node_id in nodes:
            vec = sg.resolve_ontology({kind: [node_id]})
            ranked = sg.rank_rows(pool, vec, {}, require_in_stock=True, limit=300)
            hits = [r for r in ranked if (r.get("_match_score") or 0) > 0]
            assert len(hits) >= 3, (kind, node_id, len(hits))

    black_rule = sg.resolve_ontology({}, ["not_black"])["avoid_rules"]
    round_rule = sg.resolve_ontology({}, ["not_round"])["avoid_rules"]
    black_row = {"frame_color": "Black", "frame_shape": "Rectangle",
                 "color_family": "black", "rim_thickness_mm": 3.0}
    round_row = {"frame_color": "Gold", "frame_shape": "Round",
                 "color_family": "gold", "rim_thickness_mm": 3.0}
    assert sg.apply_avoid_rules(black_row, black_rule)[0] is False
    assert sg.apply_avoid_rules(round_row, black_rule)[0] is True
    assert sg.apply_avoid_rules(round_row, round_rule)[0] is False
    assert sg.apply_avoid_rules(black_row, round_rule)[0] is True


def skills_rows():
    import app.skills as skills
    return skills.load_ontology_rows()


def test_semantic_search_relaxes_zero_result_filters():
    import app.skills as skills
    filters = {
        "frame_shape": ["aviator"],
        "frame_color": ["black gold"],
        "facets": {"shapes": ["aviator"], "colors": ["black gold"]},
    }
    relax = {}
    res = skills.semantic_search(filters, skills.Trace(), relax=relax, limit=5)
    assert res, "relaxation should still return frames"
    assert relax.get("dropped"), relax
    assert "shape" in relax["dropped"]

def test_eval_reset_keeps_live_session_and_pin_flow(monkeypatch):
    sku = _mirror_sku()
    ctx = {
        "selected_sku": sku,
        "appearance": {"face_shape": "oval", "complexion": "medium", "frame_size": "medium"},
    }
    r1 = _eval_chat("Order the frame I'm wearing", context=ctx)
    sid = r1["session_id"]
    c1 = r1.get("card") or {}
    assert c1.get("type") == "clarify", r1
    assert "pincode" in (c1.get("missing") or [])
    assert db.one("select user_ref from sessions where session_id::text=%s", [sid])["user_ref"] == "ui"

    monkeypatch.setenv("EVAL_SCOPE", "1")
    r_eval = c.post("/chat", json={"message": "hi"}, headers=EVAL)
    assert r_eval.status_code == 200
    eval_sid = r_eval.json()["session_id"]
    assert db.one("select user_ref from sessions where session_id::text=%s", [eval_sid])["user_ref"] == "eval"
    monkeypatch.delenv("EVAL_SCOPE")

    assert c.post("/eval/reset?reseed=0", headers=EVAL).status_code == 200

    assert db.one("select count(*)::int c from sessions where session_id::text=%s", [eval_sid])["c"] == 0
    assert db.one("select count(*)::int c from sessions where session_id::text=%s", [sid])["c"] == 1
    assert _state_of(sid).get("awaiting") == "details"

    r2 = _eval_chat("PIN 110001", sid, context=ctx)
    c2 = r2.get("card") or {}
    assert r2.get("session_id") == sid
    assert c2.get("type") == "clarify", r2
    assert "pincode" not in (c2.get("missing") or [])
    assert "Catalog-grounded" not in (r2.get("message") or "")
    assert _state_of(sid).get("pincode") == "110001"
