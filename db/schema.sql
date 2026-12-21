-- SureCart / ClearCart — Track 04 agentic shopping schema
-- Money is stored as integer paise. All tables idempotent-create.

create extension if not exists pgcrypto;

create table if not exists catalog (
    sku_id            text primary key,
    title             text not null,
    brand             text,
    frame_shape       text,
    frame_type        text,
    frame_material    text,
    frame_color       text,
    frame_size        text,
    product_gender    text,
    classification    text,
    model_name        text,
    price_paise       bigint not null check (price_paise >= 0),
    market_price_paise bigint,
    rating            numeric,
    image_url         text,
    raw               jsonb
);
create index if not exists idx_catalog_brand  on catalog (brand);
create index if not exists idx_catalog_shape  on catalog (frame_shape);
create index if not exists idx_catalog_shape_lower on catalog (lower(frame_shape));
create index if not exists idx_catalog_type   on catalog (frame_type);
create index if not exists idx_catalog_color  on catalog (frame_color);
create index if not exists idx_catalog_material on catalog (frame_material);
create index if not exists idx_catalog_price  on catalog (price_paise);
create index if not exists idx_catalog_gender on catalog (product_gender);

create table if not exists sku_stock (
    sku_id     text not null references catalog(sku_id),
    store_id   text not null,
    atp_qty    integer not null check (atp_qty >= 0),
    synthetic  boolean not null default true,
    updated_at timestamptz not null default now(),
    primary key (sku_id, store_id)
);
create index if not exists idx_stock_store on sku_stock (store_id, atp_qty);

create table if not exists pin_eta (
    pincode     text primary key,
    zone        text not null,
    serviceable boolean not null,
    min_days    integer not null check (min_days >= 0),
    max_days    integer not null check (max_days >= min_days),
    synthetic   boolean not null default true
);

create table if not exists offers_gold (
    offer_code         text primary key,
    scope              text not null,
    gold_required      boolean not null,
    member_price_paise bigint,
    bundle_min_qty     integer,
    bundle_pct         integer,
    discount_pct       integer,
    stackable          boolean not null default false,
    synthetic          boolean not null default true,
    flat_paise         bigint
);
alter table offers_gold add column if not exists flat_paise bigint;

create table if not exists pricing_rules (
    rule_key    text primary key,
    value_paise bigint,
    value_int   integer,
    note        text
);

create table if not exists lens_addons (
    lens_type    text primary key,
    label        text not null,
    price_paise  bigint not null check (price_paise >= 0),
    requires_rx  boolean not null default false
);

create table if not exists customers (
    customer_id     text primary key,
    display_name    text not null,
    phone           text,
    saved_size      text,
    saved_rx_id     text,
    saved_rx        jsonb,
    has_active_gold boolean not null default false,
    last_cart       jsonb,
    synthetic       boolean not null default true,
    created_at      timestamptz not null default now()
);

create table if not exists sessions (
    session_id uuid primary key default gen_random_uuid(),
    user_ref   text,
    customer_id text,
    state      jsonb not null default '{}'::jsonb,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);
alter table sessions add column if not exists customer_id text;
alter table sessions add column if not exists state jsonb not null default '{}'::jsonb;
alter table sessions add column if not exists updated_at timestamptz not null default now();

create table if not exists carts (
    cart_id         uuid primary key default gen_random_uuid(),
    session_id      uuid references sessions(session_id),
    idempotency_key text not null unique,
    cart_status     text not null default 'DRAFT'
                    check (cart_status in ('DRAFT','COMMITTED','ROLLED_BACK')),
    payment_status  text not null default 'UNPAID'
                    check (payment_status in ('UNPAID','PAID_DEMO','COD_CONFIRMED')),
    items           jsonb not null,
    pincode         text,
    total_paise     bigint,
    eta_max_days    integer,
    guard_verdict   jsonb,
    customer_id     text,
    final_payable_paise bigint,
    gold_added      boolean not null default false,
    gold_consent    boolean not null default false,
    rx_verified     boolean not null default false,
    meta            jsonb not null default '{}'::jsonb,
    created_at      timestamptz not null default now(),
    updated_at      timestamptz not null default now()
);
alter table carts add column if not exists customer_id text;
alter table carts add column if not exists final_payable_paise bigint;
alter table carts add column if not exists gold_added boolean not null default false;
alter table carts add column if not exists gold_consent boolean not null default false;
alter table carts add column if not exists rx_verified boolean not null default false;
alter table carts add column if not exists meta jsonb not null default '{}'::jsonb;

