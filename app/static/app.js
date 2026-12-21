(() => {
  'use strict';

  const STAGE_ORDER = ['intent', 'catalog', 'pricing', 'rx', 'stock', 'commit'];
  const STAGE_DEFAULT = {
    intent: 'Understanding your request',
    catalog: 'Searching the live catalog',
    pricing: 'Pricing all-in with eligible offers',
    rx: 'Checking prescription fit',
    stock: 'Checking stock & delivery window',
    commit: 'Running the guard & locking stock',
  };
  const ORDINALS = ['first', 'second', 'third', 'fourth', 'fifth'];
  const LENS_LABEL = {
    ZERO_POWER: 'Zero power',
    BLUE_CUT: 'Zero power · blue-cut',
    PRESCRIPTION: 'Prescription lenses',
    SINGLE_VISION: 'Single vision lenses',
    PROGRESSIVE: 'Progressive lenses',
    BIFOCAL: 'Bifocal lenses',
  };

  function lensText(code, label) {
    return label || LENS_LABEL[code] || code || '';
  }

  const state = {
    sessionId: null,
    customerId: '',
    busy: false,
    lastText: null,
  };

  const $ = (sel) => document.querySelector(sel);
  const els = {
    messages: $('#messages'),
    empty: $('#empty'),
    samples: $('#samples'),
    composer: $('#composer'),
    input: $('#input'),
    send: $('#send'),
    stages: $('#stages'),
    statusPill: $('#status-pill'),
    mLatency: $('#m-latency'),
    mLlm: $('#m-llm'),
    mCost: $('#m-cost'),
    mGuard: $('#m-guard'),
    mSession: $('#m-session'),
    newChat: $('#new-chat'),
    profile: $('#profile-select'),
    chatPanel: $('#chat-panel'),
    chatToggle: $('#chat-toggle'),
    chatClose: $('#chat-close'),
  };

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function pill(text, kind) {
    return el('span', 'pill' + (kind ? ' ' + kind : ''), text);
  }

  function inr(paise) {
    const n = Math.round((Number(paise) || 0) / 100);
    return '₹' + n.toLocaleString('en-IN');
  }

  function rupees(paise) {
    return Math.round((Number(paise) || 0) / 100).toLocaleString('en-IN');
  }

  function costLabel(paise) {
    return '₹' + ((Number(paise) || 0) / 100).toFixed(2);
  }

  function latencyText(ms) {
    if (typeof ms !== 'number') return '';
    return ms < 1000 ? `${Math.max(1, Math.round(ms))} ms` : `${(ms / 1000).toFixed(1)}s`;
  }

  function issueText(code) {
    const map = {
      prescription_required: 'Prescription needed before this pair can be priced',
      rx_missing: 'Prescription missing',
      no_pd: 'Pupillary distance (PD) missing',
      high_power: 'High power — optician check needed',
      cyl_out_of_range: 'Cylinder value out of range',
      sph_out_of_range: 'Sphere value out of range',
    };
    return map[code] || String(code).replace(/_/g, ' ');
  }

  function ordinal(n) {
    return ORDINALS[n - 1] || `${n}th`;
  }

  function specText(o) {
    const color = o.frame_color || o.color || '';
    const shape = o.frame_shape || o.shape || '';
    const size = o.frame_size || (o.size_band ? o.size_band + ' fit' : '');
    return [color, shape, size, lensText(o.lens_type, o.lens_label)].filter(Boolean).join(' · ');
  }

  function scrollToBottom() {
    requestAnimationFrame(() => {
      if (els.messages) els.messages.scrollTop = els.messages.scrollHeight;
      const foot = document.querySelector('.composer-wrap') || els.messages.lastElementChild;
      if (!foot) return;
      const rect = foot.getBoundingClientRect();
      const target = window.scrollY + rect.bottom - window.innerHeight + 16;
      if (target > window.scrollY) window.scrollTo({ top: target, behavior: 'smooth' });
    });
  }

  function actionButton(label, sendsText, cls) {
    const b = el('button', 'btn small ' + (cls || 'outline'), label);
    b.type = 'button';
    b.addEventListener('click', () => {
      if (!state.busy) sendMessage(sendsText);
    });
    return b;
  }

  // ---------- Rail & metrics ----------
  function resetRail() {
    if (!els.stages) return;
    els.stages.querySelectorAll('li').forEach((li) => {
      li.classList.remove('active', 'done', 'blocked');
    });
  }

  function setRailStage(name) {
    if (!els.stages) return;
    const idx = STAGE_ORDER.indexOf(name);
    if (idx < 0) return;
    els.stages.querySelectorAll('li').forEach((li) => {
      const i = STAGE_ORDER.indexOf(li.dataset.stage);
      li.classList.remove('blocked');
      if (i < idx) {
        li.classList.remove('active');
        li.classList.add('done');
      } else if (i === idx) {
        li.classList.remove('done');
        li.classList.add('active');
      } else {
        li.classList.remove('active', 'done');
      }
    });
  }

  function finishRail(payload) {
    if (!els.stages) return;
    const labels = (payload.stage_labels || []).map((s) => s.name).filter(Boolean);
    const seen = new Set(labels);
    const verdict = String(payload.guard?.verdict || payload.card?.guard_verdict || '');
    const isBlocked = verdict.startsWith('VETO') || verdict.startsWith('BLOCK')
      || payload.type === 'security_blocked' || payload.type === 'optician_escalation';
    let lastSeen = null;
    STAGE_ORDER.forEach((s) => { if (seen.has(s)) lastSeen = s; });
    const blockedStage = payload.type === 'optician_escalation' ? 'rx'
      : (lastSeen || (payload.type === 'security_blocked' ? 'intent' : null));
    els.stages.querySelectorAll('li').forEach((li) => {
      const s = li.dataset.stage;
      li.classList.remove('active', 'blocked');
      if (seen.has(s)) li.classList.add('done');
      if (isBlocked && s === blockedStage) {
        li.classList.remove('done');
        li.classList.add('blocked');
      }
    });
  }

  function setStatus(text, kind) {
    if (!els.statusPill) return;
    els.statusPill.textContent = text;
    els.statusPill.className = 'pill ' + (kind || 'idle');
  }

  function updateMetrics(payload) {
    if (!els.mLatency) return;
    if (typeof payload.latency_ms === 'number') {
      els.mLatency.textContent = latencyText(payload.latency_ms);
    }
    const llm = payload.llm || {};
    els.mLlm.textContent = String(llm.calls ?? 0);
    els.mCost.textContent = costLabel(llm.cost_paise || 0);
    const verdict = payload.guard?.verdict || payload.card?.guard_verdict
      || (payload.type === 'security_blocked' ? payload.card?.verdict : '')
      || (payload.type === 'optician_escalation' ? 'VETO_RX_ESCALATE' : 'PASS');
    let kind = 'ok';
    if (/^VETO|^BLOCK/.test(verdict)) kind = 'danger';
    else if (verdict !== 'PASS' && verdict !== 'COMMITTED') kind = 'warn';
    els.mGuard.textContent = verdict;
    els.mGuard.className = 'pill ' + kind;
    if (payload.session_id) {
      els.mSession.textContent = String(payload.session_id).slice(0, 8);
      els.mSession.title = payload.session_id;
    }
  }

  // ---------- Card renderers ----------
  function cardMeta(payload) {
    const meta = el('div', 'meta');
    if (typeof payload.latency_ms === 'number') {
      meta.append(pill(latencyText(payload.latency_ms), 'accent'));
    }
    const llm = payload.llm || {};
    meta.append(pill(`LLM ${llm.calls || 0} call${llm.calls === 1 ? '' : 's'} · ${costLabel(llm.cost_paise || 0)}`, ''));
    if (payload.fast_mode || payload.card?.banner) meta.append(pill('Fast mode', 'warn'));
    return meta;
  }

  function renderClarify(card) {
    const frag = document.createDocumentFragment();
    if (card.question) frag.append(el('p', 'lead', card.question));
    const locked = card.locked || {};
    const bits = [];
    if (locked.budget_paise) bits.push(`budget ${inr(locked.budget_paise)}`);
    if (locked.budget_any) bits.push('no budget limit');
    if (locked.frame_size) bits.push(`${locked.frame_size} fit`);
    if (locked.frame_type) bits.push(locked.frame_type);
    if (locked.face_shape) bits.push(`${locked.face_shape} face`);
    if (locked.complexion) bits.push(`${locked.complexion} complexion`);
    if (locked.pincode) bits.push(`PIN ${locked.pincode}`);
    if (locked.use_case) bits.push(locked.use_case);
    if (locked.deadline_iso) bits.push(`by ${locked.deadline_iso}`);
    if (locked.delivery_flexible) bits.push('no delivery rush');
    if (bits.length) frag.append(el('p', 'sub', 'Already noted: ' + bits.join(' · ')));

    const missing = card.missing || [];
    const wants = (...keys) => (!card.ask || keys.includes(card.ask))
      && keys.some((k) => missing.includes(k));
    const replies = [];
    if (wants('pincode')) {
      replies.push(['PIN 411001', 'PIN 411001'], ['PIN 560001', 'PIN 560001'], ['PIN 110001', 'PIN 110001']);
    }
    if (wants('frame_size')) {
      replies.push(['Narrow', 'Narrow frame size'], ['Medium', 'Medium frame size'], ['Wide', 'Wide frame size']);
    }
    if (wants('lens_mode')) {
      replies.push(['Zero power · blue-cut', 'Zero power, blue-cut lenses'],
        ['I have a prescription', 'I have a prescription']);
    }
    if (wants('frame_type')) {
      replies.push(['Full Rim', 'Full Rim'], ['Half Rim', 'Half Rim'], ['Rimless', 'Rimless']);
    }
    if (wants('budget')) {
      replies.push(['Under ₹2,000', 'budget under ₹2,000'], ['Under ₹3,500', 'budget under ₹3,500'], ['No budget limit', 'no budget limit']);
    }
    if (wants('delivery')) {
      replies.push(['By Friday', 'deliver by Friday'], ['Anytime', 'anytime delivery']);
    }
    if (wants('face_shape')) {
      replies.push(['Oval face', 'Oval face'], ['Round face', 'Round face'], ['Square face', 'Square face']);
    }
    if (wants('complexion')) {
      replies.push(['Fair', 'Fair complexion'], ['Medium', 'Medium complexion'], ['Wheatish', 'Wheatish complexion'], ['Dusky', 'Dusky complexion']);
    }
    if (wants('prescription_format', 'saved_rx')) {
      replies.push(['Example Rx', 'R SPH -2.00 CYL -0.50 AXIS 90, L SPH -2.25 CYL -0.25 AXIS 180, PD 63']);
    }
    if (replies.length) {
      const chips = el('div', 'chips');
      replies.forEach(([label, text]) => chips.append(actionButton(label, text, 'ghost')));
      frag.append(chips);
    }
    return frag;
  }

  function renderWearerPlan(plan) {
    const frag = document.createDocumentFragment();
    if (!plan || !plan.length) return frag;
    const dl = el('dl', 'kv');
    plan.forEach((w) => {
      dl.append(el('dt', '', w.label || w.wearer_id));
      const dd = el('dd');
      const status = ['PASS', 'OK'].includes(w.rx_status) ? 'ok'
        : (['WARN', 'NEED_RX'].includes(w.rx_status) ? 'warn' : 'danger');
      dd.append(el('span', '', lensText(w.lens_type, w.lens_label)));
      dd.append(document.createTextNode(' '));
      dd.append(pill(String(w.rx_status || 'UNCHECKED').replace(/_/g, ' '), status));
      if (w.issues?.length) dd.append(el('div', 'sub', w.issues.map(issueText).join('; ')));
      dl.append(dd);
    });
    frag.append(dl);
    return frag;
  }

  function thumb(o) {
    if (o && o.image_url) {
      const img = el('img', 'opt-img');
      img.src = '/img?u=' + encodeURIComponent(o.image_url);
      img.alt = o.title || o.sku_id || 'frame';
      img.loading = 'lazy';
      img.addEventListener('error', () => {
        const ph = document.createElement('div');
        ph.className = 'opt-img placeholder';
        img.replaceWith(ph);
      });
      return img;
    }
    return el('div', 'opt-img placeholder');
  }

  function renderOptionRow(o, idx) {
    const box = el('div', 'opt' + (idx === 0 ? ' top' : ''));
    const main = el('div', 'opt-main');
    main.append(thumb(o));
    const body = el('div', 'opt-body');
    const head = el('div', 'opt-head');
    head.append(el('div', 'opt-title', o.title || o.sku_id));
    head.append(el('div', 'opt-price', o.price_label || o.total_label || inr(o.total_paise)));
    body.append(head);
    const specs = specText(o);
    if (specs || o.sku_id) body.append(el('div', 'opt-specs', [specs, o.sku_id].filter(Boolean).join(' · ')));
    const badges = el('div', 'opt-badges');
    if (typeof o.atp_qty === 'number') {
      badges.append(pill(o.atp_qty > 0 ? `In stock · ${o.atp_qty}` : 'Out of stock', o.atp_qty > 0 ? 'ok' : 'danger'));
    }
    if (o.eta_label) badges.append(pill(`Delivery ${o.eta_label}`, o.deadline_missed ? 'danger' : 'ok'));
    if (o.cod_eligible === true) badges.append(pill('COD available', 'ok'));
    if (o.cod_eligible === false) badges.append(pill('Prepaid only', ''));
    if (o.rating) badges.append(pill(`Rated ${Number(o.rating).toFixed(1)}`, ''));
    (o.applied_offers || []).forEach((of) => {
      const code = typeof of === 'string' ? of : (of.code || of.offer_code || '');
      if (code) badges.append(pill(code, 'accent'));
    });
    body.append(badges);
    const actions = el('div', 'opt-actions');
    actions.append(actionButton('Choose this', `Go with the ${ordinal(idx + 1)} one.`, 'primary'));
    body.append(actions);
    main.append(body);
    box.append(main);
    return box;
  }

  function renderOptions(card) {
    const frag = document.createDocumentFragment();
    if (card.summary) frag.append(el('p', 'sub', card.summary));
    frag.append(renderWearerPlan(card.wearer_plan));
    if (card.question) frag.append(el('p', 'lead', card.question));
    const list = el('div', 'opt-list');
    (card.options || []).forEach((o, i) => list.append(renderOptionRow(o, i)));
    frag.append(list);
    const mine = /add mine for (₹[\d,]+)/i.exec(card.question || '');
    if (mine) {
      const chips = el('div', 'chips');
      chips.append(actionButton(`Add my pair now (${mine[1]})`, `Add mine for ${mine[1]}. Pay online.`, 'primary'));
      frag.append(chips);
    }
    return frag;
  }

  function totalsRows(card) {
    const totals = el('div', 'totals');
    const row = (label, value, cls) => {
      const r = el('div', 'total-row' + (cls ? ' ' + cls : ''));
      r.append(el('span', '', label), el('span', '', value));
      totals.append(r);
    };
    if (card.subtotal_paise != null) row('Subtotal', inr(card.subtotal_paise));
    if (card.discount_paise) row('Offer discount', '−' + inr(card.discount_paise));
    if (card.gold_consent && card.gold_fee_paise) row('Gold membership', inr(card.gold_fee_paise));
    if (card.gold_consent && card.gold_discount_paise) row('Gold discount', '−' + inr(card.gold_discount_paise));
    row('Total all-in', card.total_label || inr(card.total_paise), 'grand');
    return totals;
  }

  function renderConfirm(card) {
    const frag = document.createDocumentFragment();
    if (card.question) frag.append(el('p', 'lead', card.question));
    const dl = el('dl', 'kv');
    (card.items || []).forEach((it) => {
      dl.append(el('dt', '', it.wearer_label || 'you'));
      dl.append(el('dd', '', `${it.title} · ${lensText(it.lens_type, it.lens_label)} · ${inr(it.total_paise)}`));
    });
    if (card.pincode) { dl.append(el('dt', '', 'Deliver to')); dl.append(el('dd', '', `PIN ${card.pincode}${card.eta_label ? ' · ' + card.eta_label : ''}`)); }
    const saved = card.saved_rx;
    if (saved) {
      dl.append(el('dt', '', 'Saved Rx'));
      dl.append(el('dd', '', `${saved.rx_id || 'on file'} · OD ${saved.od_sph} / OS ${saved.os_sph} · PD ${saved.pd_mm} mm · ${saved.size || ''} fit`));
    }
    frag.append(dl);
    frag.append(totalsRows(card));

    const checks = card.guard_checks;
    if (checks) {
      const badges = el('div', 'opt-badges');
      badges.style.marginTop = 'var(--space-3)';
      badges.append(pill(checks.pin_serviceable ? 'PIN serviceable' : 'PIN unserviceable', checks.pin_serviceable ? 'ok' : 'danger'));
      badges.append(pill(checks.budget_ok ? 'Within budget' : 'Over budget', checks.budget_ok ? 'ok' : 'danger'));
      badges.append(pill(checks.cod_eligible ? 'COD available' : 'Prepaid only', checks.cod_eligible ? 'ok' : 'warn'));
      frag.append(badges);
    }

    const actions = el('div', 'card-actions');
    const pay = card.payment_status;
    const pinOk = !checks || checks.pin_serviceable !== false;
    const budgetOk = !checks || checks.budget_ok !== false;
    const codOk = !checks || checks.cod_eligible !== false;
    if (!pinOk || !budgetOk) {
      actions.append(actionButton('Change PIN', 'Change PIN', 'primary'));
      actions.append(actionButton('Cancel', 'Cancel', 'ghost'));
    } else if (pay === 'PAID_DEMO') {
      actions.append(actionButton('Confirm order · Pay online', 'Confirm order. Pay online.', 'primary'));
      actions.append(actionButton('Cancel', 'Cancel', 'ghost'));
    } else if (pay === 'COD_CONFIRMED') {
      if (codOk) {
        actions.append(actionButton('Confirm order · Cash on delivery', 'Confirm order. COD.', 'primary'));
      } else {
        actions.append(actionButton('Confirm order · Pay online', 'Confirm order. Pay online.', 'primary'));
      }
      actions.append(actionButton('Cancel', 'Cancel', 'ghost'));
    } else {
      actions.append(actionButton('Confirm · Pay online', 'Confirm order. Pay online.', 'primary'));
      if (codOk) {
        actions.append(actionButton('Confirm · Cash on delivery', 'Confirm order. COD.', 'outline'));
      }
      actions.append(actionButton('Cancel', 'Cancel', 'ghost'));
    }
    frag.append(actions);
    return frag;
  }

  function renderOrder(card) {
    const frag = document.createDocumentFragment();
    const banner = el('div', 'order-banner');
    banner.append(el('span', 'tick', '✓'));
    const label = card.idempotent_replay
      ? `Order already placed${card.cart_id ? ' · ' + card.cart_id : ''}`
      : (card.cart_id ? `Order placed · ${card.cart_id}` : 'Order placed');
    banner.append(el('strong', '', label));
    frag.append(banner);
    const dl = el('dl', 'kv');
    (card.items || []).forEach((it) => {
      dl.append(el('dt', '', it.wearer_label || it.title || 'item'));
      dl.append(el('dd', '', [it.title && it.wearer_label ? it.title : null, lensText(it.lens_type, it.lens_label), it.qty && it.qty > 1 ? `× ${it.qty}` : null].filter(Boolean).join(' · ') || it.sku_id || ''));
    });
    dl.append(el('dt', '', 'Paid via'));
    dl.append(el('dd', '', card.payment_label || card.payment_status || '—'));
    if (card.eta_label) { dl.append(el('dt', '', 'Delivery')); dl.append(el('dd', '', card.eta_label)); }
    if (card.applied_offers?.length) {
      dl.append(el('dt', '', 'Offers'));
      dl.append(el('dd', '', card.applied_offers.map((o) => o.code || o.offer_code || o).join(', ')));
    }
    frag.append(dl);
    frag.append(totalsRows({
      subtotal_paise: card.subtotal_paise,
      discount_paise: card.discount_paise,
      gold_consent: card.gold_consent,
      gold_fee_paise: card.gold_fee_paise,
      gold_discount_paise: card.gold_discount_paise,
      total_paise: card.final_payable_paise ?? card.total_paise,
      total_label: inr(card.final_payable_paise ?? card.total_paise),
    }));
    return frag;
  }

  function renderBasketCompare(card) {
    const frag = document.createDocumentFragment();
    if (card.question) frag.append(el('p', 'lead', card.question));
    const itemsLine = (card.items || []).map((i) => `${i.title} (${lensText(i.lens_type, i.lens_label)})`).join(' + ');
    if (itemsLine) frag.append(el('p', 'sub', itemsLine));
    const compare = el('div', 'compare');
    const goldWins = (card.basket_b_total_paise ?? Infinity) < (card.basket_a_total_paise ?? Infinity);
    const boxA = el('div', 'compare-box' + (goldWins ? '' : ' best'));
    boxA.append(el('h4', '', 'Basket A · no Gold'));
    boxA.append(el('div', 'compare-price', card.basket_a_label || inr(card.basket_a_total_paise)));
    boxA.append(el('p', 'sub', 'Pay as you go, no membership.'));
    const boxB = el('div', 'compare-box' + (goldWins ? ' best' : ''));
    boxB.append(el('h4', '', 'Basket B · with Gold'));
    boxB.append(el('div', 'compare-price', card.basket_b_label || inr(card.basket_b_total_paise)));
    boxB.append(el('p', 'sub', `Includes ${inr(card.gold_fee_paise)} Gold membership and the best eligible Gold offer.`));
    compare.append(boxA, boxB);
    frag.append(compare);
    if (card.gold_savings_paise > 0) {
      frag.append(el('p', 'sub', `Basket B saves ${inr(card.gold_savings_paise)} today.`));
    }
    const actions = el('div', 'card-actions');
    if (goldWins) {
      actions.append(actionButton('Go with Basket B · Add Gold', 'Add Gold and go with Basket B. Pay online.', 'primary'));
      actions.append(actionButton('Basket A · no Gold', 'Confirm. Pay online.', 'outline'));
    } else {
      actions.append(actionButton('Go with Basket A · no Gold', 'Confirm. Pay online.', 'primary'));
      actions.append(actionButton('Basket B · Add Gold', 'Add Gold and go with Basket B. Pay online.', 'outline'));
    }
    actions.append(actionButton('Cancel', 'Cancel', 'ghost'));
    frag.append(actions);
    return frag;
  }

  function renderGoldAdvice(card) {
    const frag = document.createDocumentFragment();
    if (card.question) frag.append(el('p', 'lead', card.question));
    const compare = el('div', 'compare');
    const boxA = el('div', 'compare-box' + (card.worth_it ? '' : ' best'));
    boxA.append(el('h4', '', 'Without Gold'));
    boxA.append(el('div', 'compare-price', inr(card.no_gold_total_paise)));
    const boxB = el('div', 'compare-box' + (card.worth_it ? ' best' : ''));
    boxB.append(el('h4', '', 'With Gold'));
    boxB.append(el('div', 'compare-price', inr(card.gold_total_paise)));
    boxB.append(el('p', 'sub', `Includes ${inr(card.gold_fee_paise)} membership fee.`));
    compare.append(boxA, boxB);
    frag.append(compare);
    const actions = el('div', 'card-actions');
    if (card.worth_it) {
      actions.append(actionButton('Continue with Gold · Pay online', 'Add with Gold. Pay online.', 'primary'));
      actions.append(actionButton('Continue without Gold · Pay online', 'Cool, add it without Gold. Pay online.', 'outline'));
    } else {
      actions.append(actionButton('Continue without Gold · Pay online', 'Cool, add it without Gold. Pay online.', 'primary'));
      actions.append(actionButton('Continue with Gold · Pay online', 'Add with Gold. Pay online.', 'outline'));
    }
    frag.append(actions);
    return frag;
  }

  function renderAlternatives(alts) {
    const wrap = el('div', 'alternatives');
    (alts || []).forEach((a) => {
      const row = el('div', 'alt-row');
      row.append(thumb(a));
      const grow = el('div', 'grow');
      grow.append(el('div', 'opt-title', a.title || a.sku_id));
      const specs = [a.frame_color, a.frame_shape, a.frame_size, a.relaxed ? `relaxes ${a.relaxed}` : null, a.sku_id].filter(Boolean);
      grow.append(el('div', 'opt-specs', specs.join(' · ')));
      row.append(grow);
      row.append(el('div', 'opt-price', a.price_label || inr(a.total_paise)));
      row.append(actionButton('Use this', `Go with ${a.sku_id}.`, 'outline'));
      wrap.append(row);
    });
    return wrap;
  }

  function renderOffers(card) {
    const frag = document.createDocumentFragment();
    if (card.question) frag.append(el('p', 'lead', card.question));
    const list = el('div', 'alternatives');
    (card.offers || []).forEach((o) => {
      const row = el('div', 'alt-row');
      const grow = el('div', 'grow');
      grow.append(el('div', 'opt-title', o.title));
      grow.append(el('div', 'opt-specs',
        `${o.gold_required ? 'Gold members only' : 'Everyone'} · code ${o.code}`));
      row.append(grow);
      list.append(row);
    });
    if ((card.offers || []).length) frag.append(list);
    if (card.gold_fee_label) {
      frag.append(el('p', 'sub',
        `Gold membership: ${card.gold_fee_label} one-time. COD up to ${card.cod_max_label || '—'}. Prices in cart are re-checked live before payment.`));
    }
    return frag;
  }

  function renderNoMatch(card) {
    const frag = document.createDocumentFragment();
    if (card.question) frag.append(el('p', 'lead', card.question));
    if (card.alternatives?.length) frag.append(renderAlternatives(card.alternatives));
    return frag;
  }

  function renderRecover(card) {
    const frag = document.createDocumentFragment();
    const titles = {
      OUT_OF_STOCK: 'Stock changed while you were deciding',
      PRICE_DRIFT: 'Price changed — order not placed',
      PIN_UNSERVICEABLE: 'We do not deliver to that PIN yet',
      ETA_BREACH: 'That deadline cannot be met',
      OVER_BUDGET: 'That would go over your budget',
      COD_NOT_ELIGIBLE: 'Cash on delivery is not available for this order',
    };
    frag.append(el('h2', '', titles[card.reason] || 'I stopped before ordering'));
    if (card.question) frag.append(el('p', 'lead', card.question));
    if (card.old_total_paise != null && card.new_total_paise != null) {
      const dl = el('dl', 'kv');
      dl.append(el('dt', '', 'Earlier quote'), el('dd', '', inr(card.old_total_paise)));
      dl.append(el('dt', '', 'Now'), el('dd', '', inr(card.new_total_paise)));
      if (card.delta_paise) dl.append(el('dt', '', 'Change'), el('dd', '', (card.delta_paise > 0 ? '+' : '−') + inr(Math.abs(card.delta_paise))));
      frag.append(dl);
    }
    const actions = el('div', 'card-actions');
    if (card.reason === 'PRICE_DRIFT' && card.new_total_paise != null) {
      actions.append(actionButton(`Approve ${inr(card.new_total_paise)}`, `Yes, approve Rs ${rupees(card.new_total_paise)}.`, 'primary'));
    } else if (card.reason === 'ETA_BREACH' || card.reason === 'PIN_UNSERVICEABLE') {
      actions.append(actionButton('Use PIN 411001', 'Use PIN 411001', 'outline'));
    } else if (card.reason === 'COD_NOT_ELIGIBLE') {
      actions.append(actionButton('Switch to Pay online', 'Pay online', 'primary'));
    } else if (card.reason === 'OVER_BUDGET') {
      actions.append(actionButton('Drop one pair', 'Drop one pair', 'outline'));
    }
    if (card.alternatives?.length) {
      frag.append(renderAlternatives(card.alternatives));
    }
    if (actions.childElementCount) frag.append(actions);
    return frag;
  }

  function renderIssueEscalation(card) {
    const frag = document.createDocumentFragment();
    frag.append(el('h2', '', 'This prescription needs an optician'));
    if (card.question) frag.append(el('p', 'lead', card.question));
    if (card.issues?.length) {
      const ul = el('ul', 'issue-list');
      card.issues.forEach((iss) => {
        const text = typeof iss === 'string' ? iss : (iss.message || iss.label || iss.code || JSON.stringify(iss));
        ul.append(el('li', '', text));
      });
      frag.append(ul);
    }
    frag.append(el('p', 'sub', 'Nothing was ordered. A Lenskart optician can verify these values, or send corrected SPH / CYL / AXIS / PD.'));
    return frag;
  }

  function renderSecurityBlocked(card) {
    const frag = document.createDocumentFragment();
    frag.append(el('h2', '', 'Blocked by the security guard'));
    if (card.question) frag.append(el('p', 'lead', card.question));
    if (card.offer_check?.length) {
      const dl = el('dl', 'kv');
      card.offer_check.forEach((o) => {
        dl.append(el('dt', '', `Code ${o.code}`));
        dl.append(el('dd', '', o.valid ? 'Valid' : 'Not valid — ₹0 discount, not applied'));
      });
      frag.append(dl);
    }
    if (card.reasons?.length) frag.append(el('p', 'sub', 'Why: ' + card.reasons.join('; ')));
    return frag;
  }

  function renderEtaBlock(card) {
    const frag = document.createDocumentFragment();
    if (card.question) frag.append(el('p', 'lead', card.question));
    if (card.options?.length) {
      const list = el('div', 'opt-list');
      card.options.forEach((o, i) => list.append(renderOptionRow(o, i)));
      frag.append(list);
    }
    return frag;
  }

  function renderCard(card, payload) {
    const frag = document.createDocumentFragment();
    const type = card?.type || payload?.type || 'clarify';
    if (card?.banner) frag.append(el('div', 'banner', card.banner));
    switch (type) {
      case 'options': frag.append(renderOptions(card)); break;
      case 'offers': frag.append(renderOffers(card)); break;
      case 'confirm': frag.append(renderConfirm(card)); break;
      case 'order': frag.append(renderOrder(card)); break;
      case 'basket_compare': frag.append(renderBasketCompare(card)); break;
      case 'gold_advice': frag.append(renderGoldAdvice(card)); break;
      case 'no_match': frag.append(renderNoMatch(card)); break;
      case 'recover': frag.append(renderRecover(card)); break;
      case 'eta_block': frag.append(renderEtaBlock(card)); break;
      case 'optician_escalation': frag.append(renderIssueEscalation(card)); break;
      case 'security_blocked': frag.append(renderSecurityBlocked(card)); break;
      case 'clarify':
      default:
        frag.append(renderClarify(card || {}));
        if (!card?.question && payload?.message) frag.append(el('p', 'lead', payload.message));
        break;
    }
    if (payload && !['order'].includes(type)) frag.append(cardMeta(payload));
    return frag;
  }

  function errorCard(container, title, message, retryText, code) {
    container.classList.add('error-card');
    const h = el('h2', '', title);
    const p = el('p', 'lead', message);
    container.append(h, p);
    if (code) container.append(el('p', 'sub', 'Reference: ' + code));
    if (retryText !== false) {
      const actions = el('div', 'card-actions');
      const retry = el('button', 'btn small primary', 'Try again');
      retry.type = 'button';
      retry.addEventListener('click', () => {
        if (state.busy) return;
        container.closest('.msg')?.remove();
        sendMessage(retryText || state.lastText || '');
      });
      actions.append(retry);
      container.append(actions);
    }
  }

  // ---------- Transport ----------
  function parseSSEChunk(buffer) {
    const events = [];
    let idx;
    while ((idx = buffer.indexOf('\n\n')) >= 0) {
      const block = buffer.slice(0, idx);
      buffer = buffer.slice(idx + 2);
      const dataLines = [];
      block.split('\n').forEach((line) => {
        if (line.startsWith('data:')) dataLines.push(line.slice(5).trimStart());
      });
      if (!dataLines.length) continue;
      try {
        events.push(JSON.parse(dataLines.join('\n')));
      } catch (err) {
        // ignore malformed frame
      }
    }
    return { events, rest: buffer };
  }

  async function sendMessage(text) {
    const trimmed = String(text || '').trim();
    if (!trimmed || state.busy) return;
    state.lastText = trimmed;
    state.busy = true;
    els.send.disabled = true;
    els.input.disabled = false;
    els.input.value = '';
    autoGrow();
    els.empty.hidden = true;
    els.empty.style.display = 'none';

    // user bubble
    const userMsg = el('div', 'msg user');
    const bubble = el('div', 'bubble', trimmed);
    userMsg.append(bubble);
    els.messages.append(userMsg);

    // skeleton bubble
    const agentMsg = el('div', 'msg agent');
    const skeleton = el('div', 'skeleton');
    const skStage = el('div', 'sk-stage');
    const skLabel = el('span', '', 'Thinking…');
    skStage.append(el('span', 'spinner'), skLabel);
    skeleton.append(skStage, el('div', 'sk-line w70'), el('div', 'sk-line w40'), el('div', 'sk-line w55'));
    agentMsg.append(skeleton);
    els.messages.append(agentMsg);
    scrollToBottom();

    resetRail();
    setRailStage('intent');
    setStatus('Working', 'working');

    let sawCard = false;
    const applyPayload = (payload) => {
      sawCard = true;
      if (payload.session_id) state.sessionId = payload.session_id;
      finishRail(payload);
      updateMetrics(payload);
      skeleton.remove();
      const card = payload.card || {};
      const cardEl = el('div', 'card');
      cardEl.append(renderCard(card, payload));
      agentMsg.append(cardEl);
      scrollToBottom();
    };

    try {
      const resp = await fetch('/chat/stream', {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({
          message: trimmed,
          session_id: state.sessionId,
          customer_id: state.customerId || null,
        }),
      });

      if (!resp.ok) {
        let body = null;
        try { body = await resp.json(); } catch (e) { body = null; }
        skeleton.remove();
        finishRail({ stage_labels: [] });
        const code = body?.error?.code || String(resp.status);
        const msg = body?.error?.message || body?.message || `The server answered ${resp.status}. Nothing was ordered or charged.`;
        const throttled = code === 'RATE_LIMITED';
        errorCard(agentMsg, throttled ? 'Slow down for a moment' : 'The request did not complete', msg, trimmed, code);
        setRailStage('intent');
        setStatus(throttled ? 'Rate limited' : 'Error', throttled ? 'warn' : 'danger');
        scrollToBottom();
        return;
      }

      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';
      let streamError = null;

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const parsed = parseSSEChunk(buffer);
        buffer = parsed.rest;
        for (const ev of parsed.events) {
          if (ev.type === 'stage' || ev.stage) {
            const name = ev.stage;
            const label = ev.label || STAGE_DEFAULT[name] || 'Working';
            skLabel.textContent = label;
            if (name) setRailStage(name);
          } else if (ev.type === 'card' && ev.payload) {
            applyPayload(ev.payload);
          } else if (ev.type === 'error') {
            streamError = ev.message || 'The agent stopped mid-answer.';
          }
        }
      }

      if (!sawCard) {
        skeleton.remove();
        if (streamError) {
          errorCard(agentMsg, 'The agent stopped early', streamError + ' Nothing was ordered or charged.', trimmed);
        } else {
          errorCard(agentMsg, 'No answer came back', 'The connection closed before the agent replied. Nothing was ordered or charged.', trimmed);
        }
        setStatus('Error', 'danger');
        scrollToBottom();
      } else {
        setStatus('Ready', 'idle');
      }
    } catch (err) {
      skeleton.remove();
      errorCard(agentMsg, 'Could not reach the server', 'Check your connection and try again. Nothing was ordered or charged.', trimmed, 'NETWORK');
      setStatus('Offline', 'danger');
      scrollToBottom();
    } finally {
      state.busy = false;
      els.send.disabled = false;
      els.input.focus();
      scrollToBottom();
    }
  }

  // ---------- Composer behaviors ----------
  function autoGrow() {
    els.input.style.height = 'auto';
    els.input.style.height = Math.min(els.input.scrollHeight, 140) + 'px';
  }

  els.input.addEventListener('input', autoGrow);
  els.input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      if (!els.send.disabled) els.composer.requestSubmit();
    }
  });
  els.composer.addEventListener('submit', (e) => {
    e.preventDefault();
    sendMessage(els.input.value);
  });

  els.samples.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-prompt]');
    if (!btn || state.busy) return;
    sendMessage(btn.dataset.prompt);
  });

  els.profile.addEventListener('change', () => {
    if (state.busy) {
      els.profile.value = state.customerId;
      return;
    }
    state.customerId = els.profile.value;
    state.sessionId = null;
  });

  els.newChat.addEventListener('click', () => {
    if (state.busy) return;
    state.sessionId = null;
    state.lastText = null;
    els.messages.replaceChildren();
    els.empty.hidden = false;
    els.empty.style.display = '';
    resetRail();
    setStatus('Idle', 'idle');
    if (els.mLatency) {
      els.mLatency.textContent = '—';
      els.mLlm.textContent = '—';
      els.mCost.textContent = '—';
      els.mGuard.textContent = '—';
      els.mGuard.className = 'pill idle';
      els.mSession.textContent = 'new';
    }
    els.input.value = '';
    autoGrow();
    els.input.focus();
  });

  function openChat(prefill) {
    if (!els.chatPanel) return;
    els.chatPanel.hidden = false;
    els.chatPanel.classList.remove('chat-closed');
    document.body.classList.add('chat-open');
    if (els.chatToggle) els.chatToggle.setAttribute('aria-expanded', 'true');
    requestAnimationFrame(() => {
      if (prefill && els.input) els.input.value = prefill;
      if (els.input) els.input.focus();
    });
  }

  function closeChat() {
    if (!els.chatPanel) return;
    els.chatPanel.hidden = true;
    els.chatPanel.classList.add('chat-closed');
    document.body.classList.remove('chat-open');
    if (els.chatToggle) {
      els.chatToggle.setAttribute('aria-expanded', 'false');
      els.chatToggle.focus();
    }
  }

  window.openFastShop = openChat;

  if (els.chatToggle) els.chatToggle.addEventListener('click', () => {
    if (els.chatPanel && els.chatPanel.hidden) openChat();
    else closeChat();
  });
  if (els.chatClose) els.chatClose.addEventListener('click', closeChat);
  document.addEventListener('click', (e) => {
    if (e.target === document.body && document.body.classList.contains('chat-open')) closeChat();
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && els.chatPanel && !els.chatPanel.hidden) closeChat();
  });

  autoGrow();
})();