create table if not exists trace_logs (
    id            bigint generated always as identity primary key,
    session_id    uuid,
    step          text not null,
    tool          text,
    request       jsonb,
    response      jsonb,
    ms            integer,
    tokens        integer,
    cost_paise    integer,
    guard_verdict text,
    llm_calls     integer not null default 0,
    rate_limited  boolean not null default false,
    created_at    timestamptz not null default now()
);
create index if not exists idx_trace_session on trace_logs (session_id, id);
alter table trace_logs add column if not exists llm_calls integer not null default 0;
alter table trace_logs add column if not exists rate_limited boolean not null default false;

-- ---------------------------------------------------------------------------
-- Pricing engine: single source of truth for quotes and commits.
-- Reads offers_gold / lens_addons / pricing_rules server-side; caller-supplied
-- codes are never accepted, so forged coupons have zero effect.
-- ---------------------------------------------------------------------------
create or replace function price_cart(
    p_items            jsonb,
    p_has_active_gold  boolean default false,
    p_use_gold         boolean default false
) returns jsonb
language plpgsql
as $$
declare
    v_item         jsonb;
    v_sku          text;
    v_qty          integer;
    v_lens         text;
    v_frame        bigint;
    v_lens_list    bigint;
    v_lens_charge  bigint;
    v_bc_flat      bigint := 0;
    v_lens_flat    bigint := 0;
    v_unit         bigint;
    v_line         bigint;
    v_lines        jsonb := '[]'::jsonb;
    v_subtotal     bigint := 0;
    v_total_qty    integer := 0;
    v_min_unit     bigint := null;
    v_bundle_pct   integer := 0;
    v_bundle_min   integer := 0;
    v_bundle_save  bigint := 0;
    v_promo_flat   bigint := 0;
    v_no_gold_disc bigint := 0;
    v_no_gold      bigint := 0;
    v_gold_pct     integer := 0;
    v_bogo_pct     integer := 0;
    v_bogo_min     integer := 0;
    v_allin_save   bigint := 0;
    v_bogo_save    bigint := 0;
    v_gold_disc    bigint := 0;
    v_gold_fee     bigint := 0;
    v_gold_total   bigint := 0;
    v_total        bigint := 0;
    v_discount     bigint := 0;
    v_use_gold_out boolean := false;
    v_offers       jsonb := '[]'::jsonb;
    v_has_bluecut  boolean := false;
    v_row          record;
begin
    if p_items is null or jsonb_typeof(p_items) <> 'array'
       or jsonb_array_length(p_items) = 0 then
        return jsonb_build_object('error', 'EMPTY_CART');
    end if;

    select coalesce(flat_paise, 0) into v_bc_flat
    from offers_gold where offer_code = 'BLUECUT-FLAT-200';
    v_bc_flat := coalesce(v_bc_flat, 0);

    for v_item in select * from jsonb_array_elements(p_items) loop
        v_sku := v_item->>'sku_id';
        v_qty := coalesce(nullif(v_item->>'qty', '')::int, 1);
        v_lens := upper(coalesce(nullif(v_item->>'lens_type', ''), 'ZERO_POWER'));

        if v_qty < 1 or v_qty > 5 then
            return jsonb_build_object('error', 'BAD_QTY', 'sku_id', v_sku);
        end if;
        if v_lens not in ('ZERO_POWER', 'BLUE_CUT', 'SINGLE_VISION',
                          'SINGLE_VISION_BLUE_CUT', 'BIFOCAL', 'PROGRESSIVE',
                          'ANTI_GLARE', 'PHOTOCHROMIC') then
            return jsonb_build_object('error', 'LENS_UNKNOWN', 'lens_type', v_lens);
        end if;

        select price_paise into v_frame from catalog where sku_id = v_sku;
        if not found then
            return jsonb_build_object('error', 'SKU_UNKNOWN', 'sku_id', v_sku);
        end if;

        select price_paise into v_lens_list from lens_addons where lens_type = v_lens;
        if not found then
            return jsonb_build_object('error', 'LENS_UNKNOWN', 'lens_type', v_lens);
        end if;

        v_lens_flat := 0;
        if v_lens in ('BLUE_CUT', 'SINGLE_VISION_BLUE_CUT') then
            v_has_bluecut := true;
            v_lens_flat := least(v_bc_flat, v_lens_list);
        end if;
        v_lens_charge := v_lens_list - v_lens_flat;
        v_unit := v_frame + v_lens_charge;
        v_line := v_unit * v_qty;

        v_subtotal := v_subtotal + v_line;
        v_total_qty := v_total_qty + v_qty;
        if v_min_unit is null or v_unit < v_min_unit then
            v_min_unit := v_unit;
        end if;

        v_lines := v_lines || jsonb_build_object(
            'sku_id', v_sku, 'qty', v_qty, 'lens_type', v_lens,
            'frame_paise', v_frame, 'lens_list_paise', v_lens_list,
            'lens_paise', v_lens_charge, 'lens_flat_paise', v_lens_flat,
            'unit_paise', v_unit, 'line_paise', v_line);
    end loop;

    -- Non-gold offers
    select bundle_pct, bundle_min_qty into v_bundle_pct, v_bundle_min
    from offers_gold
    where not gold_required and bundle_min_qty is not null
      and bundle_pct is not null and v_total_qty >= bundle_min_qty
    order by bundle_pct desc limit 1;
    if coalesce(v_bundle_pct, 0) > 0 then
        v_bundle_save := round(v_subtotal * v_bundle_pct / 100.0)::bigint;
    end if;

    select coalesce(sum(flat_paise), 0) into v_promo_flat
    from offers_gold
    where not gold_required and flat_paise is not null and scope = 'ALL';

    v_no_gold_disc := least(v_subtotal, v_bundle_save + v_promo_flat);
    v_no_gold := greatest(0, v_subtotal - v_no_gold_disc);

    -- Gold offers: best single gold rule (not stacked with each other)
    select discount_pct into v_gold_pct
    from offers_gold where offer_code = 'GOLD-ALLIN-10' and gold_required;
    select bundle_pct, bundle_min_qty into v_bogo_pct, v_bogo_min
    from offers_gold where offer_code = 'GOLD-BOGO' and gold_required;

    if coalesce(v_gold_pct, 0) > 0 then
        v_allin_save := round(v_subtotal * v_gold_pct / 100.0)::bigint;
    end if;
    if coalesce(v_bogo_pct, 0) > 0 and v_bogo_min is not null
       and v_total_qty >= v_bogo_min then
        v_bogo_save := round(v_min_unit * v_bogo_pct / 100.0)::bigint;
    end if;
    v_gold_disc := greatest(v_allin_save, v_bogo_save);

    select coalesce(value_paise, 40000) into v_gold_fee
    from pricing_rules where rule_key = 'gold_membership_fee_paise';
    v_gold_fee := coalesce(v_gold_fee, 40000);
    if p_has_active_gold then
        v_gold_fee := 0;
    end if;
    v_gold_total := greatest(0, v_subtotal - v_gold_disc + v_gold_fee);

    if p_has_active_gold or p_use_gold then
        v_use_gold_out := true;
        v_total := v_gold_total;
        v_discount := v_gold_disc;
    else
        v_use_gold_out := false;
        v_total := v_no_gold;
        v_discount := v_no_gold_disc;
    end if;

    if v_has_bluecut and v_bc_flat > 0 then
        v_offers := v_offers || to_jsonb('BLUECUT-FLAT-200'::text);
    end if;
    if v_use_gold_out then
        if v_bogo_save > 0 and v_bogo_save >= v_allin_save then
            v_offers := v_offers || to_jsonb('GOLD-BOGO'::text);
        elsif v_allin_save > 0 then
            v_offers := v_offers || to_jsonb('GOLD-ALLIN-10'::text);
        end if;
    else
        if v_bundle_save > 0 then
            v_offers := v_offers || to_jsonb('BUNDLE2-10'::text);
        end if;
        if v_promo_flat > 0 then
            v_offers := v_offers || to_jsonb('LAUNCH150'::text);
        end if;
    end if;

    return jsonb_build_object(
        'items', v_lines,
        'qty', v_total_qty,
        'subtotal_paise', v_subtotal,
        'no_gold_discount_paise', v_no_gold_disc,
        'no_gold_total_paise', v_no_gold,
        'gold_discount_paise', v_gold_disc,
        'gold_fee_paise', v_gold_fee,
        'gold_total_paise', v_gold_total,
        'gold_savings_vs_no_gold_paise', v_no_gold - v_gold_total,
        'gold_worth_it', v_gold_total < v_no_gold,
        'active_gold', p_has_active_gold,
        'use_gold', v_use_gold_out,
        'discount_paise', v_discount,
        'total_paise', v_total,
        'applied_offers', v_offers);
end;
$$;

-- Final authority on commit: locks stock, re-prices server-side, honours
-- idempotency (double click returns the existing row), and on any drift
-- returns ROLLED_BACK plus ranked alternatives instead of an error.
drop function if exists commit_cart_tx(text, uuid, jsonb, text, bigint, integer);

create or replace function commit_cart_tx(
    p_idempotency_key    text,
    p_session_id         uuid,
    p_items              jsonb,
    p_pincode            text,
    p_expected_total     bigint,
    p_max_eta_days       integer,
    p_customer_id        text default null,
    p_has_active_gold    boolean default false,
    p_use_gold           boolean default false,
    p_payment_status     text default 'UNPAID',
    p_max_budget_paise   bigint default null
) returns jsonb
language plpgsql
as $$
declare
    v_existing  carts%rowtype;
    v_item      jsonb;
    v_sku       text;
    v_qty       integer;
    v_store     text;
    v_locks     jsonb := '[]'::jsonb;
    v_eta       pin_eta%rowtype;
    v_cart_id   uuid;
    v_pricing   jsonb;
    v_total     bigint;
    v_rx_verified boolean := false;
    v_cod_max   bigint := 500000;
    v_alt       jsonb;
begin
    select * into v_existing from carts where idempotency_key = p_idempotency_key;
    if found then
        return jsonb_build_object(
            'status', v_existing.cart_status,
            'cart_id', v_existing.cart_id,
            'payment_status', v_existing.payment_status,
            'total_paise', v_existing.total_paise,
            'final_payable_paise', coalesce(v_existing.final_payable_paise, v_existing.total_paise),
            'gold_added', v_existing.gold_added,
            'gold_consent', v_existing.gold_consent,
            'rx_verified', v_existing.rx_verified,
            'idempotent_replay', true);
    end if;

    if p_items is null or jsonb_typeof(p_items) <> 'array'
       or jsonb_array_length(p_items) = 0 then
        return jsonb_build_object('status', 'ROLLED_BACK', 'reason', 'EMPTY_CART');
    end if;
    if p_payment_status not in ('UNPAID', 'PAID_DEMO', 'COD_CONFIRMED') then
        return jsonb_build_object('status', 'ROLLED_BACK', 'reason', 'BAD_PAYMENT_STATUS');
    end if;

    select * into v_eta from pin_eta where pincode = p_pincode;
    if not found or not v_eta.serviceable then
        return jsonb_build_object('status', 'ROLLED_BACK', 'reason', 'PIN_UNSERVICEABLE',
                                  'pincode', p_pincode);
    end if;
    if v_eta.max_days > p_max_eta_days then
        return jsonb_build_object('status', 'ROLLED_BACK', 'reason', 'ETA_BREACH',
                                  'eta_max_days', v_eta.max_days,
                                  'deadline_days', p_max_eta_days);
    end if;

    -- Lock stock in deterministic SKU order; no writes until all checks pass.
    for v_item in
        select value from jsonb_array_elements(p_items) order by value->>'sku_id'
    loop
        v_sku := v_item->>'sku_id';
        v_qty := coalesce(nullif(v_item->>'qty', '')::int, 1);
        if v_qty < 1 or v_qty > 5 then
            return jsonb_build_object('status', 'ROLLED_BACK', 'reason', 'BAD_QTY',
                                      'sku_id', v_sku);
        end if;
        select st.store_id into v_store
        from sku_stock st
        where st.sku_id = v_sku and st.atp_qty >= v_qty
        order by st.atp_qty desc
        limit 1
        for update of st;
        if not found then
            select coalesce(jsonb_agg(to_jsonb(a) order by a.price), '[]'::jsonb)
            into v_alt
            from (
                select c.sku_id, c.title, c.price_paise as price, c.frame_shape,
                       c.frame_color, c.frame_size, c.frame_material
                from catalog c
                where c.sku_id <> v_sku
                  and c.frame_size = (select frame_size from catalog where sku_id = v_sku)
                  and c.frame_shape = (select frame_shape from catalog where sku_id = v_sku)
                  and exists (select 1 from sku_stock s
                              where s.sku_id = c.sku_id and s.atp_qty >= v_qty)
                order by c.price_paise
                limit 4
            ) a;
            return jsonb_build_object('status', 'ROLLED_BACK', 'reason', 'OUT_OF_STOCK',
                                      'sku_id', v_sku, 'alternatives', coalesce(v_alt, '[]'::jsonb));
        end if;
        v_locks := v_locks || jsonb_build_object('sku_id', v_sku,
                                                 'store_id', v_store, 'qty', v_qty);
        if coalesce((v_item->>'rx_verified')::boolean, false) then
            v_rx_verified := true;
        end if;
    end loop;

    v_pricing := price_cart(p_items, p_has_active_gold, p_use_gold);
    if v_pricing ? 'error' then
        return jsonb_build_object('status', 'ROLLED_BACK', 'reason', v_pricing->>'error',
                                  'detail', v_pricing);
    end if;
    v_total := (v_pricing->>'total_paise')::bigint;

    if v_total <> p_expected_total then
        return jsonb_build_object('status', 'ROLLED_BACK', 'reason', 'PRICE_DRIFT',
                                  'expected_total_paise', p_expected_total,
                                  'actual_total_paise', v_total,
                                  'pricing', v_pricing);
    end if;
    if p_max_budget_paise is not null and v_total > p_max_budget_paise then
        return jsonb_build_object('status', 'ROLLED_BACK', 'reason', 'OVER_BUDGET',
                                  'total_paise', v_total,
                                  'budget_paise', p_max_budget_paise);
    end if;

    select coalesce(value_paise, 500000) into v_cod_max
    from pricing_rules where rule_key = 'cod_max_paise';
    v_cod_max := coalesce(v_cod_max, 500000);
    if p_payment_status = 'COD_CONFIRMED' and v_total > v_cod_max then
        return jsonb_build_object('status', 'ROLLED_BACK', 'reason', 'COD_NOT_ELIGIBLE',
                                  'total_paise', v_total, 'cod_max_paise', v_cod_max);
    end if;

    insert into carts (session_id, idempotency_key, cart_status, payment_status,
                       items, pincode, total_paise, final_payable_paise,
                       eta_max_days, guard_verdict, customer_id,
                       gold_added, gold_consent, rx_verified, meta)
    values (p_session_id, p_idempotency_key, 'COMMITTED', p_payment_status,
            p_items, p_pincode, v_total, v_total, v_eta.max_days,
            jsonb_build_object('verdict', 'PASS', 'pricing', v_pricing),
            p_customer_id, (p_use_gold or p_has_active_gold), p_use_gold,
            v_rx_verified,
            jsonb_build_object('applied_offers', v_pricing->'applied_offers',
                               'gold_fee_paise', v_pricing->'gold_fee_paise'))
    returning cart_id into v_cart_id;

    for v_item in select value from jsonb_array_elements(v_locks) loop
        update sku_stock
        set atp_qty = atp_qty - (v_item->>'qty')::int,
            updated_at = now()
        where sku_id = v_item->>'sku_id'
          and store_id = v_item->>'store_id';
    end loop;

    return jsonb_build_object(
        'status', 'COMMITTED', 'cart_id', v_cart_id, 'total_paise', v_total,
        'final_payable_paise', v_total, 'eta_max_days', v_eta.max_days,
        'payment_status', p_payment_status,
        'gold_added', (p_use_gold or p_has_active_gold),
        'gold_consent', p_use_gold,
        'rx_verified', v_rx_verified,
        'applied_offers', v_pricing->'applied_offers',
        'pricing', v_pricing,
        'idempotent_replay', false);
end;
$$;

-- Price many single-SKU candidates in one round trip using the same engine.
create or replace function price_candidates(
    p_skus             text[],
    p_lens_type        text,
    p_qty              integer default 1,
    p_has_active_gold  boolean default false,
    p_use_gold         boolean default false
) returns jsonb
language plpgsql
as $$
declare
    v_sku   text;
    v_items jsonb;
    v_out   jsonb := '{}'::jsonb;
begin
    foreach v_sku in array p_skus loop
        v_items := jsonb_build_array(jsonb_build_object(
            'sku_id', v_sku, 'qty', coalesce(p_qty, 1),
            'lens_type', upper(coalesce(nullif(p_lens_type, ''), 'ZERO_POWER'))));
        v_out := jsonb_set(v_out, array[v_sku],
                           price_cart(v_items, p_has_active_gold, p_use_gold));
    end loop;
    return v_out;
end;
$$;

-- ---------------------------------------------------------------------------
-- Frame try-on / search catalogue for all catalog rows.
-- Mirrors the 59-frame frontend catalog.json record shape, normalised:
--   frame_profiles        one row per SKU: card fields, record jsonb (full catalog.json shape)
--   frame_lenses          left/right lens openings as canvas fractions
--   frame_assets          source image URLs + generated cutout / lens-mask paths
--   frame_geometry        measurements taken from the cutout image
--   frame_search_factors  colour / material / style / alias factors + 24-d proxy embedding
--   frame_temples         temple-arm colour + material derived from the side photo
-- ---------------------------------------------------------------------------
alter table catalog add column if not exists side_image_url text;
alter table catalog add column if not exists frame_processed_at timestamptz;

create table if not exists frame_profiles (
    sku_id              text primary key references catalog(sku_id) on delete cascade,
    code                text,
    name                text not null,
    shape               text not null,
    color               text not null,
    image               text not null,
    fit                 real not null,
    lift                real not null default 0.015,
    brand               text,
    collection          text,
    category            text,
    material            text,
    material_family     text,
    rim_type            text,
    color_hex           text,
    color_hex_name      text,
    color_hex_measured  text,
    temple_color        text,
    temple_hex          text,
    lens_color          text,
    lens_tint_alpha     real not null default 0,
    gender              text,
    dimensions          text,
    dimensions_notation text,
    frame_width_mm      real,
    lens_width_mm       real,
    lens_height_mm      real,
    bridge_mm           real,
    temple_mm           real,
    weight_grams        real,
    frame_size          text,
    price               integer,
    mrp                 integer,
    currency            text not null default 'INR',
    discount_pct        integer,
    rating              real,
    rating_count        integer,
    review_count        integer,
    in_stock            boolean,
    stock_badge         text,
    stock_count         integer,
    included_lens       text,
    swatch_count        integer not null default 1,
    product_url         text,
    pastelness          real,
    superellipse_n      real,
    upsweep_deg         real,
    source              text not null,
    image_source        text not null,
    data_quality        text not null,
    inferred_fields     text[] not null default '{}',
    record              jsonb not null,
    created_at          timestamptz not null default now(),
    updated_at          timestamptz not null default now()
);
create index if not exists idx_frame_profiles_shape    on frame_profiles (shape);
create index if not exists idx_frame_profiles_material on frame_profiles (material_family);
create index if not exists idx_frame_profiles_rim      on frame_profiles (rim_type);
create index if not exists idx_frame_profiles_price    on frame_profiles (price);

create table if not exists frame_lenses (
    sku_id   text not null references frame_profiles(sku_id) on delete cascade,
    position text not null check (position in ('left', 'right')),
    cx       real not null,
    cy       real not null,
    rx       real not null,
    ry       real not null,
    source   text not null check (source in ('measured', 'prior')),
    primary key (sku_id, position)
);

create table if not exists frame_assets (
    sku_id             text primary key references frame_profiles(sku_id) on delete cascade,
    front_image_url    text,
    side_image_url     text,
    cutout_png_path    text not null,
    lens_mask_png_path text not null,
    front_sha256       text,
    side_sha256        text,
    cutout_width_px    integer not null,
    cutout_height_px   integer not null,
    cutout_bytes       integer,
    mask_bytes         integer,
    extracted_at       timestamptz not null default now()
);

create table if not exists frame_geometry (
    sku_id                   text primary key references frame_profiles(sku_id) on delete cascade,
    measured_from_image      boolean not null,
    lens_detection           text not null check (lens_detection in ('holes', 'edges', 'prior')),
    view_angle               text not null check (view_angle in ('front', 'angled', 'side', 'unknown')),
    superellipse_n           real,
    superellipse_fit_error   real,
    aspect_ratio             real,
    upsweep_deg              real,
    rim_thickness_mm         real,
    lens_pixels              integer,
    lens_opening_alpha_ratio real,
    contour_embedding        real[],
    lens_bbox_left           integer[],
    lens_bbox_right          integer[],
    source_width_px          integer not null,
    source_height_px         integer not null,
    normalisation_scale      real,
    source_bbox              integer[],
    px_per_mm                real,
    frame_alpha_measured     real,
    updated_at               timestamptz not null default now()
);

create table if not exists frame_search_factors (
    sku_id            text primary key references frame_profiles(sku_id) on delete cascade,
    shape_category    text not null,
    pastel_label      text,
    lab_primary       real[],
    lab_secondary     real[],
    delta_e           real,
    finish_type       text,
    frame_alpha       real,
    transparent_frame boolean not null default false,
    style_tags        text[] not null default '{}',
    multilingual_aliases jsonb not null default '{}'::jsonb,
    hedge_intervals   jsonb not null default '{}'::jsonb,
    relative_deltas   jsonb not null default '{}'::jsonb,
    rx_compat         jsonb not null default '{}'::jsonb,
    pd_fit_min_mm     integer,
    pd_fit_max_mm     integer,
    embedding         real[],
    embedding_source  text not null default 'proxy',
    updated_at        timestamptz not null default now()
);
create index if not exists idx_frame_factors_pastel on frame_search_factors (pastel_label);
create index if not exists idx_frame_factors_tags   on frame_search_factors using gin (style_tags);
create index if not exists idx_frame_factors_shape  on frame_search_factors (shape_category);
create index if not exists idx_frame_factors_clear  on frame_search_factors (transparent_frame) where transparent_frame;
create index if not exists idx_frame_geo_dna_search on frame_geometry (measured_from_image, view_angle, rim_thickness_mm, superellipse_n);
create index if not exists idx_stock_sku_atp        on sku_stock (sku_id, atp_qty);

create table if not exists frame_temples (
    sku_id       text primary key references frame_profiles(sku_id) on delete cascade,
    color_name   text,
    color_hex    text,
    color_source text not null,
    has_metal    boolean,
    pattern      text,
    thickness    text,
    temple       jsonb not null
);
